"""剪贴板文件操作服务。

职责单一：管理“复制 / 剪切 / 粘贴”以及删除、重命名等常用文件操作。
不依赖界面，也不修改数据库索引；索引刷新由调用方在操作完成后触发。
批量移动/复制/删除使用线程池并发执行，十万级文件时也不会长时间占用主线程。
"""
from __future__ import annotations

import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

MAX_WORKERS = 8


@dataclass
class ClipboardEntry:
    source: str
    cut: bool


class ClipboardService:
    """内存剪贴板：记录待粘贴的文件/文件夹路径。"""

    def __init__(self) -> None:
        self._entries: list[ClipboardEntry] = []

    @property
    def count(self) -> int:
        return len(self._entries)

    def copy(self, paths: list[str]) -> None:
        """复制模式放入剪贴板。"""
        self._entries = [
            ClipboardEntry(source=str(Path(item)), cut=False)
            for item in paths if Path(item).exists()
        ]

    def cut(self, paths: list[str]) -> None:
        """剪切模式放入剪贴板。"""
        self._entries = [
            ClipboardEntry(source=str(Path(item)), cut=True)
            for item in paths if Path(item).exists()
        ]

    def clear(self) -> None:
        self._entries.clear()

    def paste(
        self, target_dir: str, workers: int = MAX_WORKERS
    ) -> tuple[int, list[str], list[tuple[str, str]]]:
        """并发粘贴到目标目录；返回 (成功数, 失败说明, 路径变更列表)。"""
        target = Path(target_dir).expanduser()
        if not target.is_dir():
            return 0, [f"目标文件夹不存在：{target_dir}"], []
        entries = list(self._entries)
        if not entries:
            return 0, [], []
        allocate = _allocator(target)
        lock = threading.Lock()
        results: list[tuple[bool, str, tuple[str, str] | None]] = []

        def one(entry: ClipboardEntry):
            source = Path(entry.source)
            if not source.exists():
                return None
            destination = allocate(source.name)
            try:
                if entry.cut:
                    shutil.move(str(source), str(destination))
                elif source.is_dir():
                    shutil.copytree(source, destination, dirs_exist_ok=True)
                else:
                    shutil.copy2(source, destination)
            except OSError as exc:
                return (False, f"{source.name}：{exc}", None)
            relocation = (str(source), str(destination)) if entry.cut else None
            return (True, "", relocation)

        with ThreadPoolExecutor(max_workers=min(workers, len(entries))) as pool:
            for result in pool.map(one, entries):
                if result is not None:
                    with lock:
                        results.append(result)
        pasted = sum(1 for ok, _, _ in results if ok)
        failures = [error for ok, error, _ in results if not ok and error]
        relocations = [
            relocation for ok, _, relocation in results if ok and relocation
        ]
        if any(entry.cut for entry in entries):
            self.clear()
        return pasted, failures, relocations


def _allocator(target: Path):
    """返回线程安全的目标路径分配器，避免并发粘贴重名互相覆盖。"""
    lock = threading.Lock()
    reserved: set[str] = set()

    def allocate(name: str) -> Path:
        with lock:
            destination = _unique_target(target / name, reserved)
            reserved.add(str(destination).lower())
            return destination

    return allocate


def _unique_target(target: Path, reserved: set[str] | None = None) -> Path:
    """目标重名时追加 _1、_2，避免覆盖；文件夹与文件分别处理。"""

    def taken(path: Path) -> bool:
        if path.exists():
            return True
        return reserved is not None and str(path).lower() in reserved

    if not taken(target):
        return target
    is_file = target.is_file()
    stem, suffix = (target.stem, target.suffix) if is_file else (target.name, "")
    index = 1
    while True:
        candidate = target.with_name(f"{stem}_{index}{suffix}")
        if not taken(candidate):
            return candidate
        index += 1


def move_into(
    paths: list[str], target_dir: str, workers: int = MAX_WORKERS
) -> tuple[int, list[str], list[tuple[str, str]]]:
    """递归移动文件/文件夹到目标目录，完整保持内部子目录结构。"""
    target = Path(target_dir).expanduser()
    if not target.is_dir():
        return 0, [f"目标文件夹不存在：{target_dir}"], []
    allocate = _allocator(target)
    results: list[tuple[bool, str, tuple[str, str] | None]] = []

    def one(value: str):
        source = Path(value)
        if not source.exists():
            return None
        destination = allocate(source.name)
        try:
            shutil.move(str(source), str(destination))
        except OSError as exc:
            return (False, f"{source.name}：{exc}", None)
        return (True, "", (str(source), str(destination)))

    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(paths)))) as pool:
        for result in pool.map(one, paths):
            if result is not None:
                results.append(result)
    moved = sum(1 for ok, _, _ in results if ok)
    failures = [error for ok, error, _ in results if not ok and error]
    relocations = [
        relocation for ok, _, relocation in results if ok and relocation
    ]
    return moved, failures, relocations


def delete_paths(paths: list[str], workers: int = MAX_WORKERS) -> tuple[int, list[str]]:
    """并发删除文件或文件夹（不可恢复，调用方需先确认）。"""

    def one(value: str) -> str:
        path = Path(value)
        try:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
            else:
                return ""
            return ""
        except OSError as exc:
            return f"{path.name}：{exc}"

    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(paths)))) as pool:
        failures = [error for error in pool.map(one, paths) if error]
    return len(paths) - len(failures), failures


def rename_path(path: str, new_name: str) -> str:
    """重命名文件或文件夹，返回最终路径。"""
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"路径不存在：{path}")
    cleaned = str(new_name).strip()
    if not cleaned or cleaned in (".", ".."):
        raise ValueError("名称无效")
    if any(char in cleaned for char in '<>:"/\\|?*'):
        raise ValueError("名称包含非法字符")
    target = source.with_name(cleaned)
    if target.exists() and os.path.normcase(str(target)) != os.path.normcase(str(source)):
        raise FileExistsError(f"同名项目已存在：{cleaned}")
    source.rename(target)
    return str(target)

