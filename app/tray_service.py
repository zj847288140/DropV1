"""系统托盘与全局快捷键：Alt+Space 呼出快捷搜索。

托盘图标直接取 icon.ico 中与系统托盘尺寸一致的原生帧（16/20/24/32…），
既与软件图标完全一致，也不会被 Windows 二次缩放而发虚。
"""
from __future__ import annotations

import ctypes
import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

from .hotkey import WinHotkey, display, normalize
from .paths import RESOURCE_ROOT

HOTKEY = "alt+space"
SM_CXSMICON = 49

try:
    from pystray._util import win32 as _pystray_win32
    from pystray._win32 import Icon as _Win32Icon
except Exception:  # 非 Windows 或旧版 pystray
    _TrayIconBase = pystray.Icon
    _HAS_MULTISIZE_ICO = False
else:
    class _IcoFileIcon(_Win32Icon):
        """直接用多尺寸 ICO 创建 HICON，避免 pystray 把单张图缩放成小图标。"""

        def __init__(self, *args, icon_path: Path | None = None, **kwargs) -> None:
            self._sd_icon_path = str(icon_path) if icon_path else None
            super().__init__(*args, **kwargs)

        def _assert_icon_handle(self) -> None:
            if self._icon_handle:
                return
            path = self._sd_icon_path
            if path and Path(path).is_file():
                # 按托盘实际像素尺寸取帧：100%/125%/150%/200% 分别对应 16/20/24/32。
                size = _tray_icon_size()
                for args in (
                    (size, size, _pystray_win32.LR_LOADFROMFILE),
                    (0, 0, _pystray_win32.LR_DEFAULTSIZE
                     | _pystray_win32.LR_LOADFROMFILE),
                ):
                    handle = _pystray_win32.LoadImage(
                        None, path, _pystray_win32.IMAGE_ICON, *args
                    )
                    if handle:
                        self._icon_handle = handle
                        return
            super()._assert_icon_handle()

    _TrayIconBase = _IcoFileIcon
    _HAS_MULTISIZE_ICO = True


def _tray_icon_path() -> Path | None:
    ico = RESOURCE_ROOT / "icon.ico"
    return ico if ico.is_file() else None


def _tray_icon_size() -> int:
    """系统托盘图标的标准像素尺寸，随系统 DPI 变化。"""
    try:
        size = int(ctypes.windll.user32.GetSystemMetrics(SM_CXSMICON))
    except Exception:
        size = 16
    return max(16, min(size, 64))


def _tray_image(size: int | None = None) -> Image.Image:
    """取与软件图标一致的托盘图标；没有 icon.ico 时用自绘兜底。"""
    ico = _tray_icon_path()
    if ico is not None:
        try:
            with Image.open(ico) as image:
                frames = sorted(set(image.info.get("sizes", ())))
                if frames:
                    target = size or _tray_icon_size()
                    larger = [frame for frame in frames if frame[0] >= target]
                    frame = min(larger) if larger else max(frames)
                    return image.ico.getimage(frame).convert("RGBA")
                return image.convert("RGBA")
        except Exception:
            pass

    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((4, 14, 60, 54), radius=9, fill="#5B8FF9")
    draw.rounded_rectangle((8, 20, 56, 50), radius=7, fill="#8FA3BF")
    draw.polygon([(8, 20), (26, 20), (31, 25), (56, 25), (56, 20), (8, 20)], fill="#6C82A6")
    draw.rounded_rectangle((24, 30, 40, 44), radius=4, fill="#E6EDF7")
    return image


class TrayService:
    def __init__(
        self,
        root,
        on_show_window: Callable[[], None],
        on_show_search: Callable[[], None],
        on_quit: Callable[[], None],
        hotkey: str = HOTKEY,
    ) -> None:
        self._hotkey = normalize(hotkey)  # 空串表示用户主动禁用全局快捷键
        self._root = root
        self._on_show_window = on_show_window
        self._on_show_search = on_show_search
        self._on_quit = on_quit
        self._backend: WinHotkey | None = None
        self._icon: pystray.Icon | None = None
        self._icon_failed = False
        self._suspended = False
        self._pending_actions: list = []
        self._actions_lock = threading.Lock()
        self._hotkey_job: str | None = None

    @property
    def hotkey_available(self) -> bool:
        return bool(self._backend and self._backend.available)

    def _queue_action(self, fn) -> None:
        """托盘菜单/热键线程只入队，绝不在工作线程调用 Tk。"""
        with self._actions_lock:
            self._pending_actions.append(fn)

    def _build_menu(self) -> pystray.Menu:
        return pystray.Menu(
            pystray.MenuItem(
                "显示主窗口",
                lambda icon, item: self._queue_action(self._on_show_window),
                default=True,
            ),
            pystray.MenuItem(
                f"快捷搜索 ({display(self._hotkey)})",
                lambda icon, item: self._queue_action(self._on_show_search),
            ),
            pystray.MenuItem(
                "退出",
                lambda icon, item: self._queue_action(self._on_quit),
            ),
        )

    def _on_hotkey(self) -> None:
        """热键线程只入队，由主线程低频轮询消费，绝不跨线程碰 Tk。"""
        # 设置对话框 grab 住输入时若唤出搜索框，搜索框收不到 Esc/点击而关不掉。
        # 因此在模态对话框（含按键捕获）期间直接丢弃热键事件。
        if self._suspended:
            return
        self._queue_action(self._on_show_search)

    def _poll_hotkey(self) -> None:
        self._hotkey_job = None
        with self._actions_lock:
            actions, self._pending_actions = self._pending_actions, []
        for fn in actions:
            if self._suspended and fn is self._on_show_search:
                continue
            try:
                fn()
            except Exception:
                pass
        try:
            self._hotkey_job = self._root.after(200, self._poll_hotkey)
        except (tk.TclError, RuntimeError):
            pass

    def suspend(self) -> None:
        self._suspended = True

    def resume(self) -> None:
        self._suspended = False

    def start(self) -> None:
        menu = self._build_menu()
        icon_path = _tray_icon_path()
        # pystray 在 visible=True 时会校验 image 非空，必须始终传一张真实图片；
        # 真正显示用的 HICON 仍由 _IcoFileIcon 从多尺寸 ICO 精确加载。
        image = _tray_image()
        if icon_path is not None and _HAS_MULTISIZE_ICO:
            self._icon = _TrayIconBase(
                "Drop", image, "Drop", menu=menu, icon_path=icon_path
            )
        else:
            self._icon = _TrayIconBase("Drop", image, "Drop", menu=menu)
        threading.Thread(target=self._run_icon, daemon=True).start()
        try:
            self._hotkey_job = self._root.after(200, self._poll_hotkey)
        except (tk.TclError, RuntimeError):
            pass
        self._backend = WinHotkey(self._hotkey, self._on_hotkey)
        self._backend.start()
        self._schedule_icon_check()

    def _run_icon(self) -> None:
        try:
            self._icon.run()
        except Exception:
            self._icon_failed = True

    def _schedule_icon_check(self) -> None:
        try:
            self._root.after(1500, self._check_icon)
        except Exception:
            pass

    def _check_icon(self) -> None:
        """托盘图标没能挂上时标记失败，让点 X 退回最小化而不是彻底消失。"""
        if self._icon is None:
            self._icon_failed = True
            return
        if not getattr(self._icon, "visible", False):
            self._icon_failed = True

    def set_hotkey(self, value: str) -> None:
        """设置里修改快捷键后立即生效；只重注册本程序自己的热键。"""
        value = normalize(value)
        if value == self._hotkey:
            return
        self._hotkey = value
        if self._backend is not None:
            self._backend.set(value)
        if self._icon is not None:
            try:
                self._icon.menu = self._build_menu()
            except Exception:
                pass

    def hide_window(self) -> None:
        """点 X 隐藏到托盘；托盘不可用时退回最小化，避免窗口彻底找不回来。"""
        if self._icon is None or self._icon_failed:
            try:
                self._root.iconify()
            except Exception:
                pass
            return
        self._root.withdraw()

    def stop(self) -> None:
        if self._hotkey_job is not None:
            try:
                self._root.after_cancel(self._hotkey_job)
            except (tk.TclError, ValueError):
                pass
            self._hotkey_job = None
        if self._backend is not None:
            self._backend.stop()
            self._backend = None
        if self._icon is not None:
            self._icon.stop()
