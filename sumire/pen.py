"""The pen (ペン): free-hand lines written into the image, one undoable edit per stroke.

A stroke is the list of points the pointer passed (image pixels). It is drawn fully opaque first and
made see-through afterwards, so a line that crosses itself never darkens where it overlaps. The nib sets the line's
character: ``solid`` (a clean round line), ``soft`` (blurred edges) or ``taper`` (thin at both ends,
like a brush pen). Steadying takes out the shake of the hand. Like text, the line counts as an
edited area (the mask) and the eraser takes it out again.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

from PIL import Image, ImageFilter
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from .decorations import valid_color
from .i18n import tr
from .imaging import Document, ImageProblem

NIBS = {"solid": tr("くっきり"), "soft": tr("やわらか"), "taper": tr("入り抜き")}
NIB_TIPS = {
    "solid": tr("太さのそろった、くっきりした線です。"),
    "soft": tr("ふちのぼけた、やわらかい線です。"),
    "taper": tr("書き始めと書き終わりが細くなる、筆ペンのような線です。"),
}
MIN_WIDTH, MAX_WIDTH = 1, 300
MAX_STEADY = 10
MAX_POINTS = 20_000
MAX_LAYER_PIXELS = 64_000_000


@dataclass(frozen=True)
class PenStyle:
    color: str = "#ff4f8b"
    width: int = 8
    nib: str = "solid"
    steady: int = 3  # 0 (none) to 10 (strong)

    def to_settings(self) -> dict:
        return {"color": self.color, "width": self.width, "nib": self.nib, "steady": self.steady}

    @classmethod
    def from_settings(cls, value) -> PenStyle:
        """A style from saved settings; anything missing or invalid keeps its default."""
        style = cls()
        if not isinstance(value, dict):
            return style
        if valid_color(value.get("color")):
            style = replace(style, color=value["color"].lower())
        if type(value.get("width")) is int and MIN_WIDTH <= value["width"] <= MAX_WIDTH:
            style = replace(style, width=value["width"])
        if value.get("nib") in NIBS:
            style = replace(style, nib=value["nib"])
        if type(value.get("steady")) is int and 0 <= value["steady"] <= MAX_STEADY:
            style = replace(style, steady=value["steady"])
        return style


def _quad(start, control, end) -> list[tuple[float, float]]:
    """Points along the curve from ``start`` towards ``control`` to ``end`` (without ``start``)."""
    reach = math.dist(start, control) + math.dist(control, end)
    count = max(1, min(16, math.ceil(reach / 3)))
    points = []
    for number in range(1, count + 1):
        t = number / count
        a, b, c = (1 - t) ** 2, 2 * (1 - t) * t, t * t
        points.append((a * start[0] + b * control[0] + c * end[0], a * start[1] + b * control[1] + c * end[1]))
    return points


def _middle(a, b) -> tuple[float, float]:
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


class Stroke:
    """A line as it is drawn: steadied, then smoothed (curves between the midpoints of the points).

    ``line`` holds points close together along the smooth line and ``distances`` how far along the
    line each one is. Points are added while the pointer moves; ``finish`` ends the line where the
    pen was lifted.
    """

    def __init__(self, style: PenStyle):
        self.style = style
        # Each point moves only part of the way towards the pointer: less, the stronger the steadying.
        self.follow = 1 - min(0.86, max(0, style.steady) * 0.086)
        self.steady: list[tuple[float, float]] = []
        self.last: tuple[float, float] | None = None
        self.line: list[tuple[float, float]] = []
        self.distances: list[float] = []
        self.finished = False

    def _extend(self, points):
        for point in points:
            self.distances.append(self.distances[-1] + math.dist(self.line[-1], point) if self.line else 0.0)
            self.line.append(point)

    def add(self, x: float, y: float) -> int:
        """Add where the pointer is now; returns the first point of ``line`` that changed."""
        changed = max(0, len(self.line) - 1)
        if self.finished or len(self.steady) >= MAX_POINTS or self.last == (x, y):
            return len(self.line)
        self.last = (x, y)
        if self.steady:
            px, py = self.steady[-1]
            self.steady.append((px + (x - px) * self.follow, py + (y - py) * self.follow))
        else:
            self.steady.append((x, y))
            self._extend([(x, y)])
        if len(self.steady) >= 3:
            control = self.steady[-2]
            self._extend(_quad(self.line[-1], control, _middle(control, self.steady[-1])))
        return changed

    def finish(self) -> int:
        """End the line where the pen was lifted; returns the first point of ``line`` that changed."""
        changed = max(0, len(self.line) - 1)
        if self.finished or not self.steady:
            self.finished = True
            return changed
        points = self.steady + ([self.last] if self.last != self.steady[-1] else [])
        for index in range(max(1, len(self.steady) - 1), len(points) - 1):
            control = points[index]
            self._extend(_quad(self.line[-1], control, _middle(control, points[index + 1])))
        if len(points) > 1:
            self._extend([points[-1]])
        self.finished = True
        return changed

    @property
    def length(self) -> float:
        return self.distances[-1] if self.distances else 0.0

    def width(self) -> float:
        return max(MIN_WIDTH, min(MAX_WIDTH, self.style.width))

    def bounds(self) -> QRectF:
        """The area the line can cover, in image pixels (before the soft nib's blur)."""
        if not self.line:
            return QRectF()
        reach = self.width() / 2 + 1
        xs, ys = [x for x, _ in self.line], [y for _, y in self.line]
        return QRectF(min(xs) - reach, min(ys) - reach, max(xs) - min(xs) + 2 * reach, max(ys) - min(ys) + 2 * reach)

    def paint(self, painter: QPainter, color: QColor, start: int = 0) -> None:
        """Paint the line from point ``start`` on, fully opaque, in image pixels.

        Every piece is drawn on its own, so where the line folds over itself nothing is left out.
        A line still being drawn is thin only at its start; a finished one at both ends.
        """
        if not self.line:
            return
        width = self.width()
        taper = self.style.nib == "taper"
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.length < 0.5:
            # A dot where the pen only touched; a tapered line being drawn starts with nothing.
            if start == 0 and (self.finished or not taper):
                radius = width / 4 if taper else width / 2
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(QPointF(*self.line[0]), radius, radius)
            return
        total = self.length if self.finished else None
        reach = min(total / 2.5, width * 6) if total is not None else width * 6
        pen = QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen)
        for index in range(max(1, start), len(self.line)):
            if taper:
                middle = (self.distances[index - 1] + self.distances[index]) / 2
                share = min(1.0, middle / reach, (total - middle) / reach if total is not None else 1.0)
                pen.setWidthF(max(0.6, width * max(0.0, share) ** 0.65))
                painter.setPen(pen)
            painter.drawLine(QPointF(*self.line[index - 1]), QPointF(*self.line[index]))


def stroke_of(points, style: PenStyle) -> Stroke:
    """The finished line through ``points`` (image pixels)."""
    stroke = Stroke(style)
    for x, y in points:
        stroke.add(float(x), float(y))
    stroke.finish()
    return stroke


def soft_radius(style: PenStyle) -> float:
    return max(0.8, style.width * 0.3) if style.nib == "soft" else 0.0


def stroke_layer(stroke: Stroke, opacity: int, size: tuple[int, int]):
    """The line's pixels inside an image of ``size`` and where they go; None if nothing shows."""
    if not stroke.line:
        return None
    blur = soft_radius(stroke.style)
    reach = math.ceil(blur * 2.5) + 2
    rect = stroke.bounds().adjusted(-reach, -reach, reach, reach).intersected(QRectF(0, 0, *size))
    if rect.isEmpty():
        return None
    left, top = math.floor(rect.left()), math.floor(rect.top())
    right, bottom = math.ceil(rect.right()), math.ceil(rect.bottom())
    if (right - left) * (bottom - top) > MAX_LAYER_PIXELS:
        raise ImageProblem(tr("線が大きすぎます。"))
    image = QImage(right - left, bottom - top, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.translate(-left, -top)
    stroke.paint(painter, QColor("#ffffff"))
    painter.end()
    from .text_tool import to_pil
    alpha = to_pil(image).getchannel("A")
    if blur:
        alpha = alpha.filter(ImageFilter.GaussianBlur(blur))
    opacity = max(0, min(100, opacity))
    if opacity < 100:
        alpha = alpha.point(lambda value: value * opacity // 100)
    if alpha.getbbox() is None:
        return None
    layer = Image.new("RGBA", alpha.size, stroke.style.color)
    layer.putalpha(alpha)
    return layer, (left, top)


def apply_layer(document: Document, layer) -> bool:
    """Composite ``layer`` (pixels, top left) over the image as one undoable edit; it counts as edited."""
    pixels, (x, y) = layer
    box = (x, y, x + pixels.width, y + pixels.height)
    before = document.image.crop(box)
    before_mask = document.edit_mask.crop(box)
    after = before.copy()
    after.alpha_composite(pixels)
    after_mask = before_mask.copy()
    after_mask.paste(255, (0, 0, pixels.width, pixels.height), pixels.getchannel("A").point(lambda value: 255 if value else 0))
    document.image.paste(after, box[:2])
    document.edit_mask.paste(after_mask, box[:2])
    try:
        return document.commit(before, box, before_mask, cropped=True)
    except Exception:
        document.image.paste(before, box[:2])
        document.edit_mask.paste(before_mask, box[:2])
        raise
