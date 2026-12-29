"""主窗口：只做事件转发与状态展示，业务全部委托给服务层。"""
from __future__ import annotations

import queue
import shutil
import threading
import time
import tkinter as tk
import uuid
import tkinter.ttk as ttk
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image

from ..archiver import ArchiveReport, ArchiveService, safe_folder_name
from ..categories import CATEGORY_INFO, category_dir_name, category_for
from ..category_service import CategoryService
from ..config import (
    AppConfig,
    ConfigService,
    physical_private_dir,
    workspace_key,
)
from ..content_indexer import ContentIndexer
from ..database import DragRecord, FileRecord, FileRepository
from ..clipboard_service import (
    ClipboardService,
    delete_paths,
    rename_path,
)
from ..file_service import FileService
from ..performance import PerformanceMonitor
from ..merge import (
    DigestCache,
    delete_confirmed,
    describe_error,
    merge_move,
    unique_path,
)
from ..initializer import (
    ExecuteResult,
    ScanPlan,
    execute_plan,
    latest_batch_log,
    restore_batch,
    scan_workspace,
)
from ..library import LibraryService, NavSelection, SyncResult
from ..paths import APP_ROOT, RESOURCE_ROOT
from ..platform import OSCompat
from . import theme as ui_theme
from .dialogs.archive_result_dialog import (
    ArchiveResultDialog,
    DragHistoryDialog,
    ProgressDetailDialog,
)
from .dialogs.init_preview_dialog import InitPreviewDialog
from .dialogs.init_result_dialog import InitResultDialog
from .dialogs.settings_dialog import SettingsDialog
from .dialogs.text_dialog import CategoryDialog, TextDialog
from .match_window import MatchWindow
from .icons import ICONS, apply_window_icon
from .widgets.archive_tree import ArchiveTree
from .widgets.drop_zone import DropZone
from .widgets.search_list import SearchList, ToolTip, short_path
from .theme import (
    ACCENT,
    apply_appearance,
    apply_theme,
    ACCENT_HOVER,
    BG,
    BORDER,
    MUTED,
    SUCCESS,
    SURFACE,
    SURFACE_HOVER,
    TEXT,
)


@dataclass(frozen=True)
class MenuItem:
    """菜单项声明：新增菜单只需追加配置，不需要改界面布局代码。"""

    label: str
    kind: str = "command"          # command / check / separator / workspace_cascade
    command: str | None = None     # MainWindow 上的方法名
    variable: str | None = None    # MainWindow 上的 BooleanVar 名


MENU_SPECS: dict[str, tuple[MenuItem, ...]] = {
    "file": (
        MenuItem("切换仓库", kind="workspace_cascade"),
        MenuItem("", kind="separator"),
        MenuItem("刷新 / 同步", command="_sync"),
        MenuItem("桌面整理", command="_open_desktop_tidy"),
        MenuItem("设置", command="_open_settings"),
        MenuItem("", kind="separator"),
        MenuItem(
            "选中自动预览",
            kind="check",
            command="_on_auto_preview_toggle",
            variable="_auto_preview_var",
        ),
    ),
}


def _is_within(child: Path, parent: Path) -> bool:
    """child 是否等于 parent 或位于 parent 内部。"""
    try:
        child_path = Path(child).resolve()
        parent_path = Path(parent).resolve()
    except OSError:
        return False
    return child_path == parent_path or parent_path in child_path.parents


class MainWindow:
    def __init__(
        self,
        root: ctk.CTk,
        config_service: ConfigService,
        archive_service: ArchiveService,
        repository: FileRepository,
        file_service: FileService,
        library_service: LibraryService,
        dnd_available: bool = True,
        os_info: OSCompat | None = None,
        content_indexer: ContentIndexer | None = None,
        performance: PerformanceMonitor | None = None,
    ) -> None:
        self._root = root
        self._config_service = config_service
        self._archive_service = archive_service
        self._repository = repository
        self._file_service = file_service
        self._library_service = library_service
        self._category_service = CategoryService(config_service.load, repository)
        self._clipboard = ClipboardService()
        self._digest = DigestCache(repository)
        self._dnd_available = dnd_available
        self._os_info = os_info
        self._content_indexer = content_indexer
        self._performance = performance
        self._last_perf_update = 0.0
        self._selected_dir = ""
        self._selected_category = ""
        self._selected_tag = ""
        self._selected_private = False
        self._browse_mode = False
        self._sort_field = "mtime"
        self._sort_desc = True
        self._selected_types: set[str] = set()
        # Win7 上 ttk.Treeview 首次布局/重绘成本近似随行数线性增长（约 2ms/行），
        # 一屏只显示 15~20 行，首屏给 40 行足够，其余走「加载更多」，
        # 把每次搜索后主线程最长阻塞压到最小。
        self._page_size = 40
        self._offset = 0
        self._archiving = False
        self._archive_cancel_event: threading.Event | None = None
        self._archive_batch_id: str = ""
        self._archive_paths: list[str] = []
        self._progress_events: list[str] = []
        self._archive_progress_indeterminate = False
        self._last_progress_at = 0.0
        self._watchdog_job: str | None = None
        self._history_dialog = None
        self._progress_dialog = None
        self._syncing = False
        self._initializing = False
        self.on_config_saved = None
        self.on_workspace_changed = None
        self.on_settings_open = None
        self.on_settings_close = None
        config = self._config_service.load()
        current_ws = self._config_service.current_workspace(config)
        self._workspace_search_var = ctk.StringVar(value=current_ws.alias)
        self._preview_keyword = ""
        self._search_job: str | None = None
        # 所有后台线程只往队列里投递回调，UI 更新统一在主线程 drain
        self._ui_queue: queue.Queue = queue.Queue()
        self._drain_job: str | None = None
        # 单工作线程：Win7 上同时跑两条全表 LIKE/FTS 会直接把 CPU 和磁盘占满，
        # 过期查询由 SQLite progress handler 中止，绝不允许堆积并发。
        self._query_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="drop-query"
        )
        self._main_thread = threading.current_thread()
        self._query_seq = 0
        self._query_inflight = False
        self._result_total = 0
        # 预览窗首次选中文件时才创建，省掉启动阶段 0.2 秒的控件绘制。
        self._match_window: MatchWindow | None = None

        root.title("Drop")
        apply_window_icon(root)
        root.configure(fg_color=BG)
        # 自定义顶栏：原生标题栏只保留任务栏图标，界面顶部放图标 + 文件菜单。
        root.overrideredirect(True)
        root.geometry("1120x720")
        root.minsize(940, 620)
        self._maximized = False
        self._normal_geometry = ""
        self._build_ui()
        ui_theme.register_theme_refresh(self._apply_theme_overrides)
        # 后台线程绝不能直接调用 Tk（event_generate/after 在 Win7 上会与
        # 主线程互相等待导致假死）；只入队列，由主线程自适应 after 轮询消费。
        # 空闲时 1~2 秒一次，有查询/归档在飞时 40ms 一次，CPU 占用几乎为零。
        self._drain_job = self._root.after(1000, self._drain_ui)
        self._refresh()
        self._status_var.set(self._compat_status())
        self._center_window()

    # ------------------------------------------------------------------
    # 线程 → UI 调度
    # ------------------------------------------------------------------
    def _schedule_drain(self, delay: int = 0) -> None:
        """仅主线程调用：把 UI 结果消费提前到指定时刻。"""
        if threading.current_thread() is not self._main_thread:
            return
        try:
            if self._drain_job is not None:
                self._root.after_cancel(self._drain_job)
        except (tk.TclError, ValueError):
            pass
        try:
            self._drain_job = self._root.after(delay, self._drain_ui)
        except (tk.TclError, RuntimeError):
            pass

    def _dispatch(self, fn, args: tuple = ()) -> None:
        """线程安全地投递 UI 回调（任意线程均可调用，绝不触碰 Tk 控件）。"""
        self._ui_queue.put((fn, args))
        # 仅主线程可以安全调用 after；工作线程由 _drain_ui 的自适应轮询消费。
        if threading.current_thread() is self._main_thread:
            self._schedule_drain(0)

    def _drain_ui(self) -> None:
        """主线程消费后台结果；队列空时不高频空转。"""
        if self._drain_job is not None:
            try:
                self._root.after_cancel(self._drain_job)
            except (tk.TclError, ValueError):
                pass
            self._drain_job = None
        try:
            while True:
                fn, args = self._ui_queue.get_nowait()
                try:
                    fn(*args)
                except Exception:
                    pass
        except queue.Empty:
            pass
        self._update_perf_label()
        busy = (
            self._query_inflight
            or getattr(self, "_archiving", False)
            or getattr(self, "_syncing", False)
            or getattr(self, "_initializing", False)
            or not self._ui_queue.empty()
        )
        viewable = self._root.winfo_viewable()
        if busy:
            interval = 60 if viewable else 120
        else:
            interval = 1000 if viewable else 2000
        try:
            self._drain_job = self._root.after(interval, self._drain_ui)
        except (tk.TclError, RuntimeError):
            pass

    def _on_perf_hover(self, entering: bool) -> None:
        """默认只显示简短健康度；鼠标悬停才展开 CPU/内存明细。"""
        self._perf_hover = entering
        try:
            self._perf_var.set(
                self._perf_full if entering else self._perf_health
            )
        except (tk.TclError, AttributeError):
            pass

    def _update_perf_label(self) -> None:
        if self._performance is None:
            return
        now = time.monotonic()
        if now - self._last_perf_update < 2.0:
            return
        self._last_perf_update = now
        snapshot = self._performance.snapshot()
        self._perf_full = (
            f"{snapshot['health']} · CPU {snapshot['cpu']:.0f}% "
            f"· {snapshot['memory']:.0f} MB"
        )
        self._perf_health = snapshot["health"]
        color = ui_theme.c("DANGER") if snapshot["pressured"] else MUTED
        try:
            self._perf_var.set(
                self._perf_full if self._perf_hover else self._perf_health
            )
            self._perf_label.configure(text_color=color)
        except (tk.TclError, AttributeError):
            pass

    def show(self) -> None:
        # 从托盘恢复时界面要整窗重绘；先给后台回填一个强制让路窗口，
        # 避免 Win7 上恰好在算大文件 MD5 / 提取正文时把 CPU 顶满导致卡顿。
        if self._performance is not None:
            self._performance.mark_interactive(
                3.0 if self._os_info and self._os_info.is_win7 else 1.5
            )
        self._root.deiconify()
        self._root.lift()
        self._root.attributes("-topmost", True)
        self._root.after(200, lambda: self._root.attributes("-topmost", False))

    def set_status(self, text: str) -> None:
        self._status_var.set(text)

    def _compat_status(self) -> str:
        if self._os_info and self._os_info.is_win7:
            return "就绪 · Windows 7 兼容模式"
        return "就绪"

    def _center_window(self) -> None:
        self._root.update_idletasks()
        width = self._root.winfo_width()
        height = self._root.winfo_height()
        x = (self._root.winfo_screenwidth() - width) // 2
        y = (self._root.winfo_screenheight() - height) // 2
        self._root.geometry(f"{width}x{height}+{x}+{y}")

    def _display_path(self, path: str) -> str:
        return short_path(path)

    def _start_resize(self, event) -> None:
        """拖拽区高度固定，不再进入拉伸状态。"""
        return

    def _do_resize(self, event) -> None:
        """拖拽区高度固定，保留空实现兼容旧事件绑定。"""
        return

    def _end_resize(self, event) -> None:
        return

    def _apply_drop_height(self) -> None:
        """折叠后保留一条淡灰横幅，展开时恢复完整拖拽区。"""
        height = 30 if self._drop_collapsed else self._drop_height
        self._right_shell.grid_rowconfigure(0, minsize=height)
        self._drop_zone.grid()
        self._drop_zone.configure(
            height=height,
            corner_radius=0,
            fg_color=ui_theme.c("BG"),
            border_width=0,
        )

    def _toggle_drop_zone(self, collapsed: bool) -> None:
        self._drop_collapsed = bool(collapsed)
        self._apply_drop_height()

    @staticmethod
    def _styled_option_menu(master, **kwargs) -> ctk.CTkOptionMenu:
        """统一下拉框为带 1px 灰边的中性样式。"""
        return ui_theme.BorderedOptionMenu(master, **kwargs)

    def _add_menu_button(self, master, label: str, spec_key: str):
        """顶栏内嵌菜单文字：与顶栏同底、无独立按钮外形。"""
        item = ctk.CTkLabel(
            master, text=f"{label} ▾", width=56, height=28,
            fg_color="transparent", corner_radius=0,
            text_color=ui_theme.c("TEXT"), font=ui_theme.font(12),
        )
        item.bind("<Button-1>", lambda _event: self._show_menu(spec_key))
        item.bind(
            "<Enter>",
            lambda _event: item.configure(text_color=ui_theme.c("BRAND")),
        )
        item.bind(
            "<Leave>",
            lambda _event: item.configure(text_color=ui_theme.c("TEXT")),
        )
        setattr(self, f"_{spec_key}_menu_button", item)
        self._build_menu(spec_key)
        return item

    def _build_menu(self, spec_key: str) -> tk.Menu:
        """通用菜单构建器：按声明式配置生成菜单，支持命令/勾选/子菜单。"""
        old = getattr(self, f"_{spec_key}_menu", None)
        if old is not None:
            try:
                old.destroy()
            except tk.TclError:
                pass
        menu = tk.Menu(self._root, tearoff=0)
        ui_theme.style_menu(menu, 12)
        for item in MENU_SPECS[spec_key]:
            if item.kind == "separator":
                menu.add_separator()
            elif item.kind == "command":
                menu.add_command(label=item.label, command=getattr(self, item.command))
            elif item.kind == "check":
                menu.add_checkbutton(
                    label=item.label,
                    variable=getattr(self, item.variable),
                    command=getattr(self, item.command),
                )
            elif item.kind == "workspace_cascade":
                self._add_workspace_cascade(menu)
        setattr(self, f"_{spec_key}_menu", menu)
        return menu

    def _add_workspace_cascade(self, menu: tk.Menu) -> None:
        """动态仓库列表作为子菜单注入，避免把配置写死在界面里。"""
        config = self._config_service.load()
        current_alias = self._config_service.current_workspace(config).alias
        submenu = tk.Menu(menu, tearoff=0)
        ui_theme.style_menu(submenu, 12)
        for item in config.workspaces:
            label = ("• " if item.alias == current_alias else "") + item.alias
            submenu.add_command(
                label=label,
                command=lambda alias=item.alias: self._switch_workspace(alias),
            )
        menu.add_cascade(label="切换仓库", menu=submenu)

    def _build_file_menu(self) -> None:
        self._build_menu("file")

    def _show_menu(self, spec_key: str) -> None:
        menu = getattr(self, f"_{spec_key}_menu", None)
        button = getattr(self, f"_{spec_key}_menu_button", None)
        if menu is None or button is None:
            return
        try:
            menu.tk_popup(
                button.winfo_rootx(),
                button.winfo_rooty() + button.winfo_height(),
            )
        finally:
            menu.grab_release()

    # ------------------------------------------------------------------
    # 自定义顶栏：拖动 / 最小化 / 最大化 / 关闭 / 右下角缩放
    # ------------------------------------------------------------------
    def _start_title_drag(self, event) -> None:
        if self._maximized:
            return
        self._title_drag = (
            event.x_root - self._root.winfo_rootx(),
            event.y_root - self._root.winfo_rooty(),
        )

    def _do_title_drag(self, event) -> None:
        offset = getattr(self, "_title_drag", None)
        if not offset:
            return
        self._root.geometry(f"+{event.x_root - offset[0]}+{event.y_root - offset[1]}")

    def _end_title_drag(self, event=None) -> None:
        self._title_drag = None

    def _toggle_maximize(self) -> None:
        if self._maximized:
            self._root.geometry(self._normal_geometry)
            self._maximized = False
            self._max_button.configure(text="□")
        else:
            self._normal_geometry = self._root.geometry()
            width = self._root.winfo_screenwidth()
            height = self._root.winfo_screenheight()
            self._root.geometry(f"{width}x{height}+0+0")
            self._maximized = True
            self._max_button.configure(text="❐")

    def _start_window_resize(self, event) -> None:
        self._window_resize = (
            event.x_root, event.y_root,
            self._root.winfo_width(), self._root.winfo_height(),
        )

    def _do_window_resize(self, event) -> None:
        state = getattr(self, "_window_resize", None)
        if not state or self._maximized:
            return
        width = max(940, state[2] + event.x_root - state[0])
        height = max(620, state[3] + event.y_root - state[1])
        self._root.geometry(f"{width}x{height}")

    def _end_window_resize(self, event=None) -> None:
        self._window_resize = None

    def _close_window(self) -> None:
        """关闭按钮与托盘行为一致：隐藏窗口而不是退出进程。"""
        self._root.withdraw()

    def _minimize_window(self) -> None:
        """无边框窗口不能 iconify，最小化只能隐藏到托盘。"""
        self._root.withdraw()

    def _bind_title_drag(self, widget) -> None:
        widget.bind("<Button-1>", self._start_title_drag, add="+")
        widget.bind("<B1-Motion>", self._do_title_drag, add="+")
        widget.bind("<ButtonRelease-1>", self._end_title_drag, add="+")
        # 双击顶栏空白处切换全屏；拖动/双击互不干扰。
        widget.bind("<Double-1>", lambda _e: self._toggle_maximize(), add="+")

    def _build_ui(self) -> None:
        root = self._root
        self._drop_height = 104
        self._drop_collapsed = False
        self._resizing = False
        # 分区之间只留窄灰缝，卡片内边距单独控制。
        pad = ui_theme.PAD
        inner = ui_theme.INNER_PAD
        # 自定义顶栏：比窗口底略深，图标 → Drop → 文件菜单 → 窗口控制。
        title_bar = ctk.CTkFrame(
            root, height=32, corner_radius=0,
            fg_color=ui_theme.c("TITLE_BAR"), border_width=0,
        )
        title_bar.pack(fill="x", side="top")
        title_bar.pack_propagate(False)
        # 顶栏下沿：1px 极浅灰细线。用原生 Frame 保证像素级精确（CTk 缩放会吞掉 1px）。
        divider = tk.Frame(
            root, height=1, bg=ui_theme.c("TOP_BORDER"),
            highlightthickness=0, bd=0,
        )
        divider.pack(fill="x", side="top")
        divider.pack_propagate(False)
        self._title_divider = divider

        config = self._config_service.load()
        self._auto_preview_var = ctk.BooleanVar(value=config.auto_preview)

        logo = None
        icon_file = RESOURCE_ROOT / "icon.ico"
        if icon_file.is_file():
            try:
                logo = ctk.CTkImage(
                    light_image=Image.open(icon_file),
                    dark_image=Image.open(icon_file),
                    size=(20, 20),
                )
            except Exception:
                logo = None
        self._logo_image = logo
        logo_label = ctk.CTkLabel(title_bar, text="", image=logo, fg_color="transparent")
        logo_label.pack(side="left", padx=(12, 6))
        title_label = ctk.CTkLabel(
            title_bar,
            text="Drop",
            font=ui_theme.font(14, "bold"),
            text_color=ui_theme.c("TEXT"),
        )
        title_label.pack(side="left")
        self._add_menu_button(title_bar, "文件", "file").pack(side="left", padx=(12, 0))

        controls = ctk.CTkFrame(title_bar, fg_color="transparent")
        controls.place(relx=1.0, rely=0.5, anchor="e", x=-6)

        def window_button(text, command):
            return ctk.CTkButton(
                controls, text=text, width=30, height=26, corner_radius=6,
                fg_color="transparent", hover_color=ui_theme.c("SURFACE_3"),
                text_color=ui_theme.c("TEXT"), border_width=0,
                font=ui_theme.font(13), command=command,
            )

        window_button("─", self._minimize_window).pack(side="left", padx=2)
        self._max_button = window_button("□", self._toggle_maximize)
        self._max_button.pack(side="left", padx=2)
        window_button("×", self._close_window).pack(side="left", padx=2)
        for widget in (title_bar, logo_label, title_label):
            self._bind_title_drag(widget)

        # 内容区只剩三块：左侧圆角浅灰侧边栏、右侧拖拽区、右侧搜索+文件列表。
        shell = ctk.CTkFrame(
            root, corner_radius=ui_theme.RADIUS,
            fg_color=ui_theme.c("BG"), border_width=0,
        )
        shell.pack(fill="both", expand=True, padx=pad, pady=(pad, pad))
        self._shell = shell
        shell.grid_rowconfigure(0, weight=1)
        shell.grid_columnconfigure(0, weight=1)

        main = ctk.CTkFrame(shell, fg_color="transparent")
        main.grid(row=0, column=0, sticky="nsew", padx=pad, pady=pad)
        main.grid_rowconfigure(0, weight=1)
        main.grid_columnconfigure(0, minsize=230)
        main.grid_columnconfigure(1, minsize=12)   # 左右两块之间的留白
        main.grid_columnconfigure(2, weight=1)

        self._archive_tree = ArchiveTree(
            main,
            category_provider=lambda: self._repository.categories(
                self._current_workspace_key()
            ),
            tag_provider=lambda: self._repository.tags(self._current_workspace_key()),
            on_select=self._select_nav,
            children_provider=self._library_service.list_dir,
            root_provider=lambda: self._config_service.load().archive_dir,
            private_dir_provider=self._private_dir_path,
            private_label_provider=lambda: self._config_service.load().private_dir,
            on_context=self._show_tree_context_menu,
            on_move=self._move_tree_item,
            dispatch=self._dispatch,
        )
        self._archive_tree.configure(
            corner_radius=ui_theme.RADIUS, fg_color=ui_theme.c("SURFACE_2"),
            border_width=0,
        )
        self._archive_tree.grid(row=0, column=0, sticky="nsew")

        right_shell = ctk.CTkFrame(main, fg_color="transparent")
        right_shell.grid(row=0, column=2, sticky="nsew")
        right_shell.grid_columnconfigure(0, weight=1)
        right_shell.grid_rowconfigure(0, minsize=self._drop_height, weight=0)
        right_shell.grid_rowconfigure(1, weight=1)
        self._right_shell = right_shell

        self._drop_zone = DropZone(
            right_shell,
            on_drop=self._handle_drop,
            enable_dnd=self._dnd_available,
            on_pick_files=None if self._dnd_available else self._pick_files,
            on_pick_dirs=None if self._dnd_available else self._pick_dirs,
            workspace_name_provider=lambda: self._config_service.current_workspace(
                self._config_service.load()
            ).alias,
            on_history=self._show_drag_history,
            on_toggle=self._toggle_drop_zone,
        )
        # 外层用与容器一致的 BG 方形底，圆角视觉完全交给 canvas 的圆角填充图，
        # 避免 CTkFrame 圆角外侧露出白色直角楔形。
        self._drop_zone.configure(
            height=self._drop_height,
            corner_radius=0,
            fg_color=ui_theme.c("BG"),
            border_width=0,
        )
        self._drop_zone.grid_propagate(False)
        self._drop_zone.grid(row=0, column=0, sticky="nsew")
        self._apply_drop_height()

        right = ctk.CTkFrame(
            right_shell, corner_radius=ui_theme.RADIUS,
            fg_color=ui_theme.c("SURFACE"),
            border_width=1, border_color=ui_theme.c("BORDER"),
        )
        right.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        right.grid_rowconfigure(3, weight=1)
        right.grid_columnconfigure(0, weight=1)

        # 与设置页一致：不画分隔线，靠留白和底色区分搜索/列表/状态区。
        search_frame = ctk.CTkFrame(right, fg_color="transparent")
        search_frame.grid(row=0, column=0, sticky="ew", padx=12, pady=12)
        search_frame.grid_columnconfigure(0, weight=1)
        self._search_frame = search_frame
        # 不用 textvariable：CTkEntry 只有在没有绑定变量时才会激活占位提示，
        # 否则输入框永远空白。取值统一走 self._search_entry.get()。
        self._search_entry = ui_theme.SolidEntry(
            search_frame,
            placeholder_text="搜索文件名或内容...",
            placeholder_text_color=ui_theme.c("MUTED_LIGHT"),
            corner_radius=8,
            fg_color=ui_theme.c("SURFACE"),
            border_width=1,
            border_color=ui_theme.c("BORDER"),
            height=36,
            font=ctk.CTkFont(size=13),
        )
        self._search_entry.grid(row=0, column=0, sticky="ew")
        self._search_entry.bind(
            "<KeyRelease>", lambda event: self._schedule_refresh()
        )
        # 搜索栏只保留搜索框、内容范围与列表/卡片切换。
        self._search_scope = ctk.StringVar(value="搜索全部内容")
        self._styled_option_menu(
            search_frame,
            variable=self._search_scope,
            values=["搜索全部内容", "仅搜索文件名"],
            width=150, height=36,
            fg_color=ui_theme.c("SURFACE"),
            border_width=1,
            border_color=ui_theme.c("BORDER"),
            command=lambda value: self._refresh(True),
        ).grid(row=0, column=1, padx=(8, 0))
        view_box = ctk.CTkFrame(
            search_frame, corner_radius=8, height=36,
            fg_color=ui_theme.c("SURFACE"), border_width=1,
            border_color=ui_theme.c("BORDER"),
        )
        view_box.grid(row=0, column=2, padx=(8, 0))
        view_box.grid_propagate(False)
        self._view_var = ctk.StringVar(value="列表")
        self._view_selector = ctk.CTkSegmentedButton(
            view_box,
            values=["列表", "卡片"],
            variable=self._view_var,
            command=self._switch_view,
            border_width=0,
            fg_color=ui_theme.c("SURFACE"),
            selected_color=ui_theme.c("SELECTED"),
            selected_hover_color=ui_theme.c("SELECTED"),
            unselected_color=ui_theme.c("SURFACE"),
            unselected_hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT"),
            corner_radius=6,
            height=32,
        )
        self._view_selector.pack(padx=1, pady=1, fill="y")
        self._apply_drop_height()

        breadcrumb = ctk.CTkFrame(right, fg_color="transparent", height=26)
        self._breadcrumb_frame = breadcrumb
        breadcrumb.grid(row=2, column=0, sticky="ew", padx=inner, pady=(0, 4))
        breadcrumb.grid_columnconfigure(1, weight=1)
        self._back_button = ctk.CTkButton(
            breadcrumb, text="← 上级", width=64, height=22,
            fg_color=SURFACE_HOVER, hover_color=BORDER, text_color=TEXT,
            command=self._go_up,
        )
        self._back_button.grid(row=0, column=0, padx=(0, 6))
        self._breadcrumb_label = ctk.CTkLabel(
            breadcrumb, text="", anchor="w", font=ctk.CTkFont(size=11),
            text_color=MUTED,
        )
        self._breadcrumb_label.grid(row=0, column=1, sticky="ew")

        self._result_list = SearchList(
            right,
            on_open=self._open_file,
            on_context_menu=self._show_context_menu,
            on_load_more=self._load_more,
            on_quick_delete=self._delete,
            on_sort=self._apply_sort,
            on_select=self._show_preview,
            path_display=self._display_path,
            on_expand=self._expand_dir,
            on_type_filter=self._apply_type_filter,
            type_options_provider=self._type_options_async,
            type_options_async=True,
        )
        self._result_list.grid(row=3, column=0, sticky="nsew", padx=inner)

        status_frame = ctk.CTkFrame(right, fg_color="transparent")
        status_frame.grid(row=5, column=0, sticky="ew", padx=inner, pady=(4, 8))
        status_frame.grid_columnconfigure(2, weight=1)
        self._stats_var = ctk.StringVar(value="当前共 0 个文件")
        ctk.CTkLabel(
            status_frame,
            textvariable=self._stats_var,
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=MUTED,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            status_frame, text="，", anchor="w",
            font=ctk.CTkFont(size=12), text_color=MUTED,
        ).grid(row=0, column=1, sticky="w")
        self._status_var = ctk.StringVar(value="就绪")
        ctk.CTkLabel(
            status_frame,
            textvariable=self._status_var,
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=MUTED,
        ).grid(row=0, column=2, sticky="w")
        actions = ctk.CTkFrame(status_frame, fg_color="transparent")
        actions.grid(row=0, column=3, sticky="e")
        self._archive_actions = actions
        ctk.CTkButton(
            actions, text="明细", width=52, height=22,
            fg_color="transparent", border_width=0,
            text_color=ui_theme.c("TEXT"),
            hover_color=ui_theme.c("SURFACE_3"),
            command=self._show_progress_details,
        ).pack(side="left", padx=(0, 6))
        self._cancel_button = ctk.CTkButton(
            actions, text="中止", width=52, height=22, state="disabled",
            fg_color="transparent", border_width=0,
            text_color=ui_theme.c("TEXT"),
            hover_color=ui_theme.c("SURFACE_3"),
            command=self._cancel_archive,
        )
        self._cancel_button.pack(side="left")
        self._perf_var = ctk.StringVar(value="流畅")
        self._perf_full = ""
        self._perf_health = "流畅"
        self._perf_hover = False
        self._perf_label = ctk.CTkLabel(
            status_frame,
            textvariable=self._perf_var,
            anchor="e",
            font=ctk.CTkFont(size=10),
            text_color=MUTED,
        )
        self._perf_label.grid(row=0, column=4, sticky="e", padx=(12, 0))
        self._perf_label.bind("<Enter>", lambda _e: self._on_perf_hover(True))
        self._perf_label.bind("<Leave>", lambda _e: self._on_perf_hover(False))
        self._archive_progress = ttk.Progressbar(
            status_frame, orient="horizontal", mode="determinate", maximum=100
        )
        self._archive_progress.grid(
            row=1, column=0, columnspan=5, sticky="ew", pady=(5, 0)
        )
        self._archive_actions.grid_remove()
        self._archive_progress.grid_remove()

        self._root.bind("<Button-1>", self._hide_preview_on_blank, add="+")
        # 预览窗弹出后会抢走键盘焦点，主窗口与预览窗都要接住 ↑↓ 切换文件。
        for sequence in ("<Up>", "<Down>"):
            self._root.bind(sequence, self._on_list_nav_key, add="+")
        # 文件列表的常规快捷键；输入框/文本域保留原生 Ctrl+A/C/X/V 行为。
        for sequence in (
            "<Control-a>", "<Control-c>", "<Control-x>", "<Control-v>",
            "<Delete>", "<Return>",
        ):
            self._root.bind(sequence, self._on_file_shortcut, add="+")
        # 无原生标题栏时补一个右下角缩放手柄，保持窗口可自由调整大小。
        grip = ctk.CTkFrame(
            root, width=12, height=12, fg_color="transparent", cursor="size_nw_se"
        )
        grip.place(relx=1.0, rely=1.0, anchor="se")
        grip.bind("<Button-1>", self._start_window_resize)
        grip.bind("<B1-Motion>", self._do_window_resize)
        grip.bind("<ButtonRelease-1>", self._end_window_resize)

        self._update_workspace_labels()

    def _widget_in_results(self, widget) -> bool:
        while widget is not None:
            if widget is self._result_list:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _on_file_shortcut(self, event) -> str | None:
        cls = event.widget.winfo_class()
        if cls in ("Entry", "TEntry", "Text", "TCombobox", "Spinbox", "TSpinbox"):
            return None
        if not self._widget_in_results(event.widget):
            return None
        key = event.keysym.lower()
        ctrl = bool(event.state & 0x0004)
        if ctrl and key == "a":
            self._result_list.select_all()
            self._result_list.focus_list()
            return "break"
        if ctrl and key in ("c", "x"):
            records = self._result_list.selected_records()
            if not records:
                return "break"
            paths = [record.new_path for record in records if record.new_path]
            if not paths:
                return "break"
            if key == "c":
                self._clipboard.copy(paths)
                try:
                    self._file_service.copy_files(paths)
                    suffix = "，也可粘贴到其他程序"
                except (OSError, ValueError):
                    suffix = ""
                self._status_var.set(f"已复制 {len(paths)} 项到剪贴板{suffix}")
            else:
                self._clipboard.cut(paths)
                self._status_var.set(f"已剪切 {len(paths)} 项，请到目标目录粘贴")
            return "break"
        if ctrl and key == "v":
            target = self._paste_target_dir()
            self._paste_into(target)
            return "break"
        if key == "delete" and not ctrl:
            self._delete_selected()
            return "break"
        if key == "return" and not ctrl:
            records = self._result_list.selected_records()
            if records:
                self._open_file(records[0].new_path)
                return "break"
        return None

    def _paste_target_dir(self) -> str:
        """列表模式下 Ctrl+V 的落点：当前浏览目录，否则工作区根目录。"""
        if self._browse_mode and self._selected_dir:
            return self._selected_dir
        return self._config_service.load().archive_dir

    def _on_list_nav_key(self, event, from_preview: bool = False) -> str | None:
        cls = event.widget.winfo_class()
        # 左侧目录树、预览表格保留原生方向键；结果列表由自身绑定处理。
        if cls == "Treeview":
            return None
        # 搜索框等输入控件不劫持方向键。
        if not from_preview and cls in (
            "Entry", "TEntry", "Text", "TCombobox", "Spinbox", "TSpinbox",
        ):
            return None
        delta = -1 if event.keysym == "Up" else 1
        if self._result_list.move_selection(delta):
            return "break"
        return None

    def _hide_preview_on_blank(self, event) -> None:
        # 图钉固定后，点击主窗口空白不再收起预览；点 X 或再点图钉才关闭。
        if self._match_window is not None and self._match_window.pinned:
            return
        widget = event.widget
        protected = (self._result_list, self._archive_tree, self._drop_zone)
        while widget is not None:
            if any(widget is item for item in protected):
                return
            widget = getattr(widget, "master", None)
        self._show_preview(None)

    def _apply_theme_overrides(self) -> None:
        try:
            self._view_selector.configure(
                fg_color=ui_theme.c("SURFACE"),
                selected_color=ui_theme.c("SELECTED"),
                selected_hover_color=ui_theme.c("SELECTED"),
                unselected_color=ui_theme.c("SURFACE"),
                unselected_hover_color=ui_theme.c("SURFACE_3"),
                text_color=ui_theme.c("TEXT"),
            )
        except (tk.TclError, AttributeError):
            pass
        try:
            # 占位提示颜色不随主题自动重绘，换肤时手动同步一次。
            self._search_entry.configure(
                placeholder_text_color=ui_theme.c("MUTED_LIGHT"),
                fg_color=ui_theme.c("SURFACE"),
                border_color=ui_theme.c("BORDER"),
            )
        except (tk.TclError, AttributeError):
            pass
    def _current_workspace_key(self) -> str:
        config = self._config_service.load()
        return workspace_key(config.current_workspace_path or config.archive_dir)

    def _search_workspace_key(self) -> str:
        """把选中的工作区别名解析为数据库隔离键。"""
        scope = self._workspace_search_var.get()
        config = self._config_service.load()
        for item in config.workspaces:
            if item.alias == scope:
                return workspace_key(item.path)
        return self._current_workspace_key()

    def _update_workspace_labels(self) -> None:
        """以最新配置刷新「文件」菜单与拖拽区提示。"""
        config = self._config_service.load()
        workspace = self._config_service.current_workspace(config)
        self._workspace_search_var = ctk.StringVar(value=workspace.alias)
        self._build_file_menu()
        try:
            self._drop_zone.refresh_workspace_hint()
        except (AttributeError, tk.TclError):
            pass

    def _switch_workspace(self, alias: str) -> None:
        config = self._config_service.load()
        target = next((item.path for item in config.workspaces if item.alias == alias), "")
        if not target:
            return
        self._result_list.set_records([], total=0, has_more=False)
        self._selected_dir = ""
        self._selected_category = ""
        self._selected_tag = ""
        self._selected_private = False
        self._selected_types.clear()
        self._result_list.set_active_types(self._selected_types)
        self._show_preview(None)
        updated = self._config_service.set_current_workspace(config, target)
        self._config_service.save(updated)
        if self.on_workspace_changed:
            self.on_workspace_changed(updated)
        self._update_workspace_labels()
        self._archive_tree.reload()
        self._archive_tree.reset_to_all()
        self._refresh(True, announce=True)

    def _private_dir_path(self) -> str:
        config = self._config_service.load()
        return str(Path(config.archive_dir) / physical_private_dir(config))

    def _select_nav(self, selection: NavSelection) -> None:
        self._pending_nav_preview = ""
        self._show_preview(None)
        if selection.kind == "category":
            self._selected_category = selection.value
            self._selected_dir = ""
            self._selected_tag = ""
            self._selected_private = False
            self._browse_mode = False
        elif selection.kind == "tag":
            self._selected_tag = selection.value
            self._selected_category = ""
            self._selected_dir = ""
            self._selected_private = False
            self._browse_mode = False
        elif selection.kind == "folder":
            self._selected_dir = selection.value
            self._selected_category = ""
            self._selected_tag = ""
            self._selected_private = False
            self._browse_mode = True
        elif selection.kind == "file":
            # 目录树中选中文件：定位到所在目录并直接预览文件。
            self._selected_dir = str(Path(selection.value).parent)
            self._selected_category = ""
            self._selected_tag = ""
            self._selected_private = False
            self._browse_mode = True
            self._pending_nav_preview = selection.value
        elif selection.kind == "private":
            self._selected_dir = selection.value or self._private_dir_path()
            self._selected_category = ""
            self._selected_tag = ""
            self._selected_private = True
            self._browse_mode = True
        else:
            self._selected_category = ""
            self._selected_dir = ""
            self._selected_tag = ""
            self._selected_private = False
            self._browse_mode = False
        self._refresh()
        pending = getattr(self, "_pending_nav_preview", "")
        if pending:
            self._pending_nav_preview = ""
            self._preview_path(pending)

    def _switch_view(self, value: str) -> None:
        self._result_list.set_view("card" if "卡片" in value else "list")
        self._refresh()

    def _pick_files(self) -> None:
        paths = filedialog.askopenfilenames(parent=self._root, title="选择要归档的文件")
        if paths:
            self._handle_drop(list(paths))

    def _pick_dirs(self) -> None:
        path = filedialog.askdirectory(parent=self._root, title="选择要归档的文件夹")
        if path:
            self._handle_drop([path])

    # ------------------------------------------------------------------
    # 桌面整理
    # ------------------------------------------------------------------
    @staticmethod
    def _desktop_dir() -> Path | None:
        """桌面路径：优先标准 Desktop，其次 OneDrive 重定向的 Desktop。"""
        for candidate in (
            Path.home() / "Desktop",
            Path.home() / "OneDrive" / "Desktop",
        ):
            try:
                if candidate.is_dir():
                    return candidate
            except OSError:
                continue
        return None

    def _open_desktop_tidy(self) -> None:
        """扫描桌面上的单文件，按类型给出归集计划，确认后再移动。"""
        desktop = self._desktop_dir()
        if desktop is None:
            messagebox.showinfo("桌面整理", "未找到桌面目录，无法整理。", parent=self._root)
            return
        config = self._config_service.load()
        root = Path(config.archive_dir).expanduser()
        rules = {
            str(ext).lower(): str(value)
            for ext, value in config.classify_rules.items()
        }
        private_dir = safe_folder_name(physical_private_dir(config))
        # 快捷方式、可执行文件与常见临时/中间文件都不整理
        ignored = {
            ".lnk", ".url", ".exe", ".tmp", ".temp",
            ".crdownload", ".part",
        }
        plan: list[tuple[Path, Path]] = []
        try:
            entries = list(desktop.iterdir())
        except OSError as exc:
            self._show_error("桌面整理失败", describe_error(exc))
            return
        for path in entries:
            try:
                # 文件夹、快捷方式、Office ~$ 锁文件/临时文件以及未配置分类的类型都不处理
                if path.is_symlink() or not path.is_file():
                    continue
                if path.name.startswith("~") or path.name.startswith(".~"):
                    continue
                ext = path.suffix.lower()
                if ext in ignored or ext not in rules:
                    continue
                category = rules[ext]
                if category not in CATEGORY_INFO or category in ("All", "Projects"):
                    category = "Others"
                folder_name = safe_folder_name(
                    config.category_dirs.get(category) or category_dir_name(category)
                )
                if folder_name == private_dir:
                    folder_name = category_dir_name(category)
                plan.append((path, root / folder_name))
            except OSError:
                continue
        if not plan:
            messagebox.showinfo(
                "桌面整理",
                "桌面上没有符合分类规则的文件（文件夹、快捷方式、可执行文件和临时文件已忽略）。",
                parent=self._root,
            )
            return
        self._show_desktop_tidy_dialog(plan)

    def _show_desktop_tidy_dialog(self, plan: list[tuple[Path, Path]]) -> None:
        """列出待整理文件名与目标目录，等待用户确认。"""
        # 必须用 CTkToplevel：普通 tk.Toplevel 无法正确承载 CTkButton，
        # 会出现底部按钮不可见的问题。
        dialog = ctk.CTkToplevel(self._root)
        apply_window_icon(dialog)
        dialog.title("桌面整理")
        dialog.transient(self._root)
        dialog.resizable(True, True)
        dialog.configure(fg_color=ui_theme.c("BG"))
        dialog.grab_set()
        ui_theme.refresh_ttk_styles(dialog)

        header = ctk.CTkFrame(dialog, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=(14, 8))
        ctk.CTkLabel(
            header,
            text=f"以下 {len(plan)} 个文件将按类型移动到归集目录（文件夹、快捷方式、可执行文件和临时文件已忽略）：",
            font=ctk.CTkFont(size=12), text_color=ui_theme.c("TEXT"), anchor="w",
        ).pack(anchor="w")

        body = ctk.CTkFrame(
            dialog, corner_radius=10, fg_color=ui_theme.c("SURFACE"),
            border_width=0,
        )
        body.pack(fill="both", expand=True, padx=14)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)
        tree = ttk.Treeview(
            body, columns=("name", "target"), show="headings",
            selectmode="none", height=16,
        )
        tree.heading("name", text="文件名", anchor="w")
        tree.heading("target", text="即将整理到", anchor="w")
        tree.column("name", width=260, anchor="w", stretch=False)
        tree.column("target", width=450, anchor="w", stretch=True)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scrollbar.grid(row=0, column=1, sticky="ns", pady=8)
        for source, target_dir in plan:
            tree.insert("", "end", values=(source.name, str(target_dir)))

        actions = ctk.CTkFrame(dialog, fg_color="transparent")
        actions.pack(fill="x", padx=14, pady=(10, 14))
        ui_theme.SolidButton(
            actions, text="确认整理", width=120, height=34,
            command=lambda: self._confirm_desktop_tidy(dialog, plan),
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
        ).pack(side="right")
        ui_theme.SolidButton(
            actions, text="取消", width=90, height=34, command=dialog.destroy,
            fg_color=ui_theme.c("SURFACE_2"), hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT"), corner_radius=8,
        ).pack(side="right", padx=(0, 8))
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)

        # 弹窗居中覆盖在主窗口上方，不固定在屏幕左上角。
        dialog.update_idletasks()
        width, height = dialog.winfo_width(), dialog.winfo_height()
        x = self._root.winfo_rootx() + max(
            0, (self._root.winfo_width() - width) // 2
        )
        y = self._root.winfo_rooty() + max(
            0, (self._root.winfo_height() - height) // 2
        )
        x = min(max(0, x), max(0, self._root.winfo_screenwidth() - width))
        y = min(max(0, y), max(0, self._root.winfo_screenheight() - height))
        dialog.geometry(f"+{x}+{y}")

    def _confirm_desktop_tidy(self, dialog, plan: list[tuple[Path, Path]]) -> None:
        try:
            dialog.grab_release()
        except tk.TclError:
            pass
        dialog.destroy()
        self._status_var.set(f"正在整理桌面文件…（0/{len(plan)}）")
        threading.Thread(
            target=self._tidy_desktop_worker, args=(plan,), daemon=True
        ).start()

    def _tidy_desktop_worker(self, plan: list[tuple[Path, Path]]) -> None:
        """后台移动文件并补索引，避免大量文件时卡住界面。"""
        moved: list[tuple[Path, Path]] = []
        failures: list[str] = []
        for source, target_dir in plan:
            try:
                if not source.is_file():
                    continue
                target_dir.mkdir(parents=True, exist_ok=True)
                # 同名文件改名保留，绝不覆盖目标目录里已有的内容
                target = unique_path(target_dir / source.name, is_dir=False)
                shutil.move(str(source), str(target))
                moved.append((source, target))
            except Exception as exc:
                failures.append(f"{source.name}：{describe_error(exc)}")
        for target_dir in {target.parent for _, target in moved}:
            try:
                self._library_service.index_dir(
                    str(target_dir), self._current_workspace_key()
                )
            except Exception:
                continue
        self._dispatch(self._tidy_desktop_done, (moved, failures))

    def _tidy_desktop_done(
        self, moved: list[tuple[Path, Path]], failures: list[str]
    ) -> None:
        self._archive_tree.reload()
        self._refresh()
        message = f"桌面整理完成：移动 {len(moved)} 个文件"
        if failures:
            message += f"；失败 {len(failures)} 项"
        self._status_var.set(message)
        if failures:
            messagebox.showwarning(
                "桌面整理部分失败", "\n".join(failures[:10]), parent=self._root
            )
        else:
            messagebox.showinfo("桌面整理完成", message, parent=self._root)

    def _handle_drop(self, paths: list[str]) -> None:
        if self._archiving:
            self._status_var.set("已有归档任务正在进行，请稍候…")
            return
        if not paths:
            return
        config = self._config_service.load()
        private_dir = Path(config.archive_dir) / safe_folder_name(
            physical_private_dir(config)
        )
        merging = []
        for value in paths:
            candidate = Path(value)
            try:
                if candidate.is_dir() and (private_dir / candidate.name).is_dir():
                    merging.append(candidate.name)
            except OSError:
                continue
        if merging:
            preview = "、".join(merging[:3])
            if not messagebox.askyesno(
                "目录已存在",
                f"私有目录中已存在：{preview}\n\n"
                "将合并处理：同名且内容相同（MD5）的文件只保留一份，"
                "内容不同的文件改名保留，不会覆盖。\n\n是否继续？",
                parent=self._root,
            ):
                return
        self._archiving = True
        self._archive_cancel_event = threading.Event()
        # 批次号由界面统一生成，服务层与异常收尾写同一批历史明细。
        self._archive_batch_id = (
            datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]
        )
        self._archive_paths = list(paths)
        self._progress_events = ["准备归档…"]
        self._stop_archive_progress()
        self._archive_progress["value"] = 0
        self._archive_progress.grid()
        self._archive_actions.grid()
        self._drop_zone.set_busy(True, 0)
        self._cancel_button.configure(state="normal")
        self._status_var.set("正在移动… 0%")
        threading.Thread(
            target=self._archive_worker,
            args=(paths, self._archive_cancel_event),
            daemon=True,
        ).start()
        self._last_progress_at = time.monotonic()
        self._arm_archive_watchdog()

    def _archive_worker(self, paths: list[str], cancel_event: threading.Event) -> None:
        def report_progress(done: int, total: int, detail: str) -> None:
            indeterminate = total <= 0
            if indeterminate:
                # 目录内部文件数未知，用动作文本说明正在做什么，不伪造百分比。
                percent = 0
                message = detail or "正在归档…"
                event = detail or "正在归档…"
            else:
                percent = int(done * 100 / total) if total else 0
                message = f"正在移动… {done}/{total}（{percent}%）"
                event = f"[{percent}%] {detail}" if detail else f"[{percent}%] 处理中"
            self._dispatch(
                lambda p=percent, m=message, d=event, i=indeterminate:
                    self._apply_archive_progress(p, m, d, i),
            )

        try:
            report = self._archive_service.archive(
                paths, progress=report_progress, cancel_event=cancel_event,
                batch_id=self._archive_batch_id,
            )
        except Exception as exc:  # 后台线程不允许异常直接冒出
            text = describe_error(exc)
            self._dispatch(lambda error=text: self._archive_failed(error))
            return
        # 移动/合并本身完成后立刻回到界面；内部索引另起后台线程，不拖慢拖入。
        self._dispatch(lambda: self._archive_done(report))

    def _apply_archive_progress(
        self, value: int, message: str, detail: str, indeterminate: bool = False
    ) -> None:
        self._last_progress_at = time.monotonic()
        self._status_var.set(message)
        if indeterminate:
            if not self._archive_progress_indeterminate:
                self._archive_progress.stop()
                self._archive_progress.configure(mode="indeterminate")
                self._archive_progress_indeterminate = True
            self._archive_progress.start(12)
            self._drop_zone.set_status(message)
        else:
            if self._archive_progress_indeterminate:
                self._archive_progress.stop()
                self._archive_progress.configure(mode="determinate")
                self._archive_progress_indeterminate = False
            self._archive_progress["value"] = value
            self._drop_zone.set_progress(value)
        self._progress_events.append(detail)
        if len(self._progress_events) > 2000:
            del self._progress_events[:len(self._progress_events) - 2000]

    def _stop_archive_progress(self) -> None:
        if self._archive_progress_indeterminate:
            self._archive_progress.stop()
            self._archive_progress.configure(mode="determinate")
            self._archive_progress_indeterminate = False

    def _arm_archive_watchdog(self) -> None:
        self._disarm_archive_watchdog()
        if not self._archiving:
            return
        self._watchdog_job = self._root.after(1000, self._check_archive_watchdog)

    def _disarm_archive_watchdog(self) -> None:
        if self._watchdog_job is not None:
            try:
                self._root.after_cancel(self._watchdog_job)
            except (tk.TclError, ValueError):
                pass
            self._watchdog_job = None

    def _check_archive_watchdog(self) -> None:
        self._watchdog_job = None
        if not self._archiving or self._archive_cancel_event is None:
            return
        elapsed = time.monotonic() - self._last_progress_at
        if elapsed < 30:
            if elapsed >= 10:
                self._status_var.set(
                    f"{int(elapsed)} 秒没有新的进度事件，仍在处理；可点中止"
                )
            self._arm_archive_watchdog()
            return
        self._archive_cancel_event.set()
        self._cancel_button.configure(state="disabled")
        self._status_var.set("长时间没有新的进度事件，已请求中止；正在等待安全收尾")
        self._progress_events.append("看门狗：长时间没有新的进度事件，已请求中止")

    def _cancel_archive(self) -> None:
        if not self._archiving or self._archive_cancel_event is None:
            return
        self._archive_cancel_event.set()
        self._cancel_button.configure(state="disabled")
        self._status_var.set("正在安全中止… 未处理文件将保持原位")
        self._progress_events.append("用户选择中止：等待当前文件完成后停止")

    def _show_progress_details(self) -> None:
        if self._progress_dialog is not None and self._progress_dialog.winfo_exists():
            self._progress_dialog.lift()
            self._progress_dialog.focus_force()
            return
        self._progress_dialog = ProgressDetailDialog(
            self._root, lambda: list(self._progress_events)
        )

    def _show_drag_history(self) -> None:
        if self._history_dialog is not None and self._history_dialog.winfo_exists():
            self._history_dialog.lift()
            self._history_dialog.focus_force()
            return
        self._history_dialog = DragHistoryDialog(self._root, self._repository)

    def _archive_failed(self, error: str) -> None:
        self._archiving = False
        self._disarm_archive_watchdog()
        self._archive_cancel_event = None
        self._cancel_button.configure(state="disabled")
        self._stop_archive_progress()
        self._archive_progress["value"] = 0
        self._archive_actions.grid_remove()
        self._archive_progress.grid_remove()
        self._drop_zone.set_busy(False)
        self._progress_events.append(f"结果：归档失败：{error}")
        if len(self._progress_events) > 2000:
            del self._progress_events[:len(self._progress_events) - 2000]
        self._persist_archive_failure(error)
        self._status_var.set(f"归档失败：{error}（明细已写入拖拽历史）")
        messagebox.showerror(
            "归档失败",
            f"{error}\n\n本次明细已写入拖拽历史，可右键拖拽区查看。",
            parent=self._root,
        )

    def _persist_archive_failure(self, error: str) -> None:
        """异常收尾：同一批次写明细；服务层未落历史时补失败记录。"""
        batch_id = self._archive_batch_id
        if not batch_id:
            return
        suffix = f"结果：归档异常终止：{error}"
        try:
            saved = [
                text
                for _step, text in self._repository.drag_details(batch_id, limit=5000)
            ]
        except Exception:
            saved = []
        # 服务层若已写入部分明细，保留它们再补异常结果，不能覆盖已完成的过程。
        details = (saved or list(self._progress_events)) + [suffix]
        created_at = datetime.now().isoformat(timespec="seconds")
        try:
            self._repository.insert_drag_details(batch_id, details, created_at)
        except Exception:
            pass
        try:
            if self._repository.has_drag_history(batch_id):
                return
        except Exception:
            return
        config = self._config_service.load()
        workspace = config.current_workspace_path or config.archive_dir
        records = [
            DragRecord(
                batch_id=batch_id,
                filename=Path(raw).name or raw,
                original_path=raw,
                status="失败",
                note=error,
                created_at=created_at,
                workspace=workspace,
            )
            for raw in self._archive_paths
        ]
        try:
            self._repository.insert_drag_history(records)
        except Exception:
            pass

    def _index_archived_dirs_async(self, report: ArchiveReport) -> None:
        """目录内部索引后台补，不阻塞拖入结果展示。"""
        paths = [
            item.new_path for item in report.archived
            if item.is_dir and item.new_path and Path(item.new_path).is_dir()
        ]
        if not paths:
            return

        def work() -> None:
            for path in paths:
                try:
                    self._library_service.index_tree(path)
                except Exception:
                    continue
            try:
                self._dispatch(self._refresh)
            except tk.TclError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _archive_done(self, report: ArchiveReport) -> None:
        self._disarm_archive_watchdog()
        self._stop_archive_progress()
        self._archive_progress["value"] = 100
        self._drop_zone.set_progress(100)
        self._archiving = False
        self._archive_cancel_event = None
        self._cancel_button.configure(state="disabled")
        self._archive_actions.grid_remove()
        self._archive_progress.grid_remove()
        self._drop_zone.set_busy(False)
        # 拖拽归档后立即重建导航并同步列表显示，不等下次事件循环
        self._archive_tree.reload()
        self._archive_tree.update_idletasks()
        self._refresh(announce=True)
        self._root.update_idletasks()
        self._index_archived_dirs_async(report)
        indexed = 0
        if self._content_indexer is not None:
            indexed = self._content_indexer.submit(report.archived)
        message = f"归档完成：{len(report.archived)} 项"
        if report.cancelled:
            message = (
                f"已中止：已完成 {len(report.archived)} 项，"
                f"未处理 {len(report.cancelled_names)} 项已保留在原位置"
            )
        if indexed:
            message += f"；后台提取内容 {indexed} 个"
        if report.deduped:
            message += f"；去重 {report.deduped} 个"
        if report.renamed:
            message += f"；改名保留 {report.renamed} 个"
        if report.skipped_projects:
            message += f"；跳过项目文件夹 {len(report.skipped_projects)} 个"
        if report.skipped_folders:
            message += f"；混合拖入已忽略文件夹 {len(report.skipped_folders)} 个"
        if report.ignored:
            message += f"；跳过快捷方式 {len(report.ignored)} 个"
        if report.failures:
            message += f"；失败 {len(report.failures)} 项：{report.failures[0]}"
        self._progress_events.append(f"结果：{message}")
        if report.failures:
            self._progress_events.append(
                "失败原因：" + "；".join(report.failures[:5])
            )
        if len(self._progress_events) > 2000:
            del self._progress_events[:len(self._progress_events) - 2000]
        self._status_var.set(message)
        pending = bool(report.pending_delete) and not report.cancelled
        # 顺序固定：先展示归集结果，用户在结果窗口里点确认后才删除源文件
        confirmed = self._show_archive_result(report)
        if confirmed and pending:
            self._status_var.set("正在删除已确认存在于仓库的源文件…")
            threading.Thread(
                target=self._confirm_archive_delete, args=(report,), daemon=True
            ).start()
            return
        if pending:
            report.source_kept = True
            report.notes.append("已按你的选择保留源文件")
            self._status_var.set(f"{message}；源文件已保留")

    def _confirm_archive_delete(self, report: ArchiveReport) -> None:
        try:
            self._archive_service.confirm_delete(report)
        except Exception as exc:
            text = describe_error(exc)
            self._dispatch(lambda: self._show_error("删除源文件失败", text))
        self._dispatch(lambda: self._after_archive_delete(report))

    def _after_archive_delete(self, report: ArchiveReport) -> None:
        removed = sum(1 for item in report.archived if item.is_dir and item.source_removed)
        message = f"源文件已清理 {report.cleaned} 个"
        if removed:
            message += f"；源文件夹已删除 {removed} 个"
        if report.pending_delete:
            message += f"；仍有 {len(report.pending_delete)} 个未删除"
        if report.failures:
            message += f"；失败 {len(report.failures)} 项：{report.failures[0]}"
            self._progress_events.append(
                "删除阶段失败原因：" + "；".join(report.failures[:5])
            )
        self._progress_events.append(f"结果：{message}")
        self._status_var.set(message)
        self._show_archive_result(report)

    def _show_archive_result(self, report: ArchiveReport) -> bool:
        if (
            report.problems
            or report.deduped_files
            or report.renamed
            or report.cleaned
            or report.pending_delete
        ):
            return ArchiveResultDialog.show_archive(
                self._root, report, allow_delete=not report.cancelled
            )
        return False

    def _sync(self) -> None:
        if self._syncing:
            self._status_var.set("已有同步任务正在进行，请稍候…")
            return
        self._syncing = True
        self._status_var.set("正在同步… 扫描归档目录")
        threading.Thread(target=self._sync_worker, daemon=True).start()

    def _sync_worker(self) -> None:
        def report_progress(done: int, total: int, label: str) -> None:
            text = (
                f"正在同步… {done}/{total} · {label}"
                if total
                else f"正在同步… 已扫描 {done} 个文件 · {label}"
            )
            self._root.after(
                0,
                lambda value=text: self._status_var.set(value),
            )

        try:
            result = self._library_service.sync(progress=report_progress)
        except Exception as exc:
            self._dispatch(lambda error=str(exc): self._sync_failed(error))
            return
        self._dispatch(lambda: self._sync_done(result))

    def _sync_failed(self, error: str) -> None:
        self._syncing = False
        self._status_var.set("同步失败")
        messagebox.showerror("同步失败", error, parent=self._root)

    def _sync_done(self, result: SyncResult) -> None:
        self._syncing = False
        self._archive_tree.reload()
        self._refresh()
        self._status_var.set(
            f"同步完成：新增 {result.added} 个，更新 {result.updated} 个，"
            f"移除 {result.removed} 条失效记录"
        )
        if self._content_indexer is not None:
            indexer = self._content_indexer

            def backfill() -> None:
                time.sleep(1.0)
                while True:
                    added = indexer.submit_pending(40)
                    if not added:
                        break
                    indexer.wait_idle()
                    time.sleep(0.5)  # 让出 CPU，保证交互顺畅

            threading.Thread(
                target=backfill, name="content-backfill-sync", daemon=True
            ).start()

    def _workspace_config(self, path: str) -> AppConfig:
        """为目标工作区生成独立配置快照，不改动全局当前工作区。"""
        return self._config_service.set_current_workspace(
            self._config_service.load(), path
        )

    def _start_init_workspace(self, path: str) -> None:
        self._start_init(self._workspace_config(path))

    def _restore_init_workspace(self, path: str) -> None:
        self._restore_init(self._workspace_config(path))

    def _start_init(self, config: AppConfig | None = None) -> None:
        """初始化整理：扫描 -> 预览 -> 确认后创建目录并移动。

        传入 config 时只针对该工作区，避免误操作当前工作区。
        """
        if self._initializing:
            self._status_var.set("已有初始化任务正在进行，请稍候…")
            return
        config = config or self._config_service.load()
        if not config.workspaces:
            messagebox.showwarning(
                "请先配置工作区",
                "尚未配置任何工作区，请先在「设置 → 工作区」中添加工作区。",
                parent=self._root,
            )
            return
        if not Path(config.archive_dir).expanduser().is_dir():
            messagebox.showwarning(
                "工作区不可用",
                f"当前工作区目录不存在：\n{config.archive_dir}\n\n"
                "请先在「设置 → 工作区」中配置有效目录。",
                parent=self._root,
            )
            return
        self._initializing = True
        alias = self._config_service.workspace_alias(
            config, config.current_workspace_path or config.archive_dir
        )
        self._status_var.set(f"正在扫描工作区「{alias}」…")
        threading.Thread(
            target=self._init_scan_worker, args=(config,), daemon=True
        ).start()

    def _init_scan_worker(self, config) -> None:
        try:
            plan = scan_workspace(config)
        except Exception as exc:
            self._root.after(
                0, lambda error=str(exc): self._init_failed("扫描失败", error)
            )
            return
        self._dispatch(lambda: self._init_show_preview(plan, config))

    def _init_failed(self, title: str, error: str) -> None:
        self._initializing = False
        self._status_var.set(f"{title}：{error}")
        messagebox.showerror(title, error, parent=self._root)

    def _init_show_preview(self, plan: ScanPlan, config) -> None:
        # 整个 扫描→预览→执行 流程都保持 _initializing=True，杜绝重复点击。
        if plan.compliant and not plan.items:
            self._initializing = False
            self._status_var.set("当前工作区已符合归集策略，无需初始化")
            messagebox.showinfo(
                "无需初始化",
                "当前工作区已符合归集目录结构，且没有重复文件，无需初始化。",
                parent=self._root,
            )
            return
        if not plan.items:
            self._initializing = False
            self._status_var.set(
                f"扫描完成：无可整理内容，跳过 {len(plan.skipped)} 项"
            )
            messagebox.showinfo(
                "初始化整理",
                f"没有找到可整理的文件或文件夹。\n共跳过 {len(plan.skipped)} 项。",
                parent=self._root,
            )
            return
        if not InitPreviewDialog.ask(self._root, plan):
            self._initializing = False
            self._status_var.set("已取消初始化整理")
            return
        self._status_var.set(f"正在整理…（0/{len(plan.items)}）")
        threading.Thread(
            target=self._init_execute_worker, args=(plan, config), daemon=True
        ).start()

    def _init_execute_worker(self, plan: ScanPlan, config) -> None:
        def report_progress(done: int, total: int, label: str) -> None:
            self._root.after(
                0,
                lambda d=done, t=total, name=label: self._status_var.set(
                    f"正在整理… {d}/{t} · {name}"
                ),
            )

        try:
            result = execute_plan(plan, config, self._repository, progress=report_progress)
        except Exception as exc:
            self._root.after(
                0, lambda error=str(exc): self._init_failed("整理失败", error)
            )
            return
        self._dispatch(lambda: self._init_execute_done(result, config))

    def _init_execute_done(
        self, result: ExecuteResult, config: AppConfig | None = None
    ) -> None:
        self._initializing = False
        config = config or self._config_service.load()
        # 只刷新当前工作区的界面；操作其他工作区时不误切视图。
        if workspace_key(
            config.current_workspace_path or config.archive_dir
        ) == self._current_workspace_key():
            self._archive_tree.reload()
            if result.entries:
                self._sync()
            self._refresh()
            if result.entries and self._content_indexer is not None:
                self._content_indexer.submit_pending()
        alias = self._config_service.workspace_alias(
            config, config.current_workspace_path or config.archive_dir
        )
        message = f"工作区「{alias}」初始化完成：成功 {result.moved_count} 项"
        if result.failures:
            message += f"，失败 {len(result.failures)} 项（请查看详情）"
        self._status_var.set(message)
        InitResultDialog.show(self._root, result)

    def _restore_init(self, config: AppConfig | None = None) -> None:
        if self._initializing:
            self._status_var.set("请先等待当前初始化任务完成…")
            return
        config = config or self._config_service.load()
        target = config.current_workspace_path or config.archive_dir
        alias = self._config_service.workspace_alias(config, target)
        log = latest_batch_log(workspace_key(target))
        if log is None:
            messagebox.showinfo(
                "还原初始化",
                f"工作区「{alias}」还没有可还原的初始化批次。",
                parent=self._root,
            )
            return
        if not messagebox.askyesno(
            "还原初始化",
            f"确定还原工作区「{alias}」最近一次初始化整理吗？\n"
            f"批次：{Path(log).name}\n"
            "本次移动的文件和文件夹会移回原来的位置。",
            parent=self._root,
        ):
            return
        self._status_var.set(f"正在还原工作区「{alias}」的初始化批次…")
        threading.Thread(
            target=self._restore_init_worker,
            args=(str(log), config),
            daemon=True,
        ).start()

    def _restore_init_worker(self, log_path: str, config: AppConfig) -> None:
        def report_progress(done: int, total: int, label: str) -> None:
            self._root.after(
                0,
                lambda d=done, t=total, name=label: self._status_var.set(
                    f"正在还原… {d}/{t} · {name}"
                ),
            )

        try:
            restored, failures = restore_batch(
                log_path, self._repository, progress=report_progress
            )
        except Exception as exc:
            self._root.after(
                0, lambda error=str(exc): self._init_failed("还原失败", error)
            )
            return
        self._root.after(
            0, lambda: self._restore_init_done(restored, failures, config)
        )

    def _restore_init_done(
        self, restored: int, failures: list[str], config: AppConfig
    ) -> None:
        if workspace_key(
            config.current_workspace_path or config.archive_dir
        ) == self._current_workspace_key():
            self._archive_tree.reload()
            self._refresh()
        alias = self._config_service.workspace_alias(
            config, config.current_workspace_path or config.archive_dir
        )
        message = f"工作区「{alias}」已还原 {restored} 项"
        if failures:
            message += f"；失败 {len(failures)} 项"
        self._status_var.set(message)
        if failures:
            messagebox.showwarning(
                "部分还原失败", "\n".join(failures[:10]), parent=self._root
            )
        else:
            messagebox.showinfo("还原完成", message, parent=self._root)

    def _ensure_match_window(self) -> MatchWindow:
        if self._match_window is None:
            window = MatchWindow(self._root)
            for sequence in ("<Up>", "<Down>"):
                window.bind(
                    sequence, lambda event: self._on_list_nav_key(event, True), add="+"
                )
            self._match_window = window
        return self._match_window

    def _on_auto_preview_toggle(self) -> None:
        """勾选框状态即时持久化；取消勾选时收起当前预览窗。"""
        enabled = bool(self._auto_preview_var.get())
        config = self._config_service.load()
        config.auto_preview = enabled
        self._config_service.save(config)
        if not enabled and self._match_window is not None:
            self._match_window.hide()

    def _update_stats(self) -> None:
        """刷新底部统计：总数 + 当前选中数量。"""
        stats = getattr(self, "_stats_var", None)
        if stats is None:
            return
        unit = "个文件夹" if getattr(self, "_selected_private", False) else "个文件"
        text = f"当前共 {self._result_total} {unit}"
        result_list = getattr(self, "_result_list", None)
        selected = len(result_list.selected_records()) if result_list is not None else 0
        if selected > 1:
            text += f" · 已选 {selected} 项"
        stats.set(text)

    def _show_preview(self, record: FileRecord | None) -> None:
        if self._performance is not None:
            self._performance.mark_interactive(3.0)
        self._update_stats()
        if record is None or record.is_dir:
            if self._match_window is not None:
                self._match_window.hide()
            return
        if not self._auto_preview_var.get():
            return
        self._ensure_match_window().show(record, self._preview_keyword)

    def _type_options_async(self, callback) -> None:
        """后台计算类型筛选候选；结果通过主线程队列回调，绝不阻塞界面。"""
        def work() -> None:
            try:
                options = self._type_options()
            except Exception:
                options = []
            self._dispatch(lambda: callback(options))

        self._query_pool.submit(work)
        self._schedule_drain(40)

    def _type_options(self) -> list[tuple[str, str]]:
        """Excel 式后缀筛选：只列出当前选中范围内真实存在的后缀。

        候选随选中的目录/分类/搜索条件联动，不展示不存在的后缀，
        也不受已勾选类型影响，方便继续追加筛选。
        """
        keyword = self._search_entry.get().strip()
        browsing = self._browse_mode and bool(self._selected_dir)
        try:
            exts = self._repository.extensions(
                workspace=self._search_workspace_key(),
                keyword=keyword,
                path_prefix=self._selected_dir,
                category=self._selected_category,
                tag=self._selected_tag,
                search_content=self._search_scope.get() == "搜索全部内容",
                direct_children=browsing and not keyword,
            )
        except Exception:
            exts = []
        return [(ext, f".{ext}") for ext in exts]

    def _apply_type_filter(self, values: set[str]) -> None:
        self._selected_types = {
            str(value).strip().lower().lstrip(".")
            for value in values
            if str(value).strip()
        }
        self._result_list.set_active_types(self._selected_types)
        self._refresh(True)
        self._status_var.set(
            f"类型筛选：{len(self._selected_types)} 项"
            if self._selected_types else "已清除类型筛选"
        )

    def _preview_path(self, path: str) -> None:
        """按路径构造临时记录用于预览（左侧树选中的文件可能不在当前页）。"""
        file_path = Path(path)
        if not file_path.is_file():
            return
        try:
            stat = file_path.stat()
            created = datetime.fromtimestamp(stat.st_ctime).isoformat(timespec="seconds")
        except OSError:
            created, stat = "", None
        record = FileRecord(
            new_path=str(file_path),
            filename=file_path.name,
            ext=file_path.suffix.lower(),
            file_size=stat.st_size if stat else 0,
            created_at=created,
            mtime=stat.st_mtime if stat else 0.0,
        )
        self._show_preview(record)

    def _apply_sort(self, field: str, descending: bool) -> None:
        self._sort_field = field
        self._sort_desc = descending
        self._offset = 0
        self._refresh()

    def _schedule_refresh(self) -> None:
        if self._performance is not None:
            self._performance.mark_interactive()
        if self._search_job is not None:
            try:
                self._root.after_cancel(self._search_job)
            except tk.TclError:
                pass
        self._search_job = self._root.after(
            180, lambda: self._refresh(announce=True)
        )

    def _refresh(self, reset: bool = True, announce: bool = False) -> None:
        """筛选条件在主线程快照，查询放到后台线程，避免大数据量卡死界面。"""
        # 明细/中止只在归档进行中显示；非归档状态下每次刷新都兜底隐藏，
        # 避免任何异常完成路径遗留按钮。
        if not getattr(self, "_archiving", False):
            try:
                self._archive_actions.grid_remove()
                self._archive_progress.grid_remove()
            except (tk.TclError, AttributeError):
                pass
        if reset:
            self._offset = 0
        keyword = self._search_entry.get().strip()
        self._preview_keyword = keyword
        search_content = self._search_scope.get() == "搜索全部内容"
        has_keyword = bool(keyword)
        # 选中目录后浏览只显示直接子项；一旦有关键词，就在该目录内递归检索，
        # 保证搜索范围严格限制在当前选中的类型/目录内。
        browsing = self._browse_mode and bool(self._selected_dir)
        params = {
            "keyword": keyword,
            "path_prefix": self._selected_dir,
            "category": self._selected_category,
            "tag": self._selected_tag,
            "limit": self._page_size,
            "offset": self._offset,
            "sort_by": self._sort_field,
            "descending": self._sort_desc,
            "search_content": search_content,
            "include_dirs": self._selected_private and not has_keyword,
            "workspace": self._search_workspace_key(),
            "direct_children": browsing and not has_keyword,
            "extensions": tuple(sorted(self._selected_types)),
        }
        self._update_breadcrumb()
        self._query_seq += 1
        seq = self._query_seq
        self._query_inflight = True
        self._schedule_drain(40)  # 主线程启动快轮询，结果到达后立刻上屏
        if self._performance is not None:
            self._performance.mark_interactive()
        if announce:
            self._status_var.set("正在检索…")
        # 首页跳过高昂的 COUNT(*)，用 LIMIT+1 判断是否还有下一页；
        # 精确总数在用户停笔后单独补算，避免每个按键都做全表扫描。
        browsing = params["direct_children"] and not params["keyword"]
        fast_page = not browsing and params["offset"] == 0

        def work() -> None:
            if seq != self._query_seq:
                return

            def cancelled() -> bool:
                return seq != self._query_seq

            try:
                payload = self._repository.query_page(
                    **params, count=not fast_page, progress_check=cancelled
                )
                # 目录首次打开而索引里还没有子项：按需补一层索引再查一次，
                # 避免出现「目录看起来是空的、必须手动刷新」。
                if (
                    payload is not None
                    and browsing
                    and not payload[1]
                    and self._library_service.index_dir(
                        params["path_prefix"], params["workspace"]
                    )
                ):
                    payload = self._repository.query_page(
                        **params, count=True, progress_check=cancelled
                    )
            except Exception:
                payload = None
            if seq != self._query_seq:
                return
            self._dispatch(self._apply_query_result, (seq, params, payload, announce))
            if payload is not None and payload[1] < 0 and fast_page:
                # 停笔 180ms 后再算总数；期间用户继续输入会立刻中止这次 COUNT。
                time.sleep(0.18)
                if seq != self._query_seq:
                    return
                try:
                    _, total = self._repository.query_page(
                        **{**params, "limit": 0}, count=True,
                        progress_check=cancelled,
                    )
                except Exception:
                    total = -1
                if seq == self._query_seq:
                    self._dispatch(self._apply_query_count, (seq, total))

        self._query_pool.submit(work)

    def _apply_query_result(self, seq, params, payload, announce) -> None:
        if seq != self._query_seq:
            return  # 已有更新的请求，丢弃过期结果，避免旧结果覆盖新列表
        if payload is None:
            self._query_inflight = False
            self._status_var.set("检索失败，请重试")
            return
        records, total = payload
        if total >= 0:
            self._query_inflight = False  # 总数已明确，无后续补算
        self._result_total = total
        keyword = params["keyword"]
        empty_text = (
            "当前工作区空空如也"
            if not keyword and self._workspace_search_var.get() != "全局搜索"
            else "空空如也，换个关键词试试"
        )
        has_more = (
            params["offset"] + len(records) < total
            if total >= 0
            else len(records) >= params["limit"]
        )
        self._result_list.set_records(
            records,
            total=total,
            has_more=has_more,
            append=params["offset"] > 0,
            keyword=keyword,
            search_content=params["search_content"],
            empty_text=empty_text,
        )
        # 两个统计合并为一行显示，中间由状态栏里的逗号分隔。
        self._update_stats()
        if total < 0:
            self._status_var.set(f"已显示 {len(records)} 条，正在统计总数…")
        else:
            self._status_var.set(f"共找到 {total} 条记录")

    def _apply_query_count(self, seq, total: int) -> None:
        self._query_inflight = False
        if seq != self._query_seq:
            return
        self._result_total = total
        self._update_stats()
        self._status_var.set(
            f"共找到 {total} 条记录" if total >= 0 else "共找到多条记录"
        )

    def _load_more(self) -> None:
        if self._query_inflight:
            return
        if self._result_total >= 0 and self._offset + self._page_size >= self._result_total:
            return
        self._offset += self._page_size
        self._refresh(reset=False)

    def _open_file(self, path: str) -> None:
        if Path(path).is_dir():
            self._enter_directory(path)
            return
        try:
            self._file_service.open_file(path)
        except (OSError, FileNotFoundError) as exc:
            messagebox.showerror("打开失败", str(exc), parent=self._root)

    def _expand_dir(self, path: str, item: str) -> list[FileRecord] | None:
        """异步加载目录直接子项，返回 None 表示稍后由 load_children 回填。"""
        workspace = self._search_workspace_key()

        def work() -> None:
            try:
                children, _ = self._repository.query_page(
                    path_prefix=path, workspace=workspace,
                    direct_children=True, limit=500,
                )
                if not children and self._library_service.index_dir(path, workspace):
                    children, _ = self._repository.query_page(
                        path_prefix=path, workspace=workspace,
                        direct_children=True, limit=500,
                    )
            except Exception:
                children = []
            self._dispatch(self._apply_expand, (path, item, children))

        self._query_pool.submit(work)
        return None

    def _apply_expand(self, path: str, item: str, children: list[FileRecord]) -> None:
        self._result_list.load_children(item, path, children)
        self._archive_tree.focus_path(path)

    def _enter_directory(self, path: str) -> None:
        """在应用内进入目录：右侧展示其直接子目录和文件。"""
        self._selected_dir = str(Path(path))
        self._selected_category = ""
        self._selected_tag = ""
        self._selected_private = False
        self._browse_mode = True
        self._search_entry.delete(0, "end")
        self._show_preview(None)
        self._archive_tree.focus_path(path)
        self._refresh()

    def _go_up(self) -> None:
        if not self._selected_dir:
            return
        parent = Path(self._selected_dir).parent
        root = Path(self._config_service.load().archive_dir)
        if parent == self._selected_dir or len(parent.parts) < len(root.parts):
            self._select_nav(NavSelection(kind="all", value=""))
            return
        self._enter_directory(str(parent))

    def _update_breadcrumb(self) -> None:
        if not self._browse_mode or not self._selected_dir:
            self._breadcrumb_frame.grid_remove()
            return
        self._breadcrumb_frame.grid()
        self._back_button.configure(state="normal")
        root = Path(self._config_service.load().archive_dir)
        current = Path(self._selected_dir)
        try:
            relative = current.relative_to(root)
            parts = [root.name] + list(relative.parts)
        except ValueError:
            parts = list(current.parts)
        self._breadcrumb_label.configure(text="  /  ".join(parts))

    def _open_selected(self) -> None:
        records = self._result_list.selected_records()
        if not records:
            messagebox.showinfo("打开文件", "请先选择文件（可按 Ctrl / Shift 多选）", parent=self._root)
            return
        for record in records[:10]:
            self._open_file(record.new_path)
        self._status_var.set(f"已打开 {min(len(records), 10)} 个文件")

    def _delete_selected(self) -> None:
        records = self._result_list.selected_records()
        if not records:
            messagebox.showinfo("删除文件", "请先选择文件（可按 Ctrl / Shift 多选）", parent=self._root)
            return
        label = "该文件" if len(records) == 1 else f"选中的 {len(records)} 个文件"
        if not messagebox.askyesno("确认删除", f"确定把{label}移入回收站吗？", parent=self._root):
            return
        self._run_batch(records, self._file_service.delete, "删除")

    def _run_batch(self, records: list[FileRecord], action, label: str) -> None:
        """多选批量操作：线程池并发执行，结果汇总后统一回到主线程。"""
        total = len(records)
        if not total:
            return
        self._status_var.set(f"正在{label}… 0/{total}")
        state = {"done": 0}
        lock = threading.Lock()

        def one(record: FileRecord) -> str:
            try:
                action(record)
                error = ""
            except Exception as exc:  # 单个失败不影响其余文件
                error = f"{record.filename}：{exc}"
            with lock:
                state["done"] += 1
                done = state["done"]
            if done % 20 == 0 or done == total:
                self._dispatch(
                    self._status_var.set, (f"正在{label}… {done}/{total}",)
                )
            return error

        def runner() -> None:
            workers = min(8, max(1, total))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                errors = [error for error in pool.map(one, records) if error]
            self._dispatch(self._batch_done, (label, total, errors))

        threading.Thread(target=runner, daemon=True).start()

    def _batch_done(self, label: str, total: int, errors: list[str]) -> None:
        self._archive_tree.reload()
        self._refresh()
        message = f"{label}完成：{total - len(errors)}/{total}"
        if errors:
            message += f"；失败 {len(errors)} 项"
        self._status_var.set(message)
        if errors:
            messagebox.showwarning(
                f"部分{label}失败", "\n".join(errors[:10]), parent=self._root
            )

    def _run(self, action, success: str = "") -> None:
        try:
            action()
            if success:
                self._status_var.set(success)
            self._archive_tree.reload()
            self._refresh()
        except (OSError, ValueError, FileNotFoundError) as exc:
            messagebox.showerror("操作失败", str(exc), parent=self._root)

    def _show_tree_context_menu(self, path: str, x: int, y: int) -> None:
        """目录树右键菜单：打开、复制、剪切、粘贴、重命名、删除。"""
        target = Path(path)
        menu = tk.Menu(self._root, tearoff=0)
        ui_theme.style_menu(menu)
        menu.add_command(
            label="打开",
            command=lambda: self._run_tree_action(
                lambda: self._file_service.open_file(path)
            ),
        )
        menu.add_command(
            label="打开所在文件夹",
            command=lambda: self._run_tree_action(
                lambda: self._file_service.reveal(str(target))
            ),
        )
        menu.add_separator()
        menu.add_command(
            label="复制", command=lambda: self._clipboard.copy([path])
        )
        menu.add_command(
            label="剪切", command=lambda: self._clipboard.cut([path])
        )
        paste_dir = str(target if target.is_dir() else target.parent)
        menu.add_command(
            label=f"粘贴（{self._clipboard.count} 项）",
            command=lambda: self._paste_into(paste_dir),
        )
        menu.add_command(
            label="移动到…",
            command=lambda: self._choose_move_target(path),
        )
        menu.add_separator()
        menu.add_command(
            label="重命名…", command=lambda: self._rename_tree_item(path)
        )
        menu.add_command(
            label="删除", command=lambda: self._delete_tree_item(path)
        )
        menu.tk_popup(x, y)

    def _choose_move_target(self, path: str) -> None:
        """弹出目录选择，把文件/文件夹递归移动到目标目录。"""
        target = filedialog.askdirectory(
            parent=self._root, title="选择要移动到的目标目录",
            initialdir=str(Path(path).parent),
        )
        if target:
            self._move_tree_item(path, target)

    def _move_tree_item(self, source: str, target_dir: str) -> None:
        """拖拽/移动：同名目录递归合并、同名文件按 MD5 去重，绝不生成 _1 副本。"""
        source_path = Path(source)
        destination = Path(target_dir)
        if not source_path.exists():
            messagebox.showerror(
                "移动失败", "源路径已不存在（可能已被移动或删除）", parent=self._root
            )
            return
        if not destination.is_dir():
            messagebox.showerror(
                "移动失败", f"目标目录不存在：{destination}", parent=self._root
            )
            return
        if source_path.is_dir() and _is_within(destination, source_path):
            messagebox.showerror(
                "移动失败", "不能把文件夹移动到它自己的子目录中", parent=self._root
            )
            return
        if source_path.is_dir() and (destination / source_path.name).is_dir():
            if not messagebox.askyesno(
                "目标已存在同名文件夹",
                f"“{source_path.name}”已存在，将合并处理：\n\n"
                "· 内部同名子目录继续递归合并\n"
                "· 同名且内容相同（MD5）的文件只保留一份\n"
                "· 同名但内容不同的文件改名保留，绝不覆盖\n\n是否继续？",
                parent=self._root,
            ):
                return
        self._status_var.set("正在移动…")

        def runner() -> None:
            try:
                result = merge_move(
                    source_path,
                    destination,
                    digest=self._digest.digest,
                    defer_delete=True,
                )
            except Exception as exc:
                self._dispatch(self._show_error, ("移动失败", str(exc)))
                return
            # 物理移动已完成：先刷新目录树（读磁盘），索引改写继续在后台跑
            self._dispatch(self._move_visible, (result, target_dir))
            for old_path, new_path, is_dir in result.relocations:
                try:
                    self._repository.relocate(
                        old_path, new_path, include_children=is_dir
                    )
                except Exception:
                    continue
            self._dispatch(self._move_done, (result, target_dir, str(source_path)))
            # 目录内部索引异步补，避免大目录合并时结果窗迟迟不出现
            if Path(result.target).is_dir():
                threading.Thread(
                    target=self._index_moved_dir_async,
                    args=(result.target,),
                    daemon=True,
                ).start()

        threading.Thread(target=runner, daemon=True).start()

    def _index_moved_dir_async(self, path: str) -> None:
        try:
            self._library_service.index_tree(path)
        except Exception:
            return
        try:
            self._dispatch(self._refresh)
        except tk.TclError:
            pass

    def _move_visible(self, result, target_dir: str) -> None:
        self._archive_tree.reload()
        self._status_var.set(f"{result.summary()} · 正在同步索引…")

    def _apply_relocations(self, relocations) -> None:
        """文件/文件夹物理移动后，把数据库中的旧路径一并改写。"""
        for old_path, new_path in relocations:
            try:
                self._repository.relocate(old_path, new_path)
            except Exception:
                continue

    def _move_done(self, result, target_dir: str, source: str = "") -> None:
        self._refresh()
        moved_total = result.moved + result.moved_dirs
        target_name = Path(target_dir).name
        if moved_total:
            self._status_var.set(f"已移动 {moved_total} 项到 {target_name}")
        else:
            self._status_var.set(result.summary())
        pending = bool(result.pending_delete)
        confirmed = self._show_move_result(result, source)
        if confirmed and pending:
            self._status_var.set("正在删除已确认存在于仓库的源文件…")
            threading.Thread(
                target=self._confirm_move_delete,
                args=(result, source),
                daemon=True,
            ).start()
            return
        if pending:
            result.source_kept = True
            result.notes.append("已按你的选择保留源文件")
            self._status_var.set(f"{result.summary()}；源文件已保留")

    def _confirm_move_delete(self, result, source: str) -> None:
        source_is_dir = bool(source) and Path(source).is_dir()
        try:
            deleted, failures = delete_confirmed(result.pending_delete, source)
        except Exception as exc:
            text = describe_error(exc)
            self._dispatch(lambda: self._show_error("删除源文件失败", text))
        else:
            result.cleaned += deleted
            for failed, reason in failures:
                name = Path(failed).name
                result.failures.append(f"{name}：{reason}")
                result.problems.append((name, failed, reason))
            result.pending_delete = [
                pair for pair in result.pending_delete if Path(pair[0]).exists()
            ]
            if source_is_dir and not Path(source).exists():
                result.source_removed = True
        self._dispatch(lambda: self._show_move_result(result, source))

    def _show_move_result(self, result, source: str) -> bool:
        if (
            result.failures
            or result.deduped_files
            or result.renamed
            or result.cleaned
            or result.pending_delete
        ):
            return ArchiveResultDialog.show_merge(self._root, result, source)
        return False

    def _show_error(self, title: str, message: str) -> None:
        self._status_var.set(f"{title}：{message}")
        messagebox.showerror(title, message, parent=self._root)

    def _run_tree_action(self, action) -> None:
        """执行无需刷新索引的目录树操作。"""
        try:
            action()
        except (OSError, ValueError, FileNotFoundError) as exc:
            messagebox.showerror("操作失败", str(exc), parent=self._root)

    def _paste_into(self, target_dir: str) -> None:
        if self._clipboard.count == 0:
            messagebox.showinfo("粘贴", "剪贴板为空", parent=self._root)
            return
        self._status_var.set("正在粘贴…")

        def runner() -> None:
            try:
                pasted, failures, relocations = self._clipboard.paste(target_dir)
            except Exception as exc:
                self._dispatch(self._show_error, ("粘贴失败", str(exc)))
                return
            self._apply_relocations(relocations)
            self._dispatch(self._paste_done, (pasted, failures))

        threading.Thread(target=runner, daemon=True).start()

    def _paste_done(self, pasted: int, failures: list[str]) -> None:
        self._archive_tree.reload()
        self._refresh()
        message = f"已粘贴 {pasted} 项"
        if failures:
            message += f"；失败 {len(failures)} 项"
            messagebox.showwarning("部分粘贴失败", "\n".join(failures[:10]), parent=self._root)
        self._status_var.set(message)

    def _rename_tree_item(self, path: str) -> None:
        """重命名目录树节点并刷新索引。"""
        from tkinter import simpledialog

        name = simpledialog.askstring(
            "重命名", "新名称：", initialvalue=Path(path).name, parent=self._root
        )
        if not name:
            return
        try:
            rename_path(path, name)
        except (OSError, ValueError) as exc:
            messagebox.showerror("重命名失败", str(exc), parent=self._root)
            return
        self._archive_tree.reload()
        self._refresh()
        self._status_var.set(f"已重命名为：{name}")

    def _delete_tree_item(self, path: str) -> None:
        """删除目录树节点（不可恢复，需二次确认）。"""
        target = Path(path)
        kind = "文件夹" if target.is_dir() else "文件"
        if not messagebox.askyesno(
            "确认删除",
            f"确定永久删除{kind}「{target.name}」吗？此操作不可恢复。",
            parent=self._root,
        ):
            return
        self._status_var.set("正在删除…")

        def runner() -> None:
            deleted, failures = delete_paths([path])
            self._dispatch(self._delete_tree_done, (deleted, failures))

        threading.Thread(target=runner, daemon=True).start()

    def _delete_tree_done(self, deleted: int, failures: list[str]) -> None:
        self._archive_tree.reload()
        self._refresh()
        if failures:
            messagebox.showwarning("删除失败", "\n".join(failures), parent=self._root)
        self._status_var.set(f"已删除 {deleted} 项")

    def _show_context_menu(
        self, records: list[FileRecord], x: int, y: int
    ) -> None:
        first = records[0]
        menu = tk.Menu(self._root, tearoff=0)
        ui_theme.style_menu(menu)
        menu.add_command(
            label="打开文件",
            command=lambda: self._run(lambda: self._file_service.open_file(first.new_path)),
        )
        menu.add_command(
            label="打开文件所在文件夹",
            command=lambda: self._run(lambda: self._file_service.reveal(first.new_path)),
        )
        if not first.is_dir and category_for(
            first.filename, first.ext, first.is_dir
        ) == "Archives":
            menu.add_command(
                label="使用系统默认程序解压",
                command=lambda: self._run(
                    lambda: self._file_service.extract_archive(first.new_path),
                    "已调用系统默认程序解压",
                ),
            )
        menu.add_separator()
        menu.add_command(
            label="复制文件（可粘贴）",
            command=lambda: self._run(
                lambda: self._file_service.copy_file(first.new_path),
                "已复制文件到剪贴板",
            ),
        )
        menu.add_command(
            label="复制文件路径",
            command=lambda: self._run(
                lambda: self._file_service.copy_path(first.new_path),
                "已复制文件路径",
            ),
        )
        menu.add_separator()
        menu.add_command(
            label="移动到分类…", command=lambda: self._move_to_category(first)
        )
        menu.add_command(label="修改标签…", command=lambda: self._change_tags(first))
        menu.add_separator()
        label = "还原所选文件" if len(records) == 1 else f"还原所选 {len(records)} 项"
        menu.add_command(label=label, command=lambda: self._restore_selected(records))
        menu.add_command(label="删除到回收站", command=lambda: self._delete(first))
        menu.tk_popup(x, y)

    def _restore_selected(self, records: list[FileRecord] | None = None) -> None:
        selected = records if records is not None else self._result_list.selected_records()
        if not selected:
            messagebox.showinfo("还原", "请先选择要还原的文件（可按 Ctrl / Shift 多选）", parent=self._root)
            return
        prompt = (
            f"确定还原“{selected[0].filename}”吗？"
            if len(selected) == 1
            else f"确定还原选中的 {len(selected)} 项吗？"
        )
        if not messagebox.askyesno("确认还原", prompt, parent=self._root):
            return
        self._run_batch(selected, self._file_service.restore, "还原")

    def _move_to_category(self, record: FileRecord) -> None:
        config = self._config_service.load()
        dirs = getattr(config, "category_dirs", {}) or {}
        options = [
            (key, f"{CATEGORY_INFO[key]['icon']} {dirs.get(key) or category_dir_name(key)}")
            for key in CATEGORY_INFO
            if key not in ("All", "Projects")
        ]
        current = record.category or category_for(
            record.filename, record.ext, record.is_dir
        )
        key = CategoryDialog.ask(self._root, options, current)
        if not key:
            return
        label = dirs.get(key) or category_dir_name(key)
        self._run(
            lambda: self._file_service.change_category(record, key, label),
            f"已移动到分类：{label}",
        )

    def _change_tags(self, record: FileRecord) -> None:
        value = TextDialog.ask(
            self._root, "修改标签", "标签（逗号分隔，留空清除）：", record.tags
        )
        if value is None:
            return
        self._run(lambda: self._file_service.set_tags(record, value), "标签已更新")

    def _delete(self, record: FileRecord) -> None:
        if not messagebox.askyesno(
            "确认删除", f"确定把“{record.filename}”移入回收站吗？", parent=self._root
        ):
            return
        self._run(
            lambda: self._file_service.delete(record), f"已删除：{record.filename}"
        )

    def _open_settings(self) -> None:
        # 设置窗口 grab 住输入期间必须暂停全局热键，否则按键捕获时旧快捷键
        # 会唤出搜索框，而它被 grab 挡着收不到 Esc，只能先关设置才能关搜索。
        if self.on_settings_open:
            self.on_settings_open()
        try:
            previous = self._config_service.load()
            updated = SettingsDialog.ask(
                self._root,
                previous,
                self._config_service,
                on_init=self._start_init_workspace,
                on_restore=self._restore_init_workspace,
                category_service=self._category_service,
            )
        finally:
            if self.on_settings_close:
                self.on_settings_close()
        if updated is not None:
            # 换肤时先隐藏窗口：所有重绘在后台一次性完成，重新显示时已经是
            # 最终配色，不会出现一格一格渐变的观感。
            was_viewable = bool(self._root.winfo_viewable())
            try:
                if was_viewable:
                    self._root.withdraw()
                apply_appearance(
                    updated.font_family, updated.font_size,
                    updated.ui_density, updated.accent,
                )
                apply_theme(self._root, updated.theme)
                if self.on_config_saved:
                    self.on_config_saved(updated)
                self._update_workspace_labels()
                self._archive_tree.reload()
                self._refresh()
                self._root.update_idletasks()
            finally:
                if was_viewable:
                    self._root.deiconify()
            self._status_var.set(f"设置已保存：{updated.archive_dir}")
            # 分类规则变更后后台同步一次，确保索引分类与物理目录完全一致
            self._sync()
