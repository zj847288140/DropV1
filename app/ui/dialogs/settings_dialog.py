"""设置对话框：常规 / 工作区 / 分类规则三页，窗口居中于主界面。

本类只负责页面组装与配置落盘；工作区编辑委托给 WorkspaceEditor，
初始化整理动作通过回调交给主窗口，避免业务耦合。
"""
from __future__ import annotations

from collections.abc import Callable

import customtkinter as ctk
import tkinter as tk
from tkinter import messagebox

from ...config import (
    ACCENT_NAMES,
    DEFAULT_ACCENT,
    DEFAULT_FONT_FAMILY,
    DEFAULT_FONT_SIZE,
    DEFAULT_PRIVATE_DIR,
    DEFAULT_SHORTCUTS,
    DEFAULT_THEME,
    DEFAULT_UI_DENSITY,
    FONT_FAMILIES,
    FONT_SIZES,
    THEME_NAMES,
    UI_DENSITIES,
    AppConfig,
    ConfigService,
    workspace_key,
)
from ...hotkey import normalize
from .. import theme as ui_theme
from ..theme import theme_label
from ..widgets.rule_editor import RuleEditor
from ..widgets.shortcut_entry import ShortcutCaptureEntry
from ..widgets.workspace_editor import WorkspaceEditor


class SettingsDialog(ctk.CTkToplevel):
    def __init__(
        self,
        master: ctk.CTk,
        config: AppConfig,
        config_service: ConfigService,
        on_init: Callable[[str], None] | None = None,
        on_restore: Callable[[str], None] | None = None,
        category_service=None,
    ) -> None:
        super().__init__(master)
        from ..icons import apply_window_icon
        apply_window_icon(self)
        self.title("设置")
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self._config_service = config_service
        self._initial_config = config
        self._category_service = category_service
        self.moved_count = 0
        self.result: AppConfig | None = None
        width, height = 760, 600
        master.update_idletasks()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")

        pad = ui_theme.PAD
        self.configure(fg_color=ui_theme.c("BG"))
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        nav = ctk.CTkFrame(
            self, width=160, corner_radius=10,
            fg_color=ui_theme.c("SURFACE_2"), border_width=0,
        )
        nav.grid(row=0, column=0, sticky="nsw", padx=pad, pady=pad)
        nav.grid_propagate(False)
        ctk.CTkLabel(
            nav, text="设置项", font=ui_theme.font(12, "bold"),
            text_color=ui_theme.c("TEXT"),
        ).pack(anchor="w", padx=ui_theme.INNER_PAD, pady=ui_theme.INNER_PAD)

        content = ctk.CTkFrame(
            self, corner_radius=10,
            fg_color=ui_theme.c("SURFACE"), border_width=0,
        )
        content.grid(row=0, column=1, sticky="nsew", padx=(0, pad), pady=pad)
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(0, weight=1)

        self._pages: dict[str, ctk.CTkFrame] = {}
        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        for key, label in (
            ("general", "常规"),
            ("appearance", "外观"),
            ("workspace", "工作区"),
            ("rules", "分类规则"),
        ):
            button = ui_theme.SolidButton(
                nav, text=label, width=136, height=36, anchor="w",
                command=lambda page=key: self._show(page),
                fg_color=ui_theme.c("SURFACE"), hover_color=ui_theme.c("SURFACE_3"),
                text_color=ui_theme.c("TEXT_SECONDARY"), corner_radius=8,
                font=ui_theme.font(12),
            )
            button.pack(padx=ui_theme.INNER_PAD, pady=3)
            self._nav_buttons[key] = button
            page = ctk.CTkFrame(content, fg_color="transparent")
            page.grid(row=0, column=0, sticky="nsew",
                      padx=ui_theme.INNER_PAD + 2, pady=ui_theme.INNER_PAD + 2)
            self._pages[key] = page

        self._build_general(config)
        self._build_appearance(config)
        self._build_workspace(config, on_init, on_restore)
        self._build_rules(config)

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=1, column=0, columnspan=2, sticky="e", padx=pad, pady=(0, pad))
        ui_theme.SolidButton(
            buttons, text="取消", width=80, height=36,
            fg_color=ui_theme.c("SURFACE_3"), hover_color=ui_theme.c("BORDER"),
            text_color=ui_theme.c("TEXT"), command=self._cancel, corner_radius=8,
        ).pack(side="left", padx=(0, 8))
        ui_theme.SolidButton(
            buttons, text="保存", width=80, height=36, command=self._confirm,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
        ).pack(side="left")

        self._show("general")
        self.grab_set()

    def _show(self, key: str) -> None:
        self._pages[key].tkraise()
        for page_key, button in self._nav_buttons.items():
            active = page_key == key
            button.configure(
                fg_color=ui_theme.c("NAV_SELECTED") if active else ui_theme.c("SURFACE"),
                border_color=ui_theme.c("BORDER"),
                text_color=ui_theme.c("TEXT") if active else ui_theme.c("TEXT_SECONDARY"),
            )

    def _add_reset_bar(self, page_key: str, command) -> None:
        bar = ctk.CTkFrame(self._pages[page_key], fg_color="transparent")
        bar.pack(fill="x", side="bottom", pady=(12, 0))
        ui_theme.SolidButton(
            bar, text="还原默认", width=96, height=32, command=command,
            fg_color=ui_theme.c("SURFACE"), hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT_SECONDARY"), corner_radius=8,
            font=ui_theme.font(12),
        ).pack(side="right")

    def _lock_private(self) -> None:
        self._private_entry.configure(state="readonly")
        if getattr(self, "_private_lock", None) is not None:
            self._private_lock.configure(text="🔒", text_color=ui_theme.c("MUTED"))

    def _unlock_private(self) -> None:
        self._private_entry.configure(state="normal")
        if getattr(self, "_private_lock", None) is not None:
            self._private_lock.configure(text="🔓", text_color=ui_theme.c("ACCENT"))
        self._private_entry.focus_set()

    def _toggle_private_lock(self, event=None) -> None:
        if str(self._private_entry.cget("state")) == "readonly":
            self._unlock_private()
        else:
            self._lock_private()

    def _show_private_menu(self, event) -> None:
        try:
            self._private_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._private_menu.grab_release()

    def _reset_general(self) -> None:
        self._private_var.set(DEFAULT_PRIVATE_DIR)
        self._hotkey_var.set(DEFAULT_SHORTCUTS["search"])
        self._lock_private()

    def _reset_appearance(self) -> None:
        self._theme_var.set(theme_label(DEFAULT_THEME))
        self._font_var.set(DEFAULT_FONT_FAMILY)
        self._font_size_var.set(str(DEFAULT_FONT_SIZE))
        self._density_var.set(DEFAULT_UI_DENSITY)
        self._accent_var.set(DEFAULT_ACCENT)

    def _reset_rules(self) -> None:
        self._rule_editor.reset()

    def _build_general(self, config: AppConfig) -> None:
        """常规页：私有目录名、快捷键。"""
        page = self._pages["general"]
        ctk.CTkLabel(
            page, text="私有目录名（文件夹统一存放）",
            font=ui_theme.font(12, "bold"),
        ).pack(anchor="w", pady=(0, 8))
        self._private_var = ctk.StringVar(value=config.private_dir)
        # 默认只读：点锁图标或右键输入框解锁；改名只改导航显示名，不动磁盘目录。
        private_row = ctk.CTkFrame(page, fg_color="transparent")
        private_row.pack(anchor="w", pady=(6, 0))
        self._private_entry = ctk.CTkEntry(
            private_row, textvariable=self._private_var, width=210, height=36,
            corner_radius=8, font=ui_theme.font(12),
            fg_color=ui_theme.c("SURFACE"),
            text_color=ui_theme.c("TEXT"),
            border_color=ui_theme.c("BORDER"),
        )
        self._private_entry.pack(side="left")
        self._private_lock = ctk.CTkLabel(
            private_row, text="🔒", width=26, height=36,
            font=ui_theme.font(14), text_color=ui_theme.c("MUTED"),
            cursor="hand2",
        )
        self._private_lock.pack(side="left", padx=(4, 0))
        self._private_lock.bind("<Button-1>", self._toggle_private_lock)
        self._private_menu = tk.Menu(self, tearoff=0)
        ui_theme.style_menu(self._private_menu)
        self._private_menu.add_command(label="解锁以修改", command=self._unlock_private)
        self._private_menu.add_command(label="恢复只读", command=self._lock_private)
        self._private_entry.bind("<Button-3>", self._show_private_menu)
        self._lock_private()
        ctk.CTkLabel(
            page,
            text="点锁图标或右键输入框可解锁修改；改名只更新导航栏显示，不会重命名磁盘目录或改动已索引文件路径。",
            font=ui_theme.font(12), text_color=ui_theme.c("MUTED"), justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(4, 0))

        ctk.CTkLabel(
            page, text="全局快捷键", font=ui_theme.font(12, "bold")
        ).pack(anchor="w", pady=(22, 8))
        ctk.CTkLabel(page, text="唤出快捷搜索", font=ui_theme.font(12)).pack(anchor="w")
        self._hotkey_var = ctk.StringVar(
            value=config.shortcuts.get("search", "alt+space")
        )
        ShortcutCaptureEntry(
            page, variable=self._hotkey_var, width=240,
            fg_color=ui_theme.c("SURFACE"),
            text_color=ui_theme.c("TEXT"),
            border_color=ui_theme.c("BORDER"),
            font=ui_theme.font(12),
        ).pack(anchor="w", pady=(6, 0))
        ctk.CTkLabel(
            page, text="点击输入框后直接按下组合键，例如 Ctrl + Shift + F；Esc 取消，Backspace 清除（留空则不启用快捷键）。保存后立即生效。",
            font=ui_theme.font(12), text_color=ui_theme.c("MUTED"),
        ).pack(anchor="w", pady=(8, 0))
        self._add_reset_bar("general", self._reset_general)

    def _build_appearance(self, config: AppConfig) -> None:
        """外观页：主题、字体、字号、界面密度与强调色。"""
        page = self._pages["appearance"]

        def section(text: str, top: int = 0) -> None:
            if top:
                ctk.CTkFrame(
                    page, height=1, fg_color=ui_theme.c("DIVIDER"),
                    corner_radius=0,
                ).pack(fill="x", pady=(top - 8, 8))
            ctk.CTkLabel(
                page, text=text,
                font=ui_theme.font(12, "bold"),
                text_color=ui_theme.c("TEXT"),
            ).pack(anchor="w", pady=(0, 10))

        section("界面主题")
        self._theme_var = ctk.StringVar(value=theme_label(config.theme))
        ui_theme.BorderedOptionMenu(
            page, variable=self._theme_var,
            values=[theme_label(name) for name in THEME_NAMES], width=240,
        ).pack(anchor="w")
        ctk.CTkLabel(
            page, text="保存后立即生效", font=ui_theme.font(12),
            text_color=ui_theme.c("MUTED"),
        ).pack(anchor="w", pady=(6, 0))

        section("字体与字号", top=20)
        ctk.CTkLabel(page, text="界面字体", font=ui_theme.font(12),
                     text_color=ui_theme.c("MUTED")).pack(anchor="w")
        self._font_var = ctk.StringVar(value=config.font_family)
        ui_theme.BorderedOptionMenu(
            page, variable=self._font_var,
            values=list(FONT_FAMILIES), width=240,
        ).pack(anchor="w", pady=(4, 12))

        ctk.CTkLabel(page, text="字号", font=ui_theme.font(12),
                     text_color=ui_theme.c("MUTED")).pack(anchor="w")
        self._font_size_var = ctk.StringVar(value=str(config.font_size))
        ui_theme.BorderedOptionMenu(
            page, variable=self._font_size_var,
            values=[str(size) for size in FONT_SIZES], width=240,
        ).pack(anchor="w", pady=(4, 0))

        section("界面密度", top=24)
        self._density_var = ctk.StringVar(value=config.ui_density)
        ctk.CTkSegmentedButton(
            page, values=list(UI_DENSITIES), variable=self._density_var,
            fg_color=ui_theme.c("SURFACE_2"),
            selected_color=ui_theme.c("NAV_SELECTED"),
            selected_hover_color=ui_theme.c("BORDER"),
            unselected_color=ui_theme.c("SURFACE_2"),
            unselected_hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT"), corner_radius=8,
            font=ui_theme.font(12),
        ).pack(anchor="w")

        section("强调色", top=24)
        self._accent_var = ctk.StringVar(value=config.accent)
        ui_theme.BorderedOptionMenu(
            page, variable=self._accent_var,
            values=list(ACCENT_NAMES), width=240,
        ).pack(anchor="w")

        ctk.CTkLabel(
            page, text="外观设置保存后立即生效",
            font=ui_theme.font(12), text_color=ui_theme.c("MUTED"),
        ).pack(anchor="w", pady=(20, 0))
        self._add_reset_bar("appearance", self._reset_appearance)

    def _build_workspace(
        self, config: AppConfig,
        on_init: Callable[[str], None] | None,
        on_restore: Callable[[str], None] | None,
    ) -> None:
        """工作区页委托给独立组件，设置页不感知编辑细节。"""
        # 初始化/还原会关闭本对话框，再把目标工作区路径交给主窗口执行。
        def request_init(path: str) -> None:
            self.destroy()
            if on_init:
                on_init(path)

        def request_restore(path: str) -> None:
            self.destroy()
            if on_restore:
                on_restore(path)

        self._workspace_editor = WorkspaceEditor(
            self._pages["workspace"], config, self._config_service,
            on_init=request_init, on_restore=request_restore,
        )
        self._workspace_editor.pack(fill="both", expand=True)

    def _build_rules(self, config: AppConfig) -> None:
        """分类规则页：可视化管理各分类目录及其包含的后缀。"""
        self._rule_editor = RuleEditor(
            self._pages["rules"], config, category_service=self._category_service
        )
        self._rule_editor.pack(fill="both", expand=True)
        self._add_reset_bar("rules", self._reset_rules)

    def _confirm(self) -> None:
        """校验输入、合并工作区与分类规则改动并保存配置。"""
        rules = self._rule_editor.rules
        category_dirs = self._rule_editor.category_dirs

        workspace_config = self._workspace_editor.config

        labels = {theme_label(name): name for name in THEME_NAMES}
        config = AppConfig(
            archive_dir=workspace_config.archive_dir,
            workspaces=list(workspace_config.workspaces),
            current_workspace_path=workspace_config.current_workspace_path,
            default_workspace_path=workspace_config.default_workspace_path,
            classify_rules=rules,
            classify_strategy=workspace_config.classify_strategy,
            theme=labels.get(self._theme_var.get(), THEME_NAMES[0]),
            shortcuts={"search": normalize(self._hotkey_var.get())},
            private_dir=self._private_var.get().strip() or DEFAULT_PRIVATE_DIR,
            private_dir_physical=workspace_config.private_dir_physical,
            category_dirs=category_dirs,
            font_family=self._font_var.get(),
            font_size=int(self._font_size_var.get()),
            ui_density=self._density_var.get(),
            accent=self._accent_var.get(),
            auto_preview=workspace_config.auto_preview,
        )
        try:
            self._config_service.save(config)
        except (ValueError, OSError) as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return
        # 分类规则或目录名有变动时，同步磁盘目录与索引；切换工作区不处理旧目录。
        if self._category_service is not None and workspace_key(
            self._initial_config.archive_dir
        ) == workspace_key(config.archive_dir):
            try:
                self.moved_count = self._category_service.apply_changes(
                    self._initial_config, config
                )
            except OSError as exc:
                messagebox.showwarning(
                    "目录同步未完成",
                    f"配置已保存，但部分目录/文件移动失败：{exc}\n"
                    "可点击「文件 → 同步」按最新规则重新整理。",
                    parent=self,
                )
        self.result = config
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()

    @classmethod
    def ask(
        cls,
        master: ctk.CTk,
        config: AppConfig,
        config_service: ConfigService,
        on_init: Callable[[str], None] | None = None,
        on_restore: Callable[[str], None] | None = None,
        category_service=None,
    ) -> AppConfig | None:
        dialog = cls(
            master, config, config_service, on_init, on_restore, category_service
        )
        dialog.wait_window()
        return dialog.result
