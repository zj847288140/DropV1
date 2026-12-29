"""初始化整理预览：确认后才真正移动文件与文件夹。"""
from __future__ import annotations

import tkinter.ttk as ttk
from pathlib import Path

import customtkinter as ctk

from ...initializer import ScanPlan
from .. import theme as ui_theme
from ..theme import ACCENT, MUTED, SURFACE_HOVER, TEXT


class InitPreviewDialog(ctk.CTkToplevel):
    """展示扫描计划并等待用户确认；confirmed=True 表示允许执行。"""

    def __init__(self, master: ctk.CTk, plan: ScanPlan) -> None:
        super().__init__(master)
        from ..icons import apply_window_icon
        apply_window_icon(self)
        self.title("工作区初始化 · 移动列表确认")
        self.transient(master)
        self.resizable(True, True)
        self.confirmed = False
        self._plan = plan

        width, height = 940, 620
        master.update_idletasks()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self.configure(fg_color=ui_theme.c("BG"))

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=ui_theme.PAD, pady=(16, 10))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header,
            text="工作区扫描完成，请确认下面的文件移动列表",
            font=ctk.CTkFont(size=16, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w")
        ctk.CTkLabel(
            header,
            text=f"工作区：{plan.source_dir}",
            font=ctk.CTkFont(size=11),
            text_color=MUTED,
            anchor="w",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        summary = (
            f"文件 {plan.file_count} 项 · 文件夹 {plan.folder_count} 项 · "
            f"跳过 {len(plan.skipped)} 项\n分类汇总：{plan.summary()}\n"
            "确认后将创建所需分类目录，并按下列列表移动文件。"
        )
        ctk.CTkLabel(
            header,
            text=summary,
            font=ctk.CTkFont(size=12),
            text_color=TEXT,
            justify="left",
            anchor="w",
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))

        table_frame = ctk.CTkFrame(self)
        table_frame.grid(row=1, column=0, sticky="nsew", padx=ui_theme.PAD)
        table_frame.grid_columnconfigure(0, weight=1)
        table_frame.grid_rowconfigure(0, weight=1)

        columns = ("kind", "name", "category", "source", "target")
        self._tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", selectmode="browse"
        )
        self._tree.heading("kind", text="类型")
        self._tree.heading("name", text="名称")
        self._tree.heading("category", text="分类")
        self._tree.heading("source", text="原位置")
        self._tree.heading("target", text="整理后位置")
        self._tree.column("kind", width=74, anchor="center")
        self._tree.column("name", width=190, anchor="w")
        self._tree.column("category", width=110, anchor="center")
        self._tree.column("source", width=220, anchor="w")
        self._tree.column("target", width=300, anchor="w")
        self._tree.tag_configure("row", foreground=TEXT)
        self._tree.tag_configure("folder", foreground=TEXT, background=SURFACE_HOVER)
        self._tree.tag_configure("dedupe", foreground=ui_theme.c("DANGER"))
        self._tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)

        scrollbar = ctk.CTkScrollbar(
            table_frame, orientation="vertical", command=self._tree.yview,
            width=10, fg_color=ui_theme.c("SCROLL_TRACK"),
            button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=5,
        )
        scrollbar.grid(row=0, column=1, sticky="ns", pady=8)
        self._tree.configure(yscrollcommand=scrollbar.set)

        for index, item in enumerate(plan.items):
            if item.action == "dedupe":
                label = "去重"
                target_text = (
                    f"保留：{item.target}" if item.target
                    else "删除重复副本（可还原）"
                )
                tag = "dedupe"
            else:
                label = "项目" if item.is_project else (
                    "文件夹" if item.kind == "folder" else "文件"
                )
                target_text = str(Path(item.target).parent)
                tag = "folder" if item.kind == "folder" else "row"
            values = (
                label,
                item.name,
                item.category,
                str(Path(item.source).parent),
                target_text,
            )
            self._tree.insert("", "end", iid=str(index), values=values, tags=(tag,))

        if plan.skipped:
            note = ctk.CTkLabel(
                self,
                text="跳过：" + "、".join(plan.skipped[:8])
                + (f" 等 {len(plan.skipped)} 项" if len(plan.skipped) > 8 else ""),
                font=ctk.CTkFont(size=11),
                text_color=MUTED,
                anchor="w",
            )
            note.grid(row=2, column=0, sticky="w", padx=ui_theme.PAD, pady=(8, 0))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=3, column=0, sticky="e", padx=ui_theme.PAD, pady=(10, 16))
        ctk.CTkButton(
            buttons,
            text="取消",
            width=100,
            fg_color=ui_theme.c("SURFACE_3"),
            hover_color=ui_theme.c("BORDER"),
            text_color=ui_theme.c("TEXT"),
            command=self._cancel,
            corner_radius=8,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            buttons,
            text=f"创建目录并移动 {len(plan.items)} 项",
            width=160,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"),
            corner_radius=8, command=self._confirm,
        ).pack(side="left")

        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.grab_set()

    def _confirm(self) -> None:
        self.confirmed = True
        self.destroy()

    def _cancel(self) -> None:
        self.confirmed = False
        self.destroy()

    @classmethod
    def ask(cls, master: ctk.CTk, plan: ScanPlan) -> bool:
        dialog = cls(master, plan)
        dialog.wait_window()
        return dialog.confirmed
