"""An independent, non-activating notification card anchored to the media widget."""
from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import QWidget

from artwork import font, glyph, tint
from media import clamp
from skin import CENTER, SUB, W, WHITE, field, rounded, surface

PAD, GAP = 16, 12
TEXT_WIDTH = W - 96


def placement(player, area, height):
    """Use screen coordinates, including monitors to the left of the primary."""
    x = clamp(player.center().x() - W / 2, area.left(), area.right() + 1 - W)
    below = player.bottom() + GAP
    above = player.top() - GAP - height
    y = below if below + height <= area.bottom() + 1 else above
    return QPoint(round(x), round(clamp(y, area.top(), area.bottom() + 1 - height)))


def body_lines(text):
    if not text:
        return ()
    layout = QTextLayout(text, font(14))
    opts = QTextOption()
    opts.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(opts)
    layout.beginLayout()
    line = layout.createLine()
    if not line.isValid():
        layout.endLayout()
        return ()
    line.setLineWidth(TEXT_WIDTH - 1)
    end = line.textLength()
    layout.endLayout()
    return tuple(part for part in (text[:end].strip(), text[end:].strip()) if part)


class NotificationCard(QWidget):
    dismissed = Signal()
    activated = Signal()

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus |
                         Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setWindowTitle("Media Island · Уведомление")
        self.alert = None
        self.icon = QImage()
        self.accent = QColor("#ffa38c")
        self.backdrop = None
        self.lines = ()
        self.remaining = 1.0
        self.pressed = False

    def clear(self):
        self.hide()
        self.alert = None
        self.lines = ()
        self.icon = QImage()
        self.pressed = False

    def present(self, alert):
        self.alert = alert
        self.pressed = False
        self.remaining = 1.0
        self.lines = body_lines(alert.body)
        self.card_h = 88 + 19 * len(self.lines)
        self.setFixedSize(W + 2 * PAD, self.card_h + 2 * PAD)
        self.icon = QImage.fromData(alert.logo) if alert.logo else QImage()
        self.update()

    def follow(self, player, area, level, remaining):
        if not self.alert or level <= 0:
            self.hide()
            return
        dest = placement(player, area, self.card_h)
        direction = 1 if dest.y() >= player.bottom() else -1
        slide = round((level - 1) * GAP * direction)
        self.move(dest - QPoint(PAD, PAD - slide))
        opacity = clamp(level)
        if abs(self.windowOpacity() - opacity) > .004 or (opacity == 1 and self.windowOpacity() != 1):
            self.setWindowOpacity(opacity)
        if not self.isVisible():
            self.show()
        self.remaining = clamp(remaining)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.pressed = True
            self.update()

    def mouseReleaseEvent(self, event):
        if self.pressed and event.button() == Qt.MouseButton.LeftButton:
            self.pressed = False
            if self.rect().contains(event.position().toPoint()):
                if event.position().x() < PAD + W - 46 or event.position().y() > PAD + 46:
                    self.activated.emit()
                self.dismissed.emit()
            self.update()

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def paintEvent(self, event):
        if not self.alert:
            return
        p = QPainter(self)
        try:
            p.setRenderHints(QPainter.RenderHint.Antialiasing |
                             QPainter.RenderHint.TextAntialiasing |
                             QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(PAD, PAD)
            self.draw_card(p)
        finally:
            p.end()

    def draw_card(self, p):
        h, accent = self.card_h, self.accent
        surface(p, QRectF(0, 0, W, h), 25, accent, .95, .97, self.backdrop)
        tile = QRectF(17, (h - 48) / 2 - 2, 48, 48)
        rounded(p, tile, 15, tint(accent, 48))
        if self.alert.device_icon:
            p.save()
            p.translate(tile.center())
            p.scale(1.55, 1.55)
            glyph(p, self.alert.device_icon, accent)
            p.restore()
        elif self.icon.isNull():
            field(p, 17, tile.center().y() - 1, 48, self.alert.app[:1].upper(),
                  font(23, True), accent, CENTER)
        else:
            p.drawImage(tile.adjusted(5, 5, -5, -5), self.icon)
        field(p, 79, 22, W - 130, self.alert.app, font(13, True), accent)
        field(p, 79, 46, TEXT_WIDTH, self.alert.title or "Новое уведомление",
              font(17, True), WHITE)
        for i, line in enumerate(self.lines):
            field(p, 79, 69 + i * 19, TEXT_WIDTH, line, font(14), SUB)
        p.save()
        p.translate(W - 25, 23)
        opacity = 80 if self.pressed else 52 if self.underMouse() else 26
        rounded(p, QRectF(-12, -12, 24, 24), 12, tint(WHITE, opacity))
        p.scale(.77, .77)
        glyph(p, "hide", WHITE)
        p.restore()
        rounded(p, QRectF(80, h - 15, W - 106, 3), 1.5, tint(WHITE, 26))
        rounded(p, QRectF(80, h - 15, (W - 106) * self.remaining, 3), 1.5, tint(accent, 220))
