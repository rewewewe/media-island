"""Scalable artwork, color extraction and vector controls for the widget."""
import colorsys
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath,
    QPainterPathStroker, QPen, QPixmap, QRadialGradient,
)


@lru_cache(maxsize=24)
def font(px, bold=False, spaced=False):
    f = QFont("Segoe UI")
    f.setPixelSize(px)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    if spaced:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.15)
    return f


def tint(color, alpha):
    c = QColor(color)
    c.setAlpha(round(alpha))
    return c


def mix(a, b, t):
    return QColor.fromRgbF(*(v * (1 - t) + w * t for v, w in
                             zip(a.getRgbF(), b.getRgbF())))


def shape(points):
    path = QPainterPath(QPointF(*points[0]))
    for xy in points[1:]:
        path.lineTo(*xy)
    path.closeSubpath()
    return path


def stroke(color, width):
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin)


@lru_cache(maxsize=2)
def triangles(single):
    outline = QPainterPathStroker()
    outline.setWidth(2.8)
    outline.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    path = QPainterPath()
    for x in ([-5.3] if single else [-10, .4]):
        h, w = (8, 13.3) if single else (6.6, 9.5)
        tri = shape([(x, -h), (x + w, 0), (x, h)])
        path = path.united(tri.united(outline.createStroke(tri)))
    return path


def glyph(p, kind, color):
    """Icons centered at the origin. No dependency on emoji or symbol fonts."""
    p.save()
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    if kind == "headphones":
        p.setPen(stroke(color, 1.7))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-7.5, -7.5, 15, 16), 0, 180 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for x in (-8.5, 3.5):
            p.drawRoundedRect(QRectF(x, -.5, 5, 8), 2.2, 2.2)
    elif kind == "microphone":
        p.drawRoundedRect(QRectF(-3.6, -9, 7.2, 11.6), 3.6, 3.6)
        p.setPen(stroke(color, 1.65))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-6.6, -8, 13.2, 13.4), 180 * 16, 180 * 16)
        p.drawLine(0, 6, 0, 9)
        p.drawLine(-3, 9, 3, 9)
    elif kind == "mouse":
        p.setPen(stroke(color, 1.65))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(-6.2, -8.7, 12.4, 17.4), 6, 6)
        p.setPen(stroke(color, 2.2))
        p.drawLine(0, -5, 0, -2)
    elif kind == "keyboard":
        p.setPen(stroke(color, 1.55))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(-9.5, -6.5, 19, 13), 2.8, 2.8)
        for x in (-6, -3, 0, 3, 6):
            for y in (-3, 0):
                p.drawPoint(x, y)
        p.drawLine(-4, 3, 4, 3)
    elif kind == "pause":
        for x in (-7.8, 2):
            p.drawRoundedRect(QRectF(x, -9, 5.8, 18), 1.7, 1.7)
    elif kind in ("next", "prev", "play"):
        if kind == "prev":
            p.scale(-1, 1)
        p.drawPath(triangles(kind == "play"))
    elif kind in ("heart", "liked"):
        contour = QPainterPath(QPointF(0, 8.2))
        contour.cubicTo(-1.3, 7.3, -9.4, 1.6, -9.4, -3.2)
        contour.cubicTo(-9.4, -8.7, -3.3, -10.3, 0, -5.8)
        contour.cubicTo(3.3, -10.3, 9.4, -8.7, 9.4, -3.2)
        contour.cubicTo(9.4, 1.6, 1.3, 7.3, 0, 8.2)
        contour.closeSubpath()
        p.setPen(stroke(color, 1.8))
        if kind == "heart":
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(contour)
    elif kind == "hide":
        p.setPen(stroke(color, 1.9))
        p.drawLine(-5, -5, 5, 5)
        p.drawLine(-5, 5, 5, -5)
    elif kind in ("pin", "pinned"):
        p.rotate(36)
        p.setPen(stroke(color, 1.6))
        if kind == "pin":
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape([(-4.2, -7.3), (4.2, -7.3), (3.3, -5.8),
                          (3.3, -1.6), (6.2, 1.6), (-6.2, 1.6),
                          (-3.3, -1.6), (-3.3, -5.8)]))
        p.drawLine(0, 2, 0, 8)
    elif kind in ("volume", "low", "silent", "mute"):
        p.setPen(stroke(color, 1.65))
        p.drawPath(shape([(-9, -2.6), (-6, -2.6), (-1.6, -6.7),
                          (-1.6, 6.7), (-6, 2.6), (-9, 2.6)]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "mute":
            p.drawLine(3, -3, 9, 3)
            p.drawLine(3, 3, 9, -3)
        elif kind != "silent":
            for r in ([5.7, 9.3] if kind == "volume" else [5.7]):
                p.drawArc(QRectF(-r - 0.8, -r, 2 * r, 2 * r), -42 * 16, 84 * 16)
    elif kind == "note":
        p.drawPath(shape([(-5, -7), (8, -10), (8, 5), (6, 5),
                          (6, -5), (-3, -3), (-3, 7), (-5, 7)]))
        for x, y in ((-6.7, 7), (4.3, 5)):
            p.drawEllipse(QPointF(x, y), 3.8, 3)
    p.restore()


def default_cover():
    image = QImage(384, 384, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(3.84, 3.84)
    sky = QLinearGradient(28, 0, 60, 85)
    for t, color in [(0, "#5045b1"), (.32, "#b568c2"), (.63, "#fa8b87"), (1, "#ffcb75")]:
        sky.setColorAt(t, color)
    p.fillRect(0, 0, 100, 100, sky)
    halo = QRadialGradient(63, 47, 42)
    halo.setColorAt(0, QColor(255, 217, 132, 200))
    halo.setColorAt(1, QColor(255, 166, 101, 0))
    p.fillRect(0, 0, 100, 100, halo)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#fff4d7"))
    p.drawEllipse(QPointF(63, 46), 16, 16)
    for y, curves, color in (
        (53, [(13, 61, 43, 41, 57, 55), (73, 65, 92, 48, 101, 47)], "#b35b94"),
        (39, [(19, 43, 23, 64, 54, 68), (81, 69, 89, 59, 101, 60)], "#713f8d"),
        (75, [(19, 78, 35, 72, 60, 64), (82, 57, 84, 47, 101, 41)], "#432c71"),
        (58, [(17, 58, 31, 74, 47, 78), (74, 86, 90, 78, 101, 71)], "#221d4e"),
        (91, [(35, 83, 61, 92, 85, 74), (94, 68, 96, 65, 101, 67)], "#13112e"),
    ):
        ridge = QPainterPath(QPointF(-1, y))
        for curve in curves:
            ridge.cubicTo(*curve)
        ridge.lineTo(101, 101)
        ridge.lineTo(-1, 101)
        ridge.closeSubpath()
        p.fillPath(ridge, QColor(color))
    p.end()
    return QPixmap.fromImage(image)


def app_icon():
    pix = QPixmap(256, 256)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    bg = QLinearGradient(30, 0, 175, 260)
    bg.setColorAt(0, "#ffa673")
    bg.setColorAt(.42, "#ff637f")
    bg.setColorAt(1, "#8f48df")
    p.setBrush(bg)
    p.drawRoundedRect(QRectF(4, 4, 248, 248), 59, 59)
    p.translate(125, 130)
    p.scale(7.5, 7.5)
    glyph(p, "note", QColor("white"))
    p.end()
    return pix


def cover_and_color(data):
    image = QImage.fromData(data) if data else QImage()
    if image.isNull():
        return default_cover(), QColor("#ffa38c")
    size = min(image.width(), image.height())
    image = image.copy((image.width() - size) // 2, (image.height() - size) // 2, size, size)
    if size > 384:
        image = image.scaledToWidth(384, Qt.TransformationMode.SmoothTransformation)
    # Vote in hue bins to avoid dull colors from averaging complementary pixels.
    thumb = image.scaled(14, 14, Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    scores = [0.0] * 24
    for y in range(14):
        for x in range(14):
            h, s, v, a = thumb.pixelColor(x, y).getHsvF()
            if h >= 0:
                scores[round(h * 24) % 24] += s * s * v * a
    if max(scores) < 0.8:
        accent = QColor("#c1b6ff")
    else:
        hue = scores.index(max(scores)) / 24
        accent = QColor.fromRgbF(*colorsys.hsv_to_rgb(hue, .45, 1))
    return QPixmap.fromImage(image), accent
