"""初始化整理结果弹窗：分栏列出成功项与失败项及原因。"""
from __future__ import annotations

import tkinter.ttk as ttk
from pathlib import Path

import customtkinter as ctk

from ...initializer import ExecuteResult
from .. import theme as ui_theme
from ..theme import ACCENT, MUTED, SURFACE_HOVER, TEXT


class InitResultDialog(ctk.CTkToplevel):
    """展示每一项的成功/失败明细，失败重点标红。"""

    def __init__(self, master: ctk.CTk, result: ExecuteResult) -> None:
        super().__init__(master)
        from ..icons import apply_window_icon
        apply_window_icon(self)
        failed = len(result.failures)
        title = f"初始化结果（失败 {failed} 项）" if failed else "初始化结果"
        self.title(title)
        self.transient(master)
        self.resizable(True, True)

        width, height = 860, 560
        master.update_idletasks()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self.configure(fg_color=ui_theme.c("BG"))
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=ui_theme.PAD, pady=(16, 8))
        if failed:
            ctk.CTkLabel(
                header,
                text=f"⚠ 有 {failed} 项失败，请按原因处理后重试",
                font=ctk.CTkFont(size=15, weight="bold"),
                text_color=ui_theme.c("DANGER"),
            ).pack(anchor="w")
        else:
            ctk.CTkLabel(
                header, text="全部完成", font=ctk.CTkFont(size=15, weight="bold")
            ).pack(anchor="w")
        ctk.CTkLabel(
            header,
            text=f"成功 {len(result.successes)} 项 · 失败 {failed} 项"
            + ("\n如需撤销，请到「设置 → 工作区」点击「还原初始化」。" if result.entries else ""),
            font=ctk.CTkFont(size=11),
            text_color=MUTED,
            justify="left",
        ).pack(anchor="w", pady=(4, 0))

        # 失败项表格
        ctk.CTkLabel(
            self, text=f"失败项（{failed}）",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=ui_theme.c("DANGER") if failed else MUTED,
        ).grid(row=1, column=0, sticky="w", padx=ui_theme.PAD, pady=(6, 2))
        fail_frame = ctk.CTkFrame(self)
        fail_frame.grid(row=2, column=0, sticky="nsew", padx=ui_theme.PAD)
        fail_frame.grid_columnconfigure(0, weight=1)
        fail_frame.grid_rowconfigure(0, weight=1)
        self._build_table(
            fail_frame,
            ("name", "category", "reason"),
            ("名称", "分类", "失败原因"),
            [("失败", item["name"], item.get("category", ""), item["reason"])
             for item in result.failures],
            tag="fail",
        )

        # 成功项表格
        ctk.CTkLabel(
            self, text=f"成功项（{len(result.successes)}）",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=3, column=0, sticky="w", padx=ui_theme.PAD, pady=(10, 2))
        success_frame = ctk.CTkFrame(self)
        success_frame.grid(row=4, column=0, sticky="nsew", padx=ui_theme.PAD)
        success_frame.grid_columnconfigure(0, weight=1)
        success_frame.grid_rowconfigure(0, weight=1)
        self._build_table(
            success_frame,
            ("action", "name", "source", "target"),
            ("操作", "名称", "原位置", "整理后位置"),
            [
                (
                    "成功",
                    item["action"],
                    item["name"],
                    str(Path(item["source"]).parent),
                    str(Path(item["target"]).parent),
                )
                for item in result.successes
            ],
            tag="ok",
        )

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=5, column=0, sticky="e", padx=ui_theme.PAD, pady=(10, 14))
        ctk.CTkButton(
            buttons, text="关闭", width=100, fg_color=ui_theme.c("ACCENT"),
            hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), command=self.destroy
        ).pack()

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.grab_set()

    def _build_table(
        self, parent, columns, headings, rows, tag: str
    ) -> ttk.Treeview:
        tree = ttk.Treeview(parent, columns=columns, show="headings", selectmode="browse")
        for col, heading in zip(columns, headings):
            tree.heading(col, text=heading)
            tree.column(col, width=160, anchor="w")
        tree.tag_configure("fail", foreground=ui_theme.c("DANGER"))
        tree.tag_configure("ok", foreground=TEXT)
        for index, row in enumerate(rows):
            # 第一列是状态标记，不计入 columns。
            tree.insert("", "end", iid=str(index), values=row[1:], tags=(tag,))
        tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scrollbar = ctk.CTkScrollbar(
            parent, orientation="vertical", command=tree.yview,
            width=10, fg_color=ui_theme.c("SCROLL_TRACK"),
            button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=5,
        )
        scrollbar.grid(row=0, column=1, sticky="ns", pady=8)
        tree.configure(yscrollcommand=scrollbar.set)
        return tree

    @classmethod
    def show(cls, master: ctk.CTk, result: ExecuteResult) -> None:
        cls(master, result).wait_window()
