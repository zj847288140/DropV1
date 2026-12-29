"""单实例检测：同时只允许运行一个 Drop。

点窗口 X 仍按原样最小化到托盘，进程保持存活；此时再次启动程序会
检测到已有实例，唤起它的窗口后自身退出，不会开出第二个实例。
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

MUTEX_NAME = "Drop_Single_Instance_v1"
WINDOW_TITLE = "Drop"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9

_handle = None


def acquire() -> bool:
    """返回 True 表示当前进程是唯一实例，可以继续启动。"""
    global _handle
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            wintypes.LPCWSTR, wintypes.BOOL, wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return True
        _handle = handle
        return ctypes.get_last_error() != ERROR_ALREADY_EXISTS
    except Exception:
        return True


def focus_existing() -> None:
    """唤起已有实例的主窗口（包括已最小化到托盘的窗口）。"""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32")
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
