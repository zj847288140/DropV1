"""极简 SVG 子集栅格化器，只依赖 Pillow。

为什么不用 cairosvg / svglib：它们要么需要本机 cairo DLL，要么依赖
reportlab，会在打包和 Win7 上引入额外风险。这里只实现图标用得到的
子集，源码即资源，任何 DPI 都按目标像素精确重绘，不会放大发虚。

支持元素：path、rect、circle、ellipse、polygon、polyline、line、
g、text、linearGradient。
路径命令：M L H V C S Q T Z（含相对指令与简写）。
扩展属性：data-min-size / data-max-size 控制某层在多大尺寸才出现，
用来给 16px 隐藏细节、给 48px 以上增加装饰。
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_NUM_RE = re.compile(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?")
_TOKEN = re.compile(
    r"([MmLlHhVvCcSsQqTtZz])|([-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?)"
)
_TRANSFORM = re.compile(r"(matrix|translate|scale|rotate)\s*\(([^)]*)\)")
_ARGC = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "Z": 0}
_NAMED = {
    "white": (255, 255, 255),
    "black": (0, 0, 0),
    "none": None,
    "transparent": None,
}
_FONTS: dict[int, ImageFont.ImageFont] = {}
_DOCS: dict[str, "SvgIcon | None"] = {}

# 仿射矩阵 (a, b, c, d, e, f)：x' = a*x + c*y + e，y' = b*x + d*y + f
Matrix = tuple


def _mul(left: Matrix, right: Matrix) -> Matrix:
    """组合两个矩阵：先应用 right，再应用 left。"""
    a0, a1, a2, a3, a4, a5 = left
    b0, b1, b2, b3, b4, b5 = right
    return (
        a0 * b0 + a2 * b1,
        a1 * b0 + a3 * b1,
        a0 * b2 + a2 * b3,
        a1 * b2 + a3 * b3,
        a0 * b4 + a2 * b5 + a4,
        a1 * b4 + a3 * b5 + a5,
    )


def _apply(matrix: Matrix, x: float, y: float) -> tuple[float, float]:
    return (
        matrix[0] * x + matrix[2] * y + matrix[4],
        matrix[1] * x + matrix[3] * y + matrix[5],
    )


def _scale_of(matrix: Matrix) -> float:
    return math.sqrt(abs(matrix[0] * matrix[3] - matrix[1] * matrix[2])) or 1.0


def _float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _tag(element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _parse_transform(text, base: Matrix) -> Matrix:
    if not text:
        return base
    matrix = base
    for name, args in _TRANSFORM.findall(text):
        values = [float(v) for v in _NUM_RE.findall(args)]
        if not values:
            continue
        if name == "translate":
            tx = values[0]
            ty = values[1] if len(values) > 1 else 0.0
            matrix = _mul(matrix, (1.0, 0.0, 0.0, 1.0, tx, ty))
        elif name == "scale":
            sx = values[0]
            sy = values[1] if len(values) > 1 else sx
            matrix = _mul(matrix, (sx, 0.0, 0.0, sy, 0.0, 0.0))
        elif name == "rotate":
            angle = math.radians(values[0])
            cos, sin = math.cos(angle), math.sin(angle)
            rotation: Matrix = (cos, sin, -sin, cos, 0.0, 0.0)
            if len(values) >= 3:
                cx, cy = values[1], values[2]
                rotation = _mul(
                    (1.0, 0.0, 0.0, 1.0, cx, cy),
                    _mul(rotation, (1.0, 0.0, 0.0, 1.0, -cx, -cy)),
                )
            matrix = _mul(matrix, rotation)
        elif name == "matrix" and len(values) == 6:
            matrix = _mul(matrix, tuple(values))
    return matrix


def _color(value, opacity: float = 1.0):
    if not value:
        return None
    text = value.strip()
    if text.startswith("url(") or text.lower() in ("none", "transparent"):
        return None
    if text.startswith("#"):
        digits = text[1:]
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) != 6:
            return None
        try:
            rgb = tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            return None
        return (*rgb, round(255 * max(0.0, min(1.0, opacity))))
    if text.lower().startswith("rgb"):
        numbers = [float(v) for v in _NUM_RE.findall(text)]
        if len(numbers) >= 3:
            return (
                round(numbers[0]), round(numbers[1]), round(numbers[2]),
                round(255 * max(0.0, min(1.0, opacity))),
            )
        return None
    rgb = _NAMED.get(text.lower())
    if rgb is None:
        return None
    return (*rgb, round(255 * max(0.0, min(1.0, opacity))))


_STYLE_KEYS = (
    "fill", "fill-opacity", "stroke", "stroke-width",
    "stroke-opacity", "stroke-linecap", "stroke-linejoin",
)


def _merge_style(element, inherited: dict) -> dict:
    """SVG 的呈现属性会从 <g> 继承到子元素，这里显式合并一次。"""
    style = dict(inherited)
    for name in _STYLE_KEYS:
        value = element.get(name)
        if value is not None:
            style[name] = value
    return style


def _font(pixel_size: int) -> ImageFont.ImageFont:
    if pixel_size not in _FONTS:
        try:
            _FONTS[pixel_size] = ImageFont.load_default(size=pixel_size)
        except TypeError:  # Pillow < 10.1 不支持 size 参数
            _FONTS[pixel_size] = ImageFont.load_default()
    return _FONTS[pixel_size]


def _cubic(points: list, p0, p1, p2, p3, steps: int = 16) -> None:
    for index in range(1, steps + 1):
        t = index / steps
        mt = 1 - t
        points.append((
            mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
            mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1],
        ))


def _quad(points: list, p0, p1, p2, steps: int = 12) -> None:
    for index in range(1, steps + 1):
        t = index / steps
        mt = 1 - t
        points.append((
            mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0],
            mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1],
        ))


def _path_subpaths(data: str) -> list[list[tuple[float, float]]]:
    tokens: list = []
    for match in _TOKEN.finditer(data or ""):
        tokens.append(match.group(1) if match.group(1) else float(match.group(2)))

    subpaths: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    x = y = 0.0
    start_x = start_y = 0.0
    last_cubic = None
    last_quad = None
    command = None
    index = 0
    total = len(tokens)

    while index < total:
        token = tokens[index]
        if isinstance(token, str):
            command = token
            index += 1
            if command in "Zz":
                if current:
                    current.append((start_x, start_y))
                    subpaths.append(current)
                    current = []
                x, y = start_x, start_y
                last_cubic = last_quad = None
            continue
        if command is None:
            break
        letter = command.upper()
        need = _ARGC.get(letter, 0)
        if need == 0 or index + need > total:
            break
        args = tokens[index:index + need]
        index += need
        relative = command.islower()

        if letter == "M":
            nx, ny = args
            x, y = (x + nx, y + ny) if relative else (nx, ny)
            if current:
                subpaths.append(current)
            current = [(x, y)]
            start_x, start_y = x, y
            command = "l" if relative else "L"
            last_cubic = last_quad = None
        elif letter == "L":
            nx, ny = args
            x, y = (x + nx, y + ny) if relative else (nx, ny)
            current.append((x, y))
            last_cubic = last_quad = None
        elif letter == "H":
            x = x + args[0] if relative else args[0]
            current.append((x, y))
            last_cubic = last_quad = None
        elif letter == "V":
            y = y + args[0] if relative else args[0]
            current.append((x, y))
            last_cubic = last_quad = None
        elif letter == "C":
            if relative:
                x1, y1, x2, y2, nx, ny = (
                    x + args[0], y + args[1], x + args[2], y + args[3],
                    x + args[4], y + args[5],
                )
            else:
                x1, y1, x2, y2, nx, ny = args
            _cubic(current, (x, y), (x1, y1), (x2, y2), (nx, ny))
            last_cubic = (x2, y2)
            last_quad = None
            x, y = nx, ny
        elif letter == "S":
            x1, y1 = (2 * x - last_cubic[0], 2 * y - last_cubic[1]) if last_cubic else (x, y)
            if relative:
                x2, y2, nx, ny = x + args[0], y + args[1], x + args[2], y + args[3]
            else:
                x2, y2, nx, ny = args
            _cubic(current, (x, y), (x1, y1), (x2, y2), (nx, ny))
            last_cubic = (x2, y2)
            last_quad = None
            x, y = nx, ny
        elif letter == "Q":
            if relative:
                x1, y1, nx, ny = x + args[0], y + args[1], x + args[2], y + args[3]
            else:
                x1, y1, nx, ny = args
            _quad(current, (x, y), (x1, y1), (nx, ny))
            last_quad = (x1, y1)
            last_cubic = None
            x, y = nx, ny
        elif letter == "T":
            x1, y1 = (2 * x - last_quad[0], 2 * y - last_quad[1]) if last_quad else (x, y)
            nx, ny = (x + args[0], y + args[1]) if relative else args
            _quad(current, (x, y), (x1, y1), (nx, ny))
            last_quad = (x1, y1)
            last_cubic = None
            x, y = nx, ny

    if current:
        subpaths.append(current)
    return subpaths


def _rect_points(x, y, width, height, rx, ry):
    if rx <= 0 or ry <= 0:
        return [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]
    rx = min(rx, width / 2)
    ry = min(ry, height / 2)
    points = [(x + rx, y)]
    corners = (
        (x + width - rx, y + ry, -90.0),
        (x + width - rx, y + height - ry, 0.0),
        (x + rx, y + height - ry, 90.0),
        (x + rx, y + ry, 180.0),
    )
    for cx, cy, start in corners:
        for step in range(1, 9):
            angle = math.radians(start + 90.0 * step / 8)
            points.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
    return points


def _ellipse_points(cx, cy, rx, ry, steps: int = 48):
    return [
        (cx + rx * math.cos(2 * math.pi * i / steps),
         cy + ry * math.sin(2 * math.pi * i / steps))
        for i in range(steps)
    ]


def _geometry(tag: str, element) -> list[list[tuple[float, float]]]:
    if tag == "path":
        return _path_subpaths(element.get("d", ""))
    if tag == "rect":
        x, y = _float(element.get("x")), _float(element.get("y"))
        width, height = _float(element.get("width")), _float(element.get("height"))
        if width <= 0 or height <= 0:
            return []
        rx = _float(element.get("rx"), 0.0) or _float(element.get("ry"), 0.0)
        ry = _float(element.get("ry"), 0.0) or rx
        return [_rect_points(x, y, width, height, rx, ry)]
    if tag in ("circle", "ellipse"):
        cx, cy = _float(element.get("cx")), _float(element.get("cy"))
        rx = _float(element.get("r"), 0.0) or _float(element.get("rx"), 0.0)
        ry = _float(element.get("r"), 0.0) or _float(element.get("ry"), 0.0)
        if rx <= 0 or ry <= 0:
            return []
        return [_ellipse_points(cx, cy, rx, ry)]
    if tag in ("polygon", "polyline"):
        values = [float(v) for v in _NUM_RE.findall(element.get("points", ""))]
        points = list(zip(values[0::2], values[1::2]))
        return [points] if len(points) >= 2 else []
    if tag == "line":
        return [[
            (_float(element.get("x1")), _float(element.get("y1"))),
            (_float(element.get("x2")), _float(element.get("y2"))),
        ]]
    return []


class _Gradient:
    def __init__(self, element) -> None:
        self.x1 = _float(element.get("x1"), 0.0)
        self.y1 = _float(element.get("y1"), 0.0)
        self.x2 = _float(element.get("x2"), 1.0)
        self.y2 = _float(element.get("y2"), 0.0)
        self.units = element.get("gradientUnits", "objectBoundingBox")
        stops = []
        for stop in element:
            if _tag(stop) != "stop":
                continue
            offset = stop.get("offset", "0")
            position = _float(offset.rstrip("%"), 0.0)
            if offset.strip().endswith("%"):
                position /= 100.0
            color = _color(
                stop.get("stop-color", "#000000"),
                _float(stop.get("stop-opacity"), 1.0),
            )
            if color is not None:
                stops.append((max(0.0, min(1.0, position)), color))
        stops.sort(key=lambda item: item[0])
        self.stops = stops or [(0.0, (0, 0, 0, 255)), (1.0, (0, 0, 0, 255))]

    def image(self, size, box):
        x0, y0, x1, y1 = box
        if self.units == "objectBoundingBox":
            width = max(1e-6, x1 - x0)
            height = max(1e-6, y1 - y0)
            ax, ay = x0 + self.x1 * width, y0 + self.y1 * height
            bx, by = x0 + self.x2 * width, y0 + self.y2 * height
        else:
            ax, ay, bx, by = self.x1, self.y1, self.x2, self.y2
        dx, dy = bx - ax, by - ay
        length_sq = dx * dx + dy * dy
        steps = 48
        small = Image.new("RGBA", (steps, steps))
        pixels = small.load()
        for row in range(steps):
            py = y0 + (row + 0.5) / steps * (y1 - y0)
            for col in range(steps):
                px = x0 + (col + 0.5) / steps * (x1 - x0)
                if length_sq <= 1e-9:
                    ratio = 0.0
                else:
                    ratio = ((px - ax) * dx + (py - ay) * dy) / length_sq
                pixels[col, row] = self._sample(max(0.0, min(1.0, ratio)))
        return small.resize(size, Image.Resampling.BILINEAR)

    def _sample(self, ratio: float):
        previous_offset, previous_color = self.stops[0]
        for offset, color in self.stops[1:]:
            if ratio <= offset:
                span = offset - previous_offset
                mix = 0.0 if span <= 1e-9 else (ratio - previous_offset) / span
                return tuple(
                    round(previous_color[i] * (1 - mix) + color[i] * mix)
                    for i in range(4)
                )
            previous_offset, previous_color = offset, color
        return self.stops[-1][1]


class SvgIcon:
    """一个 SVG 文件，可按任意像素尺寸精确重绘。"""

    def __init__(self, path: Path) -> None:
        root = ET.parse(str(path)).getroot()
        self.root = root
        view = (root.get("viewBox") or "").replace(",", " ").split()
        if len(view) == 4:
            self.width = float(view[2]) or 128.0
            self.height = float(view[3]) or 128.0
        else:
            self.width = _float(root.get("width"), 128.0) or 128.0
            self.height = _float(root.get("height"), 128.0) or 128.0
        self.gradients = {}
        for element in root.iter():
            if _tag(element) == "linearGradient" and element.get("id"):
                self.gradients[element.get("id")] = _Gradient(element)

    def render(self, size: int) -> Image.Image:
        size = max(4, int(size))
        if size <= 48:
            supersample = 4
        elif size <= 96:
            supersample = 3
        else:
            supersample = 2
        canvas_width = size * supersample
        canvas_height = max(1, round(canvas_width * self.height / self.width))
        matrix = (
            canvas_width / self.width, 0.0, 0.0,
            canvas_height / self.height, 0.0, 0.0,
        )
        canvas = Image.new("RGBA", (canvas_width, canvas_height), (0, 0, 0, 0))
        self._walk(self.root, matrix, canvas, size, 1.0, {})
        return canvas.resize(
            (size, max(1, round(size * self.height / self.width))),
            Image.Resampling.LANCZOS,
        )

    def _walk(self, element, matrix: Matrix, canvas, size: int,
              opacity: float, style: dict) -> None:
        tag = _tag(element)
        if tag in ("svg", "g"):
            matrix = _parse_transform(element.get("transform"), matrix)
            opacity *= _float(element.get("opacity"), 1.0)
            style = _merge_style(element, style)
            for child in element:
                self._walk(child, matrix, canvas, size, opacity, style)
            return
        if tag in ("defs", "linearGradient", "stop", "title", "desc"):
            return
        if size < _float(element.get("data-min-size"), 0.0):
            return
        if size > _float(element.get("data-max-size"), 1e9):
            return
        style = _merge_style(element, style)
        if tag == "text":
            self._draw_text(element, matrix, canvas, opacity, style)
            return
        subpaths = _geometry(tag, element)
        if subpaths:
            self._draw_shape(subpaths, matrix, canvas, opacity, style)

    def _draw_shape(self, subpaths, matrix: Matrix, canvas, opacity: float,
                    style: dict) -> None:
        shapes = [
            [_apply(matrix, x, y) for x, y in subpath]
            for subpath in subpaths
            if len(subpath) >= 2
        ]
        if not shapes:
            return

        mask = Image.new("L", canvas.size, 0)
        mask_draw = ImageDraw.Draw(mask)
        for points in shapes:
            if len(points) >= 3:
                mask_draw.polygon(points, fill=255)

        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        fill = style.get("fill", "#000000")
        fill_opacity = _float(style.get("fill-opacity"), 1.0) * opacity
        if fill and fill.startswith("url("):
            gradient = self.gradients.get(fill[4:].strip(" #)"))
            if gradient is not None:
                xs = [point[0] for points in shapes for point in points]
                ys = [point[1] for points in shapes for point in points]
                layer.paste(
                    gradient.image(canvas.size, (min(xs), min(ys), max(xs), max(ys))),
                    (0, 0), mask,
                )
        else:
            color = _color(fill, fill_opacity)
            if color is not None:
                layer.paste(color, (0, 0), mask)

        stroke = style.get("stroke")
        stroke_width = _float(style.get("stroke-width"), 0.0) * _scale_of(matrix)
        if stroke and stroke_width > 0:
            stroke_color = _color(
                stroke, _float(style.get("stroke-opacity"), 1.0) * opacity
            )
            if stroke_color is not None:
                draw = ImageDraw.Draw(layer)
                width = max(1, round(stroke_width))
                round_cap = style.get("stroke-linecap") == "round"
                for points in shapes:
                    draw.line(points, fill=stroke_color, width=width, joint="curve")
                    if round_cap:
                        radius = width / 2
                        for px, py in (points[0], points[-1]):
                            draw.ellipse(
                                (px - radius, py - radius, px + radius, py + radius),
                                fill=stroke_color,
                            )
        canvas.alpha_composite(layer)

    def _draw_text(self, element, matrix: Matrix, canvas, opacity: float,
                   style: dict) -> None:
        text = (element.text or "").strip()
        if not text:
            return
        px, py = _apply(matrix, _float(element.get("x")), _float(element.get("y")))
        font_size = _float(element.get("font-size"), 16.0) * _scale_of(matrix)
        font = _font(max(6, round(font_size)))
        anchor = {"middle": "ms", "end": "rs"}.get(
            element.get("text-anchor", "start"), "ls"
        )
        color = _color(
            style.get("fill", "#000000"),
            _float(style.get("fill-opacity"), 1.0) * opacity,
        )
        if color is None:
            return
        bold = element.get("font-weight", "normal") in (
            "bold", "600", "700", "800", "900"
        )
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).text(
            (px, py), text, font=font, fill=color, anchor=anchor,
            stroke_width=max(1, round(font_size * 0.05)) if bold else 0,
            stroke_fill=color,
        )
        canvas.alpha_composite(layer)


def load(path) -> "SvgIcon | None":
    """解析并缓存 SVG；失败返回 None，由调用方走兜底图标。"""
    key = str(path)
    if key not in _DOCS:
        try:
            _DOCS[key] = SvgIcon(Path(path))
        except Exception:
            _DOCS[key] = None
    return _DOCS[key]


def render(path, size: int) -> "Image.Image | None":
    icon = load(path)
    if icon is None:
        return None
    try:
        return icon.render(size)
    except Exception:
        return None
