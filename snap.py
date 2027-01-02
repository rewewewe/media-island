"""Shift-drag locations in the working area of the monitor under the pointer."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from artwork import stroke, tint

LABELS = ("Сверху слева", "Сверху по центру", "Сверху справа",
          "Слева по центру", "В центре экрана", "Справа по центру",
          "Снизу слева", "Снизу по центру", "Снизу справа")


def location(area, point):
    def third(v, length):
        return min(2, max(0, 3 * v // max(1, length)))
    return int(3 * third(point.y() - area.y(), area.height()) +
               third(point.x() - area.x(), area.width()))


def aligned(area, slot, width, height):
    row, col = divmod(slot, 3)
    def start(origin, length, size, index):
        space = max(0, length - size)
        inset = min(12, space / 2)
        return origin + (inset, space / 2, space - inset)[index]
    return QRectF(start(area.x(), area.width(), width, col),
                  start(area.y(), area.height(), height, row), width, height)


class Guides(QWidget):
    """Mouse-transparent window. Only draw the other targets and the drop outline."""
    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowTransparentForInput | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

    def indicate(self, area, slot, bounds, color):
        self.slot, self.color = slot, color
        self.outline = bounds.translated(-area.topLeft())
        self.setGeometry(area)
        if not self.isVisible():
            self.show()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            for i in range(9):
                if i == self.slot:
                    continue
                pos = aligned(self.rect(), i, 48, 48).center()
                p.setPen(stroke(tint(self.color, 170), 1.5))
                p.setBrush(QColor(14, 14, 22, 185))
                p.drawEllipse(pos, 13, 13)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self.color)
                p.drawEllipse(pos, 4, 4)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(stroke(self.color, 2))
            r = min(36, self.outline.height() / 2 + 5)
            p.drawRoundedRect(self.outline.adjusted(-5, -5, 5, 5), r, r)
        finally:
            p.end()
