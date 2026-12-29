"""通用单行文本输入对话框与分类选择对话框。"""
from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from .. import theme as ui_theme


class _FollowMasterDialog(ctk.CTkToplevel):
    """弹窗居中于主窗口，并在主窗口移动时同步跟随。"""

    def __init__(self, master: ctk.CTk) -> None:
        super().__init__(master)
        self._follow_master = master
        self._follow_job: str | None = None
        self._follow_active = True
        self._last_master_pos: tuple[int, int] | None = None

    def _center_to_master(self) -> None:
        try:
            master = self._follow_master
            master.update_idletasks()
            self.update_idletasks()
            x = master.winfo_rootx() + max(
                0, (master.winfo_width() - self.winfo_width()) // 2
            )
            y = master.winfo_rooty() + max(
                0, (master.winfo_height() - self.winfo_height()) // 2
            )
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except (tk.TclError, AttributeError):
            pass

    def _poll_master(self) -> None:
        if not self._follow_active:
            return
        try:
            pos = (self._follow_master.winfo_rootx(), self._follow_master.winfo_rooty())
            if pos != self._last_master_pos:
                self._last_master_pos = pos
                self._center_to_master()
        except (tk.TclError, AttributeError):
            pass
        self._follow_job = self.after(120, self._poll_master)

    def start_follow(self) -> None:
        self._center_to_master()
        self._last_master_pos = (
            self._follow_master.winfo_rootx(), self._follow_master.winfo_rooty()
        )
        self._poll_master()

    def destroy(self) -> None:
        self._follow_active = False
        if self._follow_job is not None:
            try:
                self.after_cancel(self._follow_job)
            except tk.TclError:
                pass
        super().destroy()


class TextDialog(_FollowMasterDialog):
    def __init__(
        self,
        master: ctk.CTk,
        title: str,
        prompt: str,
        initial: str = "",
    ) -> None:
        super().__init__(master)
        from ..icons import apply_window_icon
        apply_window_icon(self)
        self.title(title)
        self.geometry("460x180")
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.result: str | None = None

        self.configure(fg_color=ui_theme.c("BG"))
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self, text=prompt, font=ctk.CTkFont(size=14, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=ui_theme.PAD,
               pady=(ui_theme.PAD, 8))

        self._entry = ui_theme.SolidEntry(self)
        self._entry.grid(row=1, column=0, sticky="ew", padx=ui_theme.PAD)
        self._entry.insert(0, str(initial or ""))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=2, column=0, sticky="e", padx=ui_theme.PAD,
                     pady=(8, ui_theme.PAD))
        ctk.CTkButton(
            buttons, text="取消", width=80, fg_color=ui_theme.c("SURFACE_3"),
            hover_color=ui_theme.c("BORDER"), text_color=ui_theme.c("TEXT"),
            command=self._cancel, corner_radius=8,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            buttons, text="确定", width=80, command=self._confirm,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"),
            corner_radius=8,
        ).pack(side="left")

        self.start_follow()
        self.grab_set()
        self.after(80, self._entry.focus_set)

    def _confirm(self) -> None:
        self.result = self._entry.get().strip()
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()

    @classmethod
    def ask(
        cls,
        master: ctk.CTk,
        title: str,
        prompt: str,
        initial: str = "",
    ) -> str | None:
        dialog = cls(master, title, prompt, initial)
        dialog.wait_window()
        return dialog.result


class CategoryDialog(_FollowMasterDialog):
    """从系统支持的分类中下拉选择，返回分类键（如 Documents / Others）。"""

    def __init__(
        self,
        master: ctk.CTk,
        options: list[tuple[str, str]],
        current: str = "",
    ) -> None:
        super().__init__(master)
        from ..icons import apply_window_icon
        apply_window_icon(self)
        self.title("移动到分类")
        self.geometry("460x176")
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.result: str | None = None
        self._labels = [label for _, label in options]
        self._by_label = {label: key for key, label in options}
        selected = self._by_label.get(current, self._labels[0] if self._labels else "")
        self._var = ctk.StringVar(value=selected)

        self.configure(fg_color=ui_theme.c("BG"))
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self, text="选择目标分类：", font=ctk.CTkFont(size=14, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=ui_theme.PAD,
               pady=(ui_theme.PAD, 8))
        ui_theme.BorderedOptionMenu(
            self, variable=self._var, values=self._labels, width=420
        ).grid(row=1, column=0, sticky="ew", padx=ui_theme.PAD)

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=2, column=0, sticky="e", padx=ui_theme.PAD,
                     pady=(8, ui_theme.PAD))
        ctk.CTkButton(
            buttons, text="取消", width=80, fg_color=ui_theme.c("SURFACE_3"),
            hover_color=ui_theme.c("BORDER"), text_color=ui_theme.c("TEXT"),
            command=self._cancel, corner_radius=8,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            buttons, text="确定", width=80, command=self._confirm,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
        ).pack(side="left")

        self.start_follow()
        self.grab_set()

    def _confirm(self) -> None:
        self.result = self._by_label.get(self._var.get())
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()

    @classmethod
    def ask(
        cls,
        master: ctk.CTk,
        options: list[tuple[str, str]],
        current: str = "",
    ) -> str | None:
        dialog = cls(master, options, current)
        dialog.wait_window()
        return dialog.result
