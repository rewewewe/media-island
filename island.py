"""Media Island for Windows. Run with pythonw island.py or run.bat."""
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import sys
import time

if __name__ == "__main__" and sys.argv[1:2] == ["--apply-update"]:
    from installer import apply_update
    sys.exit(apply_update(*sys.argv[2:]) if len(sys.argv) == 4 else 2)

if __name__ == "__main__" and sys.argv[1:] == ["--banner-guard"]:
    from banners import guard
    sys.exit(guard())

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QActionGroup, QDesktopServices, QCursor, QIcon, QPainter, QPainterPath
from PySide6.QtWidgets import (QApplication, QMenu, QSystemTrayIcon, QWidget, QLabel,
                               QVBoxLayout, QHBoxLayout, QSlider, QWidgetAction)

from artwork import app_icon
import snap
from backdrop import Backdrop
import startup
from banners import BannerGuard
from popup import NotificationCard
from alerts import Alert, BANNER_TIME, accepts_banners, request_access, request_done
from batteries import ChargeReminder, DEVICE_NAMES, LOW_CHARGE, REMINDERS
from update_ui import UpdatePanel
from controls import VOLUME_MODES
from volume_menu import VolumeMenu
from media import MediaBridge, Sound, clamp
from player_ui import is_yandex, YANDEX
from motion import Hover, Spring
from skin import CH, CW, H, BATTERY_H, LINE_H, LINE_W, MARGIN, MODE_BUTTON, SLIDERS, W, Skin, lerp

APP = "Media Island"
FOLD_MODES = {"compact": "Мини-плеер", "line": "Тонкая полоска",
              "edge": "Скрывать до наведения на верхний край"}
SERVER = r"Local\MediaIsland.Desktop.v2"
DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Media Island"


def read_config(filename):
    try:
        data = json.loads(filename.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def on_screen(anchor, area):
    """The persisted point is always the top center of the *compact* pill."""
    return QPoint(int(clamp(anchor.x(), area.left() + CW // 2, area.right() + 1 - CW // 2)),
                  int(clamp(anchor.y(), area.top(), area.bottom() + 1 - CH)))


def frames(anchor, area, height=H):
    x, y = anchor.x(), anchor.y()
    small = QRectF(x - CW / 2, y, CW, CH)
    wide = QRectF(clamp(x - W / 2, area.left(), area.right() + 1 - W),
                  clamp(y, area.top(), area.bottom() + 1 - height), W, height)
    return small, wide


class Island(QWidget):
    def __init__(self, bridge, config=DATA / "settings.json", use_tray=True):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setWindowTitle(APP)
        self.setFixedSize(W + 2 * MARGIN, H + BATTERY_H + 2 * MARGIN)
        self.bridge, self.config = bridge, config
        self.skin, self.hover, self.spring = Skin(), Hover(), Spring()
        self.down_at = self.drag_origin = None
        self.dragged = False
        self.vol_until = self.seek_until = 0.0
        self._last = time.monotonic()
        self._tray = None
        self._quitting = False
        cfg = read_config(config)
        slot = cfg.get("snap_slot")
        self.snap_slot = slot if type(slot) is int and 0 <= slot < 9 else None
        self.guides = snap.Guides(self)
        self.fold_mode = next((mode for mode in FOLD_MODES if cfg.get("fold_mode") == mode), "compact")
        self.adaptive = cfg.get("adaptive_background") is True
        self.backdrop = Backdrop()
        self.open_until = 0
        self.feed = getattr(bridge, "alerts", None)
        self.notifications = cfg.get("notifications") is True
        self.charge_enabled = cfg.get("charge_reminder") is not False
        self.charge = ChargeReminder()
        self.charge_retry_at = 0
        self.private = cfg.get("private_notifications") is True
        self.redirect = cfg.get("redirect_banners") is True
        self.guard = BannerGuard() if use_tray else None
        self.card = NotificationCard(self)
        self.card.dismissed.connect(self.dismiss_alert)
        self.card.activated.connect(self.activate_card)
        self.updates = UpdatePanel(cfg, use_tray)
        self.updates.preferences.connect(self.save)
        self.updates.available.connect(self.update_available)
        self.updates.restart.connect(self.restart_for_update)
        self.pending_version = ""
        self.update_card = False
        self.banner = Spring()
        self.banner_until = 0.0
        self._permission = None
        self._preview = False
        mode = cfg.get("volume_mode")
        self.skin.volume_mode = mode if mode in VOLUME_MODES else "player"
        self.bridge.volume_mode = self.skin.volume_mode
        opacity = cfg.get("opacity", .91)
        self.skin.opacity = opacity if type(opacity) in (float, int) and 0 <= opacity <= 1 else .91
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self.save)
        self._notice_until = 0
        self._press_snapshot = Sound()
        self._drag_offset = 0
        self.favorites_path = self.config.with_name("favorites.json")
        self.favorites = read_config(self.favorites_path)
        self.favorites = {k: v for k, v in self.favorites.items() if isinstance(v, str)}
        self.skin.reduced = cfg.get("reduced") is True
        self.anchor = self.default_anchor()
        if type(cfg.get("cx")) is int and type(cfg.get("y")) is int:
            try:
                self.anchor = QPoint(cfg["cx"], cfg["y"])
            except OverflowError:
                self.anchor = self.default_anchor()
        elif config == DATA / "settings.json":
            folder = Path(sys.executable if getattr(sys, "frozen", False) else __file__).parent
            old = read_config(folder / "island_config.json")
            if all(type(old.get(k)) is int and abs(old[k]) < 100000 for k in ("x", "y")):
                self.anchor = QPoint(old["x"] + 120, old["y"])
        self.layout_island()
        self.menu = self.make_menu()
        if use_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = QSystemTrayIcon(QApplication.windowIcon(), self)
            self._tray.setToolTip(APP)
            self._tray.setContextMenu(self.menu)
            self._tray.activated.connect(self.tray_activated)
            self._tray.show()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        app = QApplication.instance()
        for screen in app.screens():
            self.observe_screen(screen)
        app.screenAdded.connect(self.observe_screen)
        app.screenRemoved.connect(self.layout_island)

    def observe_screen(self, screen):
        screen.availableGeometryChanged.connect(self.layout_island)

    @staticmethod
    def default_anchor():
        area = QApplication.primaryScreen().availableGeometry()
        return QPoint(area.x() + area.width() // 2, area.top() + 14)

    def layout_island(self, *_):
        screen = QApplication.screenAt(self.anchor)
        if screen is None:
            self.anchor = self.default_anchor()
            screen = QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.anchor = on_screen(self.anchor, area)
        pos = QPoint(self.anchor)
        if self.fold_mode == "edge":
            pos.setY(area.top() + 6)
        small, wide = frames(pos, area, self.skin.height)
        self.edge_y = screen.geometry().top()
        if self.fold_mode != "compact":
            small = QRectF(pos.x() - LINE_W / 2, pos.y() + (5 if self.fold_mode == "line" else 0),
                           LINE_W, LINE_H if self.fold_mode == "line" else 0)
        if self.snap_slot is not None:
            small = snap.aligned(area, self.snap_slot, small.width(), small.height())
            wide = snap.aligned(area, self.snap_slot, W, self.skin.height)
            self.anchor = QPoint(round(small.center().x()), round(small.top()))
        offset = wide.topLeft().toPoint() - QPoint(MARGIN, MARGIN)
        self.small = small.translated(-offset)
        self.wide = wide.translated(-offset)
        self.move(offset)
        self.update()

    def box(self):
        t = self.spring.value
        if self.fold_mode != "compact":
            t = max(0, t)
        return QRectF(lerp(self.small.x(), self.wide.x(), t),
                      lerp(self.small.y(), self.wide.y(), t),
                      lerp(self.small.width(), W, t), lerp(self.small.height(), self.wide.height(), t))

    def hover_area(self, cursor):
        if self.fold_mode == "edge":
            y = cursor.y() + self.y()
            x = cursor.x() + self.x()
            if abs(x - self.anchor.x()) <= CW // 2 and y >= self.edge_y:
                # Only the very top row wakes the player. Keep a bridge over the gap.
                if y == self.edge_y or (self.hover.expanded and y <= self.edge_y + 24):
                    return True
        if self.fold_mode == "line" and self.small.adjusted(-4, -6, 4, 6).contains(QPointF(cursor)):
            return True
        return self.inside(cursor)

    def inside(self, point):
        box = self.box()
        if self.fold_mode == "edge" and self.spring.value <= .001:
            return False
        radius = lerp(CH / 2, 32, clamp(self.spring.value))
        path = QPainterPath()
        path.addRoundedRect(box, radius, radius)
        return path.contains(QPointF(point))

    def hit(self, point):
        if not self.inside(point):
            return ""
        if self.fold_mode != "compact":
            if self.spring.value < .91:
                return "body"
            box = self.box()
            return self.skin.hit(QPointF((point.x() - box.x()) * W / box.width(),
                                         (point.y() - box.y()) * self.skin.height / box.height()), 1)
        return self.skin.hit(QPointF(point) - self.box().topLeft(), self.spring.value)

    def save(self):
        cfg = dict(cx=self.anchor.x(), y=self.anchor.y(),
                   snap_slot=self.snap_slot,
                   fold_mode=self.fold_mode, adaptive_background=self.adaptive,
                   check_updates=self.updates.auto.isChecked(), last_update_check=self.updates.last,
                   opacity=self.skin.opacity, reduced=self.skin.reduced,
                   volume_mode=self.skin.volume_mode, notifications=self.notifications,
                   charge_reminder=self.charge_enabled,
                   private_notifications=self.private, redirect_banners=self.redirect)
        try:
            self.config.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.config.with_suffix(".tmp")
            tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            tmp.replace(self.config)
        except OSError:
            logging.warning("Could not save preferences")

    def make_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu { background:#202026; color:#f4f4f8; padding:5px;
                    border:1px solid #47474f; font: 10pt 'Segoe UI'; }
            QMenu::item { padding:7px 25px 7px 24px; border-radius:5px; }
            QMenu::item:selected { background:#41414b; }
            QMenu::item:disabled { color:#87878d; }
            QMenu::separator { height:1px; background:#393941; margin:4px 9px; }
        """)
        show = menu.addAction("Показать островок")
        show.triggered.connect(self.toggle_window)
        self.autostart = menu.addAction("Запускать при входе в Windows")
        self.autostart.setCheckable(True)
        self.autostart.triggered.connect(self.set_autostart)
        self.refresh_autostart()
        self.volume_menu = VolumeMenu(self)
        self.volume_menu.choices[self.skin.volume_mode].setChecked(True)
        self.volume_menu.selected.connect(self.select_volume_mode)
        self.volume_menu.aboutToHide.connect(self.volume_menu_closing)
        menu.addMenu(self.volume_menu)
        alerts = menu.addMenu("Уведомления")
        self.charge_toggle = alerts.addAction(f"Напоминать о зарядке при {LOW_CHARGE}%")
        self.charge_toggle.setCheckable(True)
        self.charge_toggle.setChecked(self.charge_enabled)
        self.charge_toggle.triggered.connect(self.enable_charge_reminder)
        alerts.addSeparator()
        self.alert_toggle = alerts.addAction("Показывать под плеером")
        self.alert_toggle.setCheckable(True)
        self.alert_toggle.setChecked(self.notifications)
        self.alert_toggle.triggered.connect(self.enable_alerts)
        self.redirect_toggle = alerts.addAction("Скрывать баннеры Windows")
        self.redirect_toggle.setCheckable(True)
        self.redirect_toggle.setChecked(self.redirect)
        self.redirect_toggle.triggered.connect(self.set_redirect)
        self.hide_text = alerts.addAction("Скрывать текст")
        self.hide_text.setCheckable(True)
        self.hide_text.setChecked(self.private)
        self.hide_text.triggered.connect(self.hide_alert_text)
        alerts.addAction("Показать пример").triggered.connect(self.sample_alert)
        alerts.addSeparator()
        self.feed_status = alerts.addAction("")
        self.feed_status.setEnabled(False)
        self.access_settings = alerts.addAction("Разрешения Windows…")
        self.access_settings.triggered.connect(lambda: QDesktopServices.openUrl(
            QUrl("ms-settings:privacy-notifications")))
        alerts.aboutToShow.connect(self.alert_status)
        menu.addSeparator()
        folded = menu.addMenu("В свёрнутом виде")
        group = QActionGroup(folded)
        self.fold_actions = {}
        for mode, label in FOLD_MODES.items():
            action = folded.addAction(label)
            action.setCheckable(True)
            group.addAction(action)
            action.setChecked(self.fold_mode == mode)
            action.triggered.connect(lambda checked=False, m=mode: self.set_fold_mode(m))
            self.fold_actions[mode] = action
        self.adaptive_action = menu.addAction("Подстраивать цвет под фон")
        self.adaptive_action.setCheckable(True)
        self.adaptive_action.setChecked(self.adaptive)
        self.adaptive_action.triggered.connect(self.set_adaptive)
        locations = menu.addMenu("Положение на экране")
        self.location_actions = []
        for i, label in enumerate(snap.LABELS):
            if i in (3, 6):
                locations.addSeparator()
            action = locations.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, index=i: self.place(index))
            self.location_actions.append(action)
        locations.addSeparator()
        locations.addAction("При перетаскивании зажмите Shift").setEnabled(False)
        pin = menu.addAction("Оставить раскрытым")
        pin.setCheckable(True)
        pin.triggered.connect(self.toggle_pin)
        reset = menu.addAction("Вернуть наверх по центру")
        reset.triggered.connect(self.reset_position)
        menu.addSeparator()
        opacity = QWidgetAction(menu)
        panel = QWidget(menu)
        panel.setMinimumWidth(250)
        panel.setStyleSheet("""
          QLabel { color:#eeeef5; font:10pt 'Segoe UI'; background:transparent; }
          QLabel#percent { color:#ffb6a1; font-weight:600; }
          QSlider::groove:horizontal { height:5px; background:#494953; border-radius:2px; }
          QSlider::sub-page:horizontal { background:#ffad98; border-radius:2px; }
          QSlider::handle:horizontal { width:14px; margin:-5px 0; border-radius:7px; background:white; }
        """)
        col = QVBoxLayout(panel)
        col.setContentsMargins(15, 5, 15, 4)
        col.setSpacing(2)
        row = QHBoxLayout()
        row.addWidget(QLabel("Прозрачность фона"))
        row.addStretch()
        self.percent = QLabel()
        self.percent.setObjectName("percent")
        row.addWidget(self.percent)
        col.addLayout(row)
        self.transparency = QSlider(Qt.Orientation.Horizontal)
        self.transparency.setAccessibleName("Прозрачность фона в процентах")
        self.transparency.setRange(0, 100)
        self.transparency.setPageStep(5)
        self.transparency.setMinimumHeight(23)
        self.transparency.setValue(round((1 - self.skin.opacity) * 100))
        self.percent.setText(f"{self.transparency.value()}%")
        self.transparency.valueChanged.connect(self.set_transparency)
        col.addWidget(self.transparency)
        opacity.setDefaultWidget(panel)
        menu.addAction(opacity)
        reduced = menu.addAction("Уменьшить движение")
        reduced.setCheckable(True)
        reduced.setChecked(self.skin.reduced)
        reduced.triggered.connect(self.set_reduced)
        self.saved_menu = menu.addMenu("Любимое на этом ПК")
        self.saved_menu.aboutToShow.connect(self.fill_favorites)
        menu.addSeparator()
        self.check_action = menu.addAction("Проверить обновления")
        self.check_action.triggered.connect(self.open_updates)
        # A normal Qt quit asks closeEvent first, which hides the widget to
        # the tray. Explicit Exit must stop the event loop and run shutdown.
        menu.addAction("Выход").triggered.connect(lambda: QApplication.instance().exit(0))

        def prepare():
            show.setText("Скрыть в трей" if self.isVisible() else "Показать островок")
            show.setEnabled(bool(self._tray))
            pin.setChecked(self.hover.pinned)
            for i, item in enumerate(self.location_actions):
                item.setChecked(self.snap_slot == i)
            self.refresh_autostart()
        menu.aboutToShow.connect(prepare)
        return menu

    def alert_status(self):
        state = self.feed.status if self.feed else "error"
        self.redirect_toggle.setEnabled(self.notifications)
        self.feed_status.setText({
            "off": "Показ выключен", "ready": "Подключено к Windows",
            "quiet": "Показ приостановлен", "denied": "Нет доступа к уведомлениям",
            "error": "Windows не отвечает", "starting": "Подключение…",
        }.get(state, "Подключение…"))
        if self.redirect and state == "ready" and self.guard:
            self.feed_status.setText(self.guard.status)
        self.access_settings.setVisible(state in ("error", "denied"))

    def update_available(self, version):
        self.pending_version = version if self.updates.background else ""
        self.check_action.setText("Обновить до " + version if version else "Проверить обновления")

    def restart_for_update(self):
        self.save()
        QApplication.instance().exit(0)

    def activate_card(self):
        if self.update_card:
            self.open_updates()

    def open_updates(self):
        self.pending_version = ""
        if self.update_card:
            self.dismiss_alert()
        self.updates.open_panel()

    def set_redirect(self, on):
        self.redirect = on
        self.sync_banners(time.monotonic())
        self.save()

    def sync_banners(self, now):
        if self.guard:
            active = (self.notifications and self.redirect and self.isVisible()
                      and self.feed is not None and self.feed.healthy(now))
            self.guard.sync(active, now)

    def reset_alerts(self):
        self.card.clear()
        self.update_card = False
        self._preview = False
        self.banner.snap(0)
        if self.feed:
            self.feed.configure(self.notifications and self.isVisible(), self.private)
        self.sync_banners(time.monotonic())
        self.update()

    def enable_charge_reminder(self, on):
        self.charge_enabled = on
        if not on and self.card.alert and self.card.alert.device_icon:
            self.dismiss_alert()
        self.save()

    def show_charge_reminder(self, now):
        if not self.charge_enabled or not self.charge.pending or now < self.charge_retry_at:
            return
        if not accepts_banners():
            self.charge_retry_at = now + 2
            return
        item = self.charge.take()
        name = DEVICE_NAMES[item.kind] if self.private else item.name
        self.present_alert(Alert(name, REMINDERS[item.kind],
                                 f"Осталось {item.percent}% заряда", device_icon=item.kind),
                           preview=True)

    def enable_alerts(self, on):
        self.notifications = on
        if on:
            try:
                self._permission = request_access()
                if self._permission is not None:
                    QTimer.singleShot(200, self.check_permission)
            except Exception:
                self._permission = None
        self.reset_alerts()
        self.save()

    def check_permission(self):
        if self._permission is None or self._quitting:
            return
        try:
            if not request_done(self._permission):
                QTimer.singleShot(200, self.check_permission)
                return
        except Exception:
            pass
        self._permission = None
        self.reset_alerts()

    def hide_alert_text(self, on):
        self.private = on
        self.reset_alerts()
        self.save()

    def sample_alert(self):
        if not self.isVisible():
            self.reveal()
        self.present_alert(Alert(APP) if self.private else
                           Alert(APP, "Новое сообщение", "Теперь уведомления появляются в отдельном окне."), True)

    def present_alert(self, alert, preview=False, update=False):
        self._preview = preview
        self.update_card = update
        self.card.present(alert)
        self.banner.target = 1.0
        self.duration = BANNER_TIME if preview or not self.feed else self.feed.duration()
        if update:
            self.duration = 10
        self.banner_until = time.monotonic() + self.duration
        self.timer.start(16)

    def dismiss_alert(self):
        self.banner_until = 0
        self.banner.target = 0
        self.timer.start(16)

    def step_alert(self, now, dt, held):
        self.sync_banners(now)
        ready = self.notifications and self.feed is not None and self.feed.healthy(now)
        if self.card.alert and not self._preview and not ready:
            self.card.clear()
            self.banner.snap(0)
        elif self.card.alert:
            if self.card.underMouse() and self.banner.target and not self._preview:
                self.banner_until += dt
            if now >= self.banner_until and not self.card.pressed:
                self.banner.target = 0.0
        elif not held:
            self.show_charge_reminder(now)
            if ready and not self.card.alert:
                alert = self.feed.take(now)
                if alert:
                    self.present_alert(alert)
        if (self.pending_version and not self.card.alert and not held
                and self.updates.auto.isChecked() and accepts_banners()):
            self.present_alert(Alert(APP, f"Доступна версия {self.pending_version}",
                                     "Нажмите, чтобы перейти к обновлению."),
                               preview=True, update=True)
            self.pending_version = ""
        if self.skin.reduced:
            self.banner.snap(self.banner.target)
        else:
            self.banner.step(dt, 22, .76)
        if not self.banner.moving and self.banner.target == 0 and self.card.alert:
            self.card.clear()
            self._preview = False
            self.update_card = False
        if self.card.alert:
            screen = QApplication.screenAt(self.anchor) or self.screen()
            self.card.follow(self.box().translated(self.pos()), screen.availableGeometry(),
                             self.banner.value, (self.banner_until - now) / self.duration)

    def refresh_autostart(self):
        try:
            self.autostart.setChecked(startup.enabled())
            self.autostart.setEnabled(True)
        except OSError:
            self.autostart.setEnabled(False)

    def set_autostart(self, on):
        try:
            startup.set_enabled(on)
        except OSError:
            message = "Не удалось изменить автозапуск"
            if self._tray:
                self._tray.showMessage(APP, message)
            self.skin.notice = message
            self._notice_until = time.monotonic() + 3
        self.refresh_autostart()

    def select_volume_mode(self, mode):
        if mode not in VOLUME_MODES or mode == self.skin.volume_mode:
            return
        self.skin.volume_mode = mode
        self.volume_menu.choices[mode].setChecked(True)
        self.bridge.volume_hold = ()
        self.bridge.volume_mode = mode
        # Do not let a click or wheel event reuse the old value during discovery.
        self.skin.sound = Sound(key=self.skin.track.key)
        self.skin.volume_preview = None
        self.vol_until = 0
        self.down_at = None
        self.skin.pressed = ""
        self.save()
        self.update()

    def show_volume_menu(self):
        pos = self.mapToGlobal((self.box().topLeft() + MODE_BUTTON.bottomLeft()).toPoint())
        hint = self.volume_menu.sizeHint()
        area = self.screen().availableGeometry()
        x = int(clamp(pos.x(), area.left(), area.right() + 1 - hint.width()))
        y = pos.y() + 6
        if y + hint.height() > area.bottom() + 1:
            y = int(pos.y() - MODE_BUTTON.height() - hint.height() - 6)
        self.volume_menu.popup(QPoint(x, max(y, area.top())))

    def volume_menu_closing(self):
        self.hover.since = time.monotonic()

    def toggle_pin(self):
        self.hover.pinned = not self.hover.pinned
        if self.hover.pinned:
            if not self.isVisible():
                self.reveal()
            self.hover.expanded = True
        self.hover.since = time.monotonic()
        self.update()

    def reset_position(self):
        self.snap_slot = None
        self.anchor = self.default_anchor()
        self.layout_island()
        self.save()
        self.reveal()

    def place(self, index):
        self.snap_slot = index
        self.layout_island()
        self.save()
        self.reveal()

    def set_fold_mode(self, mode):
        if mode not in FOLD_MODES:
            return
        self.fold_mode = mode
        self.fold_actions[mode].setChecked(True)
        self.open_until = 0
        self.hover.fold()
        self.layout_island()
        self.save()

    def set_adaptive(self, on):
        self.adaptive = on
        self.backdrop.reset()
        self.skin.backdrop = self.card.backdrop = None
        self.save()
        self.update()

    def set_transparency(self, percent):
        self.percent.setText(f"{percent}%")
        self.skin.opacity = round(1 - percent / 100, 2)
        self._save_timer.start(180)
        self.update()

    def fill_favorites(self):
        menu = self.saved_menu
        menu.clear()
        if not self.favorites:
            menu.addAction("Здесь пока нет треков").setEnabled(False)
            return
        menu.addAction("Локальные закладки").setEnabled(False)
        for key, title in reversed(self.favorites.items()):
            item = menu.addMenu(title.replace("&", "&&")[:75])
            item.addAction("Скопировать").triggered.connect(
                lambda checked=False, t=title: QApplication.clipboard().setText(t))
            item.addAction("Убрать из списка").triggered.connect(
                lambda checked=False, k=key: self.local_favorite(k))

    def local_favorite(self, key, title=None):
        updated = self.favorites.copy()
        if key in updated:
            updated.pop(key)
            message = "Убрано из списка на ПК"
        elif title:
            updated[key] = title
            message = "Сохранено только на этом ПК"
        else:
            return
        try:
            self.favorites_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.favorites_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.favorites_path)
            self.favorites = updated
        except OSError:
            message = "Не удалось сохранить на ПК"
        self.skin.notice = message
        self._notice_until = time.monotonic() + 2.8
        self.update()

    def like(self, snapshot):
        tr = self.skin.track
        if not tr.title or self.bridge.track.key != tr.key:
            return
        if is_yandex(tr.app_id) or snapshot.service == YANDEX or (snapshot.heart and snapshot.key == tr.key):
            if snapshot.key != tr.key:
                snapshot = Sound(key=tr.key)
            if snapshot.heart == "pending":
                return
            self.skin.notice = "Проверяю в плеере…"
            self._notice_until = time.monotonic() + .55
            self.bridge.adjust("like", None, snapshot)
        else:
            title = " — ".join(v for v in (tr.artist, tr.title) if v)
            self.local_favorite(json.dumps(tr.key, ensure_ascii=False), title)

    def set_reduced(self, value):
        self.skin.reduced = value
        self.save()
        self.update()

    def tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.toggle_window()

    def toggle_window(self):
        if self.isVisible():
            self.hide_to_tray()
        else:
            self.reveal()

    def hide_to_tray(self):
        self.guides.hide()
        if not self._tray:
            self.hover.fold()
            return
        self.hover = Hover()
        self.spring.snap(0)
        self.skin.pressed = self.skin.hot = ""
        self.down_at = None
        self.timer.stop()
        self.backdrop.reset()
        self.open_until = 0
        self.bridge.expanded = False
        self.bridge.visible = False
        self.hide()
        self.reset_alerts()

    def reveal(self, initial=False):
        hidden = not self.isVisible()
        self.bridge.visible = True
        self.bridge.command("refresh")
        self.layout_island()
        self.show()
        if hidden:
            self.reset_alerts()
        if not initial and self.fold_mode != "compact":
            self.hover.expanded = True
            self.hover.blocked = False
            self.open_until = time.monotonic() + 1.5
        self.raise_()
        self._last = time.monotonic()
        self.timer.start(16)
        self.tick()
        self.update()

    def shutdown(self):
        self._quitting = True
        self.guides.hide()
        self.backdrop.close()
        self.updates.shutdown()
        self.card.clear()
        if self.guard:
            self.guard.close()
        self.volume_menu.close()
        if self.feed:
            self.feed.configure(False, True)
        if self._save_timer.isActive():
            self._save_timer.stop()
            self.save()
        self.timer.stop()
        if self._tray:
            self._tray.hide()
        self.bridge.close()

    def closeEvent(self, event):
        if self._quitting:
            event.accept()
        else:
            event.ignore()
            self.hide_to_tray()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide_to_tray()
        elif event.key() == Qt.Key.Key_Space and self.skin.track.toggle:
            if not event.isAutoRepeat():
                self.bridge.command("toggle")
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        self.menu.popup(event.globalPos())

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.skin.pressed = self.hit(event.position())
        if self.skin.pressed in ("", "disabled"):
            self.skin.pressed = ""
            return
        self.down_at = event.globalPosition().toPoint()
        self._press_snapshot = self.skin.sound
        self._press_key = self.skin.track.key
        if self.skin.pressed in ("volume", "mute"):
            self.bridge.volume_hold = self._press_snapshot.token
        self._drag_offset = 0
        if self.skin.pressed == "volume":
            start, end, _ = SLIDERS["volume"]
            x = event.position().x() - self.box().center().x() + W / 2
            # A stray click on the far right must not instantly jump to 100%.
            self._drag_offset = max(0, (x-start)/(end-start) - self.skin.sound.volume - .05)
        self.drag_origin = self.anchor
        self.dragged = False
        if self.skin.pressed in SLIDERS:
            self.slide(event.position())
        self.timer.start(16)
        self.update()

    def mouseMoveEvent(self, event):
        if self.down_at is not None:
            if self.skin.pressed == "body":
                pos = event.globalPosition().toPoint()
                delta = pos - self.down_at
                if delta.manhattanLength() >= 5 or self.dragged:
                    self.dragged = True
                    self.move_widget(pos, event.modifiers())
            elif self.skin.pressed in SLIDERS:
                self.slide(event.position())
        else:
            self.refresh_hover(event.position())

    def move_widget(self, pos, modifiers):
        screen = QApplication.screenAt(pos) or self.screen()
        area = screen.availableGeometry()
        magnetic = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        self.snap_slot = snap.location(area, pos) if magnetic else None
        point = pos if magnetic else self.drag_origin + (pos - self.down_at)
        self.anchor = on_screen(point, area)
        self.layout_island()
        if magnetic:
            self.guides.indicate(area, self.snap_slot, self.box().translated(self.pos()),
                                 self.skin.music_color())
        else:
            self.guides.hide()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.down_at is None:
            return
        key = self.skin.pressed
        if key in SLIDERS:
            self.slide(event.position())
            if key == "seek":
                self.bridge.command(key, self.skin.seek_preview)
                self.seek_until = time.monotonic() + .82
        elif self.dragged:
            self.move_widget(event.globalPosition().toPoint(), event.modifiers())
            self.guides.hide()
            self.save()
        elif key == self.hit(event.position()):
            if key in self.skin.movement and not self.skin.reduced:
                # Even a click shorter than one frame gives a visible impulse.
                pulse = self.skin.movement[key]
                pulse.value = max(.7, pulse.value)
                pulse.velocity = 0
            if key == "body":
                self.open_until = 0
                if self.hover.expanded:
                    self.hover.fold()
                else:
                    self.hover.expanded = True
                    self.hover.blocked = False
            elif key == "mode":
                self.show_volume_menu()
            elif key == "pin":
                self.toggle_pin()
            elif key == "hide":
                self.hide_to_tray()
            elif key == "like" and self._press_key == self.skin.track.key:
                self.like(self._press_snapshot)
            elif key == "mute":
                self.bridge.adjust("mute", None, self._press_snapshot)
            elif key in ("toggle", "next", "prev"):
                self.bridge.command(key)
        self.skin.pressed = ""
        self.bridge.volume_hold = ()
        self.down_at = None
        self.hover.since = time.monotonic()
        self.update()

    def slide(self, pos):
        key = self.skin.pressed
        start, end, _ = SLIDERS[key]
        x = pos.x() - self.box().center().x() + W / 2
        value = clamp((x - start) / (end - start))
        if key == "volume":
            self.set_volume((x - start) / (end - start) - self._drag_offset, self._press_snapshot)
        else:
            self.skin.seek_preview = value

    def set_volume(self, value, snapshot=None):
        snapshot = snapshot or self.skin.sound
        if (not snapshot.available or snapshot.token != self.skin.sound.token or
                snapshot.key != self.bridge.track.key):
            return
        self.skin.volume_preview = clamp(value)
        self.bridge.adjust("volume", self.skin.volume_preview, snapshot)
        self.vol_until = time.monotonic() + .23
        self.update()

    def wheelEvent(self, event):
        if self.hit(event.position()) in ("volume", "mute"):
            value = self.skin.volume_preview
            value = self.skin.sound.volume if value is None else value
            self.set_volume(value + event.angleDelta().y() / 120 * .02)
            event.accept()
        else:
            event.ignore()

    def refresh_hover(self, point):
        key = self.hit(point)
        hint = ""
        if key == "body" and self.spring.value >= .99 and self.skin.batteries:
            hint = self.skin.battery_hint(QPointF(point) - self.box().topLeft())
        if self.toolTip() != hint:
            self.setToolTip(hint)
        if key != self.skin.hot:
            self.skin.hot = key
            if key == "body":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            elif key in ("", "disabled"):
                self.unsetCursor()
            else:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.update()

    def tick(self):
        now = time.monotonic()
        dt, self._last = min(.1, now - self._last), now
        cursor = self.mapFromGlobal(QCursor.pos())
        inside = self.hover_area(cursor)
        held = self.down_at is not None or self.menu.isVisible() or self.volume_menu.isVisible()
        self.hover.sample(inside, held or now < self.open_until or
                          (self.card.isVisible() and self.card.underMouse()), now)
        if self.dragged and self.down_at is not None and self.skin.pressed == "body":
            modifiers = QApplication.queryKeyboardModifiers()
            if bool(modifiers & Qt.KeyboardModifier.ShiftModifier) != self.guides.isVisible():
                self.move_widget(QCursor.pos(), modifiers)
        self.bridge.expanded = self.hover.expanded
        s = self.skin
        readings = getattr(self.bridge, "batteries", ())
        if not held and s.batteries != readings:
            previous = s.height
            self.charge.observe(readings)
            if self.card.alert and self.card.alert.device_icon and self.charge.current is None:
                self.dismiss_alert()
            s.batteries = readings
            if previous != s.height:
                self.layout_island()
            self.update()
        was_moving = self.spring.moving or self.hover.expanded != self.spring.target
        if self.hover.expanded != self.spring.target:
            self.spring.target = float(self.hover.expanded)
            if (self.hover.expanded and self.fold_mode == "edge"
                    and self.snap_slot is not None and self.snap_slot >= 3):
                self.open_until = now + 1.3
            s.expanded_at = now
            if not self.hover.expanded:
                s.appear_at = now
            dt = min(dt, .016)
        if s.reduced:
            self.spring.snap(self.spring.target)
        else:
            self.spring.step(dt, 20 if self.hover.expanded else 22, .76)
        pin_changed = s.pinned != self.hover.pinned
        s.pinned = self.hover.pinned
        self.refresh_hover(cursor)
        old_preview = s.volume_preview, s.seek_preview
        if now > self.vol_until and s.pressed != "volume":
            s.volume_preview = None
        if now > self.seek_until and s.pressed != "seek":
            s.seek_preview = None
        track, sound = self.bridge.track, self.bridge.sound
        if sound.key != track.key or (sound.available and sound.route != self.skin.volume_mode):
            sound = Sound()
        prior = (s.local_like, s.notice)
        if now >= self._notice_until or s.track.key != track.key:
            s.notice = ""
        s.local_like = (not is_yandex(track.app_id) and sound.service != YANDEX and
                        json.dumps(track.key, ensure_ascii=False) in self.favorites)
        if sound.token != s.sound.token or track.key != s.track.key:
            s.volume_preview = None
            self.vol_until = 0
            if s.pressed in ("volume", "mute") or (s.pressed == "like" and track.key != s.track.key):
                self.bridge.volume_hold = ()
                self.down_at = None
                s.pressed = ""
        changed = (s.track != track or s.sound != sound or
                   prior != (s.local_like, s.notice) or
                   old_preview != (s.volume_preview, s.seek_preview))
        if s.track.key != track.key:
            s.seek_preview = None
            if s.pressed == "seek":
                s.pressed = ""
                self.down_at = None
        s.sync(track, sound, now, dt)
        if self.adaptive and not self.spring.moving and not held and not self.card.alert:
            screen = QApplication.screenAt(self.anchor) or self.screen()
            if self.fold_mode != "edge" or self.hover.expanded or self.notifications:
                color = self.backdrop.poll(now, self.box().translated(self.pos()), screen)
                changed |= s.tint_background(color, dt)
        self.card.accent, self.card.backdrop = s.music_color(), s.backdrop
        self.step_alert(now, dt, held)
        busy = self.spring.moving or held or s.fade < 1 or any(
            x.moving for seq in (s.hover, s.movement) for x in seq.values())
        animated = ((track.playing or s.scroll) and not s.reduced
                    and (self.fold_mode == "compact" or self.hover.expanded))
        if busy or was_moving or changed or animated or pin_changed:
            self.update()
        interval = 16 if busy or self.banner.moving else 32 if animated or inside else 55
        if interval != self.timer.interval():
            self.timer.start(interval)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            if self.fold_mode == "compact":
                self.skin.paint(p, self.box(), self.spring.value, time.monotonic())
            else:
                self.skin.paint_folded(p, self.box(), self.spring.value, time.monotonic(), self.fold_mode)
        finally:
            p.end()


def instance_event(name=SERVER):
    """Create one auto-reset event per Windows session. A second launch reveals it."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL,
                                    wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.CreateEventW(None, False, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel.SetEvent(handle)
        kernel.CloseHandle(handle)
        return None
    return handle


def main():
    handle = instance_event()
    if handle is None:
        return 0
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(QIcon(app_icon()))
    window = Island(MediaBridge())
    wake = QTimer(app)
    def check_relaunch():
        if ctypes.windll.kernel32.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 0:
            window.reveal()
    wake.timeout.connect(check_relaunch)
    wake.start(300)
    app.aboutToQuit.connect(window.shutdown)
    if sys.argv[1:2] == ["--finish-update"]:
        # Let the confirmation card finish before showing a low charge at startup.
        window.charge_retry_at = time.monotonic() + 2
    window.reveal(initial=True)
    if len(sys.argv) == 4 and sys.argv[1] == "--finish-update":
        from installer import acknowledge
        def finish():
            acknowledge(sys.argv[2], sys.argv[3],
                        lambda title, body: window.present_alert(Alert(APP, title, body), preview=True),
                        QTimer.singleShot)
        QTimer.singleShot(1300, finish)
    code = app.exec()
    wake.stop()
    ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))
    return code


if __name__ == "__main__":
    sys.exit(main())
