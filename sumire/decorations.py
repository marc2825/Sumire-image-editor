"""Decorations (デコ): stars, sparkles, hearts, notes, snowflakes, paw prints… stamped on the image.

Each shape is a filled path in a 100-unit box (outline shapes are stroked into filled outlines), so it
is drawn sharp at any size and needs no font. A decoration is a placement like a text (``text_tool``):
written into the pixels as one undoable edit, then moved, resized, rotated or removed through its box.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPainterPathStroker, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from .i18n import tr

MIN_SIZE, MAX_SIZE = 4, 2000

# Quick colours beside the colour picker: white, gold, pink, red, sky, mint, violet, black.
QUICK_COLORS = ("#ffffff", "#ffd84d", "#ff8ac2", "#ff4d4d", "#6cc8ff", "#62e0b0", "#b89cff", "#202020")


@dataclass(frozen=True)
class DecoStyle:
    shape: str = "star"
    size: int = 96
    color: str = "#ffd84d"
    glow: bool = False

    def to_settings(self) -> dict:
        return {"shape": self.shape, "size": self.size, "color": self.color, "glow": self.glow}

    @classmethod
    def from_settings(cls, value) -> DecoStyle:
        """A style from saved settings; anything missing or invalid keeps its default."""
        style = cls()
        if not isinstance(value, dict):
            return style
        if value.get("shape") in SHAPES:
            style = replace(style, shape=value["shape"])
        if type(value.get("size")) is int and MIN_SIZE <= value["size"] <= MAX_SIZE:
            style = replace(style, size=value["size"])
        if valid_color(value.get("color")):
            style = replace(style, color=value["color"].lower())
        if isinstance(value.get("glow"), bool):
            style = replace(style, glow=value["glow"])
        return style


def valid_color(color) -> bool:
    return (isinstance(color, str) and len(color) == 7 and color.startswith("#")
            and all(c in "0123456789abcdefABCDEF" for c in color[1:]))


# --- the shapes, in a 100 × 100 box ----------------------------------------------------------------

def _point(cx, cy, radius, degrees):
    angle = math.radians(degrees)
    return QPointF(cx + radius * math.cos(angle), cy + radius * math.sin(angle))


def _star(points, outer, inner, cx=50.0, cy=52.0):
    """A star with ``points`` tips, one pointing up."""
    polygon = QPolygonF([_point(cx, cy, outer if step % 2 == 0 else inner, -90 + step * 180 / points)
                         for step in range(points * 2)])
    path = QPainterPath()
    path.addPolygon(polygon)
    path.closeSubpath()
    return path


def _sparkle(cx, cy, radius, pinch=0.16, rotation=0.0):
    """Four tips joined by curves bowed in towards the centre (✦)."""
    tips = [_point(cx, cy, radius, rotation - 90 + 90 * step) for step in range(4)]
    path = QPainterPath(tips[0])
    for step in range(4):
        path.quadTo(_point(cx, cy, radius * pinch, rotation - 45 + 90 * step), tips[(step + 1) % 4])
    path.closeSubpath()
    return path


def _ellipse(cx, cy, rx, ry, angle=0.0):
    path = QPainterPath()
    path.addEllipse(QPointF(0, 0), rx, ry)
    transform = QTransform()
    transform.translate(cx, cy)
    transform.rotate(angle)
    return transform.map(path)


def _polygon(*points):
    path = QPainterPath()
    path.addPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
    path.closeSubpath()
    return path


def _outline(path, width=7.0):
    """The path's line as a filled shape (round joins), for the outline variants."""
    stroker = QPainterPathStroker()
    stroker.setWidth(width)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
    return stroker.createStroke(path).simplified()


def _union(*paths):
    result = QPainterPath()
    for path in paths:
        result = result.united(path)
    return result.simplified()


def _lines(segments, width):
    path = QPainterPath()
    for start, end in segments:
        path.moveTo(start)
        path.lineTo(end)
    return _outline(path, width)


def _heart():
    path = QPainterPath(QPointF(50, 90))
    path.cubicTo(18, 68, 4, 48, 4, 31)
    path.cubicTo(4, 16, 15, 7, 28, 7)
    path.cubicTo(39, 7, 47, 14, 50, 23)
    path.cubicTo(53, 14, 61, 7, 72, 7)
    path.cubicTo(85, 7, 96, 16, 96, 31)
    path.cubicTo(96, 48, 82, 68, 50, 90)
    path.closeSubpath()
    return path


def _note():
    head = _ellipse(36, 78, 13.5, 9.5, -25)
    stem = QPainterPath()
    stem.addRect(QRectF(44.5, 12, 6, 66))
    flag = QPainterPath(QPointF(50.5, 12))
    flag.cubicTo(52, 30, 78, 34, 73, 62)
    flag.cubicTo(71, 46, 61, 40, 50.5, 38)
    flag.closeSubpath()
    return _union(head, stem, flag)


def _beamed(beams):
    parts = [_ellipse(25, 80, 12.5, 9, -25), _ellipse(70, 72, 12.5, 9, -25)]
    for x, top, bottom in ((32.5, 22, 80), (77.5, 14, 72)):
        stem = QPainterPath()
        stem.addRect(QRectF(x, top, 5.5, bottom - top))
        parts.append(stem)
    for number in range(beams):
        drop = number * 17
        parts.append(_polygon((32.5, 22 + drop), (83, 14 + drop), (83, 26 + drop), (32.5, 34 + drop)))
    return _union(*parts)


def _snowflake(fancy=False):
    segments = []
    for arm in range(6):
        angle = -90 + arm * 60
        segments.append((_point(50, 50, 3, angle), _point(50, 50, 45, angle)))
        branches = ((20, 9, 35), (33, 9, 35)) if fancy else ((26, 14, 40), (13, 8, 40))
        for distance, length, spread in branches:
            base = _point(50, 50, distance, angle)
            for side in (-1, 1):
                tip_angle = math.radians(angle + side * spread)
                segments.append((base, QPointF(base.x() + length * math.cos(tip_angle), base.y() + length * math.sin(tip_angle))))
    flake = _lines(segments, 5.5 if fancy else 6.5)
    if fancy:
        hexagon = QPolygonF([_point(50, 50, 10, -90 + 60 * step) for step in range(7)])
        ring = QPainterPath()
        ring.addPolygon(hexagon)
        flake = _union(flake, _outline(ring, 4.5))
    return flake


def _paw():
    pad = QPainterPath(QPointF(50, 50))
    pad.cubicTo(66, 50, 81, 64, 81, 77)
    pad.cubicTo(81, 91, 66, 94, 50, 89)
    pad.cubicTo(34, 94, 19, 91, 19, 77)
    pad.cubicTo(19, 64, 34, 50, 50, 50)
    pad.closeSubpath()
    toes = [_ellipse(18, 46, 9, 12, -25), _ellipse(36.5, 25, 9.5, 13, -8),
            _ellipse(63.5, 25, 9.5, 13, 8), _ellipse(82, 46, 9, 12, 25)]
    return _union(pad, *toes)


def _petals(rx, ry, distance=24.0):
    return _union(*(_ellipse(50 + distance * math.cos(math.radians(a)), 50 + distance * math.sin(math.radians(a)),
                             ry, rx, a) for a in (-90 + 72 * step for step in range(5))))


def _flower(outline=False):
    petals = _petals(15, 22)
    if outline:
        centre = QPainterPath()
        centre.addEllipse(QPointF(50, 50), 7, 7)
        return _union(_outline(petals, 6), _outline(centre, 5))
    hole = QPainterPath()
    hole.addEllipse(QPointF(50, 50), 7.5, 7.5)
    return petals.subtracted(hole).simplified()


def _sakura():
    petals = _petals(16, 22)
    notches = QPainterPath()
    for step in range(5):
        notches.addEllipse(_point(50, 50, 47.5, -90 + 72 * step), 5.5, 5.5)
    centre = QPainterPath()
    centre.addEllipse(QPointF(50, 50), 5, 5)
    return petals.subtracted(notches).subtracted(centre).simplified()


def _circle(radius):
    path = QPainterPath()
    path.addEllipse(QPointF(50, 50), radius, radius)
    return path


def _crescent():
    cut = QPainterPath()
    cut.addEllipse(QPointF(67, 38), 38, 38)
    return _circle(45).subtracted(cut).simplified()


def _drop():
    path = QPainterPath(QPointF(50, 4))
    path.cubicTo(62, 26, 84, 46, 84, 64)
    path.cubicTo(84, 84, 68, 96, 50, 96)
    path.cubicTo(32, 96, 16, 84, 16, 64)
    path.cubicTo(16, 46, 38, 26, 50, 4)
    path.closeSubpath()
    return path


# id: (name, a glyph for the tooltip, builder). The order is the order of the picker.
SHAPES = {
    "star": (tr("星"), "★", lambda: _star(5, 48, 19)),
    "star_outline": (tr("星（線）"), "☆", lambda: _outline(_star(5, 45, 18))),
    "sparkle": (tr("きらめき"), "✦", lambda: _sparkle(50, 50, 48)),
    "sparkle_outline": (tr("きらめき（線）"), "✧", lambda: _outline(_sparkle(50, 50, 45), 6)),
    "sparkles": (tr("キラキラ"), "✨", lambda: _union(_sparkle(40, 58, 38), _sparkle(78, 22, 18), _sparkle(83, 75, 11))),
    "glint": (tr("光"), "✲", lambda: _union(_sparkle(50, 50, 48, 0.07), _sparkle(50, 50, 27, 0.09, 45), _circle(7))),
    "star6": (tr("六芒星"), "✶", lambda: _star(6, 48, 26, cy=50)),
    "star8": (tr("八芒星"), "✴", lambda: _star(8, 48, 18, cy=50)),
    "heart": (tr("ハート"), "♥", _heart),
    "heart_outline": (tr("ハート（線）"), "♡", lambda: _outline(_heart())),
    "note": (tr("音符"), "♪", _note),
    "notes": (tr("連なった音符"), "♫", lambda: _beamed(1)),
    "notes2": (tr("16分音符"), "♬", lambda: _beamed(2)),
    "snowflake": (tr("雪の結晶"), "❄", _snowflake),
    "snowflake2": (tr("雪の結晶（飾り）"), "❅", lambda: _snowflake(True)),
    "paw": (tr("犬の足あと"), "🐾", _paw),
    "flower": (tr("花"), "✿", _flower),
    "flower_outline": (tr("花（線）"), "❀", lambda: _flower(True)),
    "sakura": (tr("桜"), "🌸", _sakura),
    "circle": (tr("丸"), "●", lambda: _circle(46)),
    "ring": (tr("輪"), "○", lambda: _outline(_circle(43), 8)),
    "diamond": (tr("ひし形"), "◆", lambda: _polygon((50, 3), (88, 50), (50, 97), (12, 50))),
    "diamond_outline": (tr("ひし形（線）"), "◇", lambda: _outline(_polygon((50, 6), (85, 50), (50, 94), (15, 50)))),
    "crescent": (tr("三日月"), "☾", _crescent),
    "drop": (tr("しずく"), "💧", _drop),
    "bolt": (tr("稲妻"), "⚡", lambda: _polygon((60, 2), (18, 56), (46, 56), (36, 98), (84, 40), (55, 40), (68, 2))),
}


@lru_cache(maxsize=None)
def _cached(shape: str) -> QPainterPath:
    return SHAPES[shape][2]()


def shape_path(shape: str) -> QPainterPath:
    """The shape in its 100-unit box (a copy: callers may transform it)."""
    return QPainterPath(_cached(shape if shape in SHAPES else "star"))


def shape_name(shape: str) -> str:
    name, glyph, _ = SHAPES.get(shape, SHAPES["star"])
    return f"{name} {glyph}"


def glow_reach(style: DecoStyle) -> float:
    """How far the glow reaches past the box, in image pixels."""
    return style.size * 0.19 if style.glow else 0.0


def draw_decoration(painter: QPainter, style: DecoStyle) -> None:
    """Draw ``style`` in the box (0, 0)–(size, size) of the painter's current coordinates."""
    path = shape_path(style.shape)
    painter.save()
    painter.scale(style.size / 100, style.size / 100)
    color = QColor(style.color)
    if style.glow:
        # A soft halo: wide faint strokes of the colour under narrow stronger ones of a lighter tint.
        light = QColor((color.red() + 255) // 2, (color.green() + 255) // 2, (color.blue() + 255) // 2)
        for width, alpha, base in ((36, 26, color), (24, 38, color), (15, 56, color), (8, 90, light), (3.5, 140, light)):
            tint = QColor(base)
            tint.setAlpha(alpha)
            pen = QPen(tint, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.strokePath(path, pen)
    painter.fillPath(path, color)
    painter.restore()


# --- the picker ------------------------------------------------------------------------------------

def shape_icon(shape: str, color: str, size: int = 44) -> QIcon:
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(size * 0.12 * 2, size * 0.12 * 2)
    painter.scale(size * 0.76 * 2 / 100, size * 0.76 * 2 / 100)
    painter.fillPath(shape_path(shape), QColor(color))
    painter.end()
    return QIcon(pixmap)


class ShapeGrid(QWidget):
    """The shapes as a grid of buttons; one is chosen. ``chosen`` fires with its id."""

    chosen = Signal(str)

    def __init__(self, columns=6, parent=None):
        super().__init__(parent)
        from .theme import TOKENS
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(2)
        self.buttons: dict[str, QToolButton] = {}
        for number, shape in enumerate(SHAPES):
            button = QToolButton()
            button.setObjectName("decoShape")
            icon = shape_icon(shape, TOKENS["text"])
            icon.addPixmap(shape_icon(shape, TOKENS["accent"]).pixmap(88, 88), QIcon.Mode.Normal, QIcon.State.On)
            button.setIcon(icon)
            button.setIconSize(QSize(22, 22))
            button.setCheckable(True)
            button.setAutoRaise(True)
            button.setToolTip(shape_name(shape))
            button.setAccessibleName(SHAPES[shape][0])
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumSize(30, 30)
            button.clicked.connect(lambda *_args, value=shape: self.choose(value))
            grid.addWidget(button, *divmod(number, columns))
            self.buttons[shape] = button
        for column in range(columns):
            grid.setColumnStretch(column, 1)

    def choose(self, shape):
        self.set_shape(shape)
        self.chosen.emit(shape)

    def set_shape(self, shape):
        for value, button in self.buttons.items():
            button.setChecked(value == shape)


class ColorRow(QWidget):
    """A button with the colour (opens the colour dialog) and a row of quick colours under it."""

    picked = Signal(str)

    def __init__(self, title, parent=None):
        super().__init__(parent)
        from .icons import swatch
        self.title = title
        self.color = "#ffffff"
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self.button = QToolButton()
        self.button.setObjectName("colorChoice")
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.button.setAccessibleName(title)
        self.button.setToolTip(tr("{title}を選ぶ").format(title=title))
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(self.choose)
        column.addWidget(self.button)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.quick = []
        for color in QUICK_COLORS:
            chip = QToolButton()
            chip.setObjectName("colorChip")
            chip.setIcon(swatch(color, 14))
            chip.setIconSize(QSize(14, 14))
            chip.setAutoRaise(True)
            chip.setToolTip(color.upper())
            chip.setAccessibleName(tr("{title}：{color}").format(title=title, color=color.upper()))
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda *_args, value=color: self.pick(value))
            row.addWidget(chip)
            self.quick.append(chip)
        row.addStretch(1)
        column.addLayout(row)

    def choose(self):
        from PySide6.QtWidgets import QColorDialog
        color = QColorDialog.getColor(QColor(self.color), self, self.title)
        if color.isValid():
            self.pick(color.name())

    def pick(self, color):
        self.set_color(color)
        self.picked.emit(self.color)

    def set_color(self, color):
        from .icons import swatch
        self.color = color.lower()
        self.button.setIcon(swatch(self.color))
        self.button.setText(self.color.upper())
