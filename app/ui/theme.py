"""全局主题变量与换肤（浅色 / 深色两套）。

设计参考 Notion / Windows 11 / 飞书：
- 背景层 BG 与卡片层 SURFACE 分离，形成容器感
- 中性灰主按钮 + 浅灰选中态，文字层级清晰
- 所有颜色集中为语义令牌，运行时通过 c(key) 动态取值
"""
from __future__ import annotations

import sys
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable

import customtkinter as ctk

# 全局 THEME 字典：包含所有颜色变量，两套主题键完全一致。
THEME: dict[str, dict[str, str]] = {
    "light": {
        "label": "浅色", "mode": "light",
        # 空间层级：背景比卡片略深，靠色差让白卡片自然浮起（不靠硬边框）
        "BG": "#F2F3F5",              # 窗口最外层底色
        "TITLE_BAR": "#E8EAEC",       # 顶栏：比窗口底略深，压住整体轮廓
        "SURFACE": "#FFFFFF",         # 右侧主区 / 白色卡片
        "SURFACE_2": "#F7F8FA",       # 侧边栏 / 次级控件中性浅灰
        "SURFACE_3": "#ECEEF1",       # hover 次级
        "BORDER": "#D5DCE5",          # 控件边框 / 拖拽区边框
        "DIVIDER": "#D5DCE5",         # 内部分隔线
        "TOP_BORDER": "#D5DCE5",      # 顶栏下沿：1px 极浅细线
        "LIST_BG": "#FFFFFF",         # 文件列表区：与数据行/卡片统一纯白，消除列右侧与底部灰带
        "DROP_BG": "#F8F8F8",         # 拖拽区底色
        "HEADING": "#F0F1F3",         # 列表表头底色
        "ROW_HOVER": "#F3F4F5",       # 列表行 hover
        # 文字层级（冷调灰阶）
        "TEXT": "#1E293B",            # 主文字
        "TEXT_SECONDARY": "#64748B",  # 次要文字
        "MUTED": "#64748B",           # 次要文字
        "MUTED_LIGHT": "#94A3B8",     # 弱化文字
        # 品牌与状态（默认改石墨灰，整体不用蓝色）
        "BRAND": "#64748B",
        "BRAND_HOVER": "#475569",
        "BRAND_TEXT": "#FFFFFF",      # 主按钮白字
        "SELECTED": "#E4E6EA",        # 选中项 / 选中行
        "SELECTED_BORDER": "#D5DCE5",  # 卡片描边
        "SELECTED_TEXT": "#1E293B",
        "NAV_SELECTED": "#E4E6EA",    # 侧边栏选中
        "NAV_SELECTED_TEXT": "#1E293B",
        # 表头悬停与选中态同族灰
        "HEADING_HOVER": "#E4E6EA",
        "HEADING_HOVER_TEXT": "#1E293B",
        "DANGER": "#DC2626",
        "DANGER_HOVER": "#B91C1C",
        "SUCCESS": "#16A34A",
        # 功能色
        "HIT": "#E8EAED",             # 列表命中中性灰底
        "HIT_TEXT": "#1E293B",
        "PREVIEW_HIT_BG": "#FFC93C",  # 预览窗口关键词高亮：加深，一眼可辨
        "PREVIEW_HIT_TEXT": "#1F2937",
        "ROW_ODD": "#FFFFFF",
        "ROW_EVEN": "#F8F8F8",
        "CODE_BG": "#F4F5F6",
        "SCROLL_TRACK": "#ECEEF0",
        "SCROLL_BTN": "#AEB2B8",
        "SCROLL_HOVER": "#868B93",
    },
    "dark": {
        "label": "深色", "mode": "dark",
        "BG": "#14171C",
        "TITLE_BAR": "#15181E",
        "SURFACE": "#1E2229",
        "SURFACE_2": "#191D24",
        "SURFACE_3": "#272D37",
        "BORDER": "#303742",
        "DIVIDER": "#2B313B",
        "TOP_BORDER": "#3F4754",      # 顶栏下沿描边
        "LIST_BG": "#1E2229",
        "DROP_BG": "#1C2027",         # 拖拽区底色
        "HEADING": "#242A33",         # 列表表头底色
        "ROW_HOVER": "#262C35",       # 列表行 hover
        "TEXT": "#E8EDF5",
        "TEXT_SECONDARY": "#CED7E4",
        "MUTED": "#9AA6B5",
        "MUTED_LIGHT": "#64748B",     # 弱化文字
        "BRAND": "#94A3B8",           # 默认灰，整体不用蓝
        "BRAND_HOVER": "#CBD5E1",
        "BRAND_TEXT": "#14171C",
        "SELECTED": "#343A45",
        "SELECTED_BORDER": "#5A6270",
        "SELECTED_TEXT": "#E8EDF5",
        "NAV_SELECTED": "#343B47",
        "NAV_SELECTED_TEXT": "#E8EDF5",
        "HEADING_HOVER": "#2E343F",
        "HEADING_HOVER_TEXT": "#E8EDF5",
        "DANGER": "#F87171",
        "DANGER_HOVER": "#EF4444",
        "SUCCESS": "#4ADE80",
        "HIT": "#F59E0B",
        "HIT_TEXT": "#1F2937",
        "PREVIEW_HIT_BG": "#F59E0B",
        "PREVIEW_HIT_TEXT": "#1F2937",
        "ROW_ODD": "#1F2229",
        "ROW_EVEN": "#242831",
        "CODE_BG": "#191C22",
        "SCROLL_TRACK": "#20242B",
        "SCROLL_BTN": "#9AA5B4",
        "SCROLL_HOVER": "#C3CCD9",
    },
}

# 兼容旧主题名：老配置里的名字映射到新的两套。
_LEGACY = {
    "clean_light": "light",
    "geek_dark": "dark",
    "eye_care": "dark",
    "cyber_purple": "dark",
}

# 兼容旧代码的 THEMES 引用
THEMES = THEME

COLOR_KEYS = tuple(key for key in THEME["light"] if key not in ("label", "mode"))

# 全应用统一间距：主窗口与所有弹窗共用，避免各窗口灰底露出宽度不一致。
PAD = 6           # 窗口外边距 / 卡片间距：灰底只留一道细缝
INNER_PAD = 8     # 卡片内边距
RADIUS = 12       # 全局统一圆角

_current: str = "light"
_palette = dict(THEME[_current])

# 兼容旧代码的模块级常量（新代码请用 c(key)）。
BG = _palette["BG"]
SURFACE = _palette["SURFACE"]
SURFACE_HOVER = _palette["SURFACE_3"]
BORDER = _palette["BORDER"]
TEXT = _palette["TEXT"]
MUTED = _palette["MUTED"]
ACCENT = _palette["BRAND"]
ACCENT_HOVER = _palette["BRAND_HOVER"]
BRAND = _palette["BRAND"]
BRAND_HOVER = _palette["BRAND_HOVER"]
DANGER = _palette["DANGER"]
DANGER_HOVER = _palette["DANGER_HOVER"]
SUCCESS = _palette["SUCCESS"]
SELECTED = _palette["SELECTED"]
HIGHLIGHT = _palette["HIT"]
HIT_BG = _palette["HIT"]
HIT_COLOR = _palette["HIT"]
HIT_TEXT = _palette["HIT_TEXT"]
READER_BG = _palette["SURFACE"]
READER_TEXT = _palette["TEXT"]
READER_MUTED = _palette["MUTED"]
READER_ACCENT = _palette["BRAND"]

_THEME_REFRESH: list[Callable[[], None]] = []
# 强调色控件注册表：(控件, 颜色角色) 角色为 fg_color / hover_color / border_color / text_color
_ACCENT_WIDGETS: list[tuple[object, tuple[str, ...]]] = []

# 强调色可选方案（叠加在当前主题上）
ACCENTS: dict[str, dict[str, str]] = {
    "品牌蓝": {"light": "#2563EB", "dark": "#3B82F6", "hover_l": "#1D4ED8", "hover_d": "#60A5FA"},
    "青绿": {"light": "#0D9488", "dark": "#2DD4BF", "hover_l": "#0F766E", "hover_d": "#5EEAD4"},
    "紫罗兰": {"light": "#7C3AED", "dark": "#A78BFA", "hover_l": "#6D28D9", "hover_d": "#C4B5FD"},
    "石墨": {"light": "#64748B", "dark": "#94A3B8", "hover_l": "#475569", "hover_d": "#CBD5E1"},
}

_font_family = "微软雅黑"
_font_size = 11
_font_offset = 0
_dpi_scale = 1.0
_density = "标准"
_density_scale = {"紧凑": 0.92, "标准": 1.0, "宽松": 1.08}
_rowheight_scale = {"紧凑": 28, "标准": 34, "宽松": 40}
_accent = "石墨"

_BaseCTkFont = ctk.CTkFont
_tracked_fonts: list = []


def _detect_legacy_border() -> bool:
    """Windows 7 及更早系统：画布 1px 描边在 100% 缩放下几乎看不见。"""
    try:
        version = sys.getwindowsversion()
    except Exception:
        return False
    return (int(version.major), int(version.minor)) <= (6, 1)


_LEGACY_BORDER = _detect_legacy_border()


def hairline() -> int:
    """描边宽度：Win7 用 2px 保证可见，其余系统保持 1px 细线。"""
    return 2 if _LEGACY_BORDER else 1


def _scaled_size(size: int | None) -> int:
    if size is None:
        return _font_size
    return max(8, size + _font_offset)


def set_dpi_scale(scale: float) -> None:
    """记录当前屏幕 DPI 倍率，供原生 tk/ttk 字体使用，保证与 CTk 一致。"""
    global _dpi_scale
    _dpi_scale = max(0.8, min(float(scale), 2.5))


def tk_font(size: int | None = None, weight: str = "normal") -> tuple[str, int, str]:
    """原生 tk/ttk 控件统一字体。

    用正数字号（点）：Windows GDI 会按点阵映射并用 ClearType 渲染，
    Win7 上比负号像素字体明显更清晰。CTk 内部仍用像素，两者视觉大小
    经 DPI 倍率校准后一致。
    """
    pt = max(9, round(_scaled_size(size) * _dpi_scale))
    return (_font_family, pt, weight)


class _ThemedCTkFont(_BaseCTkFont):
    """应用内所有字体统一经过这里，自动套用用户字体族与字号偏移。"""

    def __init__(self, family=None, size=None, weight=None, **kwargs):
        self._sd_base_size = size
        super().__init__(
            family=family or _font_family,
            size=_scaled_size(size),
            weight=weight,
            **kwargs,
        )
        _tracked_fonts.append(self)


def font(size: int | None = None, weight: str | None = None) -> ctk.CTkFont:
    """按用户字体/字号设置生成字体，size 为 UI 基准值。"""
    return _ThemedCTkFont(size=size, weight=weight or "normal")


def install_font_patch() -> None:
    """让整个应用里的 ctk.CTkFont(...) 自动使用用户外观设置。"""
    ctk.CTkFont = _ThemedCTkFont


def refresh_fonts() -> None:
    """更新已创建字体的字体族/字号，CTk 回调会同步刷新所有控件。"""
    for item in list(_tracked_fonts):
        try:
            item.configure(family=_font_family, size=_scaled_size(item._sd_base_size))
        except Exception:
            try:
                _tracked_fonts.remove(item)
            except ValueError:
                pass


class SolidButton(ctk.CTkButton):
    """无描边按钮：靠浅灰填充与圆角形成 iOS 式轻量层级。"""

    def __init__(self, master, **kwargs):
        kwargs.setdefault("corner_radius", 8)
        kwargs.setdefault("border_width", 0)
        kwargs.setdefault("font", ctk.CTkFont(size=12))
        super().__init__(master, **kwargs)


class BorderedOptionMenu(SolidButton):
    """按钮式下拉：外观与普通按钮完全一致，只是右侧多一个下拉箭头。

    继承 SolidButton 保证背景/圆角/描边/字体与相邻按钮像素级一致；
    下拉菜单用原生 tkinter.Menu，不参与 CTk 的左右分块绘制。
    """

    def __init__(
        self, master, *, values=(), variable=None, command=None,
        width=140, height=36, **kwargs,
    ) -> None:
        self._sd_values = list(values)
        self._sd_variable = variable
        self._sd_command = command
        self._sd_menu = None
        self._sd_arrow = []
        text_var = variable if variable is not None else ctk.StringVar(
            value=self._sd_values[0] if self._sd_values else ""
        )
        kwargs["textvariable"] = text_var
        kwargs.setdefault("anchor", "w")
        kwargs.setdefault("fg_color", c("SURFACE_2"))
        kwargs.setdefault("hover_color", c("SURFACE_3"))
        kwargs.setdefault("text_color", c("TEXT"))
        super().__init__(master, width=width, height=height, **kwargs)
        self._sd_text_var = text_var
        if variable is not None:
            variable.trace_add("write", lambda *_: self._draw_arrow())
        self._draw_arrow()

    def _draw(self, no_color_updates=False):
        super()._draw(no_color_updates=no_color_updates)
        self._draw_arrow()

    def _draw_arrow(self) -> None:
        canvas = getattr(self, "_canvas", None)
        if canvas is None:
            return
        for item in self._sd_arrow:
            try:
                canvas.delete(item)
            except tk.TclError:
                pass
        self._sd_arrow = []
        try:
            x = self._apply_widget_scaling(self._current_width - 18)
            y = self._apply_widget_scaling(self._current_height / 2)
            size = self._apply_widget_scaling(8)
            self._draw_engine.draw_dropdown_arrow(x, y, size)
            self._sd_arrow = list(canvas.find_withtag("dropdown_arrow"))
            color = self._apply_appearance_mode(self._text_color)
            canvas.itemconfig("dropdown_arrow", fill=color)
        except Exception:
            pass

    def _open_menu(self) -> None:
        if not self._sd_values:
            return
        # 弹层字体必须和按钮文字同族同像素，否则会比按钮明显偏大。
        size, weight = 12, "normal"
        button_font = self.cget("font")
        if isinstance(button_font, ctk.CTkFont):
            size = button_font.cget("size")
            weight = button_font.cget("weight")
        menu = tk.Menu(self, tearoff=0)
        style_menu(menu, size, weight)
        for value in self._sd_values:
            menu.add_command(
                label=str(value),
                command=lambda v=value: (menu.destroy(), self._select(v)),
            )
        self._sd_menu = menu
        try:
            menu.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height())
        finally:
            menu.grab_release()

    def _select(self, value) -> None:
        if self._sd_variable is not None:
            self._sd_variable.set(value)
        else:
            self._sd_text_var.set(value)
        if self._sd_command is not None:
            self._sd_command(value)

    def configure(self, **kwargs):
        values = kwargs.pop("values", None)
        variable = kwargs.pop("variable", None)
        command = kwargs.pop("command", None)
        if values is not None:
            self._sd_values = list(values)
        if variable is not None:
            self._sd_variable = variable
        if command is not None:
            self._sd_command = command
        return super().configure(**kwargs)

    def cget(self, key):
        if key == "values":
            return list(self._sd_values)
        if key == "variable":
            return self._sd_variable
        if key == "command":
            return self._sd_command
        return super().cget(key)

    def _create_bindings(self, sequence=None):
        super()._create_bindings(sequence)
        if sequence is None or sequence == "<ButtonRelease-1>":
            for widget in (self, self._canvas):
                widget.bind("<ButtonRelease-1>", lambda e: self._open_menu(), add="+")


class SolidEntry(ctk.CTkEntry):
    """无描边输入框：靠浅灰填充区分输入区域。"""

    def __init__(self, master, **kwargs):
        kwargs.setdefault("corner_radius", 8)
        kwargs.setdefault("border_width", 0)
        kwargs.setdefault("fg_color", c("SURFACE_2"))
        kwargs.setdefault("text_color", c("TEXT"))
        # 必须显式给字体：CTkEntry 内部默认字体是 Roboto，会和其他控件不一致。
        kwargs.setdefault("font", ctk.CTkFont(size=12))
        super().__init__(master, **kwargs)


install_font_patch()


def _apply_accent() -> None:
    """按当前主题与用户强调色刷新品牌色，避免换肤覆盖用户设置。"""
    global ACCENT, ACCENT_HOVER, READER_ACCENT, BRAND, BRAND_HOVER
    scheme = ACCENTS.get(_accent, ACCENTS["石墨"])
    is_dark = THEME[_current]["mode"] == "dark"
    BRAND = scheme["dark" if is_dark else "light"]
    BRAND_HOVER = scheme["hover_d" if is_dark else "hover_l"]
    ACCENT, ACCENT_HOVER = BRAND, BRAND_HOVER
    READER_ACCENT = BRAND


def apply_appearance(font_family: str, font_size: int, density: str, accent: str) -> None:
    """应用字体、字号、密度与强调色（随后调用 apply_theme 刷新控件）。"""
    global _font_family, _font_size, _font_offset, _density, _accent

    _font_family = font_family or "微软雅黑"
    _font_size = font_size or 11
    _font_offset = _font_size - 11
    _density = density if density in _density_scale else "标准"
    _accent = accent if accent in ACCENTS else "石墨"
    _apply_accent()
    ctk.set_widget_scaling(_density_scale.get(_density, 1.0))
    refresh_fonts()
    refresh_accent_widgets()


def normalize(name: str) -> str:
    """把任意旧主题名归一到 light / dark。"""
    return _LEGACY.get(name, name if name in THEME else "light")


def font_family() -> str:
    """当前生效的界面字体名。"""
    return _font_family


def dpi_scale() -> float:
    """当前生效的 DPI 倍率。"""
    return _dpi_scale


def ui_scale() -> float:
    """界面总缩放 = DPI 倍率 × 密度设置，与 CTk 的 widget scaling 一致。"""
    return _dpi_scale * _density_scale.get(_density, 1.0)


def tk_font_px(size: int = 12, weight: str = "normal") -> tuple[str, int, str]:
    """原生 tk 控件用的像素字体（负值），与 CTk 控件视觉大小完全一致。

    Tk 里正数字号是「磅」：96 DPI 下 12 磅约等于 16 像素，所以原生控件
    会比 CTk 控件大一圈、看起来像另一种字体。负值按像素渲染即可对齐。
    """
    pixels = max(9, round(_scaled_size(size) * ui_scale()))
    return (_font_family, -pixels, weight)


def menu_font(size: int = 12, weight: str = "normal") -> tuple[str, int, str]:
    """原生 tk.Menu 字体，与 CTk 控件字号一致。"""
    return tk_font_px(size, weight)


def style_menu(menu, size: int = 12, weight: str = "normal") -> None:
    """统一原生菜单的字体、配色与边框，避免回落到系统默认样式。"""
    try:
        menu.configure(
            font=menu_font(size, weight),
            bg=c("SURFACE"), fg=c("TEXT"),
            activebackground=c("SURFACE_3"), activeforeground=c("TEXT"),
            activeborderwidth=0, bd=1, relief="solid",
        )
    except tk.TclError:
        pass


def c(key: str) -> str:
    """运行时取当前主题的语义色。"""
    if key in ("BRAND", "ACCENT"):
        return globals().get("BRAND", _palette["BRAND"])
    if key in ("BRAND_HOVER", "ACCENT_HOVER"):
        return globals().get("BRAND_HOVER", _palette["BRAND_HOVER"])
    if key == "SURFACE_HOVER":
        # 历史遗留名字：等价于模块级 SURFACE_HOVER（= SURFACE_3），
        # 不能落回 SURFACE，否则深色取消按钮会糊在背景里。
        key = "SURFACE_3"
    return _palette.get(key, _palette["SURFACE"])


def register_theme_refresh(callback: Callable[[], None]) -> None:
    if callback not in _THEME_REFRESH:
        _THEME_REFRESH.append(callback)


def register_accent_widget(widget, *roles: str) -> None:
    """注册一个使用强调色的控件，让强调色改动时统一刷新。

    roles 中 ``fg`` 用主色 / ``hover`` 用悬浮色 / ``border`` 用主色 /
    ``text`` 用主色。控件本身需在 configure 时接受对应选项。
    """
    for entry in _ACCENT_WIDGETS:
        if entry[0] is widget:
            return
    _ACCENT_WIDGETS.append((widget, roles))


def refresh_accent_widgets() -> None:
    """用当前强调色重刷所有注册控件（含 hover / border / text）。"""
    options = {
        "fg": ("fg_color", c("ACCENT")),
        "hover": ("hover_color", c("ACCENT_HOVER")),
        "hoverfg": ("fg_color", c("ACCENT_HOVER")),
        "border": ("border_color", c("ACCENT")),
        "text": ("text_color", c("ACCENT")),
        "button": ("button_color", c("ACCENT")),
        "button_hover": ("button_hover_color", c("ACCENT_HOVER")),
        "selected": ("selected_color", c("ACCENT")),
        "selected_hover": ("selected_hover_color", c("ACCENT_HOVER")),
    }
    for widget, roles in list(_ACCENT_WIDGETS):
        try:
            updates = {}
            for role in roles:
                option, value = options[role]
                updates[option] = value
            if updates:
                widget.configure(**updates)
        except Exception:
            continue


def current_theme() -> str:
    return _current


def theme_label(name: str) -> str:
    return THEME.get(normalize(name), THEME[_current])["label"]


def _plain(value) -> str | None:
    if isinstance(value, tuple):
        value = value[0] if value else None
    return str(value) if value else None


def _map_color(value, old: dict[str, str], new: dict[str, str]):
    text = _plain(value)
    if text is None:
        return None
    for key in COLOR_KEYS:
        if text.lower() == old[key].lower():
            return new[key]
    return None


def _recolor(widget, old: dict[str, str], new: dict[str, str]) -> None:
    for child in widget.winfo_children():
        updates: dict[str, str] = {}
        for option in (
            "fg_color", "border_color", "hover_color", "text_color",
            "button_color", "button_hover_color",
            "bg", "fg", "highlightbackground", "selectbackground", "troughcolor",
            "activebackground", "activeforeground", "selectforeground",
        ):
            try:
                value = child.cget(option)
            except Exception:
                continue
            mapped = _map_color(value, old, new)
            if mapped is not None:
                updates[option] = mapped
        for option in (
            "selected_color", "selected_hover_color",
            "unselected_color", "unselected_hover_color",
        ):
            try:
                value = child.cget(option)
            except Exception:
                continue
            if isinstance(value, (tuple, list)):
                mapped = tuple(_map_color(v, old, new) or v for v in value)
                if any(_map_color(v, old, new) for v in value):
                    updates[option] = mapped
        if updates:
            try:
                child.configure(**updates)
            except Exception:
                pass
        if isinstance(child, tk.Canvas):
            for item in child.find_all():
                item_updates: dict[str, str] = {}
                for option in ("fill", "outline", "activefill"):
                    try:
                        value = child.itemcget(item, option)
                    except Exception:
                        continue
                    mapped = _map_color(value, old, new)
                    if mapped is not None:
                        item_updates[option] = mapped
                if item_updates:
                    try:
                        child.itemconfigure(item, **item_updates)
                    except Exception:
                        pass
        _recolor(child, old, new)


def _refresh_trees(widget) -> None:
    for child in widget.winfo_children():
        if isinstance(child, ttk.Treeview):
            try:
                for tag in ("row", "file", "folder"):
                    child.tag_configure(tag, foreground=c("TEXT"), background=c("SURFACE"))
                child.tag_configure("dir", foreground=c("TEXT"),
                                    background=c("SURFACE"),
                                    font=tk_font(11))
                child.tag_configure("child", foreground=c("MUTED"), background=c("SURFACE"))
                child.tag_configure("hover", background=c("ROW_HOVER"))
                child.tag_configure("odd", background=c("ROW_ODD"), foreground=c("TEXT"))
                child.tag_configure("even", background=c("ROW_EVEN"), foreground=c("TEXT"))
                child.tag_configure("hit", background=c("HIT"), foreground=c("HIT_TEXT"),
                                    font=tk_font(11))
                child.tag_configure("fail", foreground=c("DANGER"))
                child.tag_configure("dedupe", foreground=c("DANGER"))
                child.tag_configure("ok", foreground=c("SUCCESS"))
            except Exception:
                pass
        _refresh_trees(child)


def _refresh_text_tags(widget) -> None:
    for child in widget.winfo_children():
        if isinstance(child, tk.Text):
            child.configure(bg=c("SURFACE"), fg=c("TEXT"),
                            insertbackground=c("TEXT"))
            for tag in ("body", "title", "bullet", "code", "table", "heading", "header"):
                child.tag_configure(tag, foreground=c("TEXT"))
            child.tag_configure(
                "hit", background=c("HIT"), foreground=c("HIT_TEXT"),
                font=tk_font(13, "bold"), underline=True,
            )
            child.tag_configure("muted", foreground=c("MUTED"))
        _refresh_text_tags(child)


def refresh_ttk_styles(root) -> None:
    """集中管理 ttk 样式：扁平、无网格线、表头极浅灰。"""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    # clam 主题的 Treeview.field 会用深一档颜色画一圈边框；
    # 把边框三色都压成与内容底色一致，只留底色分层。
    try:
        style.tk.call(
            "ttk::style", "element", "configure", "Treeview.field",
            "-bordercolor", c("SURFACE"),
            "-lightcolor", c("SURFACE"),
            "-darkcolor", c("SURFACE"),
            "-fieldbackground", c("SURFACE"),
        )
    except tk.TclError:
        pass
    row_height = round(_rowheight_scale.get(_density, 34) * _dpi_scale)
    body_font = tk_font(11)
    heading_font = tk_font(11)
    nav_font = tk_font(12)
    # 直接去掉 Treeview.field 元素，彻底消除系统画的一圈边框。
    flat_tree_layout = [
        ("Treeview.padding", {
            "sticky": "nswe",
            "children": [("Treeview.treearea", {"sticky": "nswe"})],
        })
    ]
    for name in ("Treeview", "Quick.Treeview", "Preview.Treeview", "List.Treeview"):
        try:
            style.layout(name, flat_tree_layout)
        except (tk.TclError, ValueError):
            pass
        bg = c("LIST_BG") if name == "List.Treeview" else c("SURFACE")
        style.configure(
            name, background=bg, fieldbackground=bg,
            foreground=c("TEXT"), rowheight=row_height, borderwidth=0, relief="flat",
            font=body_font,
        )
        style.configure(
            f"{name}.Heading", background=c("HEADING"), foreground=c("TEXT_SECONDARY"),
            borderwidth=0, relief="flat",
            font=heading_font,
        )
        # 表头常态极浅灰、悬停深一档灰；与白色数据行形成明暗层次。
        style.map(
            f"{name}.Heading",
            background=[
                ("pressed", c("HEADING_HOVER")),
                ("active", c("HEADING_HOVER")),
            ],
            foreground=[
                ("pressed", c("HEADING_HOVER_TEXT")),
                ("active", c("HEADING_HOVER_TEXT")),
            ],
        )
        style.map(
            name,
            background=[("selected", c("SELECTED"))],
            foreground=[("selected", c("SELECTED_TEXT"))],
        )
    try:
        style.layout("Nav.Treeview", flat_tree_layout)
    except (tk.TclError, ValueError):
        pass
    style.configure(
        "Nav.Treeview",
        background=c("SURFACE_2"), fieldbackground=c("SURFACE_2"),
        foreground=c("TEXT"), rowheight=max(row_height, 32), borderwidth=0, relief="flat",
        font=nav_font,
    )
    style.map(
        "Nav.Treeview",
        background=[("selected", c("NAV_SELECTED"))],
        foreground=[("selected", c("NAV_SELECTED_TEXT"))],
    )


def _apply_menu_defaults(root) -> None:
    """把界面字体写进 Tk 选项库，让所有原生菜单默认就用同一套字体与配色。"""
    try:
        root.option_add("*Menu.font", menu_font(12))
        root.option_add("*Menu.background", c("SURFACE"))
        root.option_add("*Menu.foreground", c("TEXT"))
        root.option_add("*Menu.activeBackground", c("SURFACE_3"))
        root.option_add("*Menu.activeForeground", c("TEXT"))
        root.option_add("*Menu.activeBorderWidth", 0)
        root.option_add("*Menu.borderWidth", 1)
        root.option_add("*Menu.relief", "solid")
    except tk.TclError:
        pass


def apply_theme(root, name: str) -> None:
    global _current, _palette
    global BG, SURFACE, SURFACE_HOVER, BORDER, TEXT, MUTED
    global ACCENT, ACCENT_HOVER, DANGER, DANGER_HOVER, SUCCESS, SELECTED
    global BRAND, BRAND_HOVER
    global HIGHLIGHT, HIT_BG, HIT_COLOR, HIT_TEXT
    global READER_BG, READER_TEXT, READER_MUTED, READER_ACCENT

    name = normalize(name)
    old = dict(_palette)
    new = dict(THEME[name])
    _current = name
    _palette = new
    BG, SURFACE, SURFACE_HOVER, BORDER = (
        new["BG"], new["SURFACE"], new["SURFACE_3"], new["BORDER"]
    )
    TEXT, MUTED = new["TEXT"], new["MUTED"]
    ACCENT, ACCENT_HOVER = new["BRAND"], new["BRAND_HOVER"]
    DANGER, DANGER_HOVER = new["DANGER"], new["DANGER_HOVER"]
    SUCCESS, SELECTED = new["SUCCESS"], new["SELECTED"]
    HIGHLIGHT, HIT_BG = new["HIT"], new["HIT"]
    HIT_COLOR, HIT_TEXT = new["HIT"], new["HIT_TEXT"]
    READER_BG, READER_TEXT = new["SURFACE"], new["TEXT"]
    READER_MUTED, READER_ACCENT = new["MUTED"], new["BRAND"]
    _apply_accent()

    ctk.set_appearance_mode(new["mode"])
    if root is not None:
        try:
            from customtkinter import ScalingTracker
            set_dpi_scale(ScalingTracker.get_window_dpi_scaling(root))
        except Exception:
            pass
        root.configure(fg_color=BG)
        _apply_menu_defaults(root)
        _recolor(root, old, new)
        refresh_ttk_styles(root)
        _refresh_trees(root)
        _refresh_text_tags(root)
        for callback in list(_THEME_REFRESH):
            try:
                callback()
            except Exception:
                continue
        refresh_fonts()
        refresh_accent_widgets()


def ensure_theme(name: str) -> None:
    """入口已提前应用主题时避免重复设置 CTk 外观模式。"""
    if normalize(name) != _current:
        apply_theme(None, name)


def refresh_theme(root, *, recolor: bool = True) -> None:
    """控件建好后只补一遍原生控件配色，不重复切模式/改字体。

    启动时主题已在 main.py 里应用，CTk 控件创建时就是目标模式；
    这里只处理 Canvas/Text/Treeview 等需要手动着色的控件。
    ``recolor=False`` 用于启动阶段：新控件本身已按当前色板创建，
    可以省掉一次全控件树遍历。
    """
    if root is None:
        return
    palette = dict(_palette)
    root.configure(fg_color=BG)
    _apply_menu_defaults(root)
    if recolor:
        _recolor(root, palette, palette)
    refresh_ttk_styles(root)
    _refresh_trees(root)
    _refresh_text_tags(root)
    for callback in list(_THEME_REFRESH):
        try:
            callback()
        except Exception:
            continue
