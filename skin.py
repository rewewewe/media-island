"""Qt painting in device-independent pixels. Geometry doubles as hit testing."""
import math
from html import escape
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFontMetricsF, QLinearGradient, QPainter, QPainterPath,
    QPen, QRadialGradient, QImage,
)
from artwork import cover_and_color, font, glyph, mix, stroke, tint
from media import Track, Sound, app_name, clamp
from batteries import LOW_CHARGE
from player_ui import is_yandex, YANDEX
from motion import Spring, marquee_offset

CW, CH = 238, 46
LINE_W, LINE_H = 112, 5
W, H = 378, 220
BATTERY_H = 39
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


def surface(p, b, r, accent, f, opacity, backdrop=None):
    # A soft edge outside, followed by two low-alpha lighting layers inside.
    p.save()
    outer = QPainterPath()
    outer.addRect(b.adjusted(-12, -9, 12, 16))
    outer.addRoundedRect(b, r, r)
    p.setClipPath(outer)
    p.setOpacity(opacity)
    for n in range(9, 0, -1):
        rect = b.adjusted(-n, -n * .4, n, n * 1.5)
        rounded(p, rect, r + n, QColor(0, 0, 5, max(1, round(13 - n * 1.5))))
    p.restore()
    base = QLinearGradient(0, 0, b.width() * .3, b.height())
    # A nonzero alpha keeps the entire hit area at 100% transparency.
    alpha = max(1, opacity * 255)
    top, bottom = QColor("#18181f"), QColor("#08080d")
    if backdrop is not None:
        # Keep the text legible even when the desktop is pure white.
        top = mix(top, backdrop, .27)
        bottom = mix(bottom, backdrop, .16)
        if opacity > .25:
            alpha += (255 - alpha) * backdrop.lightnessF() * .58
    base.setColorAt(0, tint(top, alpha))
    base.setColorAt(1, tint(bottom, alpha))
    rounded(p, b, r, base)
    light = QRadialGradient(35, 2, 170 + 145 * f)
    light.setColorAt(0, tint(accent, (45 + f * 17) * opacity))
    light.setColorAt(.55, tint(accent, 14 * opacity))
    light.setColorAt(1, tint(accent, 0))
    rounded(p, b, r, light)
    edge = QLinearGradient(0, 0, b.width() * .15, b.height())
    edge.setColorAt(0, QColor(255, 255, 255, 81))
    edge.setColorAt(.4, QColor(255, 255, 255, 27))
    edge.setColorAt(1, QColor(255, 255, 255, 39))
    p.setPen(QPen(QBrush(edge), 1.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(b.adjusted(.5, .5, -.5, -.5), r - .5, r - .5)


class Skin:
    def __init__(self):
        self.track, self.sound = Track(), Sound()
        self.batteries = ()
        self.cover, self.accent = cover_and_color(b"")
        self.old_cover, self.old_accent = self.cover, self.accent
        self.fade = 1.0
        self.appear_at = 0.0
        self.expanded_at = 0.0
        self.opacity = 0.91
        self.backdrop = None
        self.hot = self.pressed = ""
        self.pinned = False
        self.local_like = False
        self.notice = ""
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

    @property
    def height(self):
        return H + (BATTERY_H if self.batteries else 0)

    def enabled(self, name):
        return {
            "toggle": self.track.toggle, "prev": self.track.previous,
            "next": self.track.next, "mute": self.sound.available and self.sound.can_mute,
            "like": bool(self.track.title and self.track.app_id),
            "volume": self.sound.available, "seek": self.track.seek,
        }.get(name, True)

    def hit(self, point, t):
        x, y = point.x(), point.y()
        if t < .32:
            cx, cy, r = COMPACT_PLAY
            if math.hypot(x - cx, y - cy) < r and self.track.app_id:
                return "toggle" if self.enabled("toggle") else "disabled"
        elif t > .9:
            x -= (W - CW) * (t - 1) / 2
            y -= (self.height - CH) * (t - 1) / 2
            if MODE_BUTTON.contains(QPointF(x, y)):
                return "mode"
            for key, (cx, cy, r) in BUTTONS.items():
                if math.hypot(x - cx, y - cy) <= r:
                    return key if self.enabled(key) else "disabled"
            for key, (start, end, cy) in SLIDERS.items():
                if start - 5 <= x <= end + 5 and abs(y - cy) <= 12:
                    return key if self.enabled(key) else "disabled"
        return "body"

    def music_color(self):
        return mix(self.old_accent, self.accent, smooth(self.fade))

    def tint_background(self, color, dt):
        if color is None or self.backdrop is None or self.reduced:
            changed = color != self.backdrop
            self.backdrop = color
            return changed
        if self.backdrop.rgb() == color.rgb():
            return False
        delta = max(abs(a - b) for a, b in zip(self.backdrop.getRgb(), color.getRgb()))
        self.backdrop = color if delta < 3 else mix(self.backdrop, color, 1 - math.exp(-7 * dt))
        return True

    def paint_folded(self, p, box, t, now, mode):
        # Grow the glass first, then reveal controls without stretching text.
        height = self.height
        f = clamp(t)
        if mode == "edge" and f <= .001:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if f > .001 and f < 1:
            radius = min(box.height() * .5, 32)
            p.save()
            p.translate(box.topLeft())
            surface(p, QRectF(0, 0, box.width(), box.height()), radius,
                    self.music_color(), f, self.opacity * smooth(f / .4), self.backdrop)
            p.restore()
        if f < .35 and mode == "line":
            p.setOpacity(1 - smooth(f / .35))
            line = QRectF(box.center().x() - LINE_W / 2, box.top(), LINE_W, LINE_H)
            rounded(p, line.adjusted(-1, -1, 1, 1), 3.5, QColor(0, 0, 8, 145))
            gradient = QLinearGradient(line.topLeft(), line.topRight())
            accent = self.music_color()
            gradient.setColorAt(0, accent)
            gradient.setColorAt(.5, mix(accent, WHITE, .48))
            gradient.setColorAt(1, accent)
            rounded(p, line, LINE_H / 2, gradient)
        if f >= 1:
            p.translate(box.center())
            p.scale(box.width() / W, box.height() / height)
            self.paint(p, QRectF(-W / 2, -height / 2, W, height), 1, now)
        elif f > .5:
            layer = QImage(W, height, QImage.Format.Format_ARGB32_Premultiplied)
            layer.fill(Qt.GlobalColor.transparent)
            canvas = QPainter(layer)
            try:
                self.paint(canvas, QRectF(0, 0, W, height), 1, now, contents_only=True)
            finally:
                canvas.end()
            mask = QPainterPath()
            mask.addRoundedRect(box, 32, 32)
            p.setClipPath(mask)
            p.setOpacity(smooth((f - .5) * 2))
            p.drawImage(box.center() - QPointF(W / 2, height / 2), layer)
        p.restore()

    def paint(self, p, box, t, now, contents_only=False):
        p.save()
        p.low_contrast = self.opacity < .55
        p.setRenderHints(QPainter.RenderHint.Antialiasing |
                         QPainter.RenderHint.TextAntialiasing |
                         QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(box.topLeft())
        w, h = box.width(), box.height()
        b = QRectF(0, 0, w, h)
        f = clamp(t)
        accent = self.music_color()
        radius = lerp(CH / 2, 32, f)
        if not contents_only:
            surface(p, b, radius, accent, f, self.opacity, self.backdrop)
        clip = QPainterPath()
        clip.addRoundedRect(b, radius, radius)
        p.setClipPath(clip)
        compact = 1 - smooth(f / .38)
        opened = smooth((f - .55) / .42)
        self._cover(p, f)
        self._metadata(p, f, now, accent)
        if compact > 0 and self.track.app_id:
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
            p.translate(-W / 2, -self.height)
            self._expanded(p, now, accent)
            p.restore()
        start_x = CW - (57 if self.track.app_id else 32)
        self._wave(p, lerp(start_x, w - 39, f), lerp(CH / 2, 28, f), accent, f)
        p.restore()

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
        if self.batteries:
            for rect, group in self.battery_tiles():
                self._battery(p, accent, rect, group)

    def battery_tiles(self):
        count = min(len(self.batteries), 4)
        if count:
            width = (W - 36 - (count - 1) * 6) / count
            for i in range(count):
                group = self.batteries[i:] if i == count - 1 else self.batteries[i:i+1]
                yield QRectF(18 + i * (width + 6), 213, width, 31), group

    def battery_hint(self, point):
        for rect, group in self.battery_tiles():
            if rect.contains(point):
                def label(item):
                    value = "Нет данных" if item.percent is None else f"{item.percent}%"
                    suffix = " · идёт зарядка" if item.charging else ""
                    return f"{escape(item.name)} · {value}{suffix}"
                return "<qt>" + "<br>".join(map(label, group)) + "</qt>"
        return ""

    def _battery(self, p, accent, rect, group):
        if len(group) > 1:
            rounded(p, rect, 15.5, tint(accent, 24))
            field(p, rect.x(), rect.center().y(), rect.width(), f"+{len(group)}",
                  font(13, True), WHITE, CENTER)
            return
        item = group[0]
        amount = item.percent
        color = (SUB if amount is None else QColor("#70e1af") if item.charging else
                 QColor("#ff796d") if amount <= LOW_CHARGE else accent)
        p.save()
        p.translate(rect.topLeft())
        width = rect.width()
        rounded(p, QRectF(0, 0, width, 31), 15.5, tint(color, 24))
        p.save()
        p.translate(19, 15.5)
        glyph(p, item.kind, color)
        p.restore()
        if len(self.batteries) > 1:
            if width > 100:
                rounded(p, QRectF(35, 13.5, width - 90, 4), 2, tint(WHITE, 35))
                if amount:
                    rounded(p, QRectF(35, 13.5, (width - 90) * amount / 100, 4), 2, color)
            value = "—" if amount is None else f"{amount}%"
            field(p, width - 47, 15, 38, value, font(12, True), color, RIGHT)
            p.restore()
            return
        field(p, 38, 15, 155, item.name, font(12, True), WHITE)
        if amount is None:
            field(p, 195, 15, 132, "Нет данных", font(12), SUB, RIGHT)
        else:
            if item.charging:
                field(p, 194, 15, 90, "Зарядка", font(11), color, RIGHT)
            else:
                for i in range(10):
                    tile = QRectF(201 + 8.6 * i, 11, 6, 9)
                    rounded(p, tile, 2, tint(WHITE, 35))
                    fill = clamp(amount / 10 - i)
                    if fill:
                        rounded(p, QRectF(tile.x(), 11, max(1, 6 * fill), 9), 2, color)
            field(p, 289, 15, 38, f"{amount}%", font(12, True), color, RIGHT)
        p.restore()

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
