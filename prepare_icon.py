"""打包前准备图标资源。

1. 从 dist/icon.ico 生成多尺寸应用 ICO；
2. 校验 assets/icons/svg 下的 SVG 图标并生成 manifest.json。

文件类型图标以 SVG 为唯一源文件，运行时由 app.ui.svg_render 按目标像素
重绘，不读取本机字体、系统图标库或默认程序关联，因此任何系统上显示一致。
"""
from __future__ import annotations

import io
import json
import struct
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "dist" / "icon.ico"
TARGET = ROOT / "icon.ico"
ICON_DIR = ROOT / "assets" / "icons"
SVG_DIR = ICON_DIR / "svg"
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 180, 256)

TYPE_ICON_PALETTE: dict[str, str] = {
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

TYPE_ICON_BY_EXT: dict[str, str] = {
    ".doc": "word", ".docx": "word", ".wps": "word", ".odt": "word",
    ".rtf": "word", ".pages": "word",
    ".pdf": "pdf",
    ".txt": "notepad", ".md": "markdown",
    ".xls": "excel", ".xlsx": "excel", ".csv": "excel", ".et": "excel",
    ".numbers": "excel", ".ods": "excel",
    ".ppt": "ppt", ".pptx": "ppt", ".dps": "ppt", ".key": "ppt", ".odp": "ppt",
    ".epub": "ebook", ".mobi": "ebook", ".azw3": "ebook", ".djvu": "ebook",
    ".py": "code", ".js": "code", ".ts": "code", ".java": "code",
    ".c": "code", ".cpp": "code", ".cs": "code", ".go": "code",
    ".rs": "code", ".php": "code", ".rb": "code", ".sh": "code",
    ".html": "code", ".htm": "code", ".css": "code", ".scss": "code",
    ".vue": "code", ".jsx": "code", ".tsx": "code", ".h": "code",
    ".hpp": "code", ".bat": "code", ".ps1": "code",
    ".json": "config", ".xml": "config", ".yaml": "config", ".yml": "config",
    ".ini": "config", ".toml": "config", ".sql": "config", ".db": "config",
    ".sqlite": "config", ".sqlite3": "config",
    ".diff": "patch", ".patch": "patch",
    ".jpg": "image", ".jpeg": "image", ".png": "image", ".gif": "image",
    ".webp": "image", ".svg": "image", ".psd": "image", ".ai": "image",
    ".sketch": "image", ".fig": "image", ".bmp": "image", ".ico": "image",
    ".tif": "image", ".tiff": "image", ".heic": "image",
    ".mp4": "video", ".mkv": "video", ".avi": "video", ".mov": "video",
    ".webm": "video", ".wmv": "video", ".flv": "video", ".m4v": "video",
    ".mp3": "audio", ".wav": "audio", ".flac": "audio", ".aac": "audio",
    ".m4a": "audio", ".ogg": "audio", ".wma": "audio",
    ".vsdx": "visio", ".vsd": "visio", ".drawio": "visio", ".mm": "visio",
    ".dwg": "visio", ".dxf": "visio",
    ".zip": "zip", ".tar": "zip", ".gz": "zip", ".bz2": "zip", ".xz": "zip",
    ".rar": "rar", ".7z": "sevenzip", ".iso": "disc",
    ".exe": "app", ".msi": "app", ".apk": "android",
    ".ttf": "font", ".otf": "font", ".woff": "font", ".woff2": "font",
}

CATEGORY_ICON_KEY: dict[str, str] = {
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


def _prepare_type_icons() -> None:
    """校验 SVG 资源并写入映射表；图标本身由运行时按尺寸重绘。"""
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    if not SVG_DIR.is_dir():
        print(f"[prepare_icon] 缺少 SVG 目录：{SVG_DIR.relative_to(ROOT)}")
        sys.exit(1)

    keys = sorted(
        set(TYPE_ICON_PALETTE)
        | set(CATEGORY_ICON_KEY.values())
        | set(TYPE_ICON_BY_EXT.values())
    )
    missing = [key for key in keys if not (SVG_DIR / f"{key}.svg").is_file()]
    if missing:
        print("[prepare_icon] 缺少 SVG 图标：" + "、".join(missing))
        sys.exit(1)

    manifest = {
        "version": 2,
        "format": "svg",
        "extensions": TYPE_ICON_BY_EXT,
        "categories": CATEGORY_ICON_KEY,
        "palette": TYPE_ICON_PALETTE,
    }
    (ICON_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[prepare_icon] 已校验 {len(keys)} 个 SVG 图标并写入 manifest.json")


def _read_source_entries(path: Path) -> dict[tuple[int, int], tuple[int, bytes]]:
    raw = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", raw, 0)
    if reserved != 0 or kind != 1 or count < 1:
        raise ValueError(f"不是有效的 ICO 文件：{path}")

    entries: dict[tuple[int, int], tuple[int, bytes]] = {}
    for index in range(count):
        width, height, _, _, _, bpp, size, offset = struct.unpack_from(
            "<BBBBHHII", raw, 6 + 16 * index
        )
        dimension = (width or 256, height or 256)
        entries[dimension] = (bpp, raw[offset : offset + size])
    return entries


def _largest_frame(path: Path) -> Image.Image:
    with Image.open(path) as image:
        if hasattr(image, "ico"):
            sizes = list(image.ico.sizes())
            return image.ico.getimage(max(sizes)).convert("RGBA")
        return image.convert("RGBA")


def _png_entry(frame: Image.Image) -> bytes:
    buffer = io.BytesIO()
    frame.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _bmp_entry(frame: Image.Image) -> bytes:
    """生成 ICO 用的 32 位 BMP(DIB+AND mask)，兼容 Windows 7。"""
    width, height = frame.size
    pixels = frame.convert("RGBA").load()
    buffer = io.BytesIO()
    buffer.write(
        struct.pack(
            "<IiiHHIIiiII", 40, width, height * 2, 1, 32, 0,
            width * height * 4, 0, 0, 0, 0,
        )
    )
    for y in range(height - 1, -1, -1):
        row = bytearray()
        for x in range(width):
            r, g, b, _ = pixels[x, y]
            row.extend((b, g, r, 255))
        buffer.write(row)
    stride = ((width + 31) // 32) * 4
    for y in range(height - 1, -1, -1):
        row = bytearray(stride)
        for x in range(width):
            if pixels[x, y][3] < 128:
                row[x // 8] |= 0x80 >> (x % 8)
        buffer.write(row)
    return buffer.getvalue()


def main() -> None:
    source = SOURCE if SOURCE.is_file() else TARGET
    if not source.is_file():
        print(f"[prepare_icon] 找不到图标：{source}")
        sys.exit(1)

    source_entries = _read_source_entries(source)
    base = _largest_frame(source)
    entries: list[tuple[int, int, bytes]] = []
    for size in SIZES:
        original = source_entries.get((size, size))
        if original is not None:
            bpp, data = original
        else:
            frame = base.resize((size, size), Image.Resampling.LANCZOS)
            bpp = 32
            data = _png_entry(frame) if size == 256 else _bmp_entry(frame)
        entries.append((size, bpp, data))

    with TARGET.open("wb") as handle:
        handle.write(struct.pack("<HHH", 0, 1, len(entries)))
        offset = 6 + 16 * len(entries)
        for size, bpp, data in entries:
            dimension = 0 if size == 256 else size
            handle.write(
                struct.pack(
                    "<BBBBHHII", dimension, dimension, 0, 0, 1, bpp, len(data), offset
                )
            )
            offset += len(data)
        for _, _, data in entries:
            handle.write(data)

    source_label = source.relative_to(ROOT) if str(source).startswith(str(ROOT)) else source
    print(
        f"[prepare_icon] 已从 {source_label} 生成 {TARGET.relative_to(ROOT)}"
        f"（{'/'.join(str(s) for s in SIZES)}，原生小尺寸优先保留）"
    )
    _prepare_type_icons()


if __name__ == "__main__":
    main()
