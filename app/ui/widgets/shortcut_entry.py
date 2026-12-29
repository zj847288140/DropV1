"""快捷键捕获输入框：点击后直接按键录入组合键，无需手敲字符串。"""
from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from ...hotkey import display, keysym_to_name, normalize

_MOD_TO_NAME = {
    "Control_L": "ctrl", "Control_R": "ctrl",
    "Alt_L": "alt", "Alt_R": "alt",
    "Shift_L": "shift", "Shift_R": "shift",
    "Super_L": "win", "Super_R": "win",
    "Meta_L": "win", "Meta_R": "win",
}
_OTHER_MODIFIERS = frozenset({
    "Caps_Lock", "Num_Lock", "Scroll_Lock", "ISO_Level3_Shift",
})
_MOD_LABELS = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}
_PENDING_TIMEOUT_MS = 1500


class ShortcutCaptureEntry(ctk.CTkEntry):
    """只读展示 + 按键捕获；变量里始终存规范化的 ``ctrl+shift+f``。"""

    def __init__(
        self,
        master,
        variable: tk.StringVar,
        width: int = 240,
        **kwargs,
    ) -> None:
        kwargs.setdefault("height", 36)
        kwargs.setdefault("corner_radius", 8)
        kwargs.setdefault("placeholder_text", "点击此处，然后按下快捷键…")
        super().__init__(master, width=width, **kwargs)
        self._variable = variable
        self._capturing = False
        # 自己跟踪修饰键，不用 Tk 的 event.state：Windows 上 Alt 会激活菜单栏，
        # state 里的 Alt 位经常粘住不清除，导致 Backspace 被误判成组合键。
        self._modifiers: set[str] = set()
        self._pending_job: str | None = None
        self._trace = variable.trace_add("write", self._on_variable_changed)
        self._set_display(variable.get())
        self.bind("<Button-1>", self._begin_capture)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<KeyPress>", self._on_key_press)
        self.bind("<KeyRelease>", self._on_key_release)
        self.bind("<FocusOut>", self._on_focus_out)

    def get(self) -> str:
        return normalize(self._variable.get())

    def set(self, value: str) -> None:
        self._variable.set(normalize(value))

    def _set_display(self, value: str) -> None:
        self.delete(0, "end")
        self.insert(0, display(value))

    def _on_variable_changed(self, *_args) -> None:
        if not self._capturing:
            self._set_display(self._variable.get())

    def _on_focus_in(self, _event=None) -> None:
        self._begin_capture()

    def _show_hint(self) -> None:
        self.delete(0, "end")
        self.insert(0, "请按下快捷键…")

    def _show_pending(self) -> None:
        parts = [
            _MOD_LABELS[name]
            for name in ("ctrl", "alt", "shift", "win") if name in self._modifiers
        ]
        text = " + ".join(parts + ["…"]) if parts else "请按下快捷键…"
        self.delete(0, "end")
        self.insert(0, text)

    def _cancel_pending_reset(self) -> None:
        if self._pending_job is not None:
            try:
                self.after_cancel(self._pending_job)
            except (tk.TclError, ValueError):
                pass
            self._pending_job = None

    def _arm_pending_reset(self) -> None:
        """修饰键松手/丢失 KeyRelease 时，也要把提示恢复，避免 Alt 卡在框里。"""
        self._cancel_pending_reset()
        try:
            self._pending_job = self.after(
                _PENDING_TIMEOUT_MS, self._reset_pending
            )
        except (tk.TclError, RuntimeError):
            pass

    def _reset_pending(self) -> None:
        self._pending_job = None
        self._modifiers.clear()
        if self._capturing:
            self._show_hint()

    def _begin_capture(self, _event=None) -> None:
        if self._capturing:
            return
        self._capturing = True
        self._modifiers.clear()
        self._cancel_pending_reset()
        self.focus_set()
        self._show_hint()

    def _on_key_press(self, event) -> str:
        if not self._capturing:
            self._begin_capture()
        keysym = event.keysym
        # 清除和取消优先于一切修饰键状态，绝不让 Alt 把它们挡住。
        if keysym == "Escape":
            self._end_capture()
            return "break"
        if keysym in ("BackSpace", "Delete"):
            self._variable.set("")
            self._end_capture()
            return "break"
        modifier = _MOD_TO_NAME.get(keysym)
        if modifier is not None or keysym in _OTHER_MODIFIERS:
            if modifier is not None:
                self._modifiers.add(modifier)
            self._show_pending()
            self._arm_pending_reset()
            return "break"
        name = keysym_to_name(keysym, 0, False)
        if not name:
            self._show_pending()
            self._arm_pending_reset()
            return "break"
        combo = normalize("+".join(self._modifiers | {name}))
        if combo:
            self._variable.set(combo)
        self._end_capture()
        return "break"

    def _on_key_release(self, event) -> str:
        modifier = _MOD_TO_NAME.get(event.keysym)
        if modifier is not None:
            self._modifiers.discard(modifier)
            if self._capturing:
                if self._modifiers:
                    self._show_pending()
                    self._arm_pending_reset()
                else:
                    self._cancel_pending_reset()
                    self._show_hint()
        return "break"

    def _on_focus_out(self, _event=None) -> None:
        if self._capturing:
            self._end_capture()

    def _end_capture(self) -> None:
        self._capturing = False
        self._modifiers.clear()
        self._cancel_pending_reset()
        self._set_display(self._variable.get())

    def destroy(self) -> None:
        self._cancel_pending_reset()
        try:
            self._variable.trace_remove("write", self._trace)
        except (tk.TclError, AttributeError):
            pass
        super().destroy()
