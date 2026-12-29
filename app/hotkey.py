"""全局快捷键：规范化解析 + Win32 RegisterHotKey 事件驱动注册。

历史实现用 ``keyboard`` 库装全局低级钩子，系统里每次按键都会回调 Python，
既吃 CPU，也会在改快捷键时用 ``clear_all_hotkeys`` 误清掉别的程序的钩子。
这里改为 Win32 原生热键：空闲时不占 CPU、不与其它热键库互相干扰，且换键
可以立即生效。非 Windows 平台保留 ``keyboard`` 兜底。
"""
from __future__ import annotations

import ctypes
import os
import queue
import threading
from collections.abc import Callable
from ctypes import wintypes

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
HOTKEY_ID = 1
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_HOTKEY_CHANGE = 0x8001

_MOD_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl",
    "alt": "alt", "shift": "shift",
    "win": "win", "meta": "win", "super": "win", "cmd": "win",
}
_MOD_ORDER = ("ctrl", "alt", "shift", "win")

_KEY_ALIASES = {
    "spacebar": "space", "space": "space", " ": "space",
    "return": "enter", "enter": "enter",
    "esc": "esc", "escape": "esc",
    "pgup": "pageup", "prior": "pageup", "pageup": "pageup",
    "pgdn": "pagedown", "next": "pagedown", "pagedown": "pagedown",
    "del": "delete", "delete": "delete",
    "ins": "insert", "insert": "insert",
    "backspace": "backspace", "back": "backspace",
    "tab": "tab", "home": "home", "end": "end",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "plus": "+", "add": "+", "minus": "-", "subtract": "-",
    "multiply": "*", "divide": "/",
    "comma": ",", "period": ".", "dot": ".", "semicolon": ";",
    "apostrophe": "'", "quote": "'", "bracketleft": "[",
    "bracketright": "]", "backslash": "\\", "grave": "`",
    "oem_3": "`", "slash": "/", "equal": "=",
    "pause": "pause", "break": "pause",
    "capslock": "capslock", "numlock": "numlock",
    "scrolllock": "scrolllock", "printscreen": "printscreen",
}

_VK_NAMES: dict[str, int] = {
    "space": 0x20, "enter": 0x0D, "esc": 0x1B, "tab": 0x09,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "pause": 0x13, "capslock": 0x14, "numlock": 0x90,
    "scrolllock": 0x91, "printscreen": 0x2C,
    "+": 0xBB, "-": 0xBD, ",": 0xBC, ".": 0xBE, "/": 0xBF,
    ";": 0xBA, "'": 0xC0, "[": 0xDB, "]": 0xDD, "\\": 0xDC, "`": 0xC0,
    "=": 0xBB, "*": 0x6A,
}
for _code in range(ord("A"), ord("Z") + 1):
    _VK_NAMES[chr(_code).lower()] = _code
for _code in range(ord("0"), ord("9") + 1):
    _VK_NAMES[chr(_code)] = _code
for _index in range(1, 25):
    _VK_NAMES[f"f{_index}"] = 0x6F + _index

_DISPLAY_OVERRIDES = {
    "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win",
    "space": "Space", "enter": "Enter", "esc": "Esc", "tab": "Tab",
    "backspace": "Backspace", "delete": "Del", "insert": "Ins",
    "home": "Home", "end": "End", "pageup": "PgUp", "pagedown": "PgDn",
    "up": "↑", "down": "↓", "left": "←", "right": "→",
    "capslock": "CapsLock", "numlock": "NumLock",
    "scrolllock": "ScrollLock", "printscreen": "PrintScreen",
    "pause": "Pause", "+": "+", "-": "-", ",": ",", ".": ".",
    "/": "/", ";": ";", "'": "'", "[": "[", "]": "]", "\\": "\\",
    "`": "`", "=": "=", "*": "*",
}


def normalize(value: str) -> str:
    """把任意写法归一成 ``ctrl+shift+f`` 形式；无效返回空串。"""
    tokens = [part.strip().lower() for part in str(value or "").split("+")]
    tokens = [part for part in tokens if part]
    if not tokens:
        return ""
    modifiers: set[str] = set()
    keys: list[str] = []
    for part in tokens:
        if part in _MOD_ALIASES:
            modifiers.add(_MOD_ALIASES[part])
        else:
            keys.append(_KEY_ALIASES.get(part, part))
    if not keys:
        return ""
    key = keys[-1]
    if key not in _VK_NAMES:
        return ""
    mods = [name for name in _MOD_ORDER if name in modifiers]
    return "+".join(mods + [key])


def display(value: str) -> str:
    """把规范写法显示成 ``Ctrl + Shift + F``；空值给出提示。"""
    canonical = normalize(value)
    if not canonical:
        return "未设置"
    parts = canonical.split("+")
    return " + ".join(_DISPLAY_OVERRIDES.get(part, part.upper()) for part in parts)


def parse(value: str) -> tuple[int, int] | None:
    """转成 (Win32 修饰键位, 虚拟键码)；无法注册时返回 None。"""
    canonical = normalize(value)
    if not canonical:
        return None
    parts = canonical.split("+")
    key = parts[-1]
    vk = _VK_NAMES.get(key)
    if vk is None:
        return None
    flags = 0
    for part in parts[:-1]:
        flags |= {
            "ctrl": MOD_CONTROL, "alt": MOD_ALT,
            "shift": MOD_SHIFT, "win": MOD_WIN,
        }.get(part, 0)
    return flags, vk


def keysym_to_name(keysym: str, state: int = 0, super_down: bool = False) -> str | None:
    """Tk 按键符号 → 规范键名；修饰键本身返回 None。"""
    if keysym in (
        "Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R",
        "Super_L", "Super_R", "Meta_L", "Meta_R", "Caps_Lock",
        "Num_Lock", "Scroll_Lock", "ISO_Level3_Shift",
    ):
        return None
    if len(keysym) == 1 and keysym.isalnum():
        name = keysym.lower()
    elif keysym.startswith("F") and keysym[1:].isdigit():
        name = keysym.lower()
    else:
        name = _KEY_ALIASES.get(keysym.lower())
        if name is None:
            return None
    mods: list[str] = []
    if super_down or keysym.startswith("Super"):
        mods.append("win")
    # Tk on Windows: Control=0x0004, Alt=0x0008, Shift=0x0001, AltGr=0x0080
    if state & 0x0004 or state & 0x0080:
        mods.append("ctrl")
    if state & 0x0008 or state & 0x0080:
        mods.append("alt")
    if state & 0x0001:
        mods.append("shift")
    return "+".join(mods + [name])


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


class WinHotkey:
    """事件驱动的全局热键；注册/改键/消息循环都在同一个后台线程。"""

    def __init__(self, combo: str, on_trigger: Callable[[], None]) -> None:
        self._combo = normalize(combo)
        self._on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._commands: queue.Queue[str] = queue.Queue()
        self._lock = threading.RLock()
        self.available = False
        self._fallback = None

    def start(self) -> None:
        if os.name != "nt":
            self._start_fallback()
            return
        try:
            self._thread = threading.Thread(
                target=self._loop, name="drop-hotkey", daemon=True
            )
            self._thread.start()
            self._ready.wait(2.0)
        except Exception:
            self.available = False
        if not self.available and self._combo:
            self._start_fallback()

    def _start_fallback(self) -> None:
        try:
            import keyboard  # 延迟导入：Windows 上完全不加载这个全局钩子库
        except ImportError:
            return
        self._fallback = keyboard
        try:
            if self._combo:
                keyboard.add_hotkey(
                    self._combo, self._on_trigger, suppress=False
                )
            self.available = bool(self._combo)
        except Exception:
            self.available = False

    @staticmethod
    def _register(user32, combo: str) -> bool:
        parsed = parse(combo)
        if parsed is None:
            return False
        flags, vk = parsed
        try:
            return bool(
                user32.RegisterHotKey(
                    0, HOTKEY_ID, flags | MOD_NOREPEAT, vk
                )
            )
        except Exception:
            return False

    def _loop(self) -> None:
        user32 = ctypes.windll.user32
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        user32.GetMessageW.restype = wintypes.LONG
        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(_MSG), wintypes.HWND,
            wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        # PostThreadMessage 要求目标线程已有消息队列；先 peek 一次建立它，
        # 否则 start() 刚返回就 set() 时第一条改键消息会被丢弃。
        probe = _MSG()
        user32.PeekMessageW(ctypes.byref(probe), 0, 0, 0, 0)
        # RegisterHotKey(hwnd=0) 的 WM_HOTKEY 投递到注册线程的消息队列，
        # 因此注册和 GetMessage 必须留在同一个线程。
        self._thread_id = int(ctypes.windll.kernel32.GetCurrentThreadId())
        with self._lock:
            current = self._combo
        registered = self._register(user32, current) if current else False
        self.available = registered
        self._ready.set()

        message = _MSG()
        try:
            while True:
                result = user32.GetMessageW(ctypes.byref(message), 0, 0, 0)
                if result <= 0:
                    break
                if message.message == WM_HOTKEY and message.wParam == HOTKEY_ID:
                    try:
                        self._on_trigger()
                    except Exception:
                        pass
                elif message.message == WM_HOTKEY_CHANGE:
                    new_combo = ""
                    try:
                        new_combo = self._commands.get_nowait()
                    except queue.Empty:
                        pass
                    if registered:
                        user32.UnregisterHotKey(0, HOTKEY_ID)
                        registered = False
                    current = new_combo
                    if current:
                        registered = self._register(user32, current)
                    self.available = registered
        finally:
            if registered:
                try:
                    user32.UnregisterHotKey(0, HOTKEY_ID)
                except Exception:
                    pass

    def set(self, value: str) -> None:
        """立即换成新快捷键；只重注册自己那一个热键。"""
        combo = normalize(value)
        with self._lock:
            if combo == self._combo:
                return
            self._combo = combo
        if self._fallback is not None:
            try:
                self._fallback.clear_all_hotkeys()
                if combo:
                    self._fallback.add_hotkey(
                        combo, self._on_trigger, suppress=False
                    )
                self.available = bool(combo)
            except Exception:
                self.available = False
            return
        if self._thread is not None and self._thread_id:
            self._commands.put(combo)
            try:
                ctypes.windll.user32.PostThreadMessageW(
                    self._thread_id, WM_HOTKEY_CHANGE, 0, 0
                )
            except Exception:
                pass

    def stop(self) -> None:
        if self._fallback is not None:
            try:
                self._fallback.clear_all_hotkeys()
            except Exception:
                pass
            self._fallback = None
        if self._thread is not None and self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(
                    self._thread_id, WM_QUIT, 0, 0
                )
            except Exception:
                pass
            self._thread.join(timeout=1.0)
            self._thread = None
            self._thread_id = 0
