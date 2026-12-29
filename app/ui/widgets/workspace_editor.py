"""工作区管理组件：列表右键操作 + 添加/编辑弹窗。

所有操作都针对用户在列表中右键选中的工作区，并显式传入其路径，
避免误作用于当前工作区。配置落盘仍由设置对话框统一负责。
"""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import customtkinter as ctk
import tkinter as tk
from tkinter import filedialog, messagebox

from ...config import AppConfig, ConfigService, Workspace, workspace_key
from .. import theme as ui_theme
from ..theme import MUTED


class WorkspaceEditor(ctk.CTkFrame):
    """工作区配置的可视化编辑器。

    页面只保留「添加」按钮；修改、删除、设为默认、打开目录、初始化、
    还原全部通过工作区列表的右键菜单执行，确保操作对象明确。
    """

    def __init__(
        self,
        master: ctk.CTk,
        config: AppConfig,
        config_service: ConfigService,
        on_changed: Callable[[], None] | None = None,
        on_init: Callable[[str], None] | None = None,
        on_restore: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._config_service = config_service
        self.config = config
        self._on_changed = on_changed
        self._on_init = on_init
        self._on_restore = on_restore
        self._selected_path: str = ""
        self._build()
        self._refresh_list()

    # ------------------------------------------------------------------ #
    # 界面构建
    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        ctk.CTkLabel(
            self, text="工作区管理（右键列表可进行各项操作）",
            font=ui_theme.font(12, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        self._list = tk.Listbox(
            self, height=8, bg=ui_theme.c("SURFACE_2"), fg=ui_theme.c("TEXT"),
            selectbackground=ui_theme.c("SELECTED"),
            selectforeground=ui_theme.c("TEXT"),
            relief="flat", bd=0, exportselection=False,
            font=ui_theme.tk_font_px(12), highlightthickness=0,
        )
        self._list.pack(fill="both", expand=True)
        self._list.bind("<<ListboxSelect>>", self._on_select)
        self._list.bind("<Button-3>", self._show_list_menu)

        self._menu = tk.Menu(self, tearoff=0)
        ui_theme.style_menu(self._menu)
        for label, command in (
            ("修改", self._edit),
            ("删除", self._delete),
            ("设为默认", self._set_default),
            ("打开所在目录", self._open_dir),
            ("初始化", self._request_init),
            ("还原", self._request_restore),
        ):
            self._menu.add_command(label=label, command=command)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", pady=(8, 0))
        ui_theme.SolidButton(
            bar, text="添加", width=100, height=32, command=self._add,
            fg_color=ui_theme.c("ACCENT"),
            hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
        ).pack(side="left")

        ctk.CTkLabel(
            self,
            text="提示：右键工作区可修改别名与路径、删除、设为默认、打开目录、初始化或还原；操作只针对所选工作区。",
            font=ui_theme.font(12), text_color=MUTED, justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(8, 0))

    # ------------------------------------------------------------------ #
    # 列表与选中
    # ------------------------------------------------------------------ #
    def _refresh_list(self) -> None:
        """按当前配置重绘列表，并标记默认/当前工作区。"""
        self._list.delete(0, "end")
        default_key = workspace_key(self.config.default_workspace_path)
        current_key = workspace_key(
            self.config.current_workspace_path or self.config.archive_dir
        )
        selected_index = None
        for index, item in enumerate(self.config.workspaces):
            key = workspace_key(item.path)
            marks = []
            if key == default_key:
                marks.append("默认")
            if key == current_key:
                marks.append("当前")
            suffix = f"（{' / '.join(marks)}）" if marks else ""
            self._list.insert("end", f"{item.alias}  —  {item.path}{suffix}")
            if self._selected_path and key == workspace_key(self._selected_path):
                selected_index = index
        if selected_index is not None:
            self._list.selection_set(selected_index)

    def _selected_index(self) -> int | None:
        if self._selected_path:
            key = workspace_key(self._selected_path)
            for index, item in enumerate(self.config.workspaces):
                if workspace_key(item.path) == key:
                    return index
        selection = self._list.curselection()
        return int(selection[0]) if selection else None

    def _selected_workspace(self) -> Workspace | None:
        index = self._selected_index()
        if index is None or index >= len(self.config.workspaces):
            return None
        return self.config.workspaces[index]

    def _on_select(self, event=None) -> None:
        selection = self._list.curselection()
        if not selection:
            return
        index = int(selection[0])
        if index < len(self.config.workspaces):
            self._selected_path = self.config.workspaces[index].path

    def _show_list_menu(self, event) -> None:
        index = self._list.nearest(event.y)
        if index < 0 or index >= len(self.config.workspaces):
            return
        self._list.selection_clear(0, "end")
        self._list.selection_set(index)
        self._on_select()
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    # ------------------------------------------------------------------ #
    # 添加 / 修改弹窗
    # ------------------------------------------------------------------ #
    def _add(self) -> None:
        self._open_editor(None)

    def _edit(self) -> None:
        workspace = self._selected_workspace()
        if workspace is not None:
            self._open_editor(workspace)

    def _open_editor(self, workspace: Workspace | None) -> None:
        dialog = ctk.CTkToplevel(self.winfo_toplevel())
        dialog.title("添加工作区" if workspace is None else "修改工作区")
        dialog.transient(self.winfo_toplevel())
        dialog.resizable(False, False)
        dialog.configure(fg_color=ui_theme.c("BG"))
        dialog.grab_set()

        alias_var = ctk.StringVar(value=workspace.alias if workspace else "")
        path_var = ctk.StringVar(value=workspace.path if workspace else "")

        ctk.CTkLabel(
            dialog, text="别名", font=ui_theme.font(12), anchor="w"
        ).grid(row=0, column=0, sticky="w", padx=(ui_theme.PAD, 6), pady=(ui_theme.PAD, 4))
        ui_theme.SolidEntry(
            dialog, textvariable=alias_var, width=320, height=32,
            fg_color=ui_theme.c("SURFACE_2"), font=ui_theme.font(12),
        ).grid(row=0, column=1, columnspan=2, sticky="ew", padx=(0, ui_theme.PAD), pady=(ui_theme.PAD, 4))

        ctk.CTkLabel(
            dialog, text="路径", font=ui_theme.font(12), anchor="w"
        ).grid(row=1, column=0, sticky="w", padx=(ui_theme.PAD, 6), pady=(4, ui_theme.PAD))
        ui_theme.SolidEntry(
            dialog, textvariable=path_var, width=320, height=32,
            fg_color=ui_theme.c("SURFACE_2"), font=ui_theme.font(12),
        ).grid(row=1, column=1, sticky="ew", padx=(0, 6), pady=(4, ui_theme.PAD))

        def browse() -> None:
            chosen = filedialog.askdirectory(parent=dialog, title="选择工作区目录")
            if chosen:
                path_var.set(chosen)

        ui_theme.SolidButton(
            dialog, text="选择目录...", width=100, height=32, command=browse,
            fg_color=ui_theme.c("SURFACE_2"), hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT"), corner_radius=8,
        ).grid(row=1, column=2, sticky="w", padx=(0, ui_theme.PAD), pady=(4, ui_theme.PAD))

        def save() -> None:
            alias = alias_var.get().strip()
            raw_path = path_var.get().strip()
            if not alias:
                messagebox.showwarning("工作区", "请输入别名。", parent=dialog)
                return
            if not raw_path:
                messagebox.showwarning("工作区", "请输入或选择路径。", parent=dialog)
                return
            path = str(Path(raw_path).expanduser())
            key = workspace_key(path)
            for item in self.config.workspaces:
                if workspace_key(item.path) == key and (
                    workspace is None or workspace_key(workspace.path) != key
                ):
                    messagebox.showerror(
                        "工作区", f"该路径已被「{item.alias}」使用。", parent=dialog
                    )
                    return

            updated = self.config
            if workspace is None:
                updated = self._config_service.add_workspace(updated, alias, path)
            else:
                old_path = workspace.path
                old_key = workspace_key(old_path)
                if alias != workspace.alias:
                    updated = self._config_service.rename_workspace(
                        updated, old_path, alias
                    )
                if old_key != key:
                    was_current = old_key == workspace_key(
                        updated.current_workspace_path or updated.archive_dir
                    )
                    was_default = old_key == workspace_key(updated.default_workspace_path)
                    updated = self._config_service.remove_workspace(updated, old_path)
                    updated = self._config_service.add_workspace(updated, alias, path)
                    if was_current:
                        updated = self._config_service.set_current_workspace(
                            updated, path
                        )
                    if was_default:
                        updated = self._config_service.set_default_workspace(
                            updated, path
                        )
            self.config = updated
            self._selected_path = path
            dialog.grab_release()
            dialog.destroy()
            self._refresh_list()
            self._notify_changed()

        actions = ctk.CTkFrame(dialog, fg_color="transparent")
        actions.grid(row=2, column=0, columnspan=3, sticky="ew",
                     padx=ui_theme.PAD, pady=(0, ui_theme.PAD))
        ui_theme.SolidButton(
            actions, text="保存", width=100, height=32, command=save,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
        ).pack(side="right")
        ui_theme.SolidButton(
            actions, text="取消", width=80, height=32,
            command=lambda: (dialog.grab_release(), dialog.destroy()),
            fg_color=ui_theme.c("SURFACE_2"),
            hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT"), corner_radius=8,
        ).pack(side="right", padx=(0, 8))

        dialog.update_idletasks()
        parent = self.winfo_toplevel()
        width, height = dialog.winfo_width(), dialog.winfo_height()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        x = min(max(0, x), max(0, dialog.winfo_screenwidth() - width))
        y = min(max(0, y), max(0, dialog.winfo_screenheight() - height))
        dialog.geometry(f"+{x}+{y}")

    # ------------------------------------------------------------------ #
    # 右键操作
    # ------------------------------------------------------------------ #
    def _delete(self) -> None:
        workspace = self._selected_workspace()
        if workspace is None:
            return
        if len(self.config.workspaces) <= 1:
            messagebox.showerror("工作区", "至少保留一个工作区", parent=self)
            return
        if not messagebox.askyesno(
            "删除工作区",
            f"确定删除「{workspace.alias}」吗？\n{workspace.path}\n\n"
            "只会移除工作区配置，不会删除目录中的文件。",
            parent=self,
        ):
            return
        self.config = self._config_service.remove_workspace(
            self.config, workspace.path
        )
        self._selected_path = ""
        self._refresh_list()
        self._notify_changed()

    def _set_default(self) -> None:
        workspace = self._selected_workspace()
        if workspace is None:
            return
        self.config = self._config_service.set_default_workspace(
            self.config, workspace.path
        )
        self._selected_path = workspace.path
        self._refresh_list()
        self._notify_changed()

    def _open_dir(self) -> None:
        workspace = self._selected_workspace()
        if workspace is None:
            return
        target = Path(workspace.path).expanduser()
        if not target.is_dir():
            messagebox.showerror(
                "打开目录", f"目录不存在：\n{target}", parent=self
            )
            return
        try:
            if os.name == "nt":
                os.startfile(str(target))  # noqa: S606
            else:
                import webbrowser
                webbrowser.open(target.as_uri())
        except OSError as exc:
            messagebox.showerror("打开目录", str(exc), parent=self)

    def _request_init(self) -> None:
        workspace = self._selected_workspace()
        if workspace is not None and self._on_init:
            self._on_init(workspace.path)

    def _request_restore(self) -> None:
        workspace = self._selected_workspace()
        if workspace is not None and self._on_restore:
            self._on_restore(workspace.path)

    # ------------------------------------------------------------------ #
    # 对外接口
    # ------------------------------------------------------------------ #
    def reset(self, config: AppConfig) -> None:
        """恢复为给定配置（设置页重置使用）。"""
        self.config = config
        self._selected_path = ""
        self._refresh_list()

    def _notify_changed(self) -> None:
        if self._on_changed:
            self._on_changed()
