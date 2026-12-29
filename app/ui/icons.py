"""随 exe 打包的 Win11 Fluent 风格文件类型图标。

图标源文件统一放在 ``assets/icons/svg``，由 :mod:`app.ui.svg_render` 在运行时
按目标像素重绘。整个过程不读取本机字体、系统图标库或默认程序关联，因此
Win7 / Win10 / Win11 以及任何软件安装环境下显示完全一致。

关键点：所有图片都按「逻辑尺寸 × 界面缩放」渲染成设备像素，Treeview 与
CTkImage 拿到的就是最终像素尺寸，不会被二次放大，高 DPI 下依然锐利。
"""
from __future__ import annotations

import ctypes
import json
from ctypes import wintypes
from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from ..categories import category_for
from ..paths import ICON_ROOT, RESOURCE_ROOT
from . import svg_render
from . import theme as ui_theme

SVG_ROOT = ICON_ROOT / "svg"


class _SHFILEINFOW(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


try:
    _SHELL32 = ctypes.windll.shell32
    _SHELL32.SHGetFileInfoW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_SHFILEINFOW),
        wintypes.UINT, wintypes.UINT,
    ]
    _SHELL32.SHGetFileInfoW.restype = wintypes.HANDLE
except (AttributeError, OSError):
    _SHELL32 = None

DEFAULT_CATEGORY_ICON_KEY: dict[str, str] = {
    "All": "all",
    "Documents": "word",
    "Spreadsheets": "excel",
    "Presentations": "ppt",
    "Ebooks": "ebook",
    "Code": "code",
    "Config": "config",
    "Patches": "patch",
    "Images": "image",
    "Videos": "video",
    "Audio": "audio",
    "Diagrams": "visio",
    "Archives": "zip",
    "Installers": "app",
    "Fonts": "font",
    "Projects": "folder",
    "Others": "generic",
}

FALLBACK_PALETTE: dict[str, str] = {
    "all": "#2563EB",
    "word": "#185ABD",
    "excel": "#107C41",
    "ppt": "#C43E1C",
    "pdf": "#D13438",
    "notepad": "#2E86C1",
    "markdown": "#2B579A",
    "code": "#007ACC",
    "config": "#038387",
    "patch": "#6B7280",
    "ebook": "#B7791F",
    "image": "#8764B8",
    "video": "#D13470",
    "audio": "#F7630C",
    "visio": "#0F6CBD",
    "zip": "#E9A800",
    "rar": "#7B4F9D",
    "sevenzip": "#2D7FF9",
    "disc": "#3B82F6",
    "app": "#4B5563",
    "android": "#3DDC84",
    "font": "#8764B8",
    "folder": "#E9A800",
    "generic": "#6B7280",
}


def _load_manifest() -> tuple[dict[str, str], dict[str, str]]:
    try:
        data = json.loads((ICON_ROOT / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        data = {}
    extensions = data.get("extensions") or {}
    categories = data.get("categories") or DEFAULT_CATEGORY_ICON_KEY
    return (
        {str(key).lower(): str(value) for key, value in extensions.items()},
        {str(key): str(value) for key, value in categories.items()},
    )


TYPE_ICON_BY_EXT, CATEGORY_ICON_KEY = _load_manifest()


def _icon_key(category: str, path: str, is_dir: bool = False) -> str:
    # 私有目录和所有文件夹统一使用 Win11 风格文件夹图标。
    if is_dir or category == "Projects":
        return "folder"
    suffix = Path(path).suffix.lower()
    return TYPE_ICON_BY_EXT.get(suffix, CATEGORY_ICON_KEY.get(category, "generic"))


def ui_scale() -> float:
    """当前界面缩放（DPI × 密度），最小 1.0，避免图标被缩得比逻辑尺寸还小。"""
    return max(1.0, ui_theme.ui_scale())


def device_size(size: int) -> int:
    """把逻辑尺寸换算成实际渲染像素。"""
    return max(8, round(int(size) * ui_scale()))


_RENDERED: dict[tuple[str, int], Image.Image] = {}


def _fallback(key: str, pixel: int) -> Image.Image:
    """SVG 缺失或解析失败时的兜底：彩色圆角底 + 白色文件形状。"""
    color = FALLBACK_PALETTE.get(key, FALLBACK_PALETTE["generic"])
    factor = 4
    side = max(16, pixel) * factor
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (side * 0.09, side * 0.09, side * 0.91, side * 0.91),
        radius=side * 0.20, fill=color,
    )
    draw.rounded_rectangle(
        (side * 0.31, side * 0.20, side * 0.69, side * 0.80),
        radius=side * 0.05, fill=(255, 255, 255, 236),
    )
    return image.resize((pixel, pixel), Image.Resampling.LANCZOS)


def _render_key(key: str, pixel: int) -> Image.Image:
    cache_key = (key, pixel)
    image = _RENDERED.get(cache_key)
    if image is None:
        image = svg_render.render(SVG_ROOT / f"{key}.svg", pixel)
        if image is None:
            image = _fallback(key, pixel)
        _RENDERED[cache_key] = image
        if len(_RENDERED) > 400:
            _RENDERED.pop(next(iter(_RENDERED)))
    return image


def _pil_for_key(key: str, size: int) -> Image.Image:
    """按逻辑尺寸取图，返回的是设备像素尺寸的图片。"""
    return _render_key(key, device_size(size))


class IconProvider:
    """缓存 Tk / CTk 可用的图标；全部来自打包的 SVG 资源。"""

    def __init__(self) -> None:
        self._photo: dict[tuple, ImageTk.PhotoImage] = {}
        self._ctk: dict[tuple, ctk.CTkImage] = {}
        self._type_cache: dict[tuple[str, bool], str] = {}

    def reset(self) -> None:
        """DPI / 主题变化后丢弃纯 PIL 渲染缓存，Tk 图片对象继续保留引用。"""
        _RENDERED.clear()

    @staticmethod
    def device_size(size: int) -> int:
        """逻辑尺寸对应的实际像素，供缩略图等自绘场景对齐。"""
        return device_size(size)

    def pil_for_path(
        self, path: str, size: int = 16, is_dir: bool = False
    ) -> Image.Image:
        category = "Projects" if is_dir else category_for(Path(path).name)
        return _pil_for_key(_icon_key(category, path, is_dir), size)

    def get(self, category: str, size: int = 32) -> ImageTk.PhotoImage:
        key = (category or "Others", size, device_size(size))
        if key not in self._photo:
            icon_key = CATEGORY_ICON_KEY.get(category or "Others", "generic")
            self._photo[key] = ImageTk.PhotoImage(_pil_for_key(icon_key, size))
        return self._photo[key]

    def get_for_path(
        self, path: str, size: int = 16, is_dir: bool = False
    ) -> ImageTk.PhotoImage:
        # 按「图标类型」而非完整路径缓存：100 行列表只需 5~10 个 PhotoImage，
        # 避免每行重建 Tk 图片对象和重复跑分类推断（Win7 上首屏卡顿来源之一）。
        category = "Projects" if is_dir else category_for(Path(path).name)
        icon_key = _icon_key(category, path, is_dir)
        key = (icon_key, size, device_size(size))
        if key not in self._photo:
            self._photo[key] = ImageTk.PhotoImage(_pil_for_key(icon_key, size))
        return self._photo[key]

    def ctk_get(self, category: str, size: int = 32) -> ctk.CTkImage:
        key = (category or "Others", size, device_size(size))
        if key not in self._ctk:
            icon_key = CATEGORY_ICON_KEY.get(category or "Others", "generic")
            image = _pil_for_key(icon_key, size)
            self._ctk[key] = ctk.CTkImage(
                light_image=image, dark_image=image, size=(size, size)
            )
        return self._ctk[key]

    def ctk_get_for_path(
        self, path: str, size: int = 48, is_dir: bool = False
    ) -> ctk.CTkImage:
        key = (path.lower(), size, is_dir, device_size(size))
        if key not in self._ctk:
            category = "Projects" if is_dir else category_for(Path(path).name)
            icon_key = _icon_key(category, path, is_dir)
            image = _pil_for_key(icon_key, size)
            self._ctk[key] = ctk.CTkImage(
                light_image=image, dark_image=image, size=(size, size)
            )
            if len(self._ctk) > 800:
                self._ctk.pop(next(iter(self._ctk)))
        return self._ctk[key]

    def type_name(self, path: str, is_dir: bool = False) -> str:
        """返回资源管理器风格的类型描述，按扩展名缓存，避免逐文件调用 Shell。"""
        suffix = "" if is_dir else Path(path).suffix.lower()
        cache_key = (suffix, is_dir)
        if cache_key not in self._type_cache:
            name = _type_name_for_name("x" + suffix, is_dir)
            if not name:
                name = "文件夹" if is_dir else (
                    f"{suffix[1:].upper()} 文件" if suffix else "文件"
                )
            self._type_cache[cache_key] = name
            if len(self._type_cache) > 800:
                self._type_cache.pop(next(iter(self._type_cache)))
        return self._type_cache[cache_key]


ICONS = IconProvider()
ui_theme.register_theme_refresh(ICONS.reset)


def _type_name_for_name(name: str, is_dir: bool) -> str:
    """读取 Windows 资源管理器中显示的类型描述；失败时返回空串。

    这里只取「类型名称」文本，不取图标，因此不影响跨系统图标一致性。
    """
    if is_dir:
        return "文件夹"
    if _SHELL32 is None:
        return ""
    try:
        info = _SHFILEINFOW()
        _SHELL32.SHGetFileInfoW(
            name, 0x80, ctypes.byref(info), ctypes.sizeof(info), 0x410
        )
        return info.szTypeName or ""
    except Exception:
        return ""


WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON = 11
SM_CXSMICON = 49
GA_ROOT = 2


def _load_hicon(ico: Path, size: int) -> int:
    """从多尺寸 ICO 里取指定像素的原生帧，不经过任何缩放。"""
    try:
        handle = ctypes.windll.user32.LoadImageW(
            None, str(ico), IMAGE_ICON, size, size, LR_LOADFROMFILE
        )
        return int(handle or 0)
    except Exception:
        return 0


def _apply_window_hicons(window, ico: Path) -> None:
    """分别设置 ICON_SMALL / ICON_BIG，保证标题栏与任务栏都是高清原生帧。

    Tk 的 iconbitmap 只给一个 32px 的 HICON，Windows 再把它缩到 16px，
    标题栏和 100% 缩放下的任务栏就会发虚；这里按系统度量各取一张。
    """
    try:
        user32 = ctypes.windll.user32
        user32.GetAncestor.restype = wintypes.HWND
        hwnd = user32.GetAncestor(window.winfo_id(), GA_ROOT)
        if not hwnd:
            return
        user32.SendMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t
        small_size = max(16, int(user32.GetSystemMetrics(SM_CXSMICON)))
        big_size = max(32, int(user32.GetSystemMetrics(SM_CXICON)))
        small = _load_hicon(ico, small_size)
        big = _load_hicon(ico, big_size)
        if big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
        if small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
    except Exception:
        pass


def apply_window_icon(window) -> None:
    """所有窗口统一使用根目录的 icon.ico；打包后从 _MEIPASS 读取。

    先 iconbitmap 设置窗口类图标，再按系统尺寸显式设置大小图标，
    这样任务栏、标题栏、Alt+Tab 都取到同尺寸的原生帧，不会模糊。
    """
    ico = RESOURCE_ROOT / "icon.ico"
    if not ico.is_file():
        return
    try:
        window.iconbitmap(str(ico))
    except Exception:
        _iconphoto_fallback(window, ico)
    _apply_window_hicons(window, ico)


def _iconphoto_fallback(window, ico: Path) -> None:
    """非 Windows 兜底：直接使用 ICO 里对应尺寸的原生帧，不从 256 图缩放。"""
    try:
        with Image.open(ico) as image:
            sizes = set(image.info.get("sizes", ()))
            frames = []
            for size in (16, 32, 48, 64):
                if (size, size) in sizes:
                    frames.append(image.ico.getimage((size, size)).convert("RGBA"))
            if not frames:
                frames = [image.convert("RGBA")]
            window._sd_icon_refs = [ImageTk.PhotoImage(frame) for frame in frames]
            window.iconphoto(True, *window._sd_icon_refs)
    except Exception:
        pass
