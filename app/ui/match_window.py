"""选中文件后弹出的内容预览窗口：文档结构化预览、图片直显、命中词标黄。"""
from __future__ import annotations

import ctypes
import os
import queue
import re
import tkinter as tk
import tkinter.font as tkfont
import tkinter.ttk as ttk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import customtkinter as ctk
from openpyxl.utils import get_column_letter
from PIL import Image, ImageDraw

from . import theme
from ..database import FileRecord
from .widgets.search_list import ToolTip, format_size

try:
    from docx import Document
except ImportError:
    Document = None
try:
    from openpyxl import load_workbook
except ImportError:
    load_workbook = None
try:
    import xlrd
except ImportError:
    xlrd = None
try:
    from pptx import Presentation
except ImportError:
    Presentation = None
try:
    from PyPDF2 import PdfReader
except ImportError:
    PdfReader = None

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico",
}
CODE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".cpp", ".h", ".hpp",
    ".cs", ".go", ".rs", ".php", ".rb", ".sh", ".bat", ".ps1", ".pl", ".lua",
    ".swift", ".kt", ".scala", ".html", ".htm", ".css", ".scss", ".vue",
    ".json", ".xml", ".csv", ".sql", ".yaml", ".yml", ".ini", ".toml", ".svg",
    ".env", ".cfg", ".conf", ".properties", ".gradle", ".cmake", ".diff", ".patch",
}
TEXT_EXTS = {
    ".txt", ".text", ".md", ".markdown", ".log", ".rst", ".tex", ".srt",
    ".vtt", ".tsv", ".gitignore",
} | CODE_EXTS
WORD_EXTS = {".docx", ".docm", ".dotx", ".dotm"}
EXCEL_EXTS = {".xlsx", ".xlsm", ".xltx", ".xltm"}
PPT_EXTS = {".pptx", ".pptm", ".ppsx", ".ppsm"}
TABLE_EXTS = EXCEL_EXTS | {".xls"}
# 旧版 / 第三方文档同样按可预览处理，仅缺少专用结构化解析器
DOC_EXTS = WORD_EXTS | EXCEL_EXTS | PPT_EXTS | {
    ".doc", ".dot", ".rtf", ".wps", ".odt", ".pages",
    ".xls", ".xlt", ".et", ".ods", ".numbers",
    ".ppt", ".pps", ".pot", ".dps", ".odp", ".key", ".pdf", ".epub",
}
# 真正的二进制：压缩包、安装包、可执行/编译产物、音视频、字体、数据库等
BINARY_EXTS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".z", ".cab", ".arj",
    ".iso", ".dmg", ".tgz", ".lz", ".lzma",
    ".exe", ".msi", ".dll", ".sys", ".drv", ".so", ".dylib", ".pyd", ".ocx",
    ".bin", ".o", ".obj", ".lib", ".a", ".class", ".jar", ".wasm", ".pyc",
    ".pyo", ".apk", ".dex", ".elf", ".com", ".scr",
    ".mp3", ".mp4", ".avi", ".mkv", ".mov", ".wmv", ".flv", ".webm", ".m4v",
    ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma",
    ".psd", ".ai", ".sketch", ".fig", ".heic",
    ".ttf", ".otf", ".woff", ".woff2", ".fon",
    ".db", ".sqlite", ".sqlite3", ".mdb", ".accdb", ".dat",
    ".dwg", ".dxf", ".vsd", ".vsdx", ".mobi", ".azw3", ".djvu",
}
_BINARY_MAGIC = (
    b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08",  # ZIP / JAR / APK
    b"\xd0\xcf\x11\xe0",                            # OLE 复合文档
    b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe",         # 可执行文件
    b"\x1f\x8b", b"BZh", b"\xfd7zXZ", b"7z\xbc\xaf\x27\x1c", b"Rar!",
)
_VISIBLE_RUN = re.compile(r"[\x20-\x7E\u4e00-\u9FFF]{6,}")
PREVIEW_CHARS = 20000


def _is_binary_file(path: Path, ext: str) -> bool:
    """只有真二进制返回 True；文本、Office/WPS 文档、图片一律可预览。"""
    # 已知可预览格式直接放行；无后缀文件继续走嗅探，避免把二进制误当文本。
    if ext in IMAGE_EXTS or ext in DOC_EXTS or ext in TEXT_EXTS:
        return False
    if ext in BINARY_EXTS:
        return True
    # 未知后缀按文件魔数与控制字符比例嗅探，避免把改过后缀的文本误判成二进制
    try:
        with path.open("rb") as handle:
            head = handle.read(4096)
    except OSError:
        return True
    if not head:
        return False
    if head.startswith(_BINARY_MAGIC):
        return True
    sample = head[:2048]
    control = sum(1 for byte in sample if byte < 32 and byte not in (9, 10, 13))
    return b"\x00" in sample or control / len(sample) > 0.1


def _zip_xml_text(path: Path) -> str:
    """ODF / OOXML / EPUB 等 ZIP 容器的通用文本兜底。"""
    try:
        import zipfile
        import xml.etree.ElementTree as ET

        parts: list[str] = []
        with zipfile.ZipFile(path) as archive:
            names = [
                name for name in archive.namelist()
                if name.lower().endswith((".xml", ".xhtml", ".html", ".htm"))
            ]
            for name in names[:60]:
                try:
                    root = ET.fromstring(archive.read(name))
                except Exception:
                    continue
                for node in root.iter():
                    if not isinstance(node.tag, str):
                        continue
                    tag = node.tag.rsplit("}", 1)[-1].lower()
                    if tag not in ("t", "p", "h", "text", "title", "span"):
                        continue
                    text = (node.text or "").strip()
                    if len(text) > 1:
                        parts.append(text)
        return "\n".join(parts)[:PREVIEW_CHARS]
    except Exception:
        return ""


def _rtf_text(path: Path) -> str:
    try:
        raw = path.read_bytes()[:4 * 1024 * 1024].decode("gbk", errors="ignore")
    except OSError:
        return ""
    raw = re.sub(
        r"\\u(-?\d+)\??",
        lambda match: chr(int(match.group(1)) % 65536), raw,
    )
    raw = re.sub(r"\\[a-zA-Z]+-?\d*\s?", "", raw)
    return raw.replace("{", "").replace("}", "")[:PREVIEW_CHARS]


def _legacy_binary_text(path: Path) -> str:
    """旧版 .doc/.ppt/.wps 等 OLE 文档：按 UTF-16LE / GBK 抽取可读文字。"""
    try:
        raw = path.read_bytes()[:4 * 1024 * 1024]
    except OSError:
        return ""
    odd = raw[1::2]
    # UTF-16LE 文本的高位字节集中在 0x00（ASCII）或 0x4E-0x9F（常用汉字）
    wide = bool(odd) and sum(
        1 for byte in odd if byte == 0 or 0x4E <= byte <= 0x9F
    ) / len(odd) > 0.55
    encodings = ("utf-16-le", "gbk") if wide else ("gbk", "utf-16-le")
    for encoding in encodings:
        decoded = raw.decode(encoding, errors="ignore")
        runs = [
            run.strip() for run in _VISIBLE_RUN.findall(decoded)
            if sum(1 for char in run if char.isalpha()) >= 2
        ]
        text = "\n".join(runs)[:PREVIEW_CHARS]
        if text.strip():
            return text
    return ""


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def _read_text(path: Path, keyword: str = "") -> str:
    """读取预览文本；关键词不在开头时定位命中窗口，兼顾高亮与效率。

    对超大文件用分块扫描，命中后 seek 到窗口位置读取，避免整文件载入内存。
    """
    try:
        max_scan = 12 * 1024 * 1024  # 最多扫描前 12MB，避免超大文件卡顿
        head_size = PREVIEW_CHARS * 2
        with path.open("rb") as handle:
            head_raw = handle.read(head_size)
            head = _decode(head_raw)
            if not keyword or keyword.lower() in head.lower():
                return head[:PREVIEW_CHARS]

            needle = keyword.lower()
            chunk = 65536
            overlap = len(needle)
            pos = len(head_raw)
            carry = ""
            while pos < max_scan:
                handle.seek(pos)
                raw = handle.read(min(chunk, max_scan - pos))
                if not raw:
                    break
                block = carry + _decode(raw)
                index = block.lower().find(needle)
                if index >= 0:
                    hit_pos = pos - len(carry) + index
                    start = max(0, hit_pos - PREVIEW_CHARS // 3)
                    handle.seek(start)
                    return _decode(handle.read(head_size))[:PREVIEW_CHARS]
                carry = block[-overlap:] if overlap else ""
                pos += len(raw)
        return head[:PREVIEW_CHARS]
    except Exception:
        return ""


def _docx_xml_text(path: Path) -> str:
    """直接从 docx 的 XML 提取文字，覆盖文本框等 python-docx 读不到的内容。"""
    try:
        import zipfile
        import xml.etree.ElementTree as ET

        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with zipfile.ZipFile(path) as archive:
            names = [
                name for name in archive.namelist()
                if name.startswith("word/") and name.endswith(".xml")
                and ("document" in name or "header" in name or "footer" in name
                     or "footnote" in name or "endnote" in name)
            ]
            parts: list[str] = []
            for name in names:
                try:
                    root = ET.fromstring(archive.read(name))
                except ET.ParseError:
                    continue
                for node in root.iter(f"{ns}t"):
                    if node.text and node.text.strip():
                        parts.append(node.text.strip())
            return " ".join(parts)
    except Exception:
        return ""


def _docx_segments(path: Path, keyword: str = "") -> list[tuple[str, str]]:
    if Document is None:
        xml_text = _docx_xml_text(path)
        return [(xml_text[:PREVIEW_CHARS] + "\n", "body")] if xml_text else []
    try:
        document = Document(str(path))
        segments: list[tuple[str, str]] = []
        first = True

        # 按文档 body 的原始顺序遍历段落与表格，避免表格全堆到末尾。
        body = document.element.body
        para_map = {id(p._p): p for p in document.paragraphs}
        table_map = {id(t._tbl): t for t in document.tables}
        for child in body.iterchildren():
            paragraph = para_map.get(id(child))
            if paragraph is not None:
                text = paragraph.text.strip()
                if not text:
                    continue
                style = (paragraph.style.name if paragraph.style else "").lower()
                if first:
                    tag, first = "title", False
                elif "heading" in style:
                    tag = "heading"
                elif "list" in style or text.startswith(("•", "-", "·")):
                    tag = "bullet"
                else:
                    tag = "body"
                segments.append((text + "\n", tag))
                continue
            table = table_map.get(id(child))
            if table is not None:
                segments.append(("\n", "body"))
                for row in table.rows:
                    cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                    segments.append(("  │  ".join(cells) + "\n", "table"))

        if first and document.paragraphs:
            text = document.paragraphs[0].text.strip()
            if text:
                segments.append((text + "\n", "title"))

        # 结构化段落为空，或命中词不在结构化内容里时，用 XML 全文兜底。
        joined = "".join(part for part, _ in segments)
        need_xml = not joined.strip()
        if keyword and keyword.lower() not in joined.lower():
            need_xml = True
        if need_xml:
            xml_text = _docx_xml_text(path)
            if xml_text and xml_text not in joined:
                segments.append(("\n", "body"))
                segments.append((xml_text[:PREVIEW_CHARS] + "\n", "body"))
        return segments
    except Exception:
        xml_text = _docx_xml_text(path)
        return [(xml_text[:PREVIEW_CHARS] + "\n", "body")] if xml_text else []


def _xlsx_rows(path: Path, keyword: str = "") -> list[list[str]]:
    """读取前 20 行/前 20 列；命中词在更后面时，有界地定位到命中窗口。"""
    if load_workbook is None:
        return []
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = workbook.active

            def read_window(start_row: int, count: int) -> list[list[str]]:
                rows = []
                for row in sheet.iter_rows(
                    min_row=start_row + 1, max_row=start_row + count,
                    max_col=20, values_only=True,
                ):
                    rows.append([
                        "" if value is None else str(value).replace("\n", " ").strip()
                        for value in row
                    ])
                return rows

            rows = read_window(0, 20)
            needle = keyword.lower()
            if needle and not any(needle in cell.lower() for row in rows for cell in row):
                hit_row = None
                for offset, row in enumerate(
                    sheet.iter_rows(min_row=21, max_row=520, max_col=20, values_only=True)
                ):
                    if any(needle in str(value).lower() for value in row if value is not None):
                        hit_row = 20 + offset
                        break
                if hit_row is not None:
                    start = max(0, hit_row - 8)
                    window = read_window(start, 20)
                    rows = [rows[0], *window] if start > 0 and rows else window
            return rows
        finally:
            workbook.close()
    except Exception:
        return []


def _xls_rows(path: Path, keyword: str = "") -> list[list[str]]:
    if xlrd is None:
        return []
    try:
        workbook = xlrd.open_workbook(str(path))
        sheet = workbook.sheet_by_index(0)

        def read_window(start_row: int, count: int) -> list[list[str]]:
            rows = []
            for row_index in range(start_row, min(start_row + count, sheet.nrows)):
                rows.append([
                    str(sheet.cell_value(row_index, column)).replace("\n", " ").strip()
                    for column in range(min(20, sheet.ncols))
                ])
            return rows

        rows = read_window(0, 20)
        needle = keyword.lower()
        if needle and not any(needle in cell.lower() for row in rows for cell in row):
            hit_row = None
            for row_index in range(20, min(520, sheet.nrows)):
                if any(
                    needle in str(sheet.cell_value(row_index, column)).lower()
                    for column in range(min(20, sheet.ncols))
                ):
                    hit_row = row_index
                    break
            if hit_row is not None:
                start = max(0, hit_row - 8)
                window = read_window(start, 20)
                rows = [rows[0], *window] if start > 0 and rows else window
        return rows
    except Exception:
        return []


def _excel_rows(path: Path, keyword: str = "") -> list[list[str]]:
    if path.suffix.lower() == ".xls":
        return _xls_rows(path, keyword)
    return _xlsx_rows(path, keyword)


def _xlsx_segments(path: Path, keyword: str = "") -> list[tuple[str, str]]:
    rows = _xlsx_rows(path, keyword)
    if not rows:
        return []
    widths = []
    for index in range(10):
        longest = max((len(row[index]) for row in rows if index < len(row)), default=6)
        widths.append(min(22, max(6, longest)))
    segments: list[tuple[str, str]] = []
    for row_index, row in enumerate(rows):
        line = "  ".join(
            cell[: widths[index]].ljust(widths[index])
            for index, cell in enumerate(row)
        )
        segments.append((line + "\n", "header" if row_index == 0 else "table"))
    return segments


def _pptx_segments(path: Path, keyword: str = "") -> list[tuple[str, str]]:
    if Presentation is None:
        return []
    try:
        presentation = Presentation(str(path))
        slides = list(presentation.slides)
        needle = keyword.lower()
        start = 0
        if needle:
            # 从首个命中幻灯片开始展示，否则命中词不在预览里、无法标黄
            for index, slide in enumerate(slides):
                text = " ".join(
                    shape.text_frame.text
                    for shape in slide.shapes if shape.has_text_frame
                )
                if needle in text.lower():
                    start = index
                    break
        segments: list[tuple[str, str]] = []
        for index in range(start, len(slides)):
            segments.append((f"幻灯片 {index + 1}\n", "heading"))
            for shape in slides[index].shapes:
                if shape.has_text_frame and shape.text_frame.text.strip():
                    segments.append((shape.text_frame.text.strip() + "\n", "body"))
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        cells = [cell.text.strip() for cell in row.cells]
                        segments.append(("  │  ".join(cells) + "\n", "table"))
        return segments
    except Exception:
        return []


def _pdf_segments(path: Path, keyword: str = "") -> list[tuple[str, str]]:
    if PdfReader is None:
        return []
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    return []
            except Exception:
                return []
        pages = reader.pages
        needle = keyword.lower()
        start = 0
        if needle:
            # 命中词可能在第 10 页之后，先定位再取窗口，保证标黄可见
            for index, page in enumerate(pages):
                try:
                    text = page.extract_text() or ""
                except Exception:
                    continue
                if needle in text.lower():
                    start = index
                    break
        segments: list[tuple[str, str]] = []
        for index in range(start, min(len(pages), start + 10)):
            try:
                text = pages[index].extract_text() or ""
            except Exception:
                continue
            for line in text.splitlines():
                if line.strip():
                    segments.append((line.strip() + "\n", "body"))
        return segments
    except Exception:
        return []


def _fallback_segments(
    path: Path, ext: str, keyword: str = ""
) -> list[tuple[str, str]]:
    """旧版 / 第三方 / 改过后缀的文档在专用解析器之外做兜底提取。"""
    if ext == ".rtf":
        text = _rtf_text(path)
    else:
        text = _zip_xml_text(path)
        if not text.strip():
            text = "".join(part for part, _ in _pdf_segments(path, keyword))
        if not text.strip():
            text = _legacy_binary_text(path)
    if keyword and text:
        index = text.lower().find(keyword.lower())
        if index >= 0:
            start = max(0, index - PREVIEW_CHARS // 3)
            text = text[start:start + PREVIEW_CHARS]
    return [(text, "body")] if text.strip() else []


def _segments_for(record: FileRecord, keyword: str = "") -> list[tuple[str, str]]:
    path = Path(record.new_path)
    ext = path.suffix.lower()
    if ext in WORD_EXTS:
        segments = _docx_segments(path, keyword)
        if segments:
            return segments
    elif ext in EXCEL_EXTS:
        segments = _xlsx_segments(path, keyword)
        if segments:
            return segments
    elif ext in PPT_EXTS:
        segments = _pptx_segments(path, keyword)
        if segments:
            return segments
    elif ext == ".pdf":
        segments = _pdf_segments(path, keyword)
        if segments:
            return segments
    elif ext in TEXT_EXTS or not ext:
        text = _read_text(path, keyword)
        if text:
            return [(text, "code" if ext in CODE_EXTS else "body")]
    if ext in DOC_EXTS:
        fallback = _fallback_segments(path, ext, keyword)
        if fallback:
            return fallback
    if record.content:
        content = record.content
        if keyword:
            index = content.lower().find(keyword.lower())
            if index >= 0:
                start = max(0, index - PREVIEW_CHARS // 3)
                return [(content[start:start + PREVIEW_CHARS], "body")]
        return [(content[:PREVIEW_CHARS], "body")]
    return []


def _pin_image(pinned: bool) -> ctk.CTkImage:
    """IDEA / PyCharm 风格斜向图钉：4 倍超采样抗锯齿，Win7 下边缘平滑。

    未固定为灰色线稿（斜 45°，可钉），已固定为强调色实心并带钉入光点。
    """
    s = 96  # 超采样画布
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    color = theme.c("ACCENT") if pinned else theme.c("MUTED")
    c = s // 2

    # 先竖直绘制图钉（帽在上、针在下），再整体顺时针旋转 45°，
    # 得到 IDEA 中「钉帽在右上、针尖在左下」的经典姿态。
    # 钉帽：圆角横条
    draw.rounded_rectangle(
        (c - 28, 8, c + 28, 26), radius=8,
        fill=color if pinned else None,
        outline=color, width=7,
    )
    # 钉身：菱形肩部（Material / IDEA 图钉特征）
    diamond = [(c, 24), (c + 22, 46), (c, 68), (c - 22, 46)]
    if pinned:
        draw.polygon(diamond, fill=color)
    else:
        draw.line(diamond + [diamond[0]], fill=color, width=7, joint="curve")
    # 针：细长针尖
    draw.polygon([(c - 5, 64), (c + 5, 64), (c, 90)], fill=color)

    rotated = image.rotate(-45, resample=Image.BICUBIC, expand=True)
    bbox = rotated.getbbox()
    if bbox:
        rotated = rotated.crop(bbox)
    pixel = max(16, round(18 * theme.ui_scale()))
    fit = pixel - 2
    w, h = rotated.size
    ratio = min(fit / w, fit / h)
    scaled = rotated.resize(
        (max(1, round(w * ratio)), max(1, round(h * ratio))), Image.LANCZOS
    )
    out = Image.new("RGBA", (pixel, pixel), (0, 0, 0, 0))
    out.paste(scaled, ((pixel - scaled.width) // 2, (pixel - scaled.height) // 2), scaled)
    return ctk.CTkImage(light_image=out, dark_image=out, size=(pixel, pixel))


# ---------------------------------------------------------------------------
# Win32 可见外框测量与吸附：
# 1) Tk geometry() 的 WxH 是客户区、+x+y 是 GetWindowRect 外框左上角，
#    带标题栏的预览窗因此比无边框主窗多出标题栏/边框。
# 2) GetWindowRect 还包含 Aero 的「不可见拉伸边框」（本机左右/底各 7px），
#    只用它会留下可见缝隙且高度差 7px；DWMWA_EXTENDED_FRAME_BOUNDS 才是
#    用户真正看到的窗口边界（Win7 Aero / Win10 均支持，无 DWM 时回退 GetWindowRect）。
# 实测可见边界及相对 GetWindowRect 的 insets 后换算成 Tk geometry；定位仍走
# Tk geometry（绕过它直接 SetWindowPos 会被 Tk 的网格几何传播重新撑大）。
# ---------------------------------------------------------------------------
_DEFAULT_EXTENTS = (-7, 0, 2, 32) if os.name == "nt" else (0, 0, 0, 0)

if os.name == "nt":
    from ctypes import wintypes

    class _WinRect(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    _USER32 = ctypes.windll.user32
    _DWM = ctypes.windll.dwmapi
    _USER32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _USER32.GetAncestor.restype = wintypes.HWND
    _USER32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_WinRect)]
    _USER32.GetWindowRect.restype = wintypes.BOOL
    _DWM.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
    ]
    _GA_ROOT = 2
    _DWMWA_EXTENDED_FRAME_BOUNDS = 9

    def _outer_hwnd(widget) -> int:
        try:
            return int(_USER32.GetAncestor(int(widget.winfo_id()), _GA_ROOT))
        except Exception:
            return 0

    def _outer_rect(hwnd: int) -> tuple[int, int, int, int] | None:
        if not hwnd:
            return None
        rect = _WinRect()
        if not _USER32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return (
            int(rect.left), int(rect.top),
            int(rect.right - rect.left), int(rect.bottom - rect.top),
        )

    def _visible_rect(hwnd: int) -> tuple[int, int, int, int] | None:
        """用户实际看到的窗口边界；无 DWM（Win7 Basic）时回退 GetWindowRect。"""
        if not hwnd:
            return None
        rect = _WinRect()
        try:
            hr = _DWM.DwmGetWindowAttribute(
                hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect), ctypes.sizeof(rect),
            )
            if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
                return (
                    int(rect.left), int(rect.top),
                    int(rect.right - rect.left), int(rect.bottom - rect.top),
                )
        except Exception:
            pass
        return _outer_rect(hwnd)
else:
    def _outer_hwnd(widget) -> int:
        return 0

    def _outer_rect(hwnd: int) -> None:
        return None

    def _visible_rect(hwnd: int) -> None:
        return None


class MatchWindow(ctk.CTkToplevel):
    """单击文件的非模态预览窗口，支持图片直显与文档结构化排版。"""

    def __init__(self, master: ctk.CTk) -> None:
        super().__init__(master)
        self.withdraw()
        from .icons import apply_window_icon
        apply_window_icon(self)
        self.title("内容预览")
        self.transient(master)
        self.resizable(True, True)
        self._enlarged = False
        self._split_mode = False
        self._placing = False
        self._place_job: str | None = None
        self._last_rect: tuple[int, int, int, int] | None = None
        self._last_geometry = ""
        # 可见框 ↔ Tk geometry 换算：(dx, dy, dw, dh)，首次映射后实测缓存。
        # 目标可见框 (x,y,w,h) -> Tk geometry "{w-dw}x{h-dh}+{x+dx}+{y+dy}"。
        self._frame_extents: tuple[int, int, int, int] | None = None
        self._screen_size = (self.winfo_screenwidth(), self.winfo_screenheight())
        self.configure(fg_color=theme.SURFACE)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)
        self.protocol("WM_DELETE_WINDOW", self.hide)
        self._image_cache: dict[str, ctk.CTkImage] = {}
        # 预览文件解析（Office/PDF/图片/大文本）全部放单工作线程；
        # 主线程只负责把结果写进 Tk 控件，Win7 上选中结果不再卡死。
        self._preview_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="drop-preview"
        )
        self._preview_seq = 0
        self._preview_visible = False
        self._preview_inflight = False
        self._preview_queue: queue.Queue = queue.Queue()
        self._preview_job: str | None = None
        self._preview_debounce: str | None = None
        self._pending_preview: tuple | None = None
        self._preview_cache: dict[tuple[str, str], tuple] = {}
        self._last_keyword = ""
        self.pinned = False
        master.bind("<Configure>", self._on_master_configure, add="+")
        theme.register_theme_refresh(self._apply_theme_colors)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=theme.PAD,
                    pady=(theme.PAD, 6))
        header.grid_columnconfigure(0, weight=1)
        self._name = tk.Text(
            header, height=1, wrap="word", bd=0, highlightthickness=0,
            bg=theme.c("SURFACE"), fg=theme.c("TEXT"),
            font=theme.tk_font(21, "bold"), padx=0, pady=0, takefocus=0,
        )
        self._name.grid(row=0, column=0, sticky="ew")
        self._name.configure(state="disabled")
        header.bind("<Double-1>", lambda event: self._toggle_size())
        self._name.bind("<Double-1>", lambda event: self._toggle_size())
        self._pin_image_off = _pin_image(False)
        self._pin_image_on = _pin_image(True)
        self._pin_button = ctk.CTkButton(
            header, text="", image=self._pin_image_off, width=34, height=28,
            command=self._toggle_pin, fg_color="transparent",
            hover_color=theme.c("SURFACE_3"), corner_radius=6,
        )
        self._pin_button.grid(row=0, column=1, padx=(8, 0))
        self._pin_tooltip = ToolTip(self._pin_button)

        def _pin_enter(event) -> None:
            self._pin_button.configure(fg_color=theme.c("SURFACE_3"))
            text = "取消固定预览窗口" if self.pinned else "固定预览窗口（不随选择自动收起）"
            self._pin_tooltip.schedule(text, event.x_root, event.y_root)

        def _pin_leave(_event=None) -> None:
            self._pin_tooltip.hide()
            self._pin_button.configure(
                fg_color=theme.c("SELECTED") if self.pinned else "transparent"
            )

        self._pin_button.bind("<Enter>", _pin_enter)
        self._pin_button.bind("<Leave>", _pin_leave)

        self._path_label = tk.Text(
            self, height=1, wrap="word", bd=0, highlightthickness=0,
            bg=theme.c("SURFACE"), fg=theme.c("MUTED"),
            font=theme.tk_font(9), padx=0, pady=0, takefocus=0,
        )
        self._path_label.grid(row=1, column=0, sticky="ew", padx=theme.PAD, pady=(0, 2))
        self._path_label.configure(state="disabled")

        self._meta = tk.Text(
            self, height=2, wrap="word", bd=0, highlightthickness=0,
            bg=theme.SURFACE, fg=theme.MUTED, font=theme.tk_font(10),
            padx=0, pady=0, takefocus=0,
        )
        self._meta.grid(row=2, column=0, sticky="ew", padx=theme.PAD, pady=(0, 6))
        self._meta.configure(state="disabled")
        self._configure_field_tags(
            self._name, theme.c("TEXT"), theme.tk_font(21, "bold")
        )
        self._configure_field_tags(
            self._path_label, theme.c("MUTED"), theme.tk_font(9)
        )
        self._configure_field_tags(
            self._meta, theme.c("MUTED"), theme.tk_font(10)
        )

        self._preview_frame = ctk.CTkFrame(
            self, corner_radius=10, fg_color=theme.READER_BG
        )
        self._preview_frame.grid(row=3, column=0, sticky="nsew", padx=theme.PAD,
                                 pady=(0, theme.PAD))
        self._preview_frame.grid_columnconfigure(0, weight=1)
        self._preview_frame.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            self._preview_frame, text="内容预览",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=theme.READER_MUTED, anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=theme.INNER_PAD, pady=(10, 2))

        self._preview_text = tk.Text(
            self._preview_frame, wrap="word", bd=0, highlightthickness=0,
            bg=theme.READER_BG, fg=theme.READER_TEXT, font=theme.tk_font(12),
        )
        self._preview_text.grid(row=1, column=0, sticky="nsew", padx=theme.INNER_PAD, pady=(0, 12))
        self._scrollbar = ctk.CTkScrollbar(
            self._preview_frame, orientation="vertical",
            command=self._preview_text.yview, width=14,
            fg_color=theme.c("SCROLL_TRACK"), button_color=theme.c("SCROLL_BTN"),
            button_hover_color=theme.c("SCROLL_HOVER"), corner_radius=7,
        )
        self._scrollbar.grid(row=1, column=1, sticky="ns", pady=(0, 12), padx=(0, 6))
        self._preview_text.configure(yscrollcommand=self._scrollbar.set)
        self._configure_tags()
        self._preview_text.configure(state="disabled")

        self._image_label = ctk.CTkLabel(
            self._preview_frame, text="", fg_color="transparent"
        )
        self._image_label.grid_remove()
        self._table: ttk.Treeview | None = None
        self._table_scrollbar: ctk.CTkScrollbar | None = None
        self._table_hscrollbar: ctk.CTkScrollbar | None = None
        self._table_hit_label: ctk.CTkLabel | None = None

    def _apply_theme_colors(self) -> None:
        try:
            self.configure(fg_color=theme.c("SURFACE"))
            self._configure_field_tags(
                self._name, theme.c("TEXT"), theme.tk_font(21, "bold")
            )
            self._configure_field_tags(
                self._path_label, theme.c("MUTED"), theme.tk_font(9)
            )
            self._configure_field_tags(
                self._meta, theme.c("MUTED"), theme.tk_font(10)
            )
            self._preview_frame.configure(fg_color=theme.c("SURFACE"))
            self._preview_text.configure(bg=theme.c("SURFACE"), fg=theme.c("TEXT"))
            self._pin_image_off = _pin_image(False)
            self._pin_image_on = _pin_image(True)
            self._pin_button.configure(
                image=self._pin_image_on if self.pinned else self._pin_image_off,
                fg_color=theme.c("SELECTED") if self.pinned else "transparent",
                hover_color=theme.c("SURFACE_3"),
            )
            for scrollbar in (self._scrollbar, self._table_scrollbar, self._table_hscrollbar):
                if scrollbar is not None:
                    scrollbar.configure(
                        fg_color=theme.c("SCROLL_TRACK"),
                        button_color=theme.c("SCROLL_BTN"),
                        button_hover_color=theme.c("SCROLL_HOVER"),
                    )
            self._configure_tags()
            if self._table is not None:
                self._table.tag_configure(
                    "odd", background=theme.c("ROW_ODD"), foreground=theme.c("TEXT")
                )
                self._table.tag_configure(
                    "even", background=theme.c("ROW_EVEN"), foreground=theme.c("TEXT")
                )
                self._table.tag_configure(
                    "hit", background=theme.c("PREVIEW_HIT_BG"),
                    foreground=theme.c("PREVIEW_HIT_TEXT"),
                )
        except (tk.TclError, AttributeError):
            pass

    @staticmethod
    def _configure_field_tags(
        widget: tk.Text, fg: str, font: tuple[str, int, str]
    ) -> None:
        """给文件名/路径/标签等文本控件配好基础与命中高亮标签。"""
        widget.configure(bg=theme.c("SURFACE"), fg=fg)
        widget.tag_configure("base", foreground=fg, font=font)
        hit_font = (font[0], font[1], "bold") if len(font) >= 3 else font
        widget.tag_configure(
            "hit", background=theme.c("PREVIEW_HIT_BG"),
            foreground=theme.c("PREVIEW_HIT_TEXT"),
            font=hit_font, underline=True,
        )

    def _fill_highlighted(
        self, widget: tk.Text, value: str, keyword: str = ""
    ) -> None:
        """写入文本并把关键词命中的位置全部标黄（文件名/路径/标签同样可见）。"""
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", value, "base")
        needle = (keyword or "").strip()
        if needle and value:
            for index, match in enumerate(
                re.finditer(re.escape(needle), value, re.IGNORECASE)
            ):
                widget.tag_add(
                    "hit",
                    self._index_of(value, match.start()),
                    self._index_of(value, match.end()),
                )
                if index >= 99:
                    break
        try:
            count = widget.count("1.0", "end", "displaylines")
            lines = count[0] if isinstance(count, (tuple, list)) else count
        except (tk.TclError, TypeError, ValueError):
            lines = value.count("\n") + 1
        widget.configure(height=max(1, min(3, int(lines))))
        widget.configure(state="disabled")

    def _toggle_pin(self) -> None:
        """固定后点击主窗口空白不再自动收起预览，点 X 或再次点图钉才关闭。"""
        self._pin_tooltip.hide()
        self.pinned = not self.pinned
        self._pin_button.configure(
            image=self._pin_image_on if self.pinned else self._pin_image_off,
            fg_color=theme.c("SELECTED") if self.pinned else "transparent",
            hover_color=theme.c("SURFACE_3"),
        )

    def _configure_tags(self) -> None:
        widget = self._preview_text
        widget.tag_configure("body", foreground=theme.READER_TEXT, font=theme.tk_font(12))
        widget.tag_configure(
            "title", foreground=theme.READER_TEXT,
            font=theme.tk_font(16, "bold"),
        )
        widget.tag_configure(
            "heading", foreground=theme.c("ACCENT"),
            font=theme.tk_font(13, "bold"), spacing1=6, spacing3=3,
        )
        widget.tag_configure(
            "bullet", foreground=theme.READER_TEXT,
            font=theme.tk_font(12), lmargin1=16, lmargin2=16,
        )
        widget.tag_configure("code", foreground=theme.READER_TEXT, font=theme.tk_font(11))
        widget.tag_configure("table", foreground=theme.READER_TEXT, font=theme.tk_font(11))
        widget.tag_configure(
            "header", foreground=theme.c("ACCENT"), font=theme.tk_font(11, "bold")
        )
        widget.tag_configure("muted", foreground=theme.READER_MUTED)
        widget.tag_configure(
            "hit", background=theme.c("PREVIEW_HIT_BG"),
            foreground=theme.c("PREVIEW_HIT_TEXT"),
            font=theme.tk_font(13, "bold"), underline=True,
        )

    def show(self, record: FileRecord, keyword: str = "") -> None:
        self._preview_seq += 1
        seq = self._preview_seq
        self._preview_visible = True
        self._last_keyword = keyword
        self.title(f"内容预览 · {record.filename}")
        # 文件名、路径、标签同步刷新并标黄：方向键切换时立刻给出反馈。
        self._fill_highlighted(self._name, record.filename, keyword)
        self._fill_highlighted(self._path_label, record.new_path, keyword)
        self._fill_highlighted(
            self._meta,
            f"归档时间：{str(record.created_at)[:16].replace('T', ' ')}   ·   大小：{format_size(record.file_size)}\n"
            f"标签：{record.tags or '无'}",
            keyword,
        )

        # 已显示时跳过 deiconify/lift/topmost 等重操作，消除方向键连按闪烁。
        was_mapped = self.winfo_ismapped()
        self._finish_show(resize=not was_mapped)

        cache_key = (record.new_path, keyword)
        cached = self._preview_cache.get(cache_key)
        if cached is not None:
            self._cancel_preview_debounce()
            self._preview_inflight = False
            self._apply_preview(seq, cached)
            return

        if not was_mapped:
            self._show_message("正在加载预览…")
        # 合并快速连按产生的解析请求：只在停顿后提交最后一个文件，
        # 单线程池不再堆积过期任务，预览切换跟手。
        self._preview_inflight = True
        self._cancel_preview_debounce()
        self._pending_preview = (seq, record, keyword)
        try:
            self._preview_debounce = self.after(70, self._submit_preview)
        except (tk.TclError, RuntimeError):
            pass

    def _cancel_preview_debounce(self) -> None:
        if self._preview_debounce is not None:
            try:
                self.after_cancel(self._preview_debounce)
            except (tk.TclError, ValueError):
                pass
            self._preview_debounce = None
        self._pending_preview = None

    def _submit_preview(self) -> None:
        self._preview_debounce = None
        pending = self._pending_preview
        self._pending_preview = None
        if pending is None:
            return
        seq, record, keyword = pending
        if seq != self._preview_seq or not self._preview_visible:
            return

        def work() -> None:
            try:
                payload = self._compute_preview(record, keyword)
            except Exception:
                payload = ("message", "无法预览该文件")
            if seq != self._preview_seq:
                return
            if len(self._preview_cache) >= 24:
                self._preview_cache.clear()
            self._preview_cache[(record.new_path, keyword)] = payload
            self._preview_queue.put((seq, payload))

        try:
            self._preview_pool.submit(work)
            self._start_preview_drain()
        except RuntimeError:  # 关闭中
            pass

    def _compute_preview(self, record: FileRecord, keyword: str) -> tuple:
        """纯解析工作：在后台线程完成，绝不触碰 Tk 控件。"""
        path = Path(record.new_path)
        ext = path.suffix.lower()
        if _is_binary_file(path, ext):
            # 仅压缩包/可执行文件等真二进制不弹窗；从其他文件切换时收起旧窗口。
            return ("none",)
        if ext in IMAGE_EXTS:
            image = self._load_image(path)
            return ("image", image) if image is not None else ("none",)
        if ext in TABLE_EXTS:
            return ("table", _excel_rows(path, keyword))
        segments = _segments_for(record, keyword)
        return ("text",) + self._prepare_text(segments, record, keyword)

    def _load_image(self, path: Path) -> ctk.CTkImage | None:
        key = str(path)
        image = self._image_cache.get(key)
        if image is not None:
            return image
        try:
            with Image.open(path) as source:
                source = source.convert("RGB")
                source.thumbnail((460, 240), Image.Resampling.LANCZOS)
                image = ctk.CTkImage(
                    light_image=source.copy(), dark_image=source.copy(),
                    size=source.size,
                )
            self._image_cache[key] = image
            return image
        except Exception:
            return None

    @staticmethod
    def _prepare_text(segments, record: FileRecord, keyword: str) -> tuple:
        """把分段、命中位置说明与高亮区间算好；主线程只做控件插入。"""
        needle = (keyword or "").strip()
        display = "".join(text for text, _ in segments)
        # 兜底：专用解析器可能只展示前若干行/页，命中词不在其中。此时用已
        # 索引的正文截取命中窗口追加，保证"搜索命中 => 预览必定标黄"。
        if needle and record.content and needle.lower() not in display.lower():
            index = record.content.lower().find(needle.lower())
            if index >= 0:
                start = max(0, index - 120)
                end = min(len(record.content), index + len(needle) + 120)
                prefix = "…" if start > 0 else ""
                suffix = "…" if end < len(record.content) else ""
                segments.append(
                    (f"\n{prefix}{record.content[start:end]}{suffix}\n", "body")
                )
                display = "".join(text for text, _ in segments)
        if not display.strip():
            display = "该文件没有可预览的文本内容。"
            segments = [(display, "muted")]
        # 明确告诉用户到底是哪一项命中：文件名 / 标签 / 路径 / 正文内容。
        banner = ""
        if needle:
            low = needle.lower()
            places = []
            if low in record.filename.lower():
                places.append("文件名")
            if low in (record.tags or "").lower():
                places.append("标签")
            if low in record.new_path.lower():
                places.append("路径")
            if low in display.lower():
                places.append("正文内容")
            if places:
                banner = f"命中关键词「{needle}」：{'、'.join(places)}\n\n"
                segments.insert(0, (banner, "muted"))
                display = banner + display
        # 命中词极多时限制标注数量：Win7 上 tk.Text 逐个 tag_add 会明显卡顿。
        ranges: list[tuple[int, int]] = []
        if needle:
            for match in re.finditer(re.escape(needle), display, re.IGNORECASE):
                # 顶部说明条始终可见，不参与滚动定位，也不重复标黄。
                if match.start() < len(banner):
                    continue
                ranges.append((match.start(), match.end()))
                if len(ranges) >= 100:
                    break
        return segments, ranges

    def _start_preview_drain(self) -> None:
        if self._preview_job is None and self._preview_visible:
            try:
                self._preview_job = self.after(30, self._poll_preview)
            except (tk.TclError, RuntimeError):
                pass

    def _poll_preview(self) -> None:
        self._preview_job = None
        try:
            while True:
                seq, payload = self._preview_queue.get_nowait()
                if seq == self._preview_seq:
                    self._apply_preview(seq, payload)
        except queue.Empty:
            pass
        if self._preview_visible and self._preview_inflight:
            self._start_preview_drain()

    def _apply_preview(self, seq: int, payload: tuple) -> None:
        if seq != self._preview_seq or not self._preview_visible:
            return
        self._preview_inflight = False
        # 结果到达时再切换视图，避免按键过程中先清空旧内容造成闪烁。
        self._reset_view()
        kind = payload[0]
        if kind == "none":
            if self.pinned:
                self._show_message("该文件不支持内容预览")
            else:
                self.hide()
            return
        if kind == "image":
            self._apply_image(payload[1])
            return
        if kind == "table":
            if not self._show_table_rows(payload[1], self._last_keyword):
                self._show_message("暂无表格数据")
            return
        if kind == "text":
            self._apply_text(payload[1], payload[2])
            return
        self._show_message(payload[1])

    def _reset_view(self) -> None:
        if self._table is not None:
            self._table.destroy()
            self._table = None
        if self._table_scrollbar is not None:
            self._table_scrollbar.destroy()
            self._table_scrollbar = None
        if self._table_hscrollbar is not None:
            self._table_hscrollbar.destroy()
            self._table_hscrollbar = None
        if self._table_hit_label is not None:
            self._table_hit_label.destroy()
            self._table_hit_label = None
        self._image_label.grid_remove()
        self._image_label.configure(image=None)
        self._show_text()

    def _finish_show(self, resize: bool = True) -> None:
        # 取消待处理的节流定位，避免它随后用旧尺寸覆盖默认尺寸。
        if self._place_job is not None:
            try:
                self.after_cancel(self._place_job)
            except tk.TclError:
                pass
            self._place_job = None
        self._last_rect = None
        self._last_geometry = ""
        self._place(resize=resize)
        if not resize and self.winfo_ismapped():
            # 已显示且只是切换文件：不再重复 deiconify/lift/topmost。
            return
        self.deiconify()
        self.after_idle(self._realign_after_show)
        self.lift()
        self.attributes("-topmost", True)
        self.after(200, lambda: self.attributes("-topmost", False))

    def _apply_image(self, image: ctk.CTkImage) -> bool:
        self._hide_table()
        self._preview_text.grid_remove()
        self._scrollbar.grid_remove()
        self._image_label.configure(image=image, text="")
        self._image_label.grid(row=1, column=0, sticky="nsew", padx=theme.INNER_PAD, pady=(0, 12))
        return True

    def _hide_image(self) -> None:
        self._image_label.grid_remove()
        self._image_label.configure(image=None)
        self._show_text()

    def _show_text(self) -> None:
        self._preview_text.grid()
        self._scrollbar.grid()

    def _hide_text(self) -> None:
        self._preview_text.grid_remove()
        self._scrollbar.grid_remove()

    def _hide_table(self) -> None:
        if self._table is not None:
            self._table.destroy()
            self._table = None
        if self._table_scrollbar is not None:
            self._table_scrollbar.destroy()
            self._table_scrollbar = None
        if self._table_hscrollbar is not None:
            self._table_hscrollbar.destroy()
            self._table_hscrollbar = None
        if self._table_hit_label is not None:
            self._table_hit_label.destroy()
            self._table_hit_label = None
        self._show_text()

    def _show_message(self, message: str) -> None:
        self._hide_table()
        widget = self._preview_text
        widget.configure(state="normal", bg=theme.READER_BG, fg=theme.READER_TEXT)
        widget.delete("1.0", "end")
        widget.insert("end", message, "muted")
        widget.configure(state="disabled")

    def _show_table_rows(self, rows: list[list[str]], keyword: str) -> bool:
        if not rows:
            return False

        self._hide_table()
        self._hide_text()
        column_count = max(1, min(20, max(len(row) for row in rows)))
        columns = [get_column_letter(index + 1) for index in range(column_count)]
        first = rows[0]
        filled = [cell for cell in first if cell.strip()]

        def is_number(value: str) -> bool:
            try:
                float(value)
                return True
            except ValueError:
                return False

        has_header = len(filled) >= 2 and not all(is_number(cell) for cell in filled)
        headers = first if has_header else columns
        data_rows = rows[1:] if has_header else rows
        needle = keyword.lower()

        theme.refresh_ttk_styles(self)

        longest_per_column = [
            headers[index] if index < len(headers) else columns[index]
            for index in range(column_count)
        ]
        for row in data_rows:
            for index in range(column_count):
                if index < len(row):
                    candidate = row[index][:80]
                    if len(candidate) > len(longest_per_column[index]):
                        longest_per_column[index] = candidate
        measure = tkfont.Font(
            family=theme.font_family(), size=round(11 * theme.dpi_scale())
        )
        widths = [
            min(220, max(72, measure.measure(longest) + 18 + (24 if i == 0 and needle else 0)))
            for i, longest in enumerate(longest_per_column)
        ]

        table = ttk.Treeview(
            self._preview_frame, columns=columns, show="headings",
            style="Preview.Treeview", selectmode="browse", height=10,
        )
        for index, column in enumerate(columns):
            table.heading(column, text=headers[index] if index < len(headers) else column)
            table.column(
                column, width=widths[index], minwidth=60,
                anchor="w", stretch=True,
            )
        table.tag_configure("odd", background=theme.c("ROW_ODD"), foreground=theme.c("TEXT"))
        table.tag_configure("even", background=theme.c("ROW_EVEN"), foreground=theme.c("TEXT"))
        table.tag_configure(
            "hit", background=theme.c("PREVIEW_HIT_BG"),
            foreground=theme.c("PREVIEW_HIT_TEXT"),
            font=theme.tk_font(11, "bold"),
        )

        for index, row in enumerate(data_rows):
            values = [row[col][:80] if col < len(row) else "" for col in range(column_count)]
            if needle and any(needle in value.lower() for value in values):
                values[0] = "• " + values[0]
                tags = ("hit",)
            else:
                tags = ("odd" if index % 2 else "even",)
            table.insert("", "end", values=values, tags=tags)

        table.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 4))
        scrollbar = ctk.CTkScrollbar(
            self._preview_frame, orientation="vertical", command=table.yview,
            width=14, fg_color=theme.c("SCROLL_TRACK"),
            button_color=theme.c("SCROLL_BTN"),
            button_hover_color=theme.c("SCROLL_HOVER"), corner_radius=7,
        )
        scrollbar.grid(row=1, column=1, sticky="ns", pady=(0, 4), padx=(0, 6))
        table.configure(yscrollcommand=scrollbar.set)
        horizontal = ctk.CTkScrollbar(
            self._preview_frame, orientation="horizontal", command=table.xview,
            height=14, fg_color=theme.c("SCROLL_TRACK"),
            button_color=theme.c("SCROLL_BTN"),
            button_hover_color=theme.c("SCROLL_HOVER"), corner_radius=7,
        )
        horizontal.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 8))
        table.configure(xscrollcommand=horizontal.set)
        self._preview_frame.grid_rowconfigure(2, weight=0)
        self._table = table
        self._table_scrollbar = scrollbar
        self._table_hscrollbar = horizontal

        if needle and any(needle in str(header).lower() for header in headers):
            self._table_hit_label = ctk.CTkLabel(
                self._preview_frame,
                text=f"命中关键词：{keyword}",
                fg_color=theme.c("PREVIEW_HIT_BG"),
                text_color=theme.c("PREVIEW_HIT_TEXT"),
                corner_radius=4, font=ctk.CTkFont(size=10, weight="bold"), anchor="w",
            )
            self._table_hit_label.grid(row=0, column=1, sticky="w", padx=8)

        if needle:
            for item in table.get_children():
                if "hit" in table.item(item, "tags"):
                    table.see(item)
                    break
        return True

    def _apply_text(self, segments, ranges: list[tuple[int, int]]) -> None:
        """主线程只做 Tk 文本插入与有限的命中标注。"""
        widget = self._preview_text
        widget.configure(state="normal", bg=theme.READER_BG, fg=theme.READER_TEXT)
        self._configure_tags()
        widget.delete("1.0", "end")
        for text, tag in segments:
            widget.insert("end", text, tag)

        display = "".join(text for text, _ in segments)
        first_hit = None
        for start_offset, end_offset in ranges:
            start = self._index_of(display, start_offset)
            end = self._index_of(display, end_offset)
            widget.tag_add("hit", start, end)
            if first_hit is None:
                first_hit = start
        widget.configure(state="disabled")
        if first_hit is not None:
            # 布局稳定后再精确滚动到命中处，确保高亮可见
            self.after_idle(lambda: self._scroll_to_hit(first_hit))

    def _scroll_to_hit(self, index: str) -> None:
        try:
            self._preview_text.see(index)
        except tk.TclError:
            pass

    @staticmethod
    def _index_of(text: str, offset: int) -> str:
        prefix = text[:offset]
        line = prefix.count("\n") + 1
        column = len(prefix) - prefix.rfind("\n") - 1
        return f"{line}.{column}"

    def hide(self) -> None:
        self._cancel_preview_debounce()
        tooltip = getattr(self, "_pin_tooltip", None)
        if tooltip is not None:
            tooltip.hide()
        self._preview_visible = False
        self._preview_inflight = False
        self._preview_seq += 1
        self.withdraw()

    def _toggle_size(self) -> None:
        self._enlarged = not self._enlarged
        self._place()

    def _on_master_configure(self, event=None) -> None:
        # 拖动主窗口时 Configure 会高频触发；30ms 节流，只处理最后一次。
        if event is not None and event.widget is not self.master:
            return
        if self._place_job is not None:
            return
        try:
            if self.winfo_ismapped():
                self._place_job = self.after(30, self._run_deferred_place)
        except tk.TclError:
            pass

    def _run_deferred_place(self) -> None:
        self._place_job = None
        try:
            if self.winfo_ismapped():
                self._place(resize=False)
        except tk.TclError:
            pass

    def _refresh_frame_extents(self) -> None:
        """窗口映射后实测可见框与 Tk geometry 的换算偏移，只测一次。"""
        if self._frame_extents is not None or not self.winfo_ismapped():
            return
        if not self._last_geometry:
            return
        hwnd = _outer_hwnd(self)
        gwr = _outer_rect(hwnd)
        visible = _visible_rect(hwnd)
        if gwr is None or visible is None:
            return
        gx, gy, req_w, req_h = self._parse_geometry(self._last_geometry)
        cw, ch = self.winfo_width(), self.winfo_height()
        # Tk 已真正落地上次 geometry（客户区尺寸与外框位置都对上）时才能实测。
        if (cw, ch) != (req_w, req_h) or (gwr[0], gwr[1]) != (gx, gy):
            return
        # 可见框相对 GetWindowRect 的内缩（Aero 不可见拉伸边框）
        il = visible[0] - gwr[0]
        it = visible[1] - gwr[1]
        ir = (gwr[0] + gwr[2]) - (visible[0] + visible[2])
        ib = (gwr[1] + gwr[3]) - (visible[1] + visible[3])
        dx, dy = -il, -it
        # 目标可见框 (x,y,w,h) -> geometry：+x 用 gwr 左上角（=x-il），
        # 客户区 = 可见宽高 - (GetWindowRect 装饰宽高 - 两侧内缩)。
        dw = (gwr[2] - cw) - il - ir
        dh = (gwr[3] - ch) - it - ib
        if 0 <= dw <= 80 and 0 <= dh <= 80 and -40 <= dx <= 40 and -40 <= dy <= 40:
            self._frame_extents = (dx, dy, dw, dh)

    def _realign_after_show(self) -> None:
        """deiconify 后补一次可见框校准，锁定真实 Aero 边框偏移。"""
        try:
            if self.winfo_ismapped():
                self._refresh_frame_extents()
                self._last_rect = None
                self._last_geometry = ""
                self._place(resize=False)
        except tk.TclError:
            pass

    def _set_geometry(self, spec: str) -> None:
        """缓存目标 spec，相同则跳过 Tk 调用；节流已覆盖高频场景。"""
        if spec == self._last_geometry:
            return
        self._last_geometry = spec
        self.geometry(spec)

    def _set_outer_rect(self, x: int, y: int, w: int, h: int) -> None:
        """按目标可见框换算成 Tk geometry；缓存相同目标避免高频拖动重复调用。"""
        rect = (int(x), int(y), max(1, int(w)), max(1, int(h)))
        if rect == self._last_rect:
            return
        self._last_rect = rect
        dx, dy, dw, dh = self._frame_extents or _DEFAULT_EXTENTS
        self._set_geometry(
            f"{max(1, rect[2] - dw)}x{max(1, rect[3] - dh)}"
            f"+{rect[0] + dx}+{rect[1] + dy}"
        )

    def _place(self, resize: bool = True) -> None:
        if self._placing:
            return
        self._placing = True
        try:
            self._apply_place(resize)
        finally:
            self._placing = False

    def _apply_place(self, resize: bool) -> None:
        master = self.master
        master_rect = _visible_rect(_outer_hwnd(master))
        if master_rect is None:
            mx, my, mw, mh = self._parse_geometry(master.geometry())
        else:
            mx, my, mw, mh = master_rect
        screen_w, screen_h = self._screen_size
        self._refresh_frame_extents()
        _, _, dw, _ = self._frame_extents or _DEFAULT_EXTENTS

        # 主窗口全屏或贴靠左半屏时，预览自动占满右半屏；
        # 主窗口恢复为普通居中窗口后回到跟随模式。
        try:
            zoomed = master.state() == "zoomed"
        except tk.TclError:
            zoomed = False
        half = screen_w // 2
        if zoomed or (mx <= 2 and mw <= half + 80):
            self._split_mode = True
        elif mx > 12 or mw > half + 80:
            if self._split_mode:
                resize = True
            self._split_mode = False

        if self._split_mode:
            self._enlarged = False
            self._set_outer_rect(half, 0, screen_w - half, screen_h)
            return

        if resize:
            client_w = int(mw * 0.8) if self._enlarged else mw // 2
            width = client_w + dw
            if self._enlarged:
                # 放大宽度放不下时收窄到可用侧，避免盖住主窗口。
                right_space = screen_w - 8 - (mx + mw)
                left_space = mx - 8
                width = min(
                    width, max(320, right_space if right_space >= left_space else left_space)
                )
        else:
            width = (
                self._last_rect[2] if self._last_rect
                else max(320, self.winfo_width()) + dw
            )
        # 外框高度与主窗口一致、上下边齐平；右侧紧贴主窗口右边缘（无缝隙），
        # 右侧放不下则切到左侧紧贴主窗口左边缘。
        height = mh
        y = my
        right_x = mx + mw
        left_x = mx - width
        if right_x + width <= screen_w - 8:
            x = right_x
        elif left_x >= 8:
            x = left_x
        else:
            x = max(8, min(right_x, screen_w - width - 8))
        self._set_outer_rect(x, y, width, height)

    @staticmethod
    def _parse_geometry(value: str) -> tuple[int, int, int, int]:
        """从 geometry 字符串解析 x/y/w/h，避免 DPI 缩放下 winfo_* 的偏差。"""
        head, _, tail = value.partition("+")
        width, _, height = head.partition("x")
        x, _, y = tail.partition("+")
        try:
            return int(x), int(y), int(width), int(height)
        except ValueError:
            return 0, 0, 1120, 720

