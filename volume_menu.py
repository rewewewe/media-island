"""Compact keyboard-accessible selector shared by the widget and tray."""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QActionGroup, QColor, QPainter
from PySide6.QtWidgets import QMenu

from artwork import font, glyph, stroke, tint
from controls import VOLUME_MODES
from skin import field, rounded, WHITE, SUB, MODE_LABELS


class VolumeMenu(QMenu):
    selected = Signal(str)

    def __init__(self, parent):
        super().__init__("Громкость", parent)
        self.setAccessibleName("Выбор регулятора громкости")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(260)
        self.setStyleSheet("""
            QMenu { padding: 6px; background: transparent; border: 0; }
            QMenu::item { padding: 14px 10px; font: 13px 'Segoe UI'; }
        """)
        self.group = QActionGroup(self)
        self.choices = {}
        descriptions = {
            "player": "Внутри музыкального плеера",
            "mixer": "Только приложение с музыкой",
            "system": "Все звуки, включая звонки",
        }
        for mode in VOLUME_MODES:
            action = self.addAction(MODE_LABELS[mode])
            action.setStatusTip(descriptions[mode])
            action.setCheckable(True)
            action.setData(mode)
            self.group.addAction(action)
            self.choices[mode] = action
        self.group.triggered.connect(lambda action: self.selected.emit(action.data()))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        p.setPen(stroke(QColor("#474750"), 1))
        p.setBrush(QColor(30, 30, 36, 251))
        p.drawRoundedRect(r, 16, 16)
        for key, action in self.choices.items():
            row = QRectF(self.actionGeometry(action))
            y = row.center().y()
            active = action == self.activeAction()
            selected = action.isChecked()
            accent = QColor("#ffc77f" if key == "system" else "#ffb39e")
            if active or selected:
                rounded(p, row, 11, tint(WHITE if active else accent, 27 if active else 18))
            p.save()
            p.translate(28, y)
            color = accent if selected or key == "system" else SUB
            if key == "mixer":
                p.setPen(stroke(color, 1.6))
                p.setBrush(color)
                for x, knob in ((-6, -3), (0, 3), (6, -1)):
                    p.drawLine(x, -7, x, 7)
                    p.drawEllipse(QPointF(x, knob), 1.6, 1.6)
            else:
                p.scale(.88, .88)
                glyph(p, "note" if key == "player" else "volume", color)
            p.restore()
            field(p, 49, y - 8, 178, action.text(), font(13, True), WHITE)
            field(p, 49, y + 9, 190, action.statusTip(), font(11), SUB)
            if selected:
                p.setPen(stroke(accent, 2.2))
                p.drawLine(QPointF(229, y), QPointF(233, y + 4))
                p.drawLine(QPointF(233, y + 4), QPointF(241, y - 5))
        p.end()
