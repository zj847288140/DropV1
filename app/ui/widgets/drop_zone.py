"""拖拽接收区组件：拖拽不可用时回退为文件/文件夹选择按钮。"""
from __future__ import annotations

from collections.abc import Callable

import tkinter as tk
import tkinter.ttk as ttk

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk
from tkinterdnd2 import COPY, DND_FILES

from ...archiver import normalize_dropped
from .. import theme as ui_theme
from ..theme import ACCENT, ACCENT_HOVER, BORDER, MUTED, SURFACE, SURFACE_HOVER, TEXT

HINT = (
    "将文件或文件夹拖拽至此\n\n"
    "散装文件按分类归档   ·   文件夹整体归入私有目录   ·   自动剔除依赖缓存"
)
FALLBACK_HINT = (
    "点击选择文件或文件夹开始归档\n\n"
    "兼容模式：文件按分类归档   ·   文件夹归入私有目录   ·   自动建立索引"
)


class DropZone(ctk.CTkFrame):
    def __init__(
        self,
        master: ctk.CTk,
        on_drop: Callable[[list[str]], None],
        enable_dnd: bool = True,
        on_pick_files: Callable[[], None] | None = None,
        on_pick_dirs: Callable[[], None] | None = None,
        workspace_name_provider: Callable[[], str] | None = None,
        on_history: Callable[[], None] | None = None,
        on_toggle: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(
            master,
            corner_radius=0,
            fg_color=ui_theme.c("BG"),
            border_width=0,
            height=104,
        )
        self._on_drop = on_drop
        self._enable_dnd = enable_dnd
        self._workspace_name_provider = workspace_name_provider
        self._on_toggle = on_toggle
        self._collapsed = False
        self._busy = False
        self._normal_hint = HINT if enable_dnd else FALLBACK_HINT
        self._redraw_job: str | None = None
        self._outline_size = (0, 0)

        # canvas 底色与父容器一致，圆角外侧不再露白；浅灰填充由圆角矩形 item 绘制。
        self._canvas = tk.Canvas(
            self, bg=ui_theme.c("BG"), highlightthickness=0, bd=0
        )
        self._canvas.pack(fill="both", expand=True, padx=0, pady=0)
        # 圆角浅灰填充：用 PIL 圆角图贴到 canvas，四角随容器圆角消失，不再露白。
        self._fill_photo = None
        self._fill = self._canvas.create_image(
            0, 0, anchor="nw", tags="sd_fill"
        )
        # 用多个 line 段绘制圆角矩形：直线保持笔直，只有四角是圆弧，
        # 避免 create_polygon(smooth=True) 把整条边画成曲线。
        self._outline = [
            self._canvas.create_line(
                0, 0, 0, 0, fill=ui_theme.c("BORDER"), dash=(4, 3),
                tags="sd_outline"
            )
            for _ in range(4 + 4 * 6)
        ]
        self._canvas.bind("<Configure>", self._on_canvas_configure)

        self._hint = ctk.CTkLabel(
            self,
            text=self._normal_hint,
            font=ui_theme.font(12),
            justify="center",
            fg_color=ui_theme.c("DROP_BG"),
            text_color=ui_theme.c("MUTED"),
        )
        self._hint.place(relx=0.5, rely=0.55 if enable_dnd else 0.4, anchor="center")

        self._progress = ttk.Progressbar(
            self, orient="horizontal", mode="determinate", maximum=100
        )
        self._progress.place(relx=0.5, rely=0.78, relwidth=0.72, anchor="center")
        self._progress.place_forget()

        # 折叠态：只保留一条细横幅，仍接收拖入；点击横幅或右侧按钮即可展开。
        self._compact = ctk.CTkLabel(
            self, text="拖拽文件至此归档（已收起）", font=ui_theme.font(11),
            text_color=ui_theme.c("MUTED"),
            fg_color=ui_theme.c("DROP_BG"), cursor="hand2",
        )
        self._compact.place_forget()
        self._compact.bind("<Button-1>", lambda event: self._toggle_collapsed())
        self.bind("<Button-1>", self._on_frame_click)

        self._toggle = ctk.CTkButton(
            self, text="收起", width=48, height=24, corner_radius=6,
            fg_color=ui_theme.c("SURFACE"), hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT"), border_width=0,
            font=ui_theme.font(11),
            command=self._toggle_collapsed,
        )
        self._toggle.place(relx=0.97, rely=0.5, anchor="e")

        self._context_menu = tk.Menu(self, tearoff=0)
        if on_history:
            self._context_menu.add_command(label="查看拖拽历史", command=on_history)
        for widget in (self, self._canvas, self._hint):
            widget.bind("<Button-3>", self._show_context_menu)

        self._apply_theme_colors()
        ui_theme.register_theme_refresh(self._apply_theme_colors)

        if enable_dnd:
            for widget in (self, self._canvas, self._hint):
                if hasattr(widget, "drop_target_register"):
                    widget.drop_target_register(DND_FILES)
                    widget.dnd_bind("<<Drop>>", self._handle_drop)
                    widget.dnd_bind("<<DropEnter>>", self._handle_enter)
                    widget.dnd_bind("<<DropLeave>>", self._handle_leave)
        else:
            buttons = ctk.CTkFrame(self, fg_color="transparent")
            buttons.place(relx=0.5, rely=0.72, anchor="center")
            if on_pick_files:
                ui_theme.SolidButton(
                    buttons, text="选择文件…", width=110, height=32, command=on_pick_files,
                    fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
                    text_color=ui_theme.c("BRAND_TEXT"),
                ).pack(side="left", padx=(0, 8))
            if on_pick_dirs:
                ui_theme.SolidButton(
                    buttons, text="选择文件夹…", width=120, height=32, command=on_pick_dirs,
                    fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
                    text_color=ui_theme.c("BRAND_TEXT"),
                ).pack(side="left")

    def _workspace_name(self) -> str:
        if self._workspace_name_provider is None:
            return "当前工作区"
        return self._workspace_name_provider() or "当前工作区"

    def refresh_workspace_hint(self) -> None:
        self._hint.configure(text=self._normal_hint)
        if self._collapsed:
            self._compact.configure(text="拖拽文件至此归档（已收起）")

    def _apply_theme_colors(self) -> None:
        try:
            self._canvas.configure(bg=ui_theme.c("BG"))
            # 主题切换后重画圆角填充色（构造初期尺寸为 1 时跳过，等 Configure 事件）。
            cw, ch = self._canvas.winfo_width(), self._canvas.winfo_height()
            if cw >= 4 and ch >= 4:
                self._paint_fill(cw, ch)
            self._canvas.itemconfigure("sd_outline", fill=ui_theme.c("BORDER"))
            self._hint.configure(
                fg_color=ui_theme.c("DROP_BG"),
                text_color=ui_theme.c("MUTED"),
            )
            self._compact.configure(text_color=ui_theme.c("MUTED"))
            self._toggle.configure(
                fg_color=ui_theme.c("SURFACE"),
                hover_color=ui_theme.c("SURFACE_3"),
                text_color=ui_theme.c("TEXT"),
            )
        except tk.TclError:
            pass

    def _toggle_collapsed(self) -> None:
        self.set_collapsed(not self._collapsed)

    def _on_frame_click(self, event) -> None:
        if self._collapsed:
            self.set_collapsed(False)

    def set_collapsed(self, collapsed: bool, notify: bool = True) -> None:
        """切换折叠态；折叠后仅留细横幅，布局高度由主窗口联动。"""
        collapsed = bool(collapsed)
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        if collapsed:
            self._canvas.pack_forget()
            self._hint.place_forget()
            self._progress.place_forget()
            self._compact.configure(text="拖拽文件至此归档（已收起）")
            self._compact.place(relx=0.5, rely=0.5, anchor="center")
            self._toggle.configure(text="展开")
        else:
            self._compact.place_forget()
            self._canvas.pack(fill="both", expand=True, padx=10, pady=8)
            self._hint.place(
                relx=0.5, rely=0.4 if self._enable_dnd else 0.28, anchor="center"
            )
            self._hint.configure(text=self._normal_hint)
            self._toggle.configure(text="收起")
            if self._busy:
                self._progress.place(relx=0.5, rely=0.78, relwidth=0.72, anchor="center")
        self._compact.lift()
        self._toggle.lift()
        if notify and self._on_toggle is not None:
            self._on_toggle(collapsed)

    def is_collapsed(self) -> bool:
        return self._collapsed

    def _on_canvas_configure(self, event) -> None:
        # 缩放时 Configure 会高频触发，合并到 idle 只重绘一次，避免闪动。
        if self._redraw_job is not None:
            try:
                self.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
        width, height = event.width, event.height
        self._redraw_job = self.after_idle(
            lambda: self._redraw_size(width, height)
        )

    def _paint_fill(self, width: int, height: int) -> None:
        """画一块圆角浅灰填充：四角透明露出 BG 底，消除白色直角楔形。"""
        if width < 4 or height < 4:
            return
        fill_color = ui_theme.c("DROP_BG")
        rgba = tuple(int(fill_color[i:i + 2], 16) for i in (1, 3, 5)) + (255,)
        pad = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(pad)
        draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=12, fill=rgba)
        self._fill_photo = ImageTk.PhotoImage(pad)
        self._canvas.itemconfigure(self._fill, image=self._fill_photo)
        self._canvas.tag_lower(self._fill)

    def _redraw_size(self, width: int, height: int) -> None:
        self._redraw_job = None
        if (width, height) == self._outline_size:
            return
        self._outline_size = (width, height)
        self._paint_fill(width, height)
        x0, y0 = 3, 3
        x1, y1 = width - 3, height - 3
        if x1 <= x0 or y1 <= y0:
            return
        radius = 12
        # 4 条直线 + 4 段圆弧（折线近似），直线绝对笔直。
        import math

        segments = [
            (x0 + radius, y0, x1 - radius, y0),
            (x1, y0 + radius, x1, y1 - radius),
            (x1 - radius, y1, x0 + radius, y1),
            (x0, y1 - radius, x0, y0 + radius),
        ]
        corners = [
            (x1 - radius, y0 + radius, -90, 0),
            (x1 - radius, y1 - radius, 0, 90),
            (x0 + radius, y1 - radius, 90, 180),
            (x0 + radius, y0 + radius, 180, 270),
        ]
        steps = 6
        points = []
        for cx, cy, start, end in corners:
            arc = [
                (
                    cx + radius * math.cos(math.radians(start + (end - start) * i / steps)),
                    cy + radius * math.sin(math.radians(start + (end - start) * i / steps)),
                )
                for i in range(steps + 1)
            ]
            points.append(arc)
        all_segments = list(segments)
        for arc in points:
            for i in range(len(arc) - 1):
                all_segments.append((arc[i][0], arc[i][1], arc[i + 1][0], arc[i + 1][1]))
        for item, coords in zip(self._outline, all_segments):
            self._canvas.coords(item, *coords)

    def set_busy(self, busy: bool, percent: float = 0) -> None:
        """大文件夹移动期间阻止重复拖入，并给出可见反馈。"""
        self._busy = busy
        if busy:
            if self._collapsed:
                self.set_collapsed(False)
            self._progress["value"] = max(0, min(100, float(percent)))
            self._progress.place(relx=0.5, rely=0.78, relwidth=0.72, anchor="center")
            self._hint.configure(text="正在准备归档…")
        else:
            self._progress.place_forget()
            self._hint.configure(text=self._normal_hint)

    def set_progress(self, value: float) -> None:
        """只显示百分比，明细由独立弹窗查看。"""
        value = max(0, min(100, float(value)))
        self._busy = True
        self._progress["value"] = value
        self._progress.place(relx=0.5, rely=0.78, relwidth=0.72, anchor="center")
        self._hint.configure(text=f"正在归档… {int(value)}%")

    def set_status(self, text: str) -> None:
        """总量未知时显示当前动作，不显示误导性的 0%。"""
        self._busy = True
        self._progress.place(relx=0.5, rely=0.78, relwidth=0.72, anchor="center")
        self._hint.configure(text=text)

    def _show_context_menu(self, event) -> str:
        try:
            if self._context_menu.index("end") is not None:
                self._context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._context_menu.grab_release()
        return "break"

    def _handle_drop(self, event) -> str:
        if self._collapsed:
            self.set_collapsed(False)
        else:
            self._canvas.itemconfigure("sd_outline", fill=ui_theme.c("BORDER"))
        if self._busy:
            return COPY
        raw_paths = list(self.tk.splitlist(event.data))
        # 在这里完成 tkdnd 字符串 -> 本地路径的转换，业务层只接收干净路径
        self._on_drop([normalize_dropped(raw) for raw in raw_paths])
        return COPY

    def _handle_enter(self, event) -> str:
        if self._collapsed:
            self._compact.configure(text=f"松手归档至 {self._workspace_name()}")
            self._compact.configure(text_color=ui_theme.c("TEXT"))
        else:
            self._canvas.itemconfigure("sd_outline", fill=ui_theme.c("MUTED"))
            self._hint.configure(text=f"松手归档至 {self._workspace_name()}")
        return COPY

    def _handle_leave(self, event) -> None:
        if self._collapsed:
            self._compact.configure(text="拖拽文件至此归档（已收起）")
            self._compact.configure(text_color=ui_theme.c("MUTED"))
        else:
            self._canvas.itemconfigure("sd_outline", fill=ui_theme.c("BORDER"))
            self._hint.configure(text=self._normal_hint)
