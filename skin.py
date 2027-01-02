"""Qt painting in device-independent pixels. Geometry doubles as hit testing."""
import math
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFontMetricsF, QLinearGradient, QPainter, QPainterPath,
    QPen, QRadialGradient, QImage,
)
from artwork import cover_and_color, font, glyph, mix, stroke, tint
from media import Track, Sound, app_name, clamp
from player_ui import is_yandex, YANDEX
from motion import Spring, marquee_offset

CW, CH = 238, 46
ALERT_H = 94
W, H = 378, 220
MARGIN = 18
BUTTONS = {
    "like": (339, 66, 17),
    "pin": (32, 148, 18), "prev": (123, 148, 23), "toggle": (189, 148, 27),
    "next": (255, 148, 23), "hide": (346, 148, 18), "mute": (31, 193, 16),
}
COMPACT_PLAY = (CW - 24, CH / 2, 19)
MODE_LABELS = {"player": "Плеер", "mixer": "Микшер", "system": "Windows"}
MODE_BUTTON = QRectF(48, 181, 73, 24)
SLIDERS = {"volume": (130, 311, 193), "seek": (66, W - 66, 104)}
WHITE = QColor("#fdfcff")
SUB = QColor("#c6c5ce")
CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def lerp(a, b, t):
    return a + (b - a) * t


def smooth(t):
    t = clamp(t)
    return t * t * (3 - 2 * t)


def time_text(seconds):
    m, s = divmod(int(max(0, seconds)), 60)
    if m >= 60:
        return f"{m // 60}:{m % 60:02}:{s:02}"
    return f"{m}:{s:02}"


def rounded(p, rect, radius, color):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawRoundedRect(rect, radius, radius)


def field(p, x, y, width, text, f, color, align=LEFT, scroll=None):
    if not text:
        return
    p.save()
    p.setFont(f)
    p.setPen(color)
    fm = QFontMetricsF(f)
    rect = QRectF(x, y - 15, width, 30)
    p.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    if scroll is not None:
        length = fm.horizontalAdvance(text)
        excess = max(0, length - width + 1)
        rect.moveLeft(x - marquee_offset(excess, scroll))
        rect.setWidth(max(width, length + 4))
    else:
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, math.floor(width))
    if getattr(p, "low_contrast", False):
        p.setPen(QColor(0, 0, 0, 200))
        for dx, dy in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            p.drawText(rect.translated(dx, dy), align, text)
        p.setPen(color)
    p.drawText(rect, align, text)
    p.restore()


class Skin:
    def __init__(self):
        self.track, self.sound = Track(), Sound()
        self.cover, self.accent = cover_and_color(b"")
        self.old_cover, self.old_accent = self.cover, self.accent
        self.fade = 1.0
        self.appear_at = 0.0
        self.expanded_at = 0.0
        self.opacity = 0.91
        self.hot = self.pressed = ""
        self.pinned = False
        self.local_like = False
        self.notice = ""
        self.alert = None
        self.alert_level = self.alert_time = 0.0
        self.alert_icon = QImage()
        self.alert_color = QColor("#95bfff")
        self.volume_mode = "player"
        self.movement = {k: Spring() for k in (*BUTTONS, *SLIDERS, "mode")}
        self.hover = {k: Spring() for k in self.movement}
        self.energy = 0
        self.phase = 0
        self.volume_preview = self.seek_preview = None
        self.reduced = False
        self.scroll = False

    def sync(self, track, sound, now, dt):
        if track.cover != self.track.cover:
            self.old_cover, self.old_accent = self.cover, self.accent
            self.cover, self.accent = cover_and_color(track.cover)
            self.fade = 0
        if self.track.key != track.key:
            self.appear_at = now
            self.expanded_at = now
            self.scroll = QFontMetricsF(font(13, True)).horizontalAdvance(track.title) > 112
        self.fade = 1 if self.reduced else min(1, self.fade + dt * 3.8)
        self.track, self.sound = track, sound
        peak = sound.peak if sound.peak is not None else .055
        amp = min(1, peak ** .45 * 1.65) if track.playing and not sound.muted else 0
        self.energy = lerp(self.energy, amp, 1 - math.exp(-dt * (32 if amp > self.energy else 8)))
        self.phase += (6 + self.energy * 6) * dt
        for key in self.movement:
            self.movement[key].target = float(self.pressed == key)
            self.hover[key].target = float(self.hot == key)
            self.movement[key].step(dt, 43 if self.pressed == key else 31, .55)
            self.hover[key].step(dt, 30, .85)

    def enabled(self, name):
        return {
            "toggle": self.track.toggle, "prev": self.track.previous,
            "next": self.track.next, "mute": self.sound.available and self.sound.can_mute,
            "like": bool(self.track.title and self.track.app_id),
            "volume": self.sound.available, "seek": self.track.seek,
        }.get(name, True)

    def hit(self, point, t):
        x, y = point.x(), point.y()
        if self.alert and y < 90:
            return "dismiss" if self.alert_level > .65 else "disabled"
        if t < .32:
            cx, cy, r = COMPACT_PLAY
            if math.hypot(x - cx, y - cy) < r and self.track.app_id:
                return "toggle" if self.enabled("toggle") else "disabled"
        elif t > .9:
            x -= (W - CW) * (t - 1) / 2
            y -= (H - CH) * (t - 1) / 2
            if MODE_BUTTON.contains(QPointF(x, y)):
                return "mode"
            for key, (cx, cy, r) in BUTTONS.items():
                if math.hypot(x - cx, y - cy) <= r:
                    return key if self.enabled(key) else "disabled"
            for key, (start, end, cy) in SLIDERS.items():
                if start - 5 <= x <= end + 5 and abs(y - cy) <= 12:
                    return key if self.enabled(key) else "disabled"
        return "body"

    def paint(self, p, box, t, now):
        p.save()
        p.low_contrast = self.opacity < .55
        p.setRenderHints(QPainter.RenderHint.Antialiasing |
                         QPainter.RenderHint.TextAntialiasing |
                         QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(box.topLeft())
        w, h = box.width(), box.height()
        b = QRectF(0, 0, w, h)
        f = clamp(t)
        accent = mix(self.old_accent, self.accent, smooth(self.fade))
        strength = smooth(self.alert_level)
        accent = mix(accent, self.alert_color, strength)
        radius = lerp(lerp(CH / 2, 28, strength), 32, f)
        self._surface(p, b, radius, accent, f)
        clip = QPainterPath()
        clip.addRoundedRect(b, radius, radius)
        p.setClipPath(clip)
        compact = 1 - smooth(f / .38)
        opened = smooth((f - .55) / .42)
        if strength < .4:
            self._cover(p, f)
            self._metadata(p, f, now, accent)
        if compact > 0 and self.track.app_id and strength < .4:
            p.save()
            p.setOpacity(compact)
            p.translate(w - CW, 0)
            self._button(p, "toggle", accent, small=True)
            p.restore()
        if opened > 0:
            p.save()
            p.setOpacity(opened)
            p.translate(w / 2, h)
            p.scale(f, f)
            p.translate(-W / 2, -H)
            self._expanded(p, now, accent)
            p.restore()
        if self.alert and strength >= .4:
            self._alert(p, strength)
        else:
            start_x = CW - (57 if self.track.app_id else 32)
            self._wave(p, lerp(start_x, w - 39, f), lerp(CH / 2, 28, f), accent, f)
        p.restore()

    def set_alert(self, alert):
        self.alert = alert
        self.alert_icon = QImage()
        if alert:
            hue = sum((n + 1) * ord(c) for n, c in enumerate(alert.app)) % 360
            self.alert_color = QColor.fromHsv(hue, 93, 255)
            if alert.logo:
                self.alert_icon.loadFromData(alert.logo)

    def _alert(self, p, strength):
        item = self.alert
        accent = self.alert_color
        p.save()
        p.setOpacity(smooth((strength - .4) / .56))
        p.translate(0, -8 * (1 - strength))
        tile = QRectF(18, 22, 48, 48)
        rounded(p, tile, 15, tint(accent, 44))
        if self.alert_icon.isNull():
            field(p, 18, 45, 48, item.app[:1].upper(), font(22, True), accent, CENTER)
        else:
            p.drawImage(tile.adjusted(5, 5, -5, -5), self.alert_icon)
        field(p, 81, 21, 233, item.app, font(12, True), accent)
        field(p, 81, 44 if item.body else 51, 257, item.title or "Новое уведомление",
              font(16, True), WHITE)
        if item.body:
            field(p, 81, 66, 267, item.body, font(13), SUB)
        p.save()
        p.translate(W - 27, 24)
        rounded(p, QRectF(-11, -11, 22, 22), 11, tint(WHITE, 39 if self.hot == "dismiss" else 22))
        p.scale(.77, .77)
        glyph(p, "hide", WHITE)
        p.restore()
        # A slim countdown remains separate from the playback seek control.
        rounded(p, QRectF(82, 82, 250, 2), 1, tint(WHITE, 26))
        rounded(p, QRectF(82, 82, 250 * clamp(self.alert_time), 2), 1, tint(accent, 210))
        p.restore()

    def _surface(self, p, b, r, accent, f):
        # A soft edge outside, followed by two low-alpha lighting layers inside.
        p.save()
        outer = QPainterPath()
        outer.addRect(b.adjusted(-12, -9, 12, 16))
        outer.addRoundedRect(b, r, r)
        p.setClipPath(outer)
        p.setOpacity(self.opacity)
        for n in range(9, 0, -1):
            rect = b.adjusted(-n, -n * .4, n, n * 1.5)
            rounded(p, rect, r + n, QColor(0, 0, 5, max(1, round(13 - n * 1.5))))
        p.restore()
        base = QLinearGradient(0, 0, b.width() * .3, b.height())
        # A nonzero alpha keeps the entire hit area at 100% transparency.
        alpha = max(1, self.opacity * 255)
        base.setColorAt(0, tint("#18181f", alpha))
        base.setColorAt(1, tint("#08080d", alpha))
        rounded(p, b, r, base)
        light = QRadialGradient(35, 2, 170 + 145 * f)
        light.setColorAt(0, tint(accent, (45 + f * 17) * self.opacity))
        light.setColorAt(.55, tint(accent, 14 * self.opacity))
        light.setColorAt(1, tint(accent, 0))
        rounded(p, b, r, light)
        edge = QLinearGradient(0, 0, b.width() * .15, b.height())
        edge.setColorAt(0, QColor(255, 255, 255, 81))
        edge.setColorAt(.4, QColor(255, 255, 255, 27))
        edge.setColorAt(1, QColor(255, 255, 255, 39))
        p.setPen(QPen(QBrush(edge), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(b.adjusted(.5, .5, -.5, -.5), r - .5, r - .5)

    def _cover(self, p, f):
        pos = lerp(7, 19, f)
        size = lerp(32, 64, f)
        radius = lerp(11, 14, f)
        art = QRectF(pos + f, pos, size, size)
        p.save()
        for i in range(5, 0, -1):
            rounded(p, art.adjusted(-i, 0, i, 1.35 * i), radius + i,
                    QColor(0, 0, 0, 9))
        path = QPainterPath()
        path.addRoundedRect(art, radius, radius)
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        if self.fade < 1:
            p.drawPixmap(art, self.old_cover, QRectF(self.old_cover.rect()))
            p.setOpacity(smooth(self.fade))
        p.drawPixmap(art, self.cover, QRectF(self.cover.rect()))
        p.setOpacity(1)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 46), 1.6))
        p.drawPath(path)
        p.restore()

    def _wave(self, p, x, y, accent, f):
        active = self.track.playing and not self.reduced
        stride = lerp(4, 5.3, f)
        width = lerp(2.35, 3.25, f)
        for i, curve in enumerate((.52, .87, 1, .77, .49)):
            wave = .59 + .41 * math.sin(self.phase * (1 + i * .04) + i * 1.72)
            intensity = (.12 + self.energy * 1.1) * wave if active else .33
            if not self.track.app_id:
                intensity = (.44, .68, .47, .83, .39)[i]
            height = width + (16 + 2 * f) * curve * intensity
            c = mix(accent, WHITE, .1 * (4 - i))
            rect = QRectF(x + (i - 2) * stride - width / 2, y - height / 2, width, height)
            rounded(p, rect, width / 2, c)

    def _metadata(self, p, f, now, accent):
        """Keep both lines attached to the cover for the entire morph."""
        tr = self.track
        x = lerp(49, 100, f)
        width = lerp(112, 208, f)
        age = now - (self.appear_at if f == 0 else self.expanded_at)
        elapsed = age if not self.reduced and f in (0, 1) else 0
        source = (self.sound.service or app_name(tr.app_id)) if tr.app_id else "Media Island"
        p.save()
        if not tr.app_id:
            p.setOpacity(1 - smooth((f - .22) / .43))
            field(p, x + 1, lerp(22, 25, f), 145, source, font(14, True), WHITE)
            p.setOpacity(smooth((f - .25) / .52))
        title = tr.title or (source if tr.app_id else "Ничего не играет")
        artist = (tr.artist or (source if f < .65 else
                  ("Воспроизведение" if tr.playing else "На паузе"))
                  if tr.app_id else "Включите музыку или видео")
        field(p, x, lerp(14, 48, f), width, title, font(round(13 + 5*f), True),
              WHITE, scroll=elapsed)
        field(p, x + f, lerp(30.5, 71, f), width, artist, font(round(11 + 3*f)), SUB)
        p.setOpacity(smooth((f - .55) / .42))
        note = self.notice or self.sound.message
        if not note and self.hot == "like" and tr.app_id:
            if self.sound.heart == "pending":
                note = "Проверяю лайк…"
            elif is_yandex(tr.app_id) or self.sound.service == YANDEX:
                note = "Уже в «Мне нравится»" if self.sound.heart == "saved" else "Добавить в «Мне нравится»"
            elif self.sound.heart == "chooser":
                note = "Выбрать плейлист в Spotify"
            elif self.sound.heart == "saved":
                note = "Уже в любимых"
            elif self.sound.heart == "add":
                note = "Добавить в любимые"
            else:
                note = "Убрать с этого ПК" if self.local_like else "Сохранить только на этом ПК"
        if note:
            field(p, x + 1, lerp(6, 25, f), width + 6, note, font(11, True), accent)
        else:
            field(p, x + 1, lerp(6, 25, f), width - 3, source.upper(), font(10, True, True), accent)
        p.restore()

    def _expanded(self, p, now, accent):
        tr = self.track
        if tr.length:
            pos = tr.elapsed(now) if self.seek_preview is None else self.seek_preview * tr.length
            elapsed, left = time_text(pos), "−" + time_text(tr.length - pos)
            size = 10 if tr.length >= 3600 else 12
            field(p, 13, 103, 50, elapsed, font(size), SUB, CENTER)
            field(p, W - 64, 103, 54, left, font(size), SUB, CENTER)
            self._slider(p, "seek", pos / tr.length, WHITE)
        else:
            rounded(p, QRectF(21, 103.5, W - 42, 1), .5, tint(WHITE, 31))
        for name in BUTTONS:
            if name != "like" or self.alert is None:
                self._button(p, name, accent)
        volume = self.sound.volume if self.volume_preview is None else self.volume_preview
        system = self.volume_mode == "system"
        color = QColor("#ffc477") if system else accent
        mode_color = color if system else WHITE
        hover = clamp(self.hover["mode"].value)
        p.save()
        p.translate(MODE_BUTTON.center())
        scale = 1 if self.reduced else 1 + .025 * hover - .07 * self.movement["mode"].value
        p.scale(scale, scale)
        rounded(p, QRectF(-36.5, -12, 73, 24), 12, tint(mode_color, (42 if system else 26) + hover * 22))
        field(p, -33, -.6, 53, MODE_LABELS[self.volume_mode], font(11, True), mode_color, CENTER)
        p.setPen(stroke(mode_color, 1.5))
        p.drawLine(21, -1, 24, 2)
        p.drawLine(24, 2, 27, -1)
        p.restore()
        if self.sound.available:
            self._slider(p, "volume", volume, tint(color, 95) if self.sound.muted else color)
        else:
            field(p, 130, 192, 182, "Сейчас недоступно", font(12), SUB, CENTER)
        value = f"{round(volume * 100)}%" if self.sound.available else "—"
        field(p, 315, 192, 41, value, font(12, True), SUB, RIGHT)

    def _slider(self, p, key, fraction, color):
        start, end, y = SLIDERS[key]
        active = clamp(self.hover[key].value + self.movement[key].value)
        size = (4 if key == "seek" else 5) + 2.4 * active
        tip = lerp(start, end, clamp(fraction))
        rounded(p, QRectF(start, y - size / 2, end - start, size),
                size / 2, tint(WHITE, 48))
        if tip > start:
            rounded(p, QRectF(start, y - size / 2, max(tip - start, size), size),
                    size / 2, color)
        radius = (4.6 if key == "volume" else 0) + (2.1 if key == "volume" else 5.8) * active
        if radius > .2 and self.enabled(key):
            p.setBrush(WHITE)
            p.drawEllipse(QPointF(tip, y), radius, radius)

    def _button(self, p, key, accent, small=False):
        x, y, _ = COMPACT_PLAY if small else BUTTONS[key]
        hover = clamp(self.hover[key].value)
        down = self.movement[key].value
        if self.reduced:
            hover = down = 0
        scale = 1 + .055 * hover - .16 * down
        p.save()
        p.translate(x, y)
        p.scale(scale, scale)
        if not self.enabled(key):
            p.setOpacity(p.opacity() * .38)
        color = WHITE
        if key == "toggle" and not small:
            rounded(p, QRectF(-24, -24, 48, 48), 24, mix(WHITE, accent, hover * .22))
            color = QColor("#14131b")
        elif hover or down > 0:
            r = 15 if small else 17 if key in ("pin", "hide", "mute", "like") else 21
            rounded(p, QRectF(-r, -r, 2 * r, 2 * r), r,
                    tint(WHITE, clamp(hover * 23 + down * 18, 0, 50)))
        if key == "toggle":
            if small:
                p.scale(.67, .67)
            icon = "pause" if self.track.playing else "play"
        elif key == "like":
            native = self.sound.heart == "saved"
            local = self.local_like and not self.sound.heart
            icon = "liked" if native or local else "heart"
            color = QColor("#ff6180") if native else accent if local else mix(WHITE, QColor("#ff7596"), hover)
        elif key == "mute":
            icon = ("mute" if self.sound.muted else "silent" if self.sound.volume == 0
                    else "low" if self.sound.volume < .45 else "volume")
            color = SUB if not self.sound.muted else accent
        elif key in ("pin", "hide"):
            icon = "pinned" if key == "pin" and self.pinned else key
            color = accent if icon == "pinned" else mix(SUB, WHITE, hover)
        else:
            icon = key
        glyph(p, icon, color)
        p.restore()
