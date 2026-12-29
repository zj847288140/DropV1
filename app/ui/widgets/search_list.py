"""文件浏览组件：双视图、多选、彩色图标、悬停快捷操作与空状态。"""
from __future__ import annotations

import hashlib
import queue
import tkinter as tk
from tkinter import font as tkfont
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import customtkinter as ctk
import tkinter.ttk as ttk
from PIL import Image
from tkinterdnd2 import COPY, DND_FILES

from ...categories import category_for
from ...database import FileRecord
from ...paths import APP_ROOT
from .. import theme as ui_theme
from ..icons import ICONS
from ..theme import (
    ACCENT,
    ACCENT_HOVER,
    BORDER,
    MUTED,
    SURFACE,
    TEXT,
)


def format_datetime(value: str) -> str:
    """把 ISO 时间 2026-12-08T16:52 显示为 2026-12-08 16:52。"""
    return str(value or "")[:16].replace("T", " ")


def format_modified(record: FileRecord) -> str:
    """展示文件自身修改时间；旧记录没有 mtime 时回退到入库时间。"""
    if record.mtime and record.mtime > 0:
        try:
            return datetime.fromtimestamp(record.mtime).strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            pass
    return format_datetime(record.created_at)


def format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def format_type(record: FileRecord) -> str:
    """类型列只展示后缀（.css），目录与无后缀文件用占位符。"""
    if record.is_dir:
        return "—"
    ext = str(getattr(record, "ext", "") or "").strip().lower()
    if not ext:
        return "—"
    return ext if ext.startswith(".") else f".{ext}"


def short_path(path: str, limit: int = 48) -> str:
    """路径过长时中间省略，保留开头盘符和结尾文件名。"""
    if len(path) <= limit:
        return path
    head = path[:14]
    tail = path[-(limit - 17):]
    return f"{head}...{tail}"


class ToolTip:
    def __init__(self, widget: tk.Misc) -> None:
        self._widget = widget
        self._window: tk.Toplevel | None = None
        self._job: str | None = None

    def schedule(self, text: str, x: int, y: int) -> None:
        self.hide()
        self._job = self._widget.after(350, lambda: self.show(text, x, y))

    def show(self, text: str, x: int, y: int) -> None:
        if self._window is not None:
            self._window.destroy()
        self._window = tk.Toplevel(self._widget.winfo_toplevel())
        self._window.overrideredirect(True)
        self._window.configure(bg=ui_theme.c("BORDER"))
        label = tk.Label(
            self._window,
            text=text,
            bg=ui_theme.c("SURFACE_3"),
            fg=ui_theme.c("TEXT"),
            justify="left",
            wraplength=520,
            font=ui_theme.tk_font(10),
            highlightthickness=1,
            highlightbackground=ui_theme.c("BORDER"),
        )
        label.pack(padx=6, pady=4)
        self._window.wm_geometry(f"+{x + 16}+{y + 18}")

    def hide(self) -> None:
        if self._job is not None:
            try:
                self._widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        if self._window is not None:
            self._window.destroy()
            self._window = None


class SearchList(ctk.CTkFrame):
    def __init__(
        self,
        master: ctk.CTk,
        on_open: Callable[[str], None],
        on_context_menu: Callable[[list[FileRecord], int, int], None],
        on_load_more: Callable[[], None],
        on_quick_delete: Callable[[FileRecord], None],
        on_sort: Callable[[str, bool], None] | None = None,
        on_select: Callable[[FileRecord | None], None] | None = None,
        path_display: Callable[[str], str] | None = None,
        on_expand: Callable[[str, str], list[FileRecord] | None] | None = None,
        on_type_filter: Callable[[set[str]], None] | None = None,
        type_options_provider: Callable[[], list[tuple[str, str]]] | None = None,
        type_options_async: bool = False,
    ) -> None:
        super().__init__(
            master, corner_radius=0, fg_color=ui_theme.c("LIST_BG"), border_width=0
        )
        self._on_open = on_open
        self._on_context_menu = on_context_menu
        self._on_quick_delete = on_quick_delete
        self._on_load_more = on_load_more
        self._on_sort = on_sort
        self._on_select = on_select
        self._on_expand = on_expand
        self._on_type_filter = on_type_filter
        self._type_options_provider = type_options_provider
        self._type_options_async = type_options_async
        self._type_popup_seq = 0
        self._active_types: set[str] = set()
        self._type_popup: tk.Toplevel | None = None
        self._type_filter_job: str | None = None
        self._expanded_paths: set[str] = set()
        self._child_rows: dict[str, list[str]] = {}
        self._sort_field = "mtime"
        self._sort_desc = True
        self._keyword = ""
        self._search_content = True
        self._thumb_cache: dict[str, ctk.CTkImage] = {}
        self._thumb_dir = APP_ROOT / "thumbnails"
        self._thumb_pool = ThreadPoolExecutor(max_workers=4)
        self._thumb_pending: set[str] = set()
        self._thumb_done_queue: queue.Queue = queue.Queue()
        self._thumb_poll_job: str | None = None
        self._card_queue: list[tuple[FileRecord, str, str]] = []
        self._cards_dirty = False
        self._has_more = False
        self._loading_more = False
        self._path_display = path_display
        self._records: dict[str, FileRecord] = {}
        self._last_notified: object | None = None
        self._last_notified_count = 0
        self._row_records: dict[str, FileRecord] = {}
        self._card_records: dict[str, FileRecord] = {}
        self._card_widgets: dict[str, ctk.CTkFrame] = {}
        self._card_selected: set[str] = set()
        self._card_anchor: int | None = None
        self._view = "list"
        self._hover_item: str | None = None
        self._render_gen = 0
        self._pending_rows: list = []
        self._chunk_job: str | None = None
        self._tooltip = ToolTip(self)
        self._default_widths = {
            "#0": 360, "created_at": 130, "type": 104, "size": 80,
        }
        # 用户手动拖过的列宽不再被窗口自适应覆盖
        self._manual_widths: set[str] = set()
        self._resize_job: str | None = None
        self._drag_before: dict[str, int] | None = None
        self._heading_drag = False
        # 鼠标左键框选：起点、是否进入拖拽、半透明框选窗口
        self._marquee_start: tuple[int, int, int] | None = None
        self._marquee_active = False
        self._marquee_window: tk.Toplevel | None = None
        self._marquee_canvas: tk.Canvas | None = None

        ui_theme.refresh_ttk_styles(self)

        columns = ("created_at", "type", "size")
        self._data_columns = columns
        self._column_titles = {
            "#0": "名称", "created_at": "修改日期", "type": "类型 ▼",
            "size": "大小",
        }
        self._column_sort = {
            "#0": "filename", "created_at": "mtime", "size": "size",
        }
        self._tree = ttk.Treeview(
            self, columns=columns, show="tree headings", selectmode="extended",
            style="List.Treeview",
        )
        self._tree.configure(displaycolumns=columns)
        self._tree.tag_configure(
            "row", font=ui_theme.tk_font(11), foreground=ui_theme.c("TEXT")
        )
        self._tree.tag_configure(
            "dir", font=ui_theme.tk_font(11), foreground=ui_theme.c("ACCENT")
        )
        self._tree.tag_configure("file", foreground=TEXT)
        self._tree.tag_configure("child", foreground=MUTED)
        self._tree.tag_configure("hover", background=ui_theme.c("ROW_HOVER"))
        self._tree.tag_configure(
            "hit",
            background=ui_theme.c("HIT"),
            foreground=ui_theme.c("HIT_TEXT"),
            font=ui_theme.tk_font(11),
        )
        self._tree.column("#0", width=360, stretch=False, anchor="w")
        # 表头与单元格统一左对齐，拖动分隔线只会改变列宽，不会带走列名。
        self._tree.heading(
            "#0", text=self._column_titles["#0"], anchor="w",
            command=lambda: self._sort_by("#0"),
        )
        for column in self._data_columns:
            self._tree.heading(
                column,
                text=self._column_titles[column],
                anchor="w",
                command=lambda name=column: self._heading_command(name),
            )
            self._tree.column(
                column, width=self._default_widths[column], stretch=False, anchor="w"
            )
        self._update_sort_headings()

        scrollbar = ctk.CTkScrollbar(
            self, orientation="vertical", command=self._tree.yview,
            width=12, fg_color=ui_theme.c("SCROLL_TRACK"),
            button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=6,
        )
        self._scrollbar = scrollbar
        self._tree.configure(yscrollcommand=scrollbar.set)

        self._cards = ctk.CTkScrollableFrame(
            self, corner_radius=10, fg_color=ui_theme.c("SURFACE")
        )
        canvas = getattr(self._cards, "_parent_canvas", None)
        if canvas is not None:
            canvas.configure(bg=ui_theme.c("SURFACE"))
            canvas.bind("<Configure>", self._relayout_cards)
        self._empty = ctk.CTkLabel(
            self,
            text="空空如也，拖入文件开始收纳吧",
            font=ctk.CTkFont(size=16),
            text_color=MUTED,
        )

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self._tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scrollbar.grid(row=0, column=1, sticky="ns", pady=8)
        # 窗口缩放/全屏时合理分配列宽：名称自适应但设上限，其余列固定
        self.bind("<Configure>", self._on_tree_resize, add="+")
        self.bind(
            "<Configure>",
            lambda event: self.after_idle(self._update_scrollbar_visibility),
            add="+",
        )
        self._cards.grid(row=0, column=0, columnspan=2, sticky="nsew", padx=8, pady=8)
        self._cards.grid_remove()
        self._empty.grid(row=0, column=0, columnspan=2, sticky="nsew")
        self._empty.grid_remove()

        # 居中的小胶囊按钮：只写「加载更多」，白底细描边与列表底色区分，
        # 不显示条数、不随列表拉伸，避免看起来像一整条宽灰带。
        self._more_button = ui_theme.SolidButton(
            self, text="加载更多", width=68, height=26, command=on_load_more,
            fg_color=ui_theme.c("SURFACE"), hover_color=ui_theme.c("SURFACE_3"),
            border_width=1, border_color=ui_theme.c("BORDER"),
            text_color=ui_theme.c("TEXT_SECONDARY"), corner_radius=13,
            font=ui_theme.font(11),
        )
        self._more_button.grid_remove()
        self._update_more_button()

    def _update_more_button(self) -> None:
        """按钮宽度只贴合「加载更多」四字，绝不显示条数或撑满整行。"""
        text = "加载更多"
        family, size_px, _ = ui_theme.tk_font_px(11)
        measure = tkfont.Font(family=family, size=size_px)
        logical = (measure.measure(text) + 20) / max(0.5, ui_theme.ui_scale())
        self._more_button.configure(text=text, width=max(56, round(logical)))

        self._tree.bind("<Up>", self._on_tree_key)
        self._tree.bind("<Down>", self._on_tree_key)
        self._tree.bind("<<TreeviewSelect>>", self._handle_tree_select)
        self._tree.bind("<<TreeviewOpen>>", self._handle_tree_open)
        self._tree.bind("<<TreeviewClose>>", self._handle_tree_close)
        self._tree.bind("<Double-1>", self._handle_double_click)
        self._tree.bind("<Button-3>", self._handle_right_click)
        self._tree.bind("<Button-1>", self._handle_tree_button)
        self._tree.bind("<ButtonPress-1>", self._track_drag_start, add="+")
        # 框选必须先于 tkdnd 的拖拽绑定注册：拖拽时直接 break，避免误拖文件。
        self._tree.bind("<ButtonPress-1>", self._begin_marquee, add="+")
        self._tree.bind("<B1-Motion>", self._drag_marquee, add="+")
        self._tree.bind("<ButtonRelease-1>", self._end_marquee, add="+")
        self.winfo_toplevel().bind("<ButtonRelease-1>", self._end_marquee, add="+")
        self._tree.bind("<ButtonRelease-1>", self._track_drag_end, add="+")
        self._tree.bind("<Motion>", self._handle_motion)
        self._tree.bind("<Leave>", self._handle_leave)
        self._cards.bind("<Button-3>", self._cards_right_click)
        self.bind("<MouseWheel>", self._maybe_load_more)
        self._tree.bind("<MouseWheel>", self._maybe_load_more)
        self._cards.bind("<MouseWheel>", self._maybe_load_more)

        # 支持把检索结果拖拽到其他程序（资源管理器/编辑器等）直接打开
        if hasattr(self._tree, "drag_source_register"):
            try:
                self._tree.drag_source_register(DND_FILES)
                self._tree.dnd_bind("<<DragInitCmd>>", self._on_drag_init)
            except Exception:
                pass

    def _update_sort_headings(self) -> None:
        for column, title in self._column_titles.items():
            if column not in self._column_sort:
                continue
            marker = ""
            if self._column_sort[column] == self._sort_field:
                marker = " ▼" if self._sort_desc else " ▲"
            self._tree.heading(column, text=title + marker, anchor="w")

    def _sort_by(self, column: str) -> None:
        field = self._column_sort.get(column)
        if not field or self._on_sort is None:
            return
        if field == self._sort_field:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_field = field
            self._sort_desc = True
        self._update_sort_headings()
        self._on_sort(field, self._sort_desc)

    def _heading_command(self, column: str) -> None:
        """点击表头触发排序或类型筛选；列宽拖拽由 ttk 原生处理。"""
        if column == "type":
            self._show_type_filter()
        else:
            self._sort_by(column)

    def _column_widths(self) -> dict[str, int]:
        widths: dict[str, int] = {}
        for column in self._default_widths:
            try:
                widths[column] = int(self._tree.column(column, "width"))
            except (tk.TclError, ValueError):
                widths[column] = self._default_widths[column]
        return widths

    def _display_order(self) -> list[str]:
        value = self._tree["displaycolumns"]
        if isinstance(value, str):
            return value.split()
        return list(value)

    def _visible_columns(self) -> list[str]:
        return ["#0"] + self._display_order()

    def _column_at(self, x: int) -> str | None:
        widths = self._column_widths()
        offset = 0
        for column in self._visible_columns():
            width = widths.get(column, 0)
            if offset <= x < offset + width:
                return column
            offset += width
        return None

    def _column_left(self, column: str) -> int:
        widths = self._column_widths()
        offset = 0
        for current in self._visible_columns():
            if current == column:
                return offset
            offset += widths.get(current, 0)
        return offset

    def _column_right(self, column: str) -> int:
        return self._column_left(column) + self._column_widths().get(column, 0)

    def _boundary_column(self, x: int) -> str | None:
        """返回双击位置靠近右侧分隔线的列（Excel 式自动列宽热区）。"""
        for column in self._visible_columns():
            if abs(x - self._column_right(column)) <= 8:
                return column
        return None

    def _auto_fit_column(self, column: str) -> None:
        """按当前已加载行的内容计算列宽，双击表头分隔线触发。"""
        try:
            font = tkfont.Font(font=ui_theme.tk_font(11))
            display = self._display_order()
            index = display.index(column) if column in display else -1
            padding = 36 if column == "#0" else 26
            width = font.measure(self._column_titles[column]) + padding + 10
            for item in self._row_records:
                if not self._tree.exists(item):
                    continue
                if column == "#0":
                    text = self._tree.item(item, "text")
                else:
                    values = list(self._tree.item(item, "values"))
                    text = values[index] if 0 <= index < len(values) else ""
                width = max(width, font.measure(str(text)) + padding)
            minimum = {"#0": 180, "created_at": 130, "type": 90, "size": 80}.get(column, 90)
            width = max(minimum, min(width, 520))
            self._tree.column(column, width=width, stretch=False)
            self._manual_widths.add(column)
        except (tk.TclError, ValueError):
            pass

    def set_active_types(self, values) -> None:
        """由主窗口回写当前筛选值，保证表头标记与筛选状态一致。"""
        self._active_types = set(values)
        title = self._column_titles["type"]
        if self._active_types:
            title = f"{title} ({len(self._active_types)})"
        try:
            self._tree.heading("type", text=title, anchor="w")
        except tk.TclError:
            pass

    def _show_type_filter(self) -> None:
        """点击「类型」表头像 Excel 一样按当前范围内的后缀多选筛选。"""
        if self._on_type_filter is None or self._type_options_provider is None:
            return
        if self._type_popup is not None:
            try:
                if self._type_popup.winfo_exists():
                    self._type_popup.destroy()
            except tk.TclError:
                pass
            self._type_popup = None
        self._type_popup_seq += 1
        seq = self._type_popup_seq
        if self._type_options_async:
            # 后缀候选会带当前关键词做 FTS/LIKE 查询；Win7 上必须放后台，
            # 否则点击表头会同步全表扫描，主线程直接卡住。
            def on_options(options: list[tuple[str, str]]) -> None:
                if seq == self._type_popup_seq:
                    self._build_type_popup(options)

            self._type_options_provider(on_options)
            return
        try:
            options = self._type_options_provider()
        except Exception:
            options = []
        self._build_type_popup(options)

    def _build_type_popup(self, options: list[tuple[str, str]]) -> None:
        if not options:
            return
        popup = tk.Toplevel(self.winfo_toplevel())
        self._type_popup = popup
        popup.title("筛选类型")
        popup.resizable(False, False)
        popup.transient(self.winfo_toplevel())
        popup.configure(bg=ui_theme.c("SURFACE"))
        popup.protocol("WM_DELETE_WINDOW", popup.destroy)
        popup.bind("<Escape>", lambda event: popup.destroy())

        # 类型较多时限制弹窗高度并提供滚动条，保证所有勾选项都能访问。
        list_area = tk.Frame(popup, bg=ui_theme.c("SURFACE"))
        list_area.pack(padx=10, pady=(10, 6), fill="both", expand=True)
        list_area.grid_rowconfigure(0, weight=1)
        list_area.grid_columnconfigure(0, weight=1)
        canvas = tk.Canvas(
            list_area, bg=ui_theme.c("SURFACE"), highlightthickness=0, bd=0,
            width=210, height=min(360, 26 * len(options) + 8),
        )
        body = tk.Frame(canvas, bg=ui_theme.c("SURFACE"))
        scrollbar = ttk.Scrollbar(list_area, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        window_id = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind(
            "<Configure>",
            lambda event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(window_id, width=event.width),
        )
        canvas.bind(
            "<MouseWheel>",
            lambda event: canvas.yview_scroll(-1 if event.delta > 0 else 1, "units"),
        )
        for value, label in options:
            var = tk.IntVar(master=popup, value=1 if value in self._active_types else 0)
            check = tk.Checkbutton(
                body, text=label, variable=var, anchor="w",
                command=lambda v=value, var=var: self._toggle_type(v, var),
                bg=ui_theme.c("SURFACE"), fg=ui_theme.c("TEXT"),
                selectcolor=ui_theme.c("SURFACE_3"),
                activebackground=ui_theme.c("SURFACE_2"),
                activeforeground=ui_theme.c("TEXT"),
                font=ui_theme.tk_font_px(11),
                bd=0, highlightthickness=0, padx=6, pady=2,
            )
            check.pack(fill="x")

        actions = tk.Frame(popup, bg=ui_theme.c("SURFACE"))
        actions.pack(padx=10, pady=(0, 10), fill="x")
        tk.Button(
            actions, text="清除筛选", command=self._clear_type_filter,
            bg=ui_theme.c("SURFACE_2"), fg=ui_theme.c("TEXT"),
            activebackground=ui_theme.c("SURFACE_3"),
            font=ui_theme.tk_font_px(11), bd=0, padx=10, pady=4,
        ).pack(side="left")
        tk.Button(
            actions, text="关闭", command=popup.destroy,
            bg=ui_theme.c("SURFACE_2"), fg=ui_theme.c("TEXT"),
            activebackground=ui_theme.c("SURFACE_3"),
            font=ui_theme.tk_font_px(11), bd=0, padx=10, pady=4,
        ).pack(side="right")

        popup.update_idletasks()
        x = self._tree.winfo_rootx() + self._column_left("type")
        y = self._tree.winfo_rooty() + 24
        x = min(max(0, x), max(0, self.winfo_screenwidth() - popup.winfo_width()))
        y = min(max(0, y), max(0, self.winfo_screenheight() - popup.winfo_height()))
        popup.geometry(f"+{x}+{y}")
        popup.deiconify()

    def _toggle_type(self, value: str, var: tk.IntVar) -> None:
        try:
            enabled = bool(var.get())
        except tk.TclError:
            enabled = value in self._active_types
        if enabled:
            self._active_types.add(value)
        else:
            self._active_types.discard(value)
        self.set_active_types(self._active_types)
        self._schedule_type_filter()

    def _clear_type_filter(self) -> None:
        self._active_types.clear()
        self.set_active_types(self._active_types)
        if self._type_popup is not None:
            try:
                self._type_popup.destroy()
            except tk.TclError:
                pass
            self._type_popup = None
        self._schedule_type_filter()

    def _schedule_type_filter(self) -> None:
        if self._on_type_filter is None:
            return
        if self._type_filter_job is not None:
            try:
                self.after_cancel(self._type_filter_job)
            except tk.TclError:
                pass
        values = set(self._active_types)

        def apply() -> None:
            self._type_filter_job = None
            self._on_type_filter(values)

        self._type_filter_job = self.after(120, apply)

    def _maybe_load_more(self, event=None) -> None:
        if not self._has_more or self._loading_more:
            return
        position = None
        if self._view == "card":
            canvas = getattr(self._cards, "_parent_canvas", None)
            if canvas is not None:
                position = canvas.yview()
        else:
            position = self._tree.yview()
        if position and position[1] >= 0.98:
            self._loading_more = True
            self._on_load_more()
            self.after(600, lambda: setattr(self, "_loading_more", False))

    def set_view(self, mode: str) -> None:
        self._view = mode
        self._tooltip.hide()
        if mode == "card":
            self._tree.grid_remove()
            self._cards.grid()
            if self._cards_dirty:
                self._rebuild_card_queue()
        else:
            self._cards.grid_remove()
            self._tree.grid()
        self.after_idle(self._update_scrollbar_visibility)

    def _rebuild_card_queue(self) -> None:
        self._cards_dirty = False
        for widget in self._cards.winfo_children():
            widget.destroy()
        self._card_widgets.clear()
        self._card_records.clear()
        self._card_selected.clear()
        self._card_anchor = None
        self._card_queue = [
            (record, key, category_for(record.filename, record.ext, record.is_dir))
            for key, record in self._records.items()
        ]
        self._render_cards_next()

    def _render_cards_next(self) -> None:
        if not self._card_queue:
            self._relayout_cards()
            return
        batch, self._card_queue = self._card_queue[:8], self._card_queue[8:]
        for record, key, category in batch:
            self._add_card(record, key, category)
        if self._card_queue:
            self.after(16, self._render_cards_next)
        else:
            self._relayout_cards()

    def set_records(
        self,
        records: list[FileRecord],
        total: int = 0,
        has_more: bool = False,
        append: bool = False,
        keyword: str = "",
        search_content: bool = True,
        empty_text: str = "空空如也，拖入文件开始收纳吧",
    ) -> None:
        self._empty.configure(text=empty_text)
        self._tooltip.hide()
        self._keyword = keyword
        self._search_content = search_content
        self._has_more = has_more
        # Win7 上一次插入 100 行 Treeview 会阻塞主线程数百毫秒甚至更久；
        # 分批渲染并带代次号，让新搜索立刻取代旧批次，主界面始终可响应。
        self._render_gen += 1
        gen = self._render_gen
        if self._chunk_job is not None:
            try:
                self.after_cancel(self._chunk_job)
            except (tk.TclError, ValueError):
                pass
            self._chunk_job = None
        if not append:
            self._tree.delete(*self._tree.get_children())
            self._records.clear()
            self._row_records.clear()
            self._child_rows.clear()
            if not keyword:
                self._expanded_paths.clear()
            for widget in self._cards.winfo_children():
                widget.destroy()
            self._card_records.clear()
            self._card_widgets.clear()
            self._card_selected.clear()
            self._card_anchor = None
            self._card_queue.clear()

        needle = keyword.strip().lower()
        rows = []
        for record in records:
            key = record.new_path
            self._records[key] = record
            row_tags = ["dir" if record.is_dir else "file"]
            # 查询层已按关键词过滤，返回即为命中项；直接标黄，避免依赖
            # 分页记录里未加载的 content 字段导致内容命中不显示。
            if needle:
                row_tags.append("hit")
            rows.append((record, key, tuple(row_tags)))

        self._cards_dirty = True
        if self._view == "card":
            if append:
                self._card_queue.extend(
                    (record, record.new_path,
                     category_for(record.filename, record.ext, record.is_dir))
                    for record in records
                )
                self._render_cards_next()
            else:
                self._rebuild_card_queue()

        empty = not records and (append or not self._tree.get_children())
        if empty:
            self._tree.grid_remove()
            self._cards.grid_remove()
            self._empty.grid()
        else:
            self._empty.grid_remove()
            if self._view == "card":
                self._tree.grid_remove()
                self._cards.grid()
            else:
                self._cards.grid_remove()
                self._tree.grid()

        if has_more:
            self._update_more_button()
            self._more_button.grid(row=1, column=0, columnspan=2, pady=(0, 8))
        else:
            self._more_button.grid_remove()

        self._pending_rows = rows
        self._render_rows_chunk(gen)

    def _render_rows_chunk(self, gen: int) -> None:
        self._chunk_job = None
        if gen != self._render_gen:
            return
        batch, self._pending_rows = self._pending_rows[:12], self._pending_rows[12:]
        for record, key, row_tags in batch:
            item_id = self._tree.insert(
                "",
                "end",
                text=record.filename,
                image=ICONS.get_for_path(key, 16, record.is_dir),
                values=(
                    format_modified(record),
                    format_type(record),
                    "" if record.is_dir else format_size(record.file_size),
                ),
                tags=row_tags,
            )
            self._row_records[item_id] = record
            if record.is_dir and self._on_expand is not None:
                self._tree.insert(
                    item_id, "end", text="", values=("", "", ""), tags=("dummy",)
                )
        if self._pending_rows:
            self._chunk_job = self.after(16, lambda: self._render_rows_chunk(gen))
        else:
            self.after_idle(self._update_scrollbar_visibility)

    def selected_records(self) -> list[FileRecord]:
        if self._view == "card":
            return [
                self._card_records[key]
                for key in self._card_selected
                if key in self._card_records
            ]
        return [
            self._row_records[item]
            for item in self._tree.selection()
            if item in self._row_records
        ]

    def clear_selection(self) -> None:
        if self._view == "card":
            for key in self._card_selected:
                self._style_card(self._card_widgets.get(key), False)
            self._card_selected.clear()
        else:
            self._tree.selection_remove(*self._tree.selection())
        self._notify_selection()

    def _request_thumb(self, key: str, category: str, label: ctk.CTkLabel) -> None:
        """后台生成缩略图并落盘缓存，不阻塞界面线程。"""
        if category != "Images":
            return
        cached = self._thumb_cache.get(key)
        if cached is not None:
            label.configure(image=cached)
            return
        if key in self._thumb_pending:
            return
        self._thumb_pending.add(key)
        pixel = ICONS.device_size(48)

        def work():
            try:
                digest = hashlib.md5(f"{key}|{pixel}".encode("utf-8")).hexdigest()
                disk = self._thumb_dir / f"{digest}.png"
                if disk.is_file():
                    with Image.open(disk) as image:
                        return image.convert("RGB")
                with Image.open(key) as source:
                    result = source.convert("RGB")
                    result.thumbnail((pixel, pixel), Image.Resampling.LANCZOS)
                self._thumb_dir.mkdir(parents=True, exist_ok=True)
                result.save(disk)
                return result
            except Exception:
                return None

        def done(image) -> None:
            self._thumb_pending.discard(key)
            if image is None:
                return
            # 图片缩略图右下角叠加文件类型图标，保证类型始终一眼可辨。
            # 画布与角标都按设备像素生成，高 DPI 下不会被二次放大。
            side = ICONS.device_size(48)
            canvas = Image.new("RGBA", (side, side), (255, 255, 255, 0))
            thumb = image.convert("RGBA")
            thumb.thumbnail((side, side), Image.Resampling.LANCZOS)
            canvas.alpha_composite(
                thumb, ((side - thumb.width) // 2, (side - thumb.height) // 2)
            )
            badge = ICONS.pil_for_path(key, 18, False)
            canvas.alpha_composite(
                badge, (side - badge.width, side - badge.height)
            )
            ctk_image = ctk.CTkImage(
                light_image=canvas, dark_image=canvas, size=(48, 48)
            )
            self._thumb_cache[key] = ctk_image
            if len(self._thumb_cache) > 600:
                oldest = next(iter(self._thumb_cache))
                self._thumb_cache.pop(oldest, None)
            try:
                label.configure(image=ctk_image)
            except (tk.TclError, AttributeError):
                pass

        def submit() -> None:
            # 工作线程只入队，不直接调用 Tk 的 after/configure。
            self._thumb_done_queue.put((done, work()))

        self._thumb_pool.submit(submit)
        if self._thumb_poll_job is None:
            self._thumb_poll_job = self.after(40, self._poll_thumbs)

    def _poll_thumbs(self) -> None:
        self._thumb_poll_job = None
        try:
            while True:
                done, image = self._thumb_done_queue.get_nowait()
                try:
                    done(image)
                except (tk.TclError, AttributeError):
                    pass
        except queue.Empty:
            pass
        if not self._thumb_done_queue.empty():
            self._thumb_poll_job = self.after(40, self._poll_thumbs)

    @staticmethod
    def _fit_name(name: str) -> str:
        clean = " ".join(name.split())
        if len(clean) <= 22:
            return clean
        first, second = clean[:11], clean[11:22]
        return f"{first}\n{second[:-1]}…"

    def _relayout_cards(self, event=None) -> None:
        width = event.width if event is not None else 0
        if not width:
            canvas = getattr(self._cards, "_parent_canvas", None)
            width = canvas.winfo_width() if canvas is not None else self._cards.winfo_width()
        columns = max(1, width // 136)
        for index, key in enumerate(self._card_records):
            widget = self._card_widgets.get(key)
            if widget is not None:
                widget.grid(
                    row=index // columns, column=index % columns,
                    padx=8, pady=8, sticky="nw",
                )
        for column in range(columns):
            self._cards.grid_columnconfigure(column, weight=0, minsize=128)

    @staticmethod
    def _style_card(card, selected: bool) -> None:
        """卡片底色与描边分层：未选中浅底细边，选中深一档高对比描边。"""
        if card is None:
            return
        if selected:
            card.configure(
                fg_color=ui_theme.c("SELECTED"),
                border_color=ui_theme.c("ACCENT"),
                border_width=2,
            )
        else:
            card.configure(
                fg_color=ui_theme.c("SURFACE"),
                border_color=ui_theme.c("SELECTED_BORDER"),
                border_width=1,
            )

    def _add_card(self, record: FileRecord, key: str, category: str) -> None:
        card = ctk.CTkFrame(
            self._cards, width=120, height=140, corner_radius=10,
            fg_color=ui_theme.c("SURFACE"), border_width=0,
        )
        self._style_card(card, False)
        card.grid_propagate(False)
        if hasattr(card, "drag_source_register"):
            try:
                card.drag_source_register(DND_FILES)
                card.dnd_bind("<<DragInitCmd>>", self._on_drag_init)
            except Exception:
                pass
        index = len(self._card_records)
        self._card_records[key] = record
        self._card_widgets[key] = card

        icon_bg = ctk.CTkLabel(
            card, text="",
            image=ICONS.ctk_get_for_path(record.new_path, 48, record.is_dir),
            fg_color=ui_theme.c("SURFACE_2"), corner_radius=8, width=60, height=60,
        )
        icon_bg.place(relx=0.5, rely=0.32, anchor="center")
        self._request_thumb(record.new_path, category, icon_bg)
        is_hit = bool(self._keyword.strip())
        name = ctk.CTkLabel(
            card, text=self._fit_name(record.filename),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=ui_theme.c("HIT_TEXT") if is_hit else TEXT,
            fg_color=ui_theme.c("HIT") if is_hit else "transparent",
            corner_radius=4,
            wraplength=108, justify="center",
        )
        name.place(relx=0.5, rely=0.78, anchor="center")
        trash = ctk.CTkLabel(card, text="×", font=ctk.CTkFont(size=16), cursor="hand2")
        trash.place(relx=0.88, rely=0.08, anchor="center")
        trash.lower()
        trash.place_forget()

        bindings = (
            ("<Button-1>", lambda e, k=key, i=index: self._card_click(e, k, i)),
            ("<Double-1>", lambda e, r=record: self._on_open(r.new_path)),
            ("<Enter>", lambda e, c=card, t=trash, r=record: self._card_enter(c, t, r, e)),
            ("<Leave>", lambda e, c=card, t=trash: self._card_leave(c, t, e)),
        )
        for widget in [card, icon_bg, name]:
            for sequence, callback in bindings:
                widget.bind(sequence, callback, add="+")
        trash.bind("<Button-1>", lambda event, r=record: self._on_quick_delete(r))

    def _card_click(self, event, key: str, index: int) -> None:
        previous = set(self._card_selected)
        if event.state & 0x0004:
            if key in self._card_selected:
                self._card_selected.remove(key)
            else:
                self._card_selected.add(key)
            self._card_anchor = index
        elif event.state & 0x0001 and self._card_anchor is not None:
            keys = list(self._card_records)
            start, end = sorted((self._card_anchor, index))
            self._card_selected.update(keys[start:end + 1])
        else:
            self._card_selected = {key}
            self._card_anchor = index
        # 只重绘选中状态发生变化的卡片，避免一次点击遍历上百个 CTk 控件。
        for item_key in previous - self._card_selected:
            self._style_card(self._card_widgets.get(item_key), False)
        for item_key in self._card_selected - previous:
            self._style_card(self._card_widgets.get(item_key), True)
        self._notify_selection()

    def _card_key_from_widget(self, widget) -> str | None:
        path = str(widget) if widget is not None else ""
        for key, card in self._card_widgets.items():
            card_path = str(card)
            if path == card_path or path.startswith(card_path + "."):
                return key
        return None

    def _cards_right_click(self, event) -> None:
        key = self._card_key_from_widget(event.widget)
        if key is None:
            key = self._card_key_from_widget(
                self.winfo_containing(event.x_root, event.y_root)
            )
        if key is None:
            return
        if key not in self._card_selected:
            self._card_click(event, key, list(self._card_records).index(key))
        self._on_context_menu(self.selected_records(), event.x_root, event.y_root)

    def _card_enter(self, card, trash, record: FileRecord, event) -> None:
        card.configure(fg_color=ui_theme.c("SURFACE_3"))
        trash.place(relx=0.88, rely=0.08, anchor="center")
        trash.lift()
        self._tooltip.schedule(f"{record.filename}\n{record.new_path}", event.x_root, event.y_root)

    def _card_leave(self, card, trash, event) -> None:
        self._tooltip.hide()
        trash.place_forget()
        key = next((k for k, w in self._card_widgets.items() if w is card), None)
        selected = key in self._card_selected if key else False
        self._style_card(card, selected)

    def _track_drag_start(self, event) -> None:
        """只在表头/分隔线区域记录初始列宽；列名本身不参与拖动。"""
        self._drag_before = None
        region = ""
        if hasattr(self._tree, "identify_region"):
            try:
                region = self._tree.identify_region(event.x, event.y)
            except tk.TclError:
                region = ""
        elif event.y > 32:
            return
        if region and region not in ("heading", "separator"):
            return
        self._heading_drag = True
        self._drag_before = self._column_widths()

    def _track_drag_end(self, event=None) -> None:
        """拖动结束后锁定真正改变过的列宽，表头文字保持原位。"""
        before = self._drag_before
        self._drag_before = None
        self._heading_drag = False
        if not before:
            return
        for column, width in before.items():
            try:
                current = int(self._tree.column(column, "width"))
            except (tk.TclError, ValueError):
                continue
            if abs(current - width) > 1:
                self._manual_widths.add(column)

    def _begin_marquee(self, event) -> None:
        """在名单区域按下左键时记下起点；达到阈值后才真正进入框选。"""
        self._marquee_start = None
        if self._view != "list":
            return
        region = ""
        if hasattr(self._tree, "identify_region"):
            try:
                region = self._tree.identify_region(event.x, event.y)
            except tk.TclError:
                region = ""
        elif event.y < 32:
            return
        if region and region not in ("tree", "cell", "nothing"):
            return
        # 已选中的行是拖拽把手：按住它拖动走文件拖出；
        # 空白区和未选中行按住左键拖动都可以框选，全屏下也能用。
        row = self._tree.identify_row(event.y)
        if row and row in self._tree.selection():
            return
        self._marquee_start = (event.x_root, event.y_root, event.state)

    def _drag_marquee(self, event) -> str | None:
        """按住左键拖动时框选经过的行；与 Ctrl 组合时保留已有选择。"""
        start = self._marquee_start
        if start is None or self._view != "list":
            return None
        start_x, start_y, state = start
        if not self._marquee_active:
            if abs(event.x_root - start_x) < 6 and abs(event.y_root - start_y) < 6:
                return None
            self._marquee_active = True
            self._open_marquee_overlay()
        left, right = sorted((start_x, event.x_root))
        top, bottom = sorted((start_y, event.y_root))
        self._draw_marquee(left, top, right - left, bottom - top)

        chosen = set(self._tree.selection()) if state & 0x0004 else set()
        origin_x = self._tree.winfo_rootx()
        origin_y = self._tree.winfo_rooty()
        local_left = left - origin_x
        local_right = right - origin_x
        local_top = top - origin_y
        local_bottom = bottom - origin_y
        for item in self._visible_rows():
            box = self._tree.bbox(item)
            if not box:
                continue
            x, y, width, height = box
            if (
                x + width >= local_left and x <= local_right
                and y + height >= local_top and y <= local_bottom
            ):
                chosen.add(item)
        self._tree.selection_set(*chosen)
        return "break"

    def _end_marquee(self, event=None) -> str | None:
        self._marquee_start = None
        if not self._marquee_active:
            return None
        self._marquee_active = False
        self._close_marquee_overlay()
        self._notify_selection()
        return "break"

    def _open_marquee_overlay(self) -> None:
        """临时透明窗口只负责画选择框，不接焦点也不拦截点击。"""
        if self._marquee_window is not None:
            return
        try:
            window = tk.Toplevel(self._tree.winfo_toplevel())
            window.overrideredirect(True)
            try:
                window.attributes("-transparentcolor", "#FFFFFF")
            except (tk.TclError, AttributeError):
                pass
            window.attributes("-alpha", 0.35)
            canvas = tk.Canvas(window, bg="#FFFFFF", highlightthickness=0)
            canvas.pack(fill="both", expand=True)
            self._marquee_window = window
            self._marquee_canvas = canvas
        except (tk.TclError, RuntimeError):
            self._marquee_window = None
            self._marquee_canvas = None

    def _draw_marquee(self, x: int, y: int, width: int, height: int) -> None:
        window, canvas = self._marquee_window, self._marquee_canvas
        if window is None or canvas is None:
            return
        try:
            window.wm_geometry(f"{max(1, width)}x{max(1, height)}+{x}+{y}")
            canvas.delete("all")
            canvas.create_rectangle(
                0, 0, max(1, width), max(1, height),
                outline=ui_theme.c("ACCENT"), fill=ui_theme.c("SELECTED"), width=1,
            )
        except tk.TclError:
            pass

    def _close_marquee_overlay(self) -> None:
        window = self._marquee_window
        self._marquee_window = None
        self._marquee_canvas = None
        if window is not None:
            try:
                window.destroy()
            except tk.TclError:
                pass

    def _update_scrollbar_visibility(self) -> None:
        """内容超出一屏就显示滚动条；小屏/首帧布局未稳时用行数交叉判断。"""
        if self._view != "list" or not self._tree.winfo_ismapped():
            self._scrollbar.grid_remove()
            return
        try:
            _, last = self._tree.yview()
            overflow = last <= 0.999
            if not overflow:
                # yview 在刚插入行或窗口缩放时可能仍返回 (0, 1)，
                # 用实际行数 × 行高与可视高度交叉校验，避免小屏漏显滚动条。
                row_height = int(float(self._tree.tk.call(
                    "ttk::style", "lookup", "List.Treeview", "-rowheight"
                )))
                content_h = len(self._tree.get_children()) * max(row_height, 1)
                overflow = content_h > self._tree.winfo_height() + 2
        except (tk.TclError, ValueError, TypeError):
            overflow = False
        if overflow:
            self._scrollbar.grid()
        else:
            self._scrollbar.grid_remove()

    def select_all(self) -> None:
        """列表/卡片视图的全选，供 Ctrl+A 调用。"""
        if self._view == "card":
            self._card_selected = set(self._card_records)
            for widget in self._card_widgets.values():
                self._style_card(widget, True)
        else:
            rows = self._visible_rows()
            self._tree.selection_set(*rows)
            if rows:
                self._tree.focus(rows[0])
        self._notify_selection()

    def focus_list(self) -> None:
        try:
            (self._cards if self._view == "card" else self._tree).focus_set()
        except tk.TclError:
            pass

    def _on_tree_resize(self, event=None) -> None:
        """窗口缩放后等布局稳定再重算列宽，避免全屏还原时读到旧宽度。"""
        if self._heading_drag:
            return
        if self._resize_job:
            try:
                self.after_cancel(self._resize_job)
            except tk.TclError:
                pass
        self._resize_job = self.after_idle(self._apply_tree_widths)

    def _apply_tree_widths(self) -> None:
        """只自适应未被拖过的列；名称列设上限，避免全屏后长到占满整屏。"""
        self._resize_job = None
        try:
            total = int(self._tree.winfo_width())
            if total < 300:
                return
            widths: dict[str, int] = {}
            for column in self._default_widths:
                try:
                    widths[column] = int(self._tree.column(column, "width"))
                except (tk.TclError, ValueError):
                    widths[column] = self._default_widths[column]
            fixed = ("created_at", "type", "size")
            used = sum(
                widths[column] for column in widths if column in self._manual_widths
            )
            used += sum(
                self._default_widths[column] for column in fixed
                if column not in self._manual_widths
            )
            flex = [column for column in ("#0",) if column not in self._manual_widths]
            if not flex:
                return
            remain = max(260, total - used - 24)
            # 与双击表头自动列宽采用同一上限，防止名称列吃掉整行。
            updated = {"#0": min(max(260, remain), 520)}
            for column, width in updated.items():
                if width != widths[column]:
                    self._tree.column(column, width=width, stretch=False)
            for column in fixed:
                if column in self._manual_widths:
                    continue
                width = self._default_widths[column]
                if width != widths[column]:
                    self._tree.column(column, width=width, stretch=False)
        except (tk.TclError, ValueError):
            pass

    def _on_drag_init(self, event) -> tuple[str, list[str], str]:
        """把当前选中项作为文件拖出，供其他程序（资源管理器/编辑器）打开。"""
        if self._marquee_active or self._marquee_start is not None:
            return ("", [], "")
        records = self.selected_records()
        paths = [record.new_path for record in records if record.new_path]
        if not paths:
            # 未选中或卡片视图无选择时，拖拽鼠标下的那一项
            if self._view == "list":
                item = self._tree.identify_row(event.y)
                record = self._row_records.get(item)
                if record:
                    paths = [record.new_path]
            else:
                widget = self.winfo_containing(event.x_root, event.y_root)
                key = self._card_key_from_widget(widget)
                record = self._card_records.get(key) if key else None
                if record:
                    paths = [record.new_path]
        if not paths:
            return ("", [], "")
        # tkdnd 用 {} 包裹含空格的路径，多个路径用空格分隔
        payload = " ".join(
            "{" + path + "}" if any(ch in path for ch in " \\") else path
            for path in paths
        )
        return (COPY, [DND_FILES], payload)

    def _notify_selection(self) -> None:
        if self._on_select is None:
            return
        selected = self.selected_records()
        record = selected[0] if selected else None
        count = len(selected)
        # <<TreeviewSelect>> 是排队事件，方向键的显式通知会与它重复；
        # 用记录对象 + 数量去重，多选数量变化时仍会通知主窗口更新统计。
        if record is self._last_notified and count == self._last_notified_count:
            return
        self._last_notified = record
        self._last_notified_count = count
        self._on_select(record)

    def _visible_rows(self) -> list[str]:
        """按可见顺序收集行（含已展开目录的子节点，排除占位行）。"""
        rows: list[str] = []

        def walk(parent: str) -> None:
            for item in self._tree.get_children(parent):
                if item in self._row_records:
                    rows.append(item)
                if self._tree.item(item, "open"):
                    walk(item)

        walk("")
        return rows

    def _on_tree_key(self, event) -> str:
        self.move_selection(-1 if event.keysym == "Up" else 1)
        return "break"

    def move_selection(self, delta: int) -> bool:
        """方向键切换选中项并同步预览，返回是否消费了按键。"""
        if self._view == "card":
            keys = list(self._card_records)
            if not keys:
                return False
            current = next((key for key in keys if key in self._card_selected), None)
            if current is None:
                index = 0 if delta > 0 else len(keys) - 1
            else:
                index = max(0, min(len(keys) - 1, keys.index(current) + delta))
            previous = set(self._card_selected)
            self._card_selected = {keys[index]}
            self._card_anchor = index
            for key in previous - self._card_selected:
                self._style_card(self._card_widgets.get(key), False)
            for key in self._card_selected - previous:
                self._style_card(self._card_widgets.get(key), True)
        else:
            rows = self._visible_rows()
            if not rows:
                return False
            current = next(
                (item for item in self._tree.selection() if item in rows), None
            )
            if current is None:
                index = 0 if delta > 0 else len(rows) - 1
            else:
                index = max(0, min(len(rows) - 1, rows.index(current) + delta))
            self._tree.selection_set(rows[index])
            self._tree.focus(rows[index])
            self._tree.see(rows[index])
        # 显式通知保证预览立刻跟随方向键，重复的 TreeviewSelect 由去重挡掉。
        self._notify_selection()
        # 预览窗 deiconify 会抢焦点，显式还给列表，保证连续按 ↑↓ 生效。
        try:
            (self._cards if self._view == "card" else self._tree).focus_set()
        except tk.TclError:
            pass
        return True

    def _handle_tree_select(self, event=None) -> None:
        self._notify_selection()

    def _handle_tree_button(self, event) -> None:
        """列区已精简，快捷删除统一走右键菜单。"""
        return

    def _handle_tree_open(self, event) -> None:
        item = self._tree.focus()
        record = self._row_records.get(item)
        if (
            record is not None and record.is_dir
            and self._on_expand is not None
            and record.new_path not in self._expanded_paths
        ):
            self._toggle_expand(item, record)

    def _handle_tree_close(self, event) -> None:
        item = self._tree.focus()
        record = self._row_records.get(item)
        if (
            record is not None and record.is_dir
            and record.new_path in self._expanded_paths
        ):
            self._collapse_dir(item, record.new_path)

    def _toggle_expand(self, item: str, record: FileRecord) -> None:
        path = record.new_path
        if path in self._expanded_paths:
            self._collapse_dir(item, path)
            return
        if self._on_expand is None:
            return
        self._expanded_paths.add(path)
        children = self._on_expand(path, item)
        # 返回 None 表示子项在后台线程加载，稍后由 load_children 回填
        if children is None:
            return
        self._fill_children(item, path, children)

    def load_children(
        self, item: str, path: str, children: list[FileRecord]
    ) -> None:
        """后台查询完成后回填子节点（供主窗口在主线程调用）。"""
        if path not in self._expanded_paths or not self._tree.exists(item):
            return
        self._fill_children(item, path, children)

    def _fill_children(
        self, item: str, path: str, children: list[FileRecord]
    ) -> None:
        for child in list(self._tree.get_children(item)):
            if child not in self._row_records:
                self._tree.delete(child)
        rows: list[str] = []
        for child in children:
            child_path = child.new_path
            child_id = self._tree.insert(
                item, "end",
                text=child.filename,
                image=ICONS.get_for_path(child_path, 16, child.is_dir),
                values=(
                    format_modified(child),
                    format_type(child),
                    "" if child.is_dir else format_size(child.file_size),
                ),
                tags=("dir" if child.is_dir else "child",),
            )
            self._row_records[child_id] = child
            if child.is_dir and self._on_expand is not None:
                self._tree.insert(
                    child_id, "end", text="", values=("", "", ""), tags=("dummy",)
                )
            rows.append(child_id)
        self._child_rows[path] = rows
        self.after_idle(self._update_scrollbar_visibility)

    def _drop_rows(self, item: str) -> None:
        for child in self._tree.get_children(item):
            self._drop_rows(child)
            self._row_records.pop(child, None)

    def _collapse_dir(self, item: str, path: str) -> None:
        self._expanded_paths.discard(path)
        for child_id in self._child_rows.pop(path, []):
            self._drop_rows(child_id)
            self._row_records.pop(child_id, None)
            if self._tree.exists(child_id):
                self._tree.delete(child_id)
        if self._tree.exists(item) and not self._tree.get_children(item):
            self._tree.insert(
                item, "end", text="", values=("", "", ""), tags=("dummy",)
            )
        self.after_idle(self._update_scrollbar_visibility)

    def _handle_double_click(self, event) -> None:
        region = ""
        if hasattr(self._tree, "identify_region"):
            try:
                region = self._tree.identify_region(event.x, event.y)
            except tk.TclError:
                region = ""
        if region in ("heading", "separator"):
            column = self._boundary_column(event.x)
            if column is not None:
                self._auto_fit_column(column)
            return "break"
        item = self._tree.identify_row(event.y)
        if not item:
            self.clear_selection()
            return
        record = self._row_records.get(item)
        if record is not None:
            self._on_open(record.new_path)

    def _handle_right_click(self, event) -> None:
        item = self._tree.identify_row(event.y)
        if not item:
            return
        if item not in self._tree.selection():
            self._tree.selection_set(item)
        records = self.selected_records()
        if records:
            self._on_context_menu(records, event.x_root, event.y_root)

    def _handle_motion(self, event) -> None:
        region = ""
        if hasattr(self._tree, "identify_region"):
            try:
                region = self._tree.identify_region(event.x, event.y)
            except tk.TclError:
                region = ""
        cursor = (
            "sb_h_double_arrow"
            if region in ("heading", "separator") and self._boundary_column(event.x)
            else ""
        )
        item = self._tree.identify_row(event.y)
        if not cursor and region in ("tree", "cell", "nothing") and not item:
            cursor = "crosshair"
        if getattr(self, "_heading_cursor", "") != cursor:
            self._heading_cursor = cursor
            self._tree.configure(cursor=cursor)
        if self._hover_item and self._hover_item != item and self._tree.exists(self._hover_item):
            old = self._hover_item
            tags = tuple(t for t in self._tree.item(old, "tags") if t != "hover")
            self._tree.item(old, tags=tags)
        self._hover_item = item
        record = self._row_records.get(item) if item else None
        if record is None:
            self._tooltip.hide()
            return
        tags = tuple(self._tree.item(item, "tags"))
        if "hover" not in tags:
            self._tree.item(item, tags=tags + ("hover",))
        self._tooltip.schedule(record.new_path, event.x_root, event.y_root)

    def _handle_leave(self, event) -> None:
        if getattr(self, "_heading_cursor", ""):
            self._heading_cursor = ""
            self._tree.configure(cursor="")
        self._tooltip.hide()
        if self._hover_item and self._tree.exists(self._hover_item):
            tags = tuple(t for t in self._tree.item(self._hover_item, "tags") if t != "hover")
            self._tree.item(self._hover_item, tags=tags)
        self._hover_item = None
