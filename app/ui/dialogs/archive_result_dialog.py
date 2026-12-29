"""归档/移动结果弹窗：用表格一眼看清新增、已存在、改名与未完成项。"""
from __future__ import annotations

import os
import tkinter as tk
import tkinter.messagebox as messagebox
import tkinter.ttk as ttk
from collections.abc import Callable
from pathlib import Path

import customtkinter as ctk

from ...archiver import ArchiveReport
from ...merge import MergeReport
from .. import theme as ui_theme
from ..theme import MUTED, TEXT
from ..widgets.search_list import format_size


def _display_width(text: str) -> int:
    """粗略的显示宽度：中文按 2 计，避免中英混排路径被静默截断。"""
    return sum(2 if ord(char) > 0x2E80 else 1 for char in text)


def compact_path(value: str, budget: int = 62) -> str:
    """超长路径从中间省略，保留盘符和最后几段，避免两个单元格连成一句。"""
    text = str(value)
    if _display_width(text) <= budget:
        return text
    parts = text.split("\\")
    if len(parts) < 2:
        return text
    root = parts[0]
    tail: list[str] = []
    for part in reversed(parts[1:]):
        candidate = "\\".join([root, "…", part] + tail)
        if _display_width(candidate) > budget:
            break
        tail.insert(0, part)
    return "\\".join([root, "…"] + tail)


class ArchiveResultDialog(ctk.CTkToplevel):
    """结果表格：总览 / 已确认存在 / 未完成，三页签互不遮挡。"""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        title: str,
        summary: str,
        note: str,
        overview: list[tuple[str, ...]],
        existing: list[tuple[str, ...]],
        problems: list[tuple[str, ...]],
        pending: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(master)
        from ..icons import apply_window_icon
        apply_window_icon(self)
        self.title(title)
        self.transient(master)
        self.resizable(True, True)
        self.confirmed_delete = False

        width, height = 1180, 640
        master.update_idletasks()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self.configure(fg_color=ui_theme.c("BG"))
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=ui_theme.PAD, pady=(16, 6))
        failed = len(problems)
        ctk.CTkLabel(
            header,
            text=("⚠ " if failed else "") + title,
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=ui_theme.c("DANGER") if failed else TEXT,
        ).pack(anchor="w")
        ctk.CTkLabel(
            header, text=summary, font=ctk.CTkFont(size=11),
            text_color=MUTED, justify="left",
        ).pack(anchor="w", pady=(4, 0))

        ctk.CTkLabel(
            self, text=note, font=ctk.CTkFont(size=11),
            text_color=MUTED, justify="left", wraplength=width - 60,
        ).grid(row=1, column=0, sticky="w", padx=ui_theme.PAD, pady=(0, 6))

        self._detail = ctk.CTkLabel(
            self, text="选中一行，可在这里查看完整路径与说明",
            font=ctk.CTkFont(size=11), text_color=MUTED,
            justify="left", anchor="w", wraplength=width - 60,
        )
        self._detail.grid(row=3, column=0, sticky="ew", padx=ui_theme.PAD, pady=(0, 2))

        tabs = ctk.CTkTabview(self, fg_color="transparent")
        tabs.grid(row=2, column=0, sticky="nsew", padx=ui_theme.PAD, pady=(0, 6))
        for name in ("总览", f"已确认存在（{len(existing)}）", f"未完成（{len(problems)}）"):
            tabs.add(name)
        self.tabs = tabs

        self._build_table(
            tabs.tab("总览"),
            ("status", "source", "target", "note"),
            ("状态", "源位置", "仓库位置", "说明 / 失败原因"),
            overview,
            (80, 380, 380, 260),
            bad_column=0,
            empty_text="本次没有需要展示的结果",
        )
        self._build_table(
            tabs.tab(f"已确认存在（{len(existing)}）"),
            ("name", "source", "target", "size"),
            ("文件名", "原位置", "仓库中现有位置", "大小"),
            existing,
            (170, 380, 400, 80),
            empty_text="没有发现重复文件",
        )
        self._build_table(
            tabs.tab(f"未完成（{len(problems)}）"),
            ("name", "location", "reason", "retained"),
            ("名称", "原位置", "原因", "源文件"),
            problems,
            (170, 400, 360, 100),
            all_bad=True,
            empty_text="没有未完成项",
        )

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=4, column=0, sticky="ew", padx=ui_theme.PAD, pady=(0, 14))
        ctk.CTkLabel(
            buttons,
            text=(
                f"先核对上面的结果；点右侧按钮后才会删除源文件和已清空的源文件夹"
                if pending else ""
            ),
            font=ctk.CTkFont(size=11), text_color=MUTED,
        ).pack(side="left")
        if pending:
            ctk.CTkButton(
                buttons, text=f"确认，删除源文件（{len(pending)}）", width=230,
                fg_color=ui_theme.c("ACCENT"),
                hover_color=ui_theme.c("ACCENT_HOVER"),
                text_color=ui_theme.c("BRAND_TEXT"), command=self._confirm_delete,
            ).pack(side="right")
            ctk.CTkButton(
                buttons, text="保留源文件", width=110, fg_color="transparent",
                border_width=0,
                text_color=TEXT, hover_color=ui_theme.c("SURFACE_HOVER"),
                command=self.destroy,
            ).pack(side="right", padx=(0, 10))
        else:
            ctk.CTkButton(
                buttons, text="关闭", width=100, fg_color=ui_theme.c("ACCENT"),
                hover_color=ui_theme.c("ACCENT_HOVER"),
                text_color=ui_theme.c("BRAND_TEXT"), command=self.destroy,
            ).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.grab_set()

    def _confirm_delete(self) -> None:
        self.confirmed_delete = True
        self.destroy()

    def _show_detail(self, tree: ttk.Treeview, details: dict[str, str]) -> None:
        selection = tree.selection()
        if not selection:
            return
        text = details.get(selection[0], "")
        if text:
            self._detail.configure(text=text)

    def _build_table(
        self,
        parent,
        columns: tuple[str, ...],
        headings: tuple[str, ...],
        rows: list[tuple[str, ...]],
        widths: tuple[int, ...],
        bad_column: int | None = None,
        all_bad: bool = False,
        empty_text: str = "",
    ) -> ttk.Treeview:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)
        tree = ttk.Treeview(parent, columns=columns, show="headings", selectmode="browse")
        for column, heading, width in zip(columns, headings, widths):
            tree.heading(column, text=heading)
            tree.column(column, width=width, anchor="w", stretch=column == columns[-1])
        tree.tag_configure("fail", foreground=ui_theme.c("DANGER"))
        tree.tag_configure("ok", foreground=TEXT)
        tree.tag_configure("empty", foreground=MUTED)
        path_columns = [index for index, heading in enumerate(headings) if "位置" in heading]
        details: dict[str, str] = {}
        for index, row in enumerate(rows):
            shown = list(row)
            for column in path_columns:
                if column < len(shown) and str(shown[column]).strip():
                    shown[column] = compact_path(
                        str(shown[column]), max(28, widths[column] // 6)
                    )
            details[str(index)] = "\n".join(
                f"{heading}：{row[column]}"
                for column, heading in enumerate(headings)
                if column < len(row) and str(row[column]).strip()
            )
            bad = all_bad or (
                bad_column is not None
                and bad_column < len(row)
                and str(row[bad_column]).startswith(("失败", "部分完成", "未完成"))
            )
            tree.insert(
                "", "end", iid=str(index), values=tuple(shown),
                tags=("fail" if bad else "ok",),
            )
        if not rows and empty_text:
            tree.insert(
                "", "end", iid="empty",
                values=(empty_text,) + ("",) * (len(columns) - 1),
                tags=("empty",),
            )
        tree.bind(
            "<<TreeviewSelect>>",
            lambda _event, t=tree, d=details: self._show_detail(t, d),
        )
        tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scrollbar = ctk.CTkScrollbar(
            parent, orientation="vertical", command=tree.yview,
            width=10, fg_color=ui_theme.c("SCROLL_TRACK"),
            button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=5,
        )
        scrollbar.grid(row=0, column=1, sticky="ns", pady=8)
        horizontal = ctk.CTkScrollbar(
            parent, orientation="horizontal", command=tree.xview,
            height=10, fg_color=ui_theme.c("SCROLL_TRACK"),
            button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=5,
        )
        horizontal.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 8))
        tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        return tree

    # ------------------------------------------------------------------ 工厂
    @classmethod
    def show_archive(
        cls, master: ctk.CTk, report: ArchiveReport, allow_delete: bool = True
    ) -> bool:
        pending_pairs = report.pending_delete if allow_delete else []
        pending = {os.path.normcase(source) for source, _ in pending_pairs}
        overview: list[tuple[str, ...]] = []
        for problem in report.problems:
            overview.append(("未完成", problem.location, "", problem.reason))
        for source, target in report.deduped_files:
            if report.source_kept:
                note = "已确认存在；按你的选择保留源文件"
            elif os.path.normcase(source) in pending:
                note = "已确认存在；确认后删除源文件"
            elif Path(source).exists():
                note = "已确认存在；源文件已保留"
            else:
                note = "已确认存在；源文件已删除"
            overview.append(("已存在", source, target, note))
        for item in report.archived:
            if item.failures:
                status = "部分完成" if (item.moved or item.deduped or item.renamed or item.cleaned) else "失败"
            else:
                status = "已入库"
            detail = f"新增 {item.moved} · 去重 {item.deduped} · 改名 {item.renamed}"
            if item.is_dir:
                if item.source_removed:
                    detail += " · 源目录已清理"
                elif item.pending_delete:
                    detail += " · 源目录待确认删除"
                elif item.residuals:
                    detail += " · 源目录保留"
            overview.append((status, item.original_path, item.new_path, detail))

        existing: list[tuple[str, ...]] = []
        for source, target in report.deduped_files:
            try:
                size = format_size(os.path.getsize(target))
            except OSError:
                size = ""
            existing.append(
                (Path(source).name, str(Path(source).parent), target, size)
            )

        problems: list[tuple[str, ...]] = []
        for problem in report.problems:
            kind = f"（{problem.kind}）" if problem.kind else ""
            problems.append(
                (
                    problem.name + kind,
                    problem.location,
                    problem.reason,
                    "已保留在原位置" if problem.retained else "已不存在",
                )
            )

        ok = sum(1 for item in report.archived if not item.failures)
        removed = sum(1 for item in report.archived if item.is_dir and item.source_removed)
        summary = (
            f"成功 {ok} 项 · 已确认存在 {len(report.deduped_files)} 个文件"
            f" · 改名保留 {report.renamed} 个 · 未完成 {len(problems)} 项"
        )
        if report.cleaned:
            summary += f" · 源文件已清理 {report.cleaned} 个"
        if pending_pairs:
            summary += f" · 待确认删除 {len(pending_pairs)} 个"
        if removed:
            summary += f" · 源目录已清理 {removed} 个"
        note = (
            "已确认存在的文件按「大小 + MD5」核对；未完成的内容全部保留在原位置，绝不丢失。"
        )
        if report.cancelled:
            note = "本次已安全中止：已完成项目有效，未处理项目保持原位置，不会删除任何源文件。"
        elif pending_pairs:
            note = (
                f"有 {len(pending_pairs)} 个文件已确认存在于仓库，源文件仍保留。"
                "核对下面的结果后，点「确认，删除源文件」才会删除它们和已清空的源文件夹。"
            )
        title = "归档结果" if not problems else f"归档结果（{len(problems)} 项未完成）"
        return cls.show(
            master, title=title, summary=summary, note=note,
            overview=overview, existing=existing, problems=problems,
            pending=pending_pairs,
        )

    @classmethod
    def show_merge(
        cls, master: ctk.CTk, report: MergeReport, source: str = ""
    ) -> bool:
        if report.failures:
            status = "部分完成" if (report.moved or report.deduped or report.renamed or report.cleaned) else "未完成"
        else:
            status = "已完成"
        if report.source_removed:
            status += " · 源目录已清理"
        elif report.pending_delete:
            status += " · 源目录待确认删除"
        elif report.residuals:
            status += " · 源目录保留"
        pending = {os.path.normcase(src) for src, _ in report.pending_delete}

        problem_rows: list[tuple[str, str, str]] = list(report.problems)
        if not problem_rows:
            seen: set[str] = set()
            for message in report.failures:
                if message in seen:
                    continue
                seen.add(message)
                label, _, reason = message.partition("：")
                problem_rows.append(
                    (label, source or report.target, reason or message)
                )

        overview: list[tuple[str, ...]] = []
        for _, location, reason in problem_rows:
            overview.append(("未完成", location, "", reason))
        for src, target in report.deduped_files:
            if report.source_kept:
                note = "已确认存在；按你的选择保留源文件"
            elif os.path.normcase(src) in pending:
                note = "已确认存在；确认后删除源文件"
            elif Path(src).exists():
                note = "已确认存在；源文件已保留"
            else:
                note = "已确认存在；源文件已删除"
            overview.append(("已存在", src, target, note))
        overview.append(
            (
                status,
                source or report.target,
                report.target,
                f"新增 {report.moved + report.moved_dirs} · "
                f"去重 {report.deduped} · 改名 {report.renamed}",
            )
        )
        existing: list[tuple[str, ...]] = []
        for src, target in report.deduped_files:
            try:
                size = format_size(os.path.getsize(target))
            except OSError:
                size = ""
            existing.append((Path(src).name, str(Path(src).parent), target, size))
        problems: list[tuple[str, ...]] = []
        for name, location, reason in problem_rows:
            problems.append(
                (
                    name,
                    location,
                    reason,
                    "已保留在原位置" if Path(location).exists() else "已不存在",
                )
            )
        summary = (
            f"移动 {report.moved + report.moved_dirs} 项"
            f" · 已确认存在 {len(report.deduped_files)} 个文件"
            f" · 改名保留 {report.renamed} 个 · 未完成 {len(problems)} 项"
        )
        if report.cleaned:
            summary += f" · 源文件已清理 {report.cleaned} 个"
        if report.pending_delete:
            summary += f" · 待确认删除 {len(report.pending_delete)} 个"
        if report.source_removed:
            summary += " · 源目录已清理"
        note = (
            "同名文件只有内容完全一致（MD5）才会去重；"
            "未能确认的内容全部保留在原位置，绝不覆盖或丢弃。"
        )
        if report.pending_delete:
            note = (
                f"有 {len(report.pending_delete)} 个文件已确认存在于仓库，源文件仍保留。"
                "核对下面的结果后，点「确认，删除源文件」才会删除它们和已清空的源文件夹。"
            )
        title = "移动结果" if not problems else f"移动结果（{len(problems)} 项未完成）"
        return cls.show(
            master, title=title, summary=summary, note=note,
            overview=overview, existing=existing, problems=problems,
            pending=report.pending_delete,
        )

    @classmethod
    def show(cls, master: ctk.CTk, **kwargs) -> bool:
        dialog = cls(master, **kwargs)
        dialog.wait_window()
        return bool(dialog.confirmed_delete)


class _SimpleTableDialog(ctk.CTkToplevel):
    """只读表格弹窗的共用骨架：标题、明细栏、按钮栏。"""

    def __init__(self, master: ctk.CTk, title: str, width: int = 1080, height: int = 560) -> None:
        super().__init__(master)
        from ..icons import apply_window_icon
        apply_window_icon(self)
        self.title(title)
        self.transient(master)
        self.resizable(True, True)
        master.update_idletasks()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self.configure(fg_color=ui_theme.c("BG"))
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._summary = ctk.CTkLabel(
            self, text="", font=ctk.CTkFont(size=11),
            text_color=MUTED, anchor="w", justify="left",
        )
        self._summary.grid(row=0, column=0, sticky="ew", padx=ui_theme.PAD, pady=(12, 4))
        self._detail = ctk.CTkLabel(
            self, text="选中一行查看完整信息", font=ctk.CTkFont(size=11),
            text_color=MUTED, anchor="w", justify="left", wraplength=width - 60,
        )
        self._detail.grid(row=2, column=0, sticky="ew", padx=ui_theme.PAD, pady=(4, 2))
        self._buttons = ctk.CTkFrame(self, fg_color="transparent")
        self._buttons.grid(row=3, column=0, sticky="ew", padx=ui_theme.PAD, pady=(0, 12))
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _summary_text(self, text: str) -> None:
        self._summary.configure(text=text)

    def _add_close(self) -> None:
        ctk.CTkButton(
            self._buttons, text="关闭", width=90, fg_color=ui_theme.c("ACCENT"),
            hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), command=self.destroy,
        ).pack(side="right")

    def _build_tree(
        self,
        columns: tuple[str, ...],
        headings: tuple[str, ...],
        widths: tuple[int, ...],
    ) -> ttk.Treeview:
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=ui_theme.PAD, pady=(4, 4))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        tree = ttk.Treeview(body, columns=columns, show="headings", selectmode="browse")
        for column, heading, width in zip(columns, headings, widths):
            tree.heading(column, text=heading)
            tree.column(column, width=width, anchor="w", stretch=column == columns[-1])
        tree.tag_configure("fail", foreground=ui_theme.c("DANGER"))
        tree.tag_configure("ok", foreground=TEXT)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical = ctk.CTkScrollbar(
            body, orientation="vertical", command=tree.yview, width=10,
            fg_color=ui_theme.c("SCROLL_TRACK"), button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=5,
        )
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ctk.CTkScrollbar(
            body, orientation="horizontal", command=tree.xview, height=10,
            fg_color=ui_theme.c("SCROLL_TRACK"), button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=5,
        )
        horizontal.grid(row=1, column=0, sticky="ew")
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        return tree


class DragHistoryDialog(_SimpleTableDialog):
    """拖拽历史：每次拖入的文件名、原路径、目标路径、时间和结果。"""

    def __init__(self, master: ctk.CTk, repository) -> None:
        super().__init__(master, "拖拽历史", width=1180, height=600)
        self._repository = repository
        self._records = []
        self._tree = self._build_tree(
            ("time", "batch", "filename", "status", "source", "target", "size"),
            ("时间", "批次", "文件名", "状态", "原路径", "目标路径", "大小"),
            (150, 140, 170, 90, 280, 280, 80),
        )
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        self._tree.bind("<Double-1>", self._on_double_click)
        self._tree.bind("<Button-3>", self._popup_menu)
        ctk.CTkButton(
            self._buttons, text="刷新", width=80, fg_color="transparent",
            border_width=0,
            text_color=TEXT, hover_color=ui_theme.c("SURFACE_HOVER"),
            command=self.refresh,
        ).pack(side="left")
        ctk.CTkButton(
            self._buttons, text="清空历史", width=90, fg_color="transparent",
            border_width=0,
            text_color=TEXT, hover_color=ui_theme.c("SURFACE_HOVER"),
            command=self._clear,
        ).pack(side="left", padx=(8, 0))
        self._add_close()
        self.refresh()

    def refresh(self) -> None:
        for item in self._tree.get_children():
            self._tree.delete(item)
        self._records = self._repository.drag_history(limit=2000)
        for index, record in enumerate(self._records):
            size = "目录" if record.is_dir else format_size(record.file_size)
            self._tree.insert(
                "", "end", iid=str(index),
                values=(
                    record.created_at,
                    record.batch_id,
                    record.filename,
                    record.status,
                    compact_path(record.original_path, 32),
                    compact_path(record.new_path, 32),
                    size,
                ),
                tags=("fail" if record.status in ("失败", "部分完成") else "ok",),
            )
        self._summary_text(f"共 {len(self._records)} 条记录（最多显示 2000 条）")

    def _on_select(self, _event) -> None:
        selection = self._tree.selection()
        if not selection:
            return
        record = self._records[int(selection[0])]
        self._detail.configure(
            text=(
                f"时间：{record.created_at}    批次：{record.batch_id}\n"
                f"原路径：{record.original_path}\n"
                f"目标路径：{record.new_path or '（未生成）'}\n"
                f"状态：{record.status}    说明：{record.note}\n"
                f"工作区：{record.workspace}"
            )
        )

    def _selected_record(self):
        selection = self._tree.selection()
        if not selection:
            return None
        index = int(selection[0])
        return self._records[index] if 0 <= index < len(self._records) else None

    def _on_double_click(self, event) -> None:
        item = self._tree.identify_row(event.y)
        if item:
            self._tree.selection_set(item)
        self._open_detail()

    def _open_detail(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        DragRecordDetailDialog(self, self._repository, record)

    def _popup_menu(self, event) -> None:
        item = self._tree.identify_row(event.y)
        if item:
            self._tree.selection_set(item)
        record = self._selected_record()
        if record is None:
            return
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="查看详情", command=self._open_detail)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _clear(self) -> None:
        if not messagebox.askyesno("清空历史", "确定清空全部拖拽历史？此操作不可撤销。", parent=self):
            return
        self._repository.clear_drag_history()
        self.refresh()


class DragRecordDetailDialog(_SimpleTableDialog):
    """单条拖拽历史详情：完整记录 + 该批次所有进度明细。"""

    def __init__(self, master: ctk.CTk, repository, record) -> None:
        super().__init__(master, "拖拽记录详情", width=920, height=580)
        self._repository = repository
        self._detail.configure(
            text=(
                f"时间：{record.created_at}    批次：{record.batch_id}\n"
                f"状态：{record.status}    大小：{format_size(record.file_size) if not record.is_dir else '目录'}\n"
                f"原路径：{record.original_path}\n"
                f"目标路径：{record.new_path or '（未生成）'}\n"
                f"说明：{record.note}\n"
                f"MD5：{record.md5 or '（未计算）'}    工作区：{record.workspace}"
            )
        )
        self._tree = self._build_tree(
            ("step", "detail"), ("步骤", "进度明细"), (70, 760)
        )
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        self._add_close()
        self.refresh(record.batch_id)

    def refresh(self, batch_id: str) -> None:
        details = self._repository.drag_details(batch_id, limit=5000)
        for item in self._tree.get_children():
            self._tree.delete(item)
        self._details = details
        for step, text in details:
            self._tree.insert("", "end", iid=str(step), values=(step, text))
        self._summary_text(f"该批次共 {len(details)} 条进度明细")

    def _on_select(self, _event) -> None:
        selection = self._tree.selection()
        if not selection:
            return
        for step, text in self._details:
            if str(step) == selection[0]:
                self._detail.configure(text=f"步骤 {step}：{text}")
                return


class ProgressDetailDialog(_SimpleTableDialog):
    """进度明细：点击主界面「明细」后单独弹出，不在主界面常驻。"""

    def __init__(self, master: ctk.CTk, events_provider: Callable[[], list[str]]) -> None:
        super().__init__(master, "归档进度明细", width=820, height=520)
        self._events_provider = events_provider
        self._tree = self._build_tree(("step", "detail"), ("步骤", "当前动作 / 文件"), (70, 700))
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        ctk.CTkButton(
            self._buttons, text="刷新", width=80, fg_color="transparent",
            border_width=0,
            text_color=TEXT, hover_color=ui_theme.c("SURFACE_HOVER"),
            command=self.refresh,
        ).pack(side="left")
        self._add_close()
        self._after = None
        self._last_signature: tuple[int, str] | None = None
        self.refresh()
        self._schedule()

    def refresh(self, force: bool = False) -> None:
        events = self._events_provider()
        # 明细没变化就不重建整棵树：自动刷新不该在无事发生时白耗 CPU。
        signature = (len(events), events[-1] if events else "")
        if not force and signature == self._last_signature:
            return
        self._last_signature = signature
        for item in self._tree.get_children():
            self._tree.delete(item)
        for index, text in enumerate(events, start=1):
            self._tree.insert("", "end", iid=str(index), values=(index, text))
        self._summary_text(f"共 {len(events)} 条明细（自动刷新）")

    def _on_select(self, _event) -> None:
        selection = self._tree.selection()
        if not selection:
            return
        events = self._events_provider()
        index = int(selection[0]) - 1
        if 0 <= index < len(events):
            self._detail.configure(text=events[index])

    def _schedule(self) -> None:
        if not self.winfo_exists():
            return
        self._after = self.after(1000, self._refresh_loop)

    def _refresh_loop(self) -> None:
        if not self.winfo_exists():
            return
        self.refresh()
        self._schedule()

    def destroy(self) -> None:
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except Exception:
                pass
        super().destroy()
