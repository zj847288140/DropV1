"""组装层：创建并连接所有服务与窗口。"""
from __future__ import annotations

import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk
from tkinterdnd2 import TkinterDnD

from .archiver import ArchiveService
from .config import ConfigService, workspace_key
from .content_indexer import ContentIndexer
from .database import FileRepository
from .file_service import FileService
from .library import LibraryService
from .performance import PerformanceMonitor
from .platform import CURRENT_OS
from .tray_service import TrayService
from .ui.main_window import MainWindow
from .ui.quick_search import QuickSearch
from .ui.theme import apply_appearance, ensure_theme, refresh_theme


class Application:
    def __init__(self) -> None:
        ctk.set_appearance_mode("light")

        self.root = ctk.CTk()
        self.os_info = CURRENT_OS
        try:
            TkinterDnD.require(self.root)  # 让 CustomTkinter 的窗口支持 tkdnd
            self.dnd_available = hasattr(tk.Widget, "drop_target_register")
        except Exception:
            self.dnd_available = False

        self.config_service = ConfigService()
        self.config = self.config_service.load()  # 启动时确保 config.json 存在
        # 启动时回到用户指定的默认工作区（仅此一次）。
        default_path = self.config.default_workspace_path
        if default_path and workspace_key(default_path) != workspace_key(
            self.config.current_workspace_path
        ):
            self.config = self.config_service.set_current_workspace(
                self.config, default_path
            )
            self.config_service.save(self.config)
        if not Path(self.config.archive_dir).expanduser().is_dir():
            workspace = self.config_service.current_workspace(self.config)
            messagebox.showwarning(
                "当前工作区不可用",
                f"工作区「{workspace.alias}」不可用：\n{self.config.archive_dir}\n\n"
                "已自动回退到默认工作区，请检查磁盘或重新选择。",
                parent=self.root,
            )
            self.config = self.config_service.fallback_workspace(self.config)
            self.config_service.save(self.config)
        apply_appearance(
            self.config.font_family, self.config.font_size,
            self.config.ui_density, self.config.accent,
        )
        ensure_theme(self.config.theme)
        # 用内存中的配置快照，避免每次数据库查询都重新读（甚至重写）config.json。
        self.perf = PerformanceMonitor()
        self.repository = FileRepository(
            root_provider=lambda: Path(self.config.archive_dir),
            workspace_provider=lambda: self.config.current_workspace_path,
        )
        self.repository.initialize()
        # 逐文件背压：回填 worker 每处理完一个文件就按 CPU 压力休眠，
        # 从机制上把后台占空比封顶，Win7 上不再出现持续 25% CPU。
        self.content_indexer = ContentIndexer(
            self.repository,
            pace=lambda: self.perf.backfill_pace(self.os_info.is_win7),
        )
        self.archive_service = ArchiveService(
            self.config_service.load, self.repository
        )
        self.file_service = FileService(self.config_service.load, self.repository)
        self.library_service = LibraryService(
            self.config_service.load, self.repository
        )
        self.window = MainWindow(
            self.root,
            self.config_service,
            self.archive_service,
            self.repository,
            self.file_service,
            self.library_service,
            dnd_available=self.dnd_available,
            os_info=self.os_info,
            content_indexer=self.content_indexer,
            performance=self.perf,
        )
        # 快捷搜索首次唤出时才创建：它有一批 CTk 控件，启动时创建要 0.3 秒以上。
        self.quick_search = None

        self._search_suspended = False

        def show_quick_search() -> None:
            # 模态设置窗口 grab 住输入时，搜索框即使弹出也收不到 Esc/点击，
            # 会一直置顶关不掉；热键和托盘菜单都要在这里一并拦住。
            if self._search_suspended:
                return
            # 唤出搜索框时先收起主窗口残留的预览窗，避免它跟着弹出或抢焦点；
            # 之后是否预览完全由用户在结果列表里主动选择决定。
            self.window._show_preview(None)
            self._ensure_quick_search().show()

        # 所有控件构造完成后只补一次原生控件配色：入口已设好 CTk 外观模式，
        # 不必再全量切一次主题（那会多一轮重绘，是启动慢的来源之一）。
        ensure_theme(self.config.theme)
        refresh_theme(self.root, recolor=False)
        def restore_window() -> None:
            self.perf.log_event("tray_restore")
            self.window.show()

        def hide_window() -> None:
            self.perf.log_event("tray_hide")
            self.tray.hide_window()

        self.tray = TrayService(
            self.root,
            on_show_window=restore_window,
            on_show_search=show_quick_search,
            on_quit=self.shutdown,
            hotkey=self.config.shortcuts.get("search", "alt+space"),
        )
        self.window.on_config_saved = self._on_config_saved
        self.window.on_workspace_changed = self._on_workspace_changed
        self.window.on_settings_open = self._on_settings_open
        self.window.on_settings_close = self._on_settings_close
        # 点 X 默认收进托盘；必须在这里就注册，不能等到第一次打开设置。
        self.root.protocol("WM_DELETE_WINDOW", hide_window)
        # 托盘、热键、性能监控与正文回填都属于启动任务，不能拖到设置窗口关闭。
        self._start_services()

    def _ensure_quick_search(self):
        if self.quick_search is None:
            def preview_from_search(record) -> None:
                self.window._preview_keyword = self.quick_search._entry.get().strip()
                self.window._show_preview(record)

            # 传内存配置快照，避免每次按键检索都重新读/写 config.json。
            self.quick_search = QuickSearch(
                self.root, self.repository, self.file_service,
                lambda: self.config, on_preview=preview_from_search,
                performance=self.perf,
            )
            self.quick_search._on_hide = lambda: self.window._show_preview(None)
            refresh_theme(self.root, recolor=False)
        return self.quick_search

    def _start_services(self) -> None:
        self.perf.start()
        self.tray.start()
        # SVG 图标首次栅格化在 Win7 上约 30~40ms/个；后台预热后，
        # 搜索结果上屏时主线程只复用现成 PIL 图，不再解析 SVG。
        def warm_icons() -> None:
            try:
                # 启动初期主线程正在建窗与首次检索，延后预热避免抢 CPU 造成卡顿。
                time.sleep(4.0 if self.os_info.is_win7 else 2.5)
                from .ui import icons
                keys = (
                    set(icons.TYPE_ICON_BY_EXT.values())
                    | set(icons.CATEGORY_ICON_KEY.values())
                    | {"folder", "generic"}
                )
                for size in (16, 32):
                    pixel = icons.device_size(size)
                    for index, key in enumerate(keys):
                        if self.perf.interactive_busy():
                            time.sleep(0.2)
                            continue
                        icons._render_key(key, pixel)
                        # 预热纯后台，分批让出 CPU，避免 Win7 上启动初期尖峰
                        if index % 2 == 1:
                            time.sleep(0.06 if self.os_info.is_win7 else 0.03)
            except Exception:
                pass

        threading.Thread(
            target=warm_icons, name="icon-warm", daemon=True
        ).start()
        # 旧库回填统一由单个协调线程串行执行（MD5 与正文绝不同时跑）：
        # 后台补 MD5 与正文各自全速时叠加会烧掉一个核心，Win7 上尤其明显。
        # 单线程 + 逐文件背压 + 批间休眠，把 CPU 占空比压到极低，
        # 用户交互期间完全暂停，索引在后台慢慢补齐即可。
        is_win7 = self.os_info.is_win7
        batch = 8 if is_win7 else 40
        def backfill_coordinator() -> None:
            try:
                time.sleep(5.0 if is_win7 else 3.0)  # 先让界面完全启动、可交互再开始回填
                pace = lambda: self.perf.backfill_pace(is_win7)
                md5_done = False
                content_done = False
                while not (md5_done and content_done):
                    if self.perf.interactive_busy():
                        time.sleep(0.8)
                        continue
                    if not md5_done:
                        started = time.monotonic()
                        # Win7 逐文件背压：单个大文件 MD5 就能占满一个核心，
                        # 每 5 个才休眠会让托盘恢复时前台抢不到 CPU。
                        added = self.library_service.backfill_md5(
                            limit=batch, delay=pace, per_file=is_win7
                        )
                        self.perf.log_event(
                            "backfill_md5", added=added,
                            cost=f"{time.monotonic() - started:.2f}s",
                        )
                        if added < batch:
                            md5_done = True
                    if self.perf.interactive_busy():
                        time.sleep(0.8)
                        continue
                    if not content_done:
                        started = time.monotonic()
                        added = self.content_indexer.submit_pending(batch)
                        if not added:
                            content_done = True
                        else:
                            self.content_indexer.wait_idle()
                        self.perf.log_event(
                            "backfill_content", added=added,
                            cost=f"{time.monotonic() - started:.2f}s",
                        )
                    time.sleep(self.perf.background_delay(is_win7))
            except Exception:
                pass

        threading.Thread(
            target=backfill_coordinator, name="backfill", daemon=True
        ).start()
        if not self.tray.hotkey_available:
            hint = (
                "未设置全局快捷键" if not self.config.shortcuts.get("search")
                else "全局快捷键注册失败"
            )
            self.window.set_status(f"就绪 · {hint}，可用托盘图标打开搜索")

    def _on_settings_open(self) -> None:
        self._search_suspended = True
        self.tray.suspend()
        # 若搜索框此前已经开着，先收起，免得被设置窗口的 grab 困住。
        if self.quick_search is not None:
            self.quick_search.hide()

    def _on_settings_close(self) -> None:
        self._search_suspended = False
        self.tray.resume()

    def _on_config_saved(self, config) -> None:
        self.config = config
        self.tray.set_hotkey(config.shortcuts.get("search", "alt+space"))

    def _on_workspace_changed(self, config) -> None:
        self.config = config
        self.window.set_status(
            f"已切换工作区：{self.config_service.current_workspace(config).alias}"
        )

    def shutdown(self) -> None:
        self.tray.stop()
        if self.quick_search is not None:
            self.quick_search.shutdown()
        self.perf.stop()
        self.content_indexer.shutdown()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
