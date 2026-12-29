"""初始化整理：扫描杂乱目录 -> 生成分类预览 -> 确认后移动 -> 一键还原。

与拖拽归档共用同一套分类规则、私有目录规则和数据库索引，但只处理
用户显式选中的初始化目录，不触碰同步按钮与拖拽流程。
"""
from __future__ import annotations

import json
import os
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .archiver import DEPENDENCY_DIRS, move_project_folder, safe_folder_name
from .categories import CATEGORY_INFO, category_dir_name
from .config import AppConfig, physical_private_dir, workspace_key
from .database import FileRecord, FileRepository
from .dedupe_service import choose_keeper, file_md5, group_by_hash
from .paths import APP_ROOT

# 扫描时直接跳过的文件类型：系统/二进制文件与无后缀文件由调用方单独处理
SKIP_EXTENSIONS = {".exe", ".dll", ".sys", ".lnk"}
# Office/WPS 打开文档时生成的临时锁文件前缀（如 ~$xxx.xlsx），不应参与归档
OFFICE_LOCK_PREFIX = "~$"


def is_office_lock(name: str) -> bool:
    """判断是否为 Office/WPS 临时锁文件。"""
    return str(name).startswith(OFFICE_LOCK_PREFIX)


def _folder_fingerprint(path: Path) -> frozenset[tuple[str, int]]:
    """目录内容指纹：相对路径 + 文件大小，用于判断是否已整体移动过。"""
    result: set[tuple[str, int]] = set()
    try:
        for current, dirs, files in os.walk(path):
            dirs[:] = [
                name for name in dirs
                if name not in SCAN_IGNORED_DIRS and not name.startswith(".")
            ]
            base = Path(current)
            for name in files:
                if is_office_lock(name):
                    continue
                item = base / name
                try:
                    size = item.stat().st_size
                except OSError:
                    size = -1
                result.add((str(item.relative_to(path)).replace("/", "\\"), size))
    except OSError:
        return frozenset()
    return frozenset(result)


def _same_folder_content(source: Path, target: Path) -> bool:
    """目标目录内容与源目录完全一致时，视为已初始化，不再重复移动。"""
    if not source.is_dir() or not target.is_dir():
        return False
    source_fp = _folder_fingerprint(source)
    if not source_fp:
        return False
    return source_fp == _folder_fingerprint(target)
# 判定为项目文件夹的特征（命中任意一个即可）
PROJECT_MARKERS = {".git", "package.json"}
# 不进入私有目录的缓存目录
SCAN_IGNORED_DIRS = DEPENDENCY_DIRS | {".idea", ".vscode"}
# 还原日志存放位置（不污染工作区目录）
BATCH_LOG_DIR = APP_ROOT / "init_batches"


@dataclass
class ScanItem:
    """预览中的一条操作项：移动归集或删除重复副本。"""

    source: str
    target: str
    kind: str  # "file" | "folder"
    category: str
    is_project: bool = False
    action: str = "move"  # "move" | "dedupe"
    md5: str = ""

    @property
    def name(self) -> str:
        return Path(self.source).name


@dataclass
class ScanPlan:
    """一次扫描的完整预览结果，扫描阶段绝不移动任何文件。"""

    source_dir: str
    items: list[ScanItem] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    duplicate_groups: list[dict] = field(default_factory=list)
    compliant: bool = False

    def summary(self) -> str:
        counts = Counter(item.category for item in self.items)
        groups = [f"{name} {count} 项" for name, count in counts.most_common()]
        deduped = sum(1 for item in self.items if item.action == "dedupe")
        if deduped:
            groups.append(f"去重 {deduped} 项")
        return "；".join(groups) if groups else "没有可整理的内容"

    @property
    def file_count(self) -> int:
        return sum(1 for item in self.items if item.kind == "file")

    @property
    def folder_count(self) -> int:
        return sum(1 for item in self.items if item.kind == "folder")


@dataclass
class ExecuteResult:
    """执行结果：记录每一项的成功/失败明细，用于结果弹窗与还原日志。"""

    entries: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)
    successes: list[dict] = field(default_factory=list)
    log_path: str = ""

    @property
    def moved_count(self) -> int:
        return len(self.entries)

    def add_failure(self, name: str, reason: str, category: str = "") -> None:
        self.failures.append(
            {"name": name, "reason": reason, "category": category}
        )

    def add_success(self, name: str, action: str, source: str, target: str) -> None:
        self.successes.append(
            {
                "name": name, "action": action,
                "source": source, "target": target,
            }
        )


def _key(path: str | Path) -> str:
    """Windows 大小写不敏感，比较目标路径时统一格式。"""
    return os.path.normcase(str(path)).replace("/", "\\")


def _unique_for_plan(target: Path, used: set[str], *, is_dir: bool) -> Path:
    """预览阶段就把计划内同名冲突错开，避免执行时相互覆盖。"""
    base, suffix = (target.name, "") if is_dir else (target.stem, target.suffix)
    candidate = target
    index = 1
    while _key(candidate) in used or candidate.exists():
        candidate = target.parent / f"{base}_{index}{suffix}"
        index += 1
    used.add(_key(candidate))
    return candidate


def _is_project_dir(path: Path) -> bool:
    try:
        return any(child.name in PROJECT_MARKERS for child in path.iterdir())
    except OSError:
        return False


def _iter_files(directory: Path):
    """递归遍历已有分类目录中的文件，但跳过缓存与隐藏目录。"""
    for current, dirs, files in os.walk(directory):
        dirs[:] = [
            name for name in dirs
            if name not in SCAN_IGNORED_DIRS and not name.startswith(".")
        ]
        for name in files:
            if is_office_lock(name):
                continue
            candidate = Path(current) / name
            if candidate.is_file():
                yield candidate


def _category_target(path: Path, root: Path, config: AppConfig) -> tuple[Path, str]:
    ext = path.suffix.lower()
    category = config.classify_rules.get(ext, "Others")
    if category not in CATEGORY_INFO or category in ("All", "Projects"):
        category = "Others"
    folder_name = safe_folder_name(
        config.category_dirs.get(category) or category_dir_name(category)
    )
    if folder_name == physical_private_dir(config):
        folder_name = category_dir_name(category)
    return root / folder_name, category


def _category_dirs(config: AppConfig) -> set[str]:
    """工作区根目录下所有合法的归集目录名（小写规范化）。"""
    names = {
        os.path.normcase(safe_folder_name(value))
        for value in config.category_dirs.values() if value
    }
    names.add(os.path.normcase(safe_folder_name(physical_private_dir(config))))
    return names


def _expected_category_dir(path: Path, root: Path, config: AppConfig) -> Path:
    """文件后缀对应的正确归集目录。"""
    target_dir, _ = _category_target(path, root, config)
    return target_dir


def _is_in_correct_category(path: Path, root: Path, config: AppConfig) -> bool:
    """文件是否已位于其后缀对应的分类目录中。"""
    try:
        return path.parent.resolve() == _expected_category_dir(path, root, config).resolve()
    except OSError:
        return False


def scan_workspace(config: AppConfig) -> ScanPlan:
    """扫描工作区，生成增量整理预览（只读）。

    只处理三类需要变更的内容：
    1. 根目录的文件夹 —— 整体移入私有目录，内部结构不变；
    2. 根目录的零散文件 —— 按后缀归入分类目录；
    3. 分类目录中分错区的文件 —— 移到后缀对应的正确分类目录；
    另外按 MD5 识别重复文件，只保留一份。
    已经归位且无重复的文件完全不动，不产生任何操作项。
    """
    root = Path(config.archive_dir).expanduser()
    if not root.is_dir():
        raise ValueError("当前工作区目录不存在，请先到「设置 → 工作区」配置")
    private_dir = safe_folder_name(physical_private_dir(config))
    plan = ScanPlan(source_dir=str(root))

    allowed = _category_dirs(config)
    category_names = {
        os.path.normcase(safe_folder_name(value))
        for value in config.category_dirs.values() if value
    }
    private_key = os.path.normcase(private_dir)
    used_targets: set[str] = set()

    def add_move(item: ScanItem) -> None:
        # 源和目标相同则无需操作。
        if os.path.normcase(item.source) == os.path.normcase(item.target):
            return
        plan.items.append(item)

    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except OSError as exc:
        raise ValueError(f"无法读取工作区：{exc}") from exc

    for child in children:
        name_key = os.path.normcase(child.name)
        if child.name in SCAN_IGNORED_DIRS or child.name.startswith("."):
            plan.skipped.append(f"{child.name}（缓存/隐藏目录）")
            continue
        if child.is_dir():
            if name_key == private_key:
                plan.skipped.append(f"{child.name}（私有目录，跳过）")
                continue
            if name_key in category_names:
                # 分类目录：只检查内部文件是否放错区，已归位的不动。
                for file_path in _iter_files(child):
                    if not _is_in_correct_category(file_path, root, config):
                        target_dir, category = _category_target(file_path, root, config)
                        add_move(ScanItem(
                            source=str(file_path),
                            target=str(target_dir / file_path.name),
                            kind="file", category=f"纠正分区→{category}",
                            md5=file_md5(file_path),
                        ))
                continue
            # 根目录的其他文件夹：整体移入私有目录，不拆解内部结构。
            target = root / private_dir / child.name
            if _same_folder_content(child, target):
                # 目标已有一份内容完全相同的目录，视为已初始化，避免嵌套重复。
                plan.skipped.append(f"{child.name}（私有目录中已有相同内容，跳过）")
                continue
            target = _unique_for_plan(target, used_targets, is_dir=True)
            add_move(ScanItem(
                source=str(child), target=str(target),
                kind="folder", category="Projects",
                is_project=_is_project_dir(child),
            ))
        elif child.is_file():
            if is_office_lock(child.name):
                plan.skipped.append(f"{child.name}（Office 临时锁文件）")
                continue
            if not child.suffix:
                plan.skipped.append(f"{child.name}（无后缀文件）")
                continue
            target_dir, category = _category_target(child, root, config)
            add_move(ScanItem(
                source=str(child), target=str(target_dir / child.name),
                kind="file", category=category, md5=file_md5(child),
            ))

    # 去重：只校验需要移动的文件 + 已在分类目录中的文件（已归位文件也要查重）。
    candidates = [item.source for item in plan.items if item.kind == "file"]
    for name in category_names:
        directory = root / name
        if directory.is_dir() and name != private_key:
            candidates.extend(str(path) for path in _iter_files(directory))

    duplicates = group_by_hash(candidates)
    category_paths = [str(root / safe_folder_name(v)) for v in config.category_dirs.values()]
    planned_sources = {os.path.normcase(item.source) for item in plan.items}
    for (name_key, checksum), members in sorted(duplicates.items()):
        keeper = choose_keeper(members, category_paths)
        plan.duplicate_groups.append({
            "md5": checksum,
            "keeper": keeper,
            "members": members,
            "filename": name_key,
        })
        for member in members:
            if os.path.normcase(member) == os.path.normcase(keeper):
                continue
            member_key = os.path.normcase(member)
            if member_key in planned_sources:
                # 已计划移动的文件：改为直接删除重复副本
                item = next(
                    item for item in plan.items
                    if os.path.normcase(item.source) == member_key
                )
                item.action = "dedupe"
                item.category = "重复文件"
                # target 在去重流程里不参与执行，这里记录保留项供预览展示。
                item.target = keeper
            else:
                plan.items.append(ScanItem(
                    source=member, target=keeper, kind="file",
                    category="重复文件", action="dedupe", md5=checksum,
                ))

    plan.compliant = not plan.items
    return plan


def scan_directory(source_dir: str, config: AppConfig) -> ScanPlan:
    """扫描指定目录生成预览计划（只读，不移动文件和文件夹）。"""
    source = Path(source_dir).expanduser()
    if not source.is_dir():
        raise ValueError(f"目录不存在或不是文件夹：{source_dir}")
    root = Path(config.archive_dir).expanduser()
    private_dir = safe_folder_name(physical_private_dir(config))
    plan = ScanPlan(source_dir=str(source))

    try:
        root_key = root.resolve()
    except OSError:
        root_key = root
    if _key(source) == _key(root):
        raise ValueError("初始化目录不能就是当前工作区本身，请选择待整理的杂乱目录")

    # 已有分类目录名 -> 分类，用于合并这些目录中已有的文件
    category_names = {
        safe_folder_name(name): category
        for category, name in config.category_dirs.items()
        if category in CATEGORY_INFO and category != "All"
    }

    used_targets: set[str] = set()
    try:
        children = sorted(source.iterdir(), key=lambda item: item.name.lower())
    except OSError as exc:
        raise ValueError(f"无法读取目录：{exc}") from exc

    for child in children:
        try:
            if child.resolve() == root_key:
                plan.skipped.append(f"{child.name}（当前工作区）")
                continue
        except OSError:
            pass
        if child.name in SCAN_IGNORED_DIRS:
            plan.skipped.append(f"{child.name}（缓存目录）")
            continue

        if child.is_dir():
            category = category_names.get(child.name)
            if category:
                # 已有分类目录：把里面的文件按规则合并到工作区对应分类
                for file_path in _iter_files(child):
                    _plan_one_file(
                        file_path, root, config, private_dir, plan, used_targets
                    )
                continue
            is_project = _is_project_dir(child)
            target_dir = root / private_dir
            target = _unique_for_plan(
                target_dir / child.name, used_targets, is_dir=True
            )
            plan.items.append(
                ScanItem(
                    source=str(child),
                    target=str(target),
                    kind="folder",
                    category="Projects",
                    is_project=is_project,
                )
            )
            continue

        if child.is_file():
            _plan_one_file(child, root, config, private_dir, plan, used_targets)

    return plan


def _plan_one_file(
    path: Path,
    root: Path,
    config: AppConfig,
    private_dir: str,
    plan: ScanPlan,
    used_targets: set[str],
) -> None:
    ext = path.suffix.lower()
    if not ext:
        plan.skipped.append(f"{path.name}（无后缀文件）")
        return
    if ext in SKIP_EXTENSIONS:
        plan.skipped.append(f"{path.name}（跳过 {ext} 文件）")
        return
    target_dir, category = _category_target(path, root, config)
    target = target_dir / path.name
    plan.items.append(
        ScanItem(
            source=str(path),
            target=str(target),
            kind="file",
            category=category,
        )
    )


def _friendly_error(name: str, exc: Exception) -> str:
    """把系统异常翻译成用户能看懂的提示。"""
    text = str(exc)
    winerror = getattr(exc, "winerror", None)
    if winerror in (32, 33) or "Permission denied" in text or "另一个程序正在使用" in text:
        return (
            f"{name}：文件正被其他程序占用（如 Excel/WPS 打开中），"
            "请关闭该程序后重试"
        )
    if isinstance(exc, FileNotFoundError):
        return f"{name}：文件已不存在或已被移动"
    if isinstance(exc, NotADirectoryError):
        return f"{name}：目标路径的上级不是文件夹"
    return f"{name}：{text}"


def _safe_size(source: Path, target: Path) -> int:
    try:
        return (target if target.exists() else source).stat().st_size
    except OSError:
        return 0


def execute_plan(
    plan: ScanPlan,
    config: AppConfig,
    repository: FileRepository,
    progress: Callable[[int, int, str], None] | None = None,
) -> ExecuteResult:
    """按预览计划执行移动并写入数据库索引，返回可用于还原的批次日志。"""
    result = ExecuteResult()
    if not plan.items:
        return result
    root = Path(config.archive_dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    workspace = config.current_workspace_path or config.archive_dir
    created_at = datetime.now().isoformat(timespec="seconds")
    total = len(plan.items)

    for index, item in enumerate(plan.items, start=1):
        if progress:
            progress(index, total, item.name)
        source = Path(item.source)
        if not source.exists():
            result.add_failure(item.name, "源文件已不存在", item.category)
            continue

        if item.action == "dedupe":
            try:
                # 重复副本先备份再删除，确保一键还原可恢复。
                backup_dir = BATCH_LOG_DIR / "backups" / datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_dir.mkdir(parents=True, exist_ok=True)
                backup = backup_dir / f"{index}_{source.name}"
                shutil.copy2(source, backup)
                source.unlink()
                result.entries.append(
                    {
                        "record_id": None,
                        "source": str(source),
                        "target": str(backup),
                        "is_dir": False,
                        "category": "重复文件",
                        "dedupe": True,
                    }
                )
            except OSError as exc:
                result.add_failure(item.name, f"去重失败：{exc}", item.category)
                continue
            result.add_success(item.name, "去重", str(source), str(backup))
            continue

        is_dir = item.kind == "folder" or source.is_dir()
        target = Path(item.target)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # 初始化是幂等操作：目标已存在时直接覆盖，不生成 _1 副本。
            safe_target = target
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink()
            if is_dir:
                folder_failures = move_project_folder(source, safe_target)
                for message in folder_failures:
                    result.add_failure(item.name, message, item.category)
            else:
                shutil.move(str(source), str(safe_target))
            record = FileRecord(
                original_path=str(source),
                new_path=str(safe_target),
                filename=item.name,
                ext="" if is_dir else source.suffix.lower(),
                file_size=0 if is_dir else _safe_size(source, safe_target),
                created_at=created_at,
                is_dir=is_dir,
                category=item.category,
                workspace=workspace,
            )
            record_id = repository.insert(record)
            result.entries.append(
                {
                    "record_id": record_id,
                    "source": str(source),
                    "target": str(safe_target),
                    "is_dir": is_dir,
                    "category": item.category,
                }
            )
            result.add_success(
                item.name,
                "移入私有目录" if is_dir else f"归类到 {item.category}",
                str(source),
                str(safe_target),
            )
        except Exception as exc:  # 单项失败不影响批次其余项
            result.add_failure(
                item.name, _friendly_error(item.name, exc).split("：", 1)[-1], item.category
            )

    if result.entries:
        BATCH_LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = BATCH_LOG_DIR / f"init_{stamp}.json"
        log_path.write_text(
            json.dumps(
                {
                    "created_at": created_at,
                    "source_dir": plan.source_dir,
                    "workspace": workspace,
                    "entries": result.entries,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        result.log_path = str(log_path)
    return result


def latest_batch_log(workspace: str = "") -> Path | None:
    """返回最近一次初始化批次日志；指定 workspace 时只匹配该工作区。"""
    if not BATCH_LOG_DIR.is_dir():
        return None
    logs = sorted(
        BATCH_LOG_DIR.glob("init_*.json"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    if not workspace or not logs:
        return logs[0] if logs else None
    key = workspace_key(workspace)
    for log in logs:
        try:
            payload = json.loads(log.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if workspace_key(str(payload.get("workspace", ""))) == key:
            return log
    return None


def restore_batch(
    log_path: str,
    repository: FileRepository,
    progress: Callable[[int, int, str], None] | None = None,
) -> tuple[int, list[str]]:
    """一键还原整个初始化批次：把文件/文件夹移回原路径并删除索引。"""
    path = Path(log_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return 0, [f"无法读取还原日志：{exc}"]
    entries = payload.get("entries", [])
    if not isinstance(entries, list):
        return 0, ["还原日志格式不正确"]

    restored, failures = 0, []
    total = len(entries)
    for index, entry in enumerate(entries, start=1):
        name = Path(str(entry.get("source", ""))).name or "未知项目"
        if progress:
            progress(index, total, name)
        record_id = entry.get("record_id")
        moved = Path(str(entry.get("target", "")))
        original = Path(str(entry.get("source", "")))
        try:
            if moved.exists():
                original.parent.mkdir(parents=True, exist_ok=True)
                target = _restore_target(original, is_dir=bool(entry.get("is_dir")))
                shutil.move(str(moved), str(target))
            if record_id is not None:
                repository.delete(int(record_id))
            restored += 1
        except Exception as exc:
            failures.append(f"{name}：{exc}")

    if not failures:
        try:
            path.rename(path.with_suffix(".restored.json"))
        except OSError:
            pass
    return restored, failures


def _restore_target(original: Path, *, is_dir: bool) -> Path:
    if not original.exists():
        return original
    base, suffix = (original.name, "") if is_dir else (original.stem, original.suffix)
    candidate = original.with_name(f"{base}_restored{suffix}")
    index = 1
    while candidate.exists():
        candidate = original.with_name(f"{base}_restored_{index}{suffix}")
        index += 1
    return candidate
