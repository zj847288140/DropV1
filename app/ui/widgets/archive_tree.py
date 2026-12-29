"""左侧导航栏：全部文件 + 动态智能分类 + 底部标签云。

目录模式只渲染根目录第一层，展开节点（<<TreeviewOpen>>）时才去扫描该层子目录；
分类/标签也在后台线程读取，避免十万级文件时初始化遍历硬盘导致界面卡死。
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path

import customtkinter as ctk
import tkinter as tk
import tkinter.ttk as ttk

from ...categories import CATEGORY_INFO
from .. import theme as ui_theme
from ...library import NavSelection, TreeNode
from ..icons import ICONS
from ..theme import BORDER, MUTED, SURFACE, SURFACE_HOVER, TEXT

ALL_KEY = ("all", "all", "")


class ArchiveTree(ctk.CTkFrame):
    def __init__(
        self,
        master: ctk.CTk,
        category_provider: Callable[[], list[str]],
        tag_provider: Callable[[], list[str]],
        on_select: Callable[[NavSelection], None],
        children_provider: Callable[[str], tuple[list[TreeNode], int]] | None = None,
        root_provider: Callable[[], str] | None = None,
        private_dir_provider: Callable[[], str] | None = None,
        private_label_provider: Callable[[], str] | None = None,
        on_context: Callable[[str, int, int], None] | None = None,
        on_move: Callable[[str, str], None] | None = None,
        dispatch: Callable | None = None,
    ) -> None:
        super().__init__(
            master,
            corner_radius=ui_theme.RADIUS,
            fg_color=ui_theme.c("SURFACE_2"),
            border_width=0,
        )
        self._category_provider = category_provider
        self._tag_provider = tag_provider
        self._children_provider = children_provider
        self._root_provider = root_provider
        self._private_dir_provider = private_dir_provider
        self._private_label_provider = private_label_provider
        self._on_select = on_select
        self._on_context = on_context
        self._on_move = on_move
        self._dispatch = dispatch
        self._drag_path: str = ""
        self._drag_armed = False
        self._drag_origin: tuple[int, int] = (0, 0)
        self._keys: dict[str, tuple[str, str, str]] = {}
        self._paths: dict[str, str] = {}
        self._items_by_path: dict[str, str] = {}
        self._loaded: set[str] = set()
        self._expanded: set[str] = set()
        self._tags: list[str] = []
        self._all_id: str = ""
        self._focus_path = ""
        self._pending_key: tuple[str, str, str] | None = None
        self._nav_seq = 0
        self._ignore_select = False
        self._active_tag = ""

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=12)
        ctk.CTkLabel(
            header,
            text="导航栏",
            font=ui_theme.font(12),
        ).pack(side="left")
        self._mode = ctk.StringVar(value="按类型")
        self._mode_button = ctk.CTkSegmentedButton(
            header,
            values=["按类型", "按目录"],
            variable=self._mode,
            command=lambda value: self.reload(),
            font=ui_theme.font(12),
            fg_color=ui_theme.c("SURFACE_2"),
            selected_color=ui_theme.c("NAV_SELECTED"),
            selected_hover_color=ui_theme.c("SURFACE_3"),
            unselected_color=ui_theme.c("SURFACE_2"),
            unselected_hover_color=ui_theme.c("SURFACE_3"),
            text_color=TEXT,
        )
        self._mode_button.pack(side="right")
        ui_theme.register_theme_refresh(self._apply_theme_colors)

        ui_theme.refresh_ttk_styles(self)

        self._tree = ttk.Treeview(
            self, show="tree", selectmode="browse", style="Nav.Treeview"
        )
        self._apply_nav_style()
        self._tree.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self._tree.bind("<<TreeviewSelect>>", self._handle_select)
        self._tree.bind("<<TreeviewOpen>>", self._handle_open)
        self._tree.bind("<<TreeviewClose>>", self._handle_close)
        self._tree.bind("<Button-3>", self._handle_context)
        self._tree.bind("<ButtonPress-1>", self._handle_drag_start)
        self._tree.bind("<B1-Motion>", self._handle_drag_motion)
        self._tree.bind("<ButtonRelease-1>", self._handle_drag_drop)

        self._tag_area = ctk.CTkFrame(self, fg_color="transparent")
        self._tag_area.pack(fill="x", padx=10, pady=(0, 10))
        ctk.CTkLabel(
            self._tag_area,
            text="标签云",
            font=ui_theme.font(11),
        ).pack(anchor="w")
        self._tag_buttons = ctk.CTkFrame(self._tag_area, fg_color="transparent")
        self._tag_buttons.pack(fill="x", pady=(4, 0))

        self.reload()

    # ------------------------------------------------------------------
    # 异步调度
    # ------------------------------------------------------------------
    def _post(self, fn: Callable, *args) -> None:
        """把回调排到 UI 线程；无调度器时退化为 after。"""
        if self._dispatch is not None:
            self._dispatch(fn, args)
        else:
            self.after(0, lambda: fn(*args))

    def _run(self, work: Callable[[], object], done: Callable) -> None:
        """后台线程执行耗时的磁盘/数据库读取，完成后回主线程渲染。"""

        def runner() -> None:
            try:
                payload = work()
            except Exception:
                return
            if payload is not None:
                self._post(done, *payload)

        threading.Thread(target=runner, daemon=True).start()

    # ------------------------------------------------------------------
    # 样式
    # ------------------------------------------------------------------
    def _apply_nav_style(self) -> None:
        try:
            style = ttk.Style(self)
            style.configure(
                "Nav.Treeview",
                background=ui_theme.c("SURFACE_2"),
                fieldbackground=ui_theme.c("SURFACE_2"),
                foreground=ui_theme.c("TEXT"),
                rowheight=34,
                borderwidth=0,
                relief="flat",
                font=ui_theme.tk_font(12),
            )
            style.map(
                "Nav.Treeview",
                background=[("selected", ui_theme.c("NAV_SELECTED"))],
                foreground=[("selected", ui_theme.c("NAV_SELECTED_TEXT"))],
            )
            self._tree.tag_configure("note", foreground=ui_theme.c("MUTED"))
        except tk.TclError:
            pass

    def _apply_theme_colors(self) -> None:
        self._apply_nav_style()
        try:
            self._mode_button.configure(
                fg_color=ui_theme.c("SURFACE_2"),
                selected_color=ui_theme.c("NAV_SELECTED"),
                selected_hover_color=ui_theme.c("SURFACE_3"),
                unselected_color=ui_theme.c("SURFACE_2"),
                unselected_hover_color=ui_theme.c("SURFACE_3"),
                text_color=ui_theme.TEXT,
            )
            for button in self._tag_buttons.winfo_children():
                if isinstance(button, ctk.CTkButton):
                    active = button.cget("text") == self._active_tag
                    button.configure(
                        fg_color=ui_theme.c("NAV_SELECTED") if active else ui_theme.c("SURFACE_2"),
                        hover_color=ui_theme.c("SURFACE_3"),
                        text_color=ui_theme.TEXT,
                    )
        except (tk.TclError, AttributeError):
            pass

    # ------------------------------------------------------------------
    # 重建
    # ------------------------------------------------------------------
    def reload(self) -> None:
        selection = self._tree.selection()
        current_key: tuple[str, str, str] = (
            self._keys.get(selection[0], ALL_KEY) if selection else ALL_KEY
        )
        focus = self._focus_path
        if not focus and current_key[0] in ("folder", "file") and current_key[2]:
            focus = current_key[2]
        self._focus_path = focus
        if focus:
            self._expand_chain(focus)
        self._tree.delete(*self._tree.get_children())
        self._keys.clear()
        self._paths.clear()
        self._items_by_path.clear()
        self._loaded.clear()
        self._nav_seq += 1
        seq = self._nav_seq
        self._pending_key = current_key
        self._all_id = self._tree.insert(
            "", "end", text=CATEGORY_INFO["All"]["label"]
        )
        self._keys[self._all_id] = ALL_KEY
        if self._mode.get() == "按目录":
            self._load_root(seq)
        else:
            self._load_types(seq)

    def _load_types(self, seq: int) -> None:
        def work():
            return tuple(self._category_provider() or ()), tuple(
                self._tag_provider() or ()
            )

        self._run(work, lambda cats, tags: self._apply_types(seq, cats, tags))

    def _apply_types(self, seq: int, categories: tuple, tags: tuple) -> None:
        if seq != self._nav_seq:
            return
        if self._private_dir_provider:
            private_label = CATEGORY_INFO["Projects"]["label"]
            if self._private_label_provider:
                try:
                    private_label = self._private_label_provider().strip() or private_label
                except Exception:
                    pass
            private_id = self._tree.insert(
                "", "end",
                text=private_label,
                image=ICONS.get("Projects", 18),
            )
            self._keys[private_id] = (
                "private", "private", self._private_dir_provider()
            )
        for category in categories:
            info = CATEGORY_INFO.get(str(category))
            if info is None or category in ("All", "Projects"):
                continue
            item_id = self._tree.insert(
                "", "end", text=info["label"],
                image=ICONS.get(category, 18),
            )
            self._keys[item_id] = ("category", "category", str(category))
        self._tags = [str(tag) for tag in tags]
        self._build_tags()
        self._restore_pending()

    def _load_root(self, seq: int) -> None:
        provider = self._children_provider
        root = self._root_provider() if self._root_provider else ""
        if provider is None or not root:
            self._restore_pending()
            return
        self._run(
            lambda: provider(root),
            lambda nodes, hidden: self._apply_root(seq, nodes, hidden),
        )

    def _apply_root(self, seq: int, nodes: list[TreeNode], hidden: int) -> None:
        if seq != self._nav_seq:
            return
        # 只渲染根目录第一层，子目录等用户展开时再逐层加载
        self._insert_nodes("", nodes, hidden)
        self._restore_expanded("")
        self._restore_pending()
        self._maybe_focus()

    # ------------------------------------------------------------------
    # 节点渲染
    # ------------------------------------------------------------------
    def _insert_nodes(
        self, parent_item: str, nodes: list[TreeNode], hidden: int = 0
    ) -> None:
        for node in nodes:
            is_dir = bool(node.is_dir)
            item_id = self._tree.insert(
                parent_item, "end", text=node.label,
                image=ICONS.get_for_path(node.path, 18, is_dir),
            )
            nav_kind = "folder" if is_dir else "file"
            self._keys[item_id] = (nav_kind, nav_kind, node.path)
            self._paths[item_id] = node.path
            self._items_by_path[os.path.normcase(node.path)] = item_id
            if is_dir:
                # 占位子节点：让 ttk 显示展开箭头，真正内容等用户展开时再加载
                self._tree.insert(item_id, "end", text="", tags=("dummy",))
        if hidden:
            self._tree.insert(
                parent_item, "end",
                text=f"… 另有 {hidden} 个文件（请在右侧列表查看）",
                tags=("note",),
            )

    def _clear_placeholders(self, item: str) -> None:
        for child in self._tree.get_children(item):
            if child not in self._paths:
                self._tree.delete(child)

    def _restore_expanded(self, parent_item: str) -> None:
        """只恢复用户真正展开过的节点，逐层异步加载。"""
        if not self._expanded:
            return
        for child in self._tree.get_children(parent_item):
            path = self._paths.get(child)
            if not path or not self._is_dir_item(child):
                continue
            normalized = os.path.normcase(path)
            if normalized in self._expanded and normalized not in self._loaded:
                self._tree.item(child, open=True)
                self._load_children(child, path)

    def _is_dir_item(self, item: str) -> bool:
        key = self._keys.get(item)
        return bool(key) and key[0] == "folder"

    def _load_children(self, item: str, path: str) -> None:
        if self._children_provider is None:
            return
        normalized = os.path.normcase(path)
        if normalized in self._loaded:
            return
        self._loaded.add(normalized)
        self._run(
            lambda: self._children_provider(path),
            lambda nodes, hidden: self._apply_children(item, path, nodes, hidden),
        )

    def _apply_children(
        self, item: str, path: str, nodes: list[TreeNode], hidden: int
    ) -> None:
        if not self._tree.exists(item):
            return
        self._clear_placeholders(item)
        self._insert_nodes(item, nodes, hidden)
        if os.path.normcase(path) in self._expanded:
            self._tree.item(item, open=True)
            self._restore_expanded(item)
        self._maybe_focus()

    def _restore_pending(self) -> None:
        key = self._pending_key
        if key is None:
            return
        target = next(
            (item for item, value in self._keys.items() if value == key), None
        )
        if target is None:
            return
        self._pending_key = None
        self._ignore_select = True
        self._tree.selection_set(target)
        self._tree.see(target)
        self.after_idle(lambda: setattr(self, "_ignore_select", False))

    def _maybe_focus(self) -> None:
        if not self._focus_path:
            return
        item = self._items_by_path.get(os.path.normcase(self._focus_path))
        if item is None:
            return
        self._focus_path = ""
        self._ignore_select = True
        self._tree.selection_set(item)
        self._tree.see(item)
        self.after_idle(lambda: setattr(self, "_ignore_select", False))

    def _expand_chain(self, path: str) -> None:
        """把 path 的所有祖先（不含盘符根）标记为展开，供恢复选中用。"""
        if self._mode.get() != "按目录":
            return
        root_text = self._root_provider() if self._root_provider else ""
        if not root_text:
            return
        try:
            root_path = Path(root_text)
            current = Path(path)
            if current.is_file():
                current = current.parent
            while True:
                try:
                    current.relative_to(root_path)
                except ValueError:
                    return
                self._expanded.add(os.path.normcase(str(current)))
                if os.path.normcase(str(current)) == os.path.normcase(str(root_path)):
                    return
                parent = current.parent
                if parent == current:
                    return
                current = parent
        except (OSError, ValueError):
            return

    def _build_tags(self, tags: list[str] | None = None) -> None:
        if tags is not None:
            self._tags = list(tags)
        for widget in self._tag_buttons.winfo_children():
            widget.destroy()
        if not self._tags:
            ctk.CTkLabel(
                self._tag_buttons, text="暂无标签", font=ctk.CTkFont(size=12),
                text_color=MUTED,
            ).pack(anchor="w")
            return
        for index, tag in enumerate(self._tags):
            button = ctk.CTkButton(
                self._tag_buttons,
                text=tag,
                width=64,
                height=24,
                font=ui_theme.font(12),
                fg_color=ui_theme.c("NAV_SELECTED") if tag == self._active_tag else ui_theme.c("SURFACE_2"),
                hover_color=ui_theme.c("SURFACE_3"),
                text_color=TEXT,
                command=lambda value=tag: self._select_tag(value),
            )
            button.grid(row=index // 2, column=index % 2, padx=(0, 4), pady=2, sticky="w")

    def focus_path(self, path: str) -> None:
        """展开并选中指定目录/文件节点（仅按目录模式有效）。"""
        if self._mode.get() != "按目录" or not path:
            return
        self._focus_path = path
        self._expand_chain(path)
        self.reload()

    def reset_to_all(self) -> None:
        self._ignore_select = True
        if self._all_id and self._tree.exists(self._all_id):
            self._tree.selection_set(self._all_id)
        self.after_idle(lambda: setattr(self, "_ignore_select", False))

    def _select_tag(self, tag: str) -> None:
        self._active_tag = "" if self._active_tag == tag else tag
        self._disable_select()
        self._on_select(NavSelection(kind="tag", value=self._active_tag))
        self._build_tags()

    def _disable_select(self) -> None:
        self._ignore_select = True
        if self._all_id and self._tree.exists(self._all_id):
            self._tree.selection_set(self._all_id)
        self.after_idle(lambda: setattr(self, "_ignore_select", False))

    # ------------------------------------------------------------------
    # 拖拽
    # ------------------------------------------------------------------
    def _handle_drag_start(self, event) -> None:
        """记录拖拽起点；仅按目录模式允许拖拽，且必须真的拖动一段距离。"""
        self._drag_path = ""
        self._drag_armed = False
        self._drag_origin = (event.x, event.y)
        if self._mode.get() != "按目录" or not self._on_move:
            return
        item = self._tree.identify_row(event.y)
        self._drag_path = self._paths.get(item, "")

    def _handle_drag_motion(self, event) -> None:
        """拖拽中高亮目标目录（不触发列表刷新，避免拖拽时查询风暴）。"""
        if not self._drag_path:
            return
        if not self._drag_armed:
            origin_x, origin_y = self._drag_origin
            # 简单的点击不应被当成拖拽，避免误移动目录
            if abs(event.x - origin_x) < 6 and abs(event.y - origin_y) < 6:
                return
            self._drag_armed = True
        item = self._tree.identify_row(event.y)
        target = self._paths.get(item, "")
        if target and os.path.normcase(target) != os.path.normcase(self._drag_path):
            self._ignore_select = True
            self._tree.selection_set(item)
            self.after_idle(lambda: setattr(self, "_ignore_select", False))

    def _handle_drag_drop(self, event) -> None:
        """拖放到目标目录时触发递归移动（剪切语义）。"""
        source = self._drag_path
        armed = self._drag_armed
        self._drag_path = ""
        self._drag_armed = False
        if not source or not armed or not self._on_move:
            return
        item = self._tree.identify_row(event.y)
        target = self._paths.get(item, "")
        if not target or os.path.normcase(target) == os.path.normcase(source):
            return
        # 目标必须是文件夹
        if Path(target).is_file():
            target = str(Path(target).parent)
        self._on_move(source, target)

    def _handle_context(self, event) -> None:
        """把右键事件交给外部处理，导航栏只提供路径。"""
        if not self._on_context:
            return
        item = self._tree.identify_row(event.y)
        if not item:
            return
        path = self._paths.get(item, "")
        if not path:
            return
        self._tree.selection_set(item)
        self._on_context(path, event.x_root, event.y_root)

    def _handle_open(self, event) -> None:
        item = self._tree.focus()
        path = self._paths.get(item, "")
        if not path:
            selection = self._tree.selection()
            if selection and selection[0] in self._paths:
                item = selection[0]
                path = self._paths[item]
        if not path:
            return
        self._expanded.add(os.path.normcase(path))
        self._load_children(item, path)

    def _handle_close(self, event) -> None:
        item = self._tree.focus()
        path = self._paths.get(item, "")
        if path:
            self._expanded.discard(os.path.normcase(path))

    def _handle_select(self, event) -> None:
        if self._ignore_select:
            return
        selection = self._tree.selection()
        if not selection or selection[0] not in self._keys:
            return
        _, nav_kind, value = self._keys[selection[0]]
        self._active_tag = ""
        self._on_select(NavSelection(kind=nav_kind, value=value))
        self._build_tags()
