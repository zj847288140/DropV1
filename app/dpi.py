"""Windows 高 DPI 感知：必须在创建任何窗口之前调用。

不声明时 Windows 会把程序当老程序做位图拉伸，导致界面和图标模糊、锯齿。
按从新到旧尝试三套 API，兼容 Win7 到 Win11；非 Windows 直接跳过。
"""
from __future__ import annotations

import ctypes
import os


def enable_dpi_awareness() -> None:
    if os.name != "nt":
        return

    # Windows 10 1607+：每显示器 DPI 感知 V2，最清晰
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except (AttributeError, OSError):
        pass

    # Windows 8.1+：每显示器 DPI 感知
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except (AttributeError, OSError):
        pass

    # Windows 7/Vista：系统级 DPI 感知
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass
