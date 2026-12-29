"""Alt+Space 全局快捷搜索：无边框、置顶、实时查询 SQLite。"""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import customtkinter as ctk
import tkinter.ttk as ttk

from ..config import AppConfig, workspace_key
from ..database import FileRecord, FileRepository
from ..snippet import marked_snippet
from ..file_service import FileService
from . import theme as ui_theme
from .theme import BORDER, MUTED, SURFACE, TEXT
from .widgets.search_list import short_path

# 这些按键只做导航/控制，不应触发重新查询（会把 ↑↓ 选中的项重置回首项）。
_NAV_KEYS = frozenset({
    "Up", "Down", "Left", "Right", "Home", "End", "Prior", "Next",
    "Return", "Escape", "Tab", "Shift_L", "Shift_R",
    "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock",
})


class QuickSearch(ctk.CTkToplevel):
    @staticmethod
    def _styled_option_menu(master, **kwargs) -> ctk.CTkOptionMenu:
        """统一下拉框为应用内单圈描边样式。"""
        return ui_theme.BorderedOptionMenu(master, **kwargs)

    def __init__(
        self,
        master: ctk.CTk,
        repository: FileRepository,
        file_service: FileService,
        config_provider: Callable[[], AppConfig] | None = None,
        on_preview: Callable[[FileRecord], None] | None = None,
        performance=None,
    ) -> None:
        super().__init__(master)
        self.withdraw()
        from .icons import apply_window_icon
        apply_window_icon(self)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(fg_color=ui_theme.c("BG"))
        self._repository = repository
        self._file_service = file_service
        self._config_provider = config_provider
        self._on_preview = on_preview
        self._performance = performance
        self._on_hide: Callable[[], None] | None = None
        self._visible = False
        self._records: dict[str, FileRecord] = {}
        self._job: str | None = None
        self._drain_job: str | None = None
        self._search_seq = 0
        self._ui_queue: queue.Queue = queue.Queue()
        self._maximized = False
        self._normal_geometry = ""
        # 分页状态：SQL 级 LIMIT/OFFSET，配合"加载更多"逐步取全，绝不截断结果
        # 同主窗口：快捷搜索一屏约 10 行，首屏 30 行足够，避免 Win7 上一次
        # 绘制几十行 Treeview 造成明显卡顿；更多结果点「加载更多」。
        self._page_size = 30
        self._offset = 0
        self._total = 0
        self._inflight = False
        self._last_keyword = ""
        self._last_search_content = True
        self._last_workspace = ""
        self._last_config = None
        # 单工作线程 + 序号丢弃：连续按键只跑最新一次查询，绝不堆积线程。
        # 主窗口同样用线程池；快捷搜索会被频繁换入换出，更不能每次按键建线程。
        self._query_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="drop-quick"
        )
        self._render_gen = 0
        self._render_rows: list[tuple] = []
        self._render_job: str | None = None
        self._alias_cache: dict[str, str] = {}

        ui_theme.refresh_ttk_styles(self)

        # 自绘标题栏：拖动移动 + 最小化 / 最大化 / 关闭。
        titlebar = ctk.CTkFrame(self, height=36, corner_radius=0,
                                fg_color=ui_theme.c("SURFACE_2"))
        titlebar.pack(fill="x", side="top")
        titlebar.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            titlebar, text="Drop · 快捷搜索",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=ui_theme.c("MUTED"), anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=14)
        controls = (
            ("─", self._minimize, ui_theme.c("SURFACE_3")),
            ("□", self._toggle_maximize, ui_theme.c("SURFACE_3")),
            ("×", self.hide, ui_theme.c("DANGER")),
        )
        for column, (text, command, hover) in enumerate(controls, start=1):
            ctk.CTkButton(
                titlebar, text=text, width=28, height=28, command=command,
                fg_color="transparent", hover_color=hover,
                text_color=ui_theme.c("TEXT"), corner_radius=6,
                font=ctk.CTkFont(size=13),
            ).grid(row=0, column=column, padx=(0, 6 if column == 3 else 2), pady=4)
        titlebar.bind("<ButtonPress-1>", self._start_move)
        titlebar.bind("<B1-Motion>", self._do_move)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(12, 8))
        top.grid_columnconfigure(0, weight=1)
        config = self._config_provider() if self._config_provider else None
        aliases = [item.alias for item in config.workspaces] if config else []
        current_alias = ""
        if config:
            current = next(
                (item for item in config.workspaces
                 if workspace_key(item.path)
                 == workspace_key(config.current_workspace_path or config.archive_dir)),
                None,
            )
            current_alias = current.alias if current else (aliases[0] if aliases else "")
        self._workspace_scope = ctk.StringVar(value=current_alias)
        self._scope_menu = self._styled_option_menu(
            top,
            variable=self._workspace_scope,
            values=aliases,
            width=110,
            command=lambda value: self._search(),
        )
        self._scope_menu.grid(row=0, column=2, padx=(8, 0))
        self._entry = ui_theme.SolidEntry(
            top,
            placeholder_text="搜索文件名、标签或内容…  选中预览  Enter 打开",
            height=40,
            font=ctk.CTkFont(size=14),
        )
        self._entry.grid(row=0, column=0, sticky="ew")
        self._scope = ctk.StringVar(value="搜索全部内容")
        self._styled_option_menu(
            top,
            variable=self._scope,
            values=["搜索全部内容", "仅搜索文件名"],
            width=110,
            command=lambda value: self._search(),
        ).grid(row=0, column=1, padx=(8, 0))
        self._entry.bind("<KeyRelease>", self._schedule_search)
        self._entry.bind("<Return>", self._open_current)
        self._entry.bind("<Escape>", lambda event: self.hide())
        self._entry.bind("<Down>", lambda event: self._move_selection(1))
        self._entry.bind("<Up>", lambda event: self._move_selection(-1))

        self._tree = ttk.Treeview(
            self,
            columns=("filename", "workspace", "path", "snippet"),
            show="headings",
            selectmode="browse",
            style="Quick.Treeview",
        )
        self._tree.heading("filename", text="文件名")
        self._tree.heading("workspace", text="工作区")
        self._tree.heading("path", text="归档路径")
        self._tree.heading("snippet", text="内容摘要")
        self._tree.column("filename", width=160, anchor="w", stretch=False)
        self._tree.column("workspace", width=90, anchor="w", stretch=False)
        self._tree.column("path", width=190, anchor="w", stretch=False)
        self._tree.column("snippet", width=250, anchor="w", stretch=True)
        self._tree.tag_configure(
            "hit",
            background=ui_theme.c("HIT"),
            foreground=ui_theme.c("HIT_TEXT"),
        )
        self._tree.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self._tree.bind("<Double-1>", self._open_current)
        self._tree.bind("<Return>", self._open_current)
        # 不绑定 <<TreeviewSelect>>：唤出搜索框与每次输入都会程序化选中首项，
        # 若跟着弹预览窗，预览窗口 deiconify 会把输入焦点抢走。
        # 预览只由用户主动选择（↑↓ / 鼠标点选）触发。
        self._tree.bind("<Up>", lambda event: self._move_selection(-1))
        self._tree.bind("<Down>", lambda event: self._move_selection(1))
        self._tree.bind("<ButtonRelease-1>", self._on_tree_click)
        self._tree.bind("<Escape>", lambda event: self.hide())

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=12, pady=(0, 6))
        hint = ctk.CTkLabel(
            footer,
            text="↑↓ 选择预览   ·   Enter 打开   ·   Esc 关闭",
            font=ctk.CTkFont(size=10),
            text_color=MUTED,
        )
        hint.pack(side="left")
        self._total_var = tk.StringVar(value="")
        ctk.CTkLabel(
            footer, textvariable=self._total_var,
            font=ctk.CTkFont(size=10), text_color=MUTED,
        ).pack(side="left", padx=(10, 0))
        self._more_button = ctk.CTkButton(
            footer, text="加载更多", width=104, height=24,
            command=self._load_more, font=ctk.CTkFont(size=10),
        )
        self._more_button.pack(side="right")
        self._more_button.pack_forget()
        # 焦点落在下拉框 / 按钮 / 标题栏时，子控件的 Escape 绑定收不到；
        # 绑在顶层窗口上兜底，保证任何时候 Esc 都能关掉搜索框。
        self.bind("<Escape>", lambda _event: self.hide(), add="+")
        self.protocol("WM_DELETE_WINDOW", self.hide)

    def show(self) -> None:
        self._sync_scope()
        width, height = 820, 430
        x = (self.winfo_screenwidth() - width) // 2
        y = max(0, (self.winfo_screenheight() - height) // 3)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self._visible = True
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self._entry.delete(0, "end")
        self._search()
        self._entry.focus_set()

    def shutdown(self) -> None:
        """退出时收掉查询线程，避免残留后台任务占 CPU。"""
        try:
            self._query_pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:  # Python 3.8 不支持 cancel_futures
            self._query_pool.shutdown(wait=False)

    def hide(self) -> None:
        if not self._visible:
            return
        self._visible = False
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        if self._drain_job is not None:
            try:
                self.after_cancel(self._drain_job)
            except tk.TclError:
                pass
            self._drain_job = None
        if self._render_job is not None:
            try:
                self.after_cancel(self._render_job)
            except tk.TclError:
                pass
            self._render_job = None
        self._render_gen += 1
        self._render_rows.clear()
        if self._on_hide is not None:
            self._on_hide()
        try:
            self.attributes("-topmost", False)
        except tk.TclError:
            pass
        self.withdraw()

    def _minimize(self) -> None:
        self.iconify()

    def _toggle_maximize(self) -> None:
        if self._maximized:
            self.geometry(self._normal_geometry)
            self._maximized = False
        else:
            self._normal_geometry = self.geometry()
            self.geometry(
                f"{self.winfo_screenwidth()}x{self.winfo_screenheight()}+0+0"
            )
            self._maximized = True

    def _start_move(self, event) -> None:
        if self._maximized:
            return
        self._move_x = event.x
        self._move_y = event.y

    def _do_move(self, event) -> None:
        if self._maximized:
            return
        x = self.winfo_x() + event.x - getattr(self, "_move_x", 0)
        y = self.winfo_y() + event.y - getattr(self, "_move_y", 0)
        self.geometry(f"+{x}+{y}")

    def _preview_current(self, event=None) -> None:
        if self._on_preview is None:
            return
        selection = self._tree.selection()
        if not selection:
            return
        record = self._records.get(selection[0])
        if record is not None:
            self._on_preview(record)
            # 预览窗 deiconify 会激活自身；把焦点显式还给搜索框，
            # 否则用户接着输入的字符会落进预览窗口。
            self.after_idle(self._restore_entry_focus)

    def _restore_entry_focus(self) -> None:
        if not self._visible:
            return
        try:
            self.focus_force()
            self._entry.focus_set()
        except tk.TclError:
            pass

    def _move_selection(self, delta: int) -> str:
        """↑↓ 主动选择结果并预览；焦点始终留在搜索框，可继续改关键词。"""
        children = self._tree.get_children()
        if not children:
            return "break"
        selection = self._tree.selection()
        if selection:
            try:
                index = children.index(selection[0])
            except ValueError:
                index = -1 if delta > 0 else len(children)
        else:
            index = -1 if delta > 0 else len(children)
        item = children[max(0, min(len(children) - 1, index + delta))]
        self._tree.selection_set(item)
        self._tree.see(item)
        self._preview_current()
        return "break"

    def _on_tree_click(self, event) -> None:
        """鼠标点选结果后主动预览（ButtonRelease 时 selection 已更新）。"""
        if self._tree.identify_region(event.x, event.y) in ("cell", "tree"):
            self._preview_current()

    def _sync_scope(self) -> None:
        """同步工作区下拉选项，并默认选中当前工作区。"""
        config = self._config_provider() if self._config_provider else None
        if not config:
            return
        aliases = [item.alias for item in config.workspaces]
        self._scope_menu.configure(values=aliases)
        current = next(
            (item for item in config.workspaces
             if workspace_key(item.path)
             == workspace_key(config.current_workspace_path or config.archive_dir)),
            None,
        )
        if current:
            self._workspace_scope.set(current.alias)

    def _schedule_search(self, event=None) -> None:
        if event is not None and event.keysym in _NAV_KEYS:
            return
        if self._performance is not None:
            self._performance.mark_interactive()
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
        self._job = self.after(150, self._search)

    def _search(self) -> None:
        self._job = None
        keyword = self._entry.get().strip()
        search_content = self._scope.get() == "搜索全部内容"
        config = self._config_provider() if self._config_provider else None
        scope = self._workspace_scope.get()
        target = next(
            (item.path for item in config.workspaces if item.alias == scope), ""
        ) if config else ""
        if not target and config:
            target = config.current_workspace_path or config.archive_dir
        workspace = workspace_key(target) if target else ""
        # 工作区别名一次算好，渲染 50 行时不再逐行做路径归一化。
        if config:
            self._alias_cache = {
                workspace_key(item.path): item.alias for item in config.workspaces
            }
        self._offset = 0
        self._run_query(keyword, search_content, workspace, config, append=False)

    def _load_more(self) -> None:
        """加载下一页，直到取完全部命中；任何一页都不省略。"""
        if self._inflight:
            return
        if self._total >= 0 and self._offset >= self._total:
            return
        self._run_query(
            self._last_keyword, self._last_search_content,
            self._last_workspace, self._last_config, append=True,
        )

    def _run_query(
        self, keyword: str, search_content: bool, workspace: str,
        config, append: bool,
    ) -> None:
        offset = self._offset
        self._last_keyword = keyword
        self._last_search_content = search_content
        self._last_workspace = workspace
        self._last_config = config
        self._search_seq += 1
        seq = self._search_seq
        self._inflight = True
        if self._performance is not None:
            self._performance.mark_interactive()
        fast_page = not append

        def runner() -> None:
            # 排队期间若已被更新的按键取代，直接跳过这次昂贵的数据库查询。
            if seq != self._search_seq:
                return

            def cancelled() -> bool:
                return seq != self._search_seq

            try:
                records, total = self._repository.query_page(
                    keyword=keyword, limit=self._page_size, offset=offset,
                    search_content=search_content, workspace=workspace,
                    count=not fast_page, progress_check=cancelled,
                )
            except Exception:
                records, total = [], -1
            # 查询完成后再判一次：慢查询回来时关键词可能已经变了。
            if seq != self._search_seq:
                return
            self._ui_queue.put(
                ("page", seq, records, total, keyword, search_content,
                 config, append, offset)
            )
            if total < 0 and fast_page:
                # 停笔后再补算总数；期间继续输入会立即中止这次 COUNT。
                time.sleep(0.18)
                if seq != self._search_seq:
                    return
                try:
                    _, total = self._repository.query_page(
                        keyword=keyword, limit=0, offset=0,
                        search_content=search_content, workspace=workspace,
                        count=True, progress_check=cancelled,
                    )
                except Exception:
                    total = -1
                if seq == self._search_seq:
                    self._ui_queue.put(("count", seq, total))

        try:
            self._query_pool.submit(runner)
            # 只允许主线程启动 after 轮询；工作线程不碰任何 Tk 对象。
            self._start_drain()
        except RuntimeError:  # 关闭中
            self._inflight = False

    def _start_drain(self) -> None:
        if self._drain_job is None and self._visible:
            try:
                self._drain_job = self.after(30, self._drain_results)
            except (tk.TclError, RuntimeError):
                pass

    def _drain_results(self) -> None:
        """主线程消费后台查询结果；只有结果在飞行时才留轮询定时器。"""
        if self._drain_job is not None:
            try:
                self.after_cancel(self._drain_job)
            except (tk.TclError, ValueError):
                pass
            self._drain_job = None
        try:
            while True:
                item = self._ui_queue.get_nowait()
                if item[0] == "count":
                    _, seq, total = item
                    if seq == self._search_seq:
                        self._inflight = False
                        self._apply_count(total)
                    continue
                (_, seq, records, total, keyword, search_content,
                 config, append, offset) = item
                if seq == self._search_seq:
                    if total >= 0:
                        self._inflight = False
                    self._render(
                        records, keyword, search_content, config,
                        total=total, append=append, offset=offset,
                    )
        except queue.Empty:
            pass
        if self._inflight and self._visible:
            try:
                self._drain_job = self.after(30, self._drain_results)
            except (tk.TclError, RuntimeError):
                pass

    def _apply_count(self, total: int) -> None:
        self._total = total
        shown = len(self._tree.get_children())
        self._total_var.set(
            f"共找到 {total} 条记录 · 已显示 {shown} 条"
            if total >= 0
            else f"已显示 {shown} 条记录"
        )
        if total >= 0:
            if shown < total:
                self._more_button.configure(text=f"加载更多（共 {total} 条）")
                self._more_button.pack(side="right")
            else:
                self._more_button.pack_forget()

    def _render(
        self, records, keyword: str, search_content: bool, config,
        total: int = -1, append: bool = False, offset: int = 0,
    ) -> None:
        self._render_gen += 1
        gen = self._render_gen
        if self._render_job is not None:
            try:
                self.after_cancel(self._render_job)
            except tk.TclError:
                pass
            self._render_job = None
        if not append:
            self._tree.delete(*self._tree.get_children())
            self._records.clear()
        rows = []
        for record in records:
            alias = self._alias_cache.get(record.workspace, "未知工作区")
            # snippet 由后台 query_page 算好；这里只拼几次字符串，
            # 绝不在主线程对最长 2 万字符的正文跑正则（那是卡顿主因）。
            snippet = marked_snippet(record) if search_content else ""
            hit = bool(search_content and keyword and snippet)
            rows.append(
                (record, (record.filename, alias, short_path(record.new_path), snippet),
                 ("hit",) if hit else ())
            )
        self._total = total
        self._offset = offset + len(records)
        shown = len(self._tree.get_children()) + len(rows)
        if total < 0:
            self._total_var.set(f"已显示 {shown} 条记录 · 正在统计…")
            if len(records) >= self._page_size:
                self._more_button.configure(text="加载更多")
                self._more_button.pack(side="right")
            else:
                self._more_button.pack_forget()
        else:
            self._total_var.set(f"共找到 {total} 条记录 · 已显示 {shown} 条")
            if shown < total:
                self._more_button.configure(text=f"加载更多（共 {total} 条）")
                self._more_button.pack(side="right")
            else:
                self._more_button.pack_forget()
        self._render_rows = rows
        if not append:
            self._tree.selection_set()  # 清空旧选中，批次结束后选首项
        self._render_rows_chunk(gen)

    def _render_rows_chunk(self, gen: int) -> None:
        self._render_job = None
        if gen != self._render_gen:
            return
        batch, self._render_rows = self._render_rows[:16], self._render_rows[16:]
        for record, values, tags in batch:
            item = self._tree.insert("", "end", values=values, tags=tags)
            self._records[item] = record
        if self._render_rows:
            self._render_job = self.after(16, lambda: self._render_rows_chunk(gen))
        elif not self._tree.selection():
            children = self._tree.get_children()
            if children:
                self._tree.selection_set(children[0])

    def _open_current(self, event=None) -> None:
        selection = self._tree.selection()
        if not selection:
            return
        record = self._records.get(selection[0])
        if record is None:
            return
        self.hide()
        try:
            self._file_service.open_file(record.new_path)
        except (OSError, ValueError):
            pass
