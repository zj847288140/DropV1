"""文件操作服务：右键菜单中的常规文件操作。"""
from __future__ import annotations

import base64
import ctypes
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

from .archiver import normalize_tags, safe_folder_name, unique_path
from .categories import CATEGORY_INFO
from .config import AppConfig
from .database import FileRecord, FileRepository

CF_HDROP = 15
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
FO_DELETE = 3
FOF_ALLOWUNDO = 0x0040
FOF_NOCONFIRMATION = 0x0010
FOF_SILENT = 0x0004


class DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt", wintypes.POINT),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def _configure_win32_api() -> None:
    """64 位下必须声明指针类型，否则 HGLOBAL 会被截断导致剪贴板写入失败。"""
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.CloseClipboard.restype = wintypes.BOOL
    ctypes.windll.shell32.SHFileOperationW.restype = ctypes.c_int


_configure_win32_api()


def _set_clipboard(format_id: int, data: bytes) -> None:
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise OSError("无法分配剪贴板内存")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        raise OSError("无法锁定剪贴板内存")
    ctypes.memmove(pointer, data, len(data))
    kernel32.GlobalUnlock(handle)

    for _ in range(10):
        if user32.OpenClipboard(0):
            break
        time.sleep(0.05)
    else:
        kernel32.GlobalFree(handle)
        raise OSError("剪贴板被其他程序占用，请稍后重试")
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(format_id, handle):
            kernel32.GlobalFree(handle)
            raise OSError("无法写入剪贴板")
    finally:
        user32.CloseClipboard()


def copy_files_to_clipboard(paths: list[str]) -> None:
    """把一个或多个文件放入剪贴板，可在资源管理器中直接粘贴。"""
    header = DROPFILES()
    header.pFiles = ctypes.sizeof(DROPFILES)
    header.fWide = True
    payload = bytes(header) + "".join(path + "\0" for path in paths).encode("utf-16le") + b"\0"
    _set_clipboard(CF_HDROP, payload)


def copy_file_to_clipboard(path: str) -> None:
    """把文件放入剪贴板，可在资源管理器中直接粘贴。"""
    copy_files_to_clipboard([path])


def copy_text_to_clipboard(text: str) -> None:
    _set_clipboard(CF_UNICODETEXT, (text + "\0").encode("utf-16le"))


def send_to_recycle_bin(path: str) -> bool:
    """移入回收站，返回是否成功。"""
    operation = SHFILEOPSTRUCTW()
    from_path = ctypes.c_wchar_p(path + "\0")
    operation.hwnd = 0
    operation.wFunc = FO_DELETE
    operation.pFrom = from_path
    operation.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    return result == 0 and not operation.fAnyOperationsAborted


def unique_restore_path(target: Path, *, is_dir: bool) -> Path:
    """还原时防冲突：同名文件改为 name_restored.ext、name_restored_1.ext ..."""
    if not target.exists():
        return target
    base, suffix = (target.name, "") if is_dir else (target.stem, target.suffix)
    candidate = target.with_name(f"{base}_restored{suffix}")
    if not candidate.exists():
        return candidate
    index = 1
    while True:
        candidate = target.with_name(f"{base}_restored_{index}{suffix}")
        if not candidate.exists():
            return candidate
        index += 1


class FileService:
    def __init__(
        self,
        config_provider: Callable[[], AppConfig],
        repository: FileRepository,
    ) -> None:
        self._config_provider = config_provider
        self._repository = repository

    def open_file(self, path: str) -> None:
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        os.startfile(path)

    def extract_archive(self, path: str) -> None:
        """调用系统为压缩包注册的默认程序执行解压。

        优先查找 Shell 右键菜单里带“解压/提取/Extract”语义的动词（WinRAR、
        7-Zip 等都会注册），找不到时退回默认打开动作；整个过程不在 UI 线程等待。
        """
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        escaped = path.replace("'", "''")
        script = f"""
$archivePath = '{escaped}'
try {{
    $shell = New-Object -ComObject Shell.Application
    $folder = $shell.Namespace([System.IO.Path]::GetDirectoryName($archivePath))
    $item = $folder.ParseName([System.IO.Path]::GetFileName($archivePath))
    $verb = $null
    foreach ($candidate in @($item.Verbs())) {{
        $name = $candidate.Name -replace '&', ''
        if ($name -match '(?i)extract here|extract to here|extract to|extract|解压到当前|解压到这里|解压到|解压|提取') {{
            if ($null -eq $verb -or $name -notmatch '(?i)extract to|解压到') {{ $verb = $candidate }}
        }}
    }}
    if ($null -ne $verb) {{ $verb.DoIt() }} else {{ $item.InvokeVerb() }}
}} catch {{
    $ErrorActionPreference = 'SilentlyContinue'
    Invoke-Item -LiteralPath $archivePath
}}
"""
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-STA", "-EncodedCommand", encoded],
            creationflags=creation_flags,
        )

    def reveal(self, path: str) -> None:
        """在资源管理器中定位：文件则选中该文件并停在其所在目录，目录则直接打开该目录。"""
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        if os.path.isdir(path):
            subprocess.Popen(["explorer", path])
        else:
            # /select, 会打开该文件所在目录并选中它，不会跳到父目录
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])

    def copy_file(self, path: str) -> None:
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        copy_file_to_clipboard(path)

    def copy_files(self, paths: list[str]) -> None:
        for path in paths:
            if not os.path.exists(path):
                raise FileNotFoundError(path)
        copy_files_to_clipboard(paths)

    def copy_path(self, path: str) -> None:
        copy_text_to_clipboard(path)

    def set_tags(self, record: FileRecord, tags: str) -> None:
        if record.id is not None:
            self._repository.update_tags(record.id, normalize_tags(tags))

    def delete(self, record: FileRecord) -> None:
        path = Path(record.new_path)
        if not path.exists():
            # 索引路径已过期且磁盘上找不到：直接清掉幽灵索引，不报错。
            if record.id is not None:
                self._repository.delete(record.id)
            return
        if not send_to_recycle_bin(str(path)):
            raise OSError(f"删除失败，仍保留在原位置：{path}")
        if record.id is not None:
            self._repository.delete(record.id)

    def change_category(
        self, record: FileRecord, category: str, folder_name: str | None = None
    ) -> str:
        """把文件移到指定分类目录，并同步索引；category 为系统分类键。"""
        if category not in CATEGORY_INFO or category in ("All", "Projects"):
            raise ValueError(f"不支持的分类：{category}")
        source = Path(record.new_path)
        if not source.is_file():
            raise FileNotFoundError(record.new_path)
        config = self._config_provider()
        root = Path(config.archive_dir)
        name = folder_name or config.category_dirs.get(category) or CATEGORY_INFO[category]["label"]
        target_dir = root / safe_folder_name(name)
        same_dir = os.path.normcase(os.path.abspath(str(source.parent))) == os.path.normcase(
            os.path.abspath(str(target_dir))
        )
        if same_dir:
            target = source
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            target = unique_path(target_dir / source.name, is_dir=False)
            shutil.move(str(source), str(target))
        if record.id is not None:
            if not same_dir:
                self._repository.update_new_path(record.id, str(target))
            self._repository.update_category(record.id, category)
        return str(target)

    def restore(self, record: FileRecord) -> str:
        """把归档文件/文件夹移回原路径，成功后删除索引记录。"""
        source = Path(record.new_path)
        if not source.exists():
            raise FileNotFoundError(record.new_path)
        original_value = (record.original_path or "").strip()
        if not original_value:
            raise ValueError("该记录没有原路径，无法还原")
        original = Path(original_value)
        original.parent.mkdir(parents=True, exist_ok=True)
        target = unique_restore_path(original, is_dir=record.is_dir or source.is_dir())
        shutil.move(str(source), str(target))
        if record.id is not None:
            self._repository.delete(record.id)
        return str(target)
