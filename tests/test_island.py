"""Regression tests. No playback or system sound changes."""
import asyncio
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from alerts import Alert, AlertFeed, BANNER_TIME
from island import Island, frames, instance_event, on_screen, read_config
from media import MediaBridge, Sound, Status, Track
from motion import Hover, Spring, marquee_offset
from skin import W, H, CW, CH, BUTTONS
from popup import GAP, PAD, body_lines, placement
from backdrop import strip
from updates import Release
from batteries import Battery
import snap


class MotionTest(unittest.TestCase):
    def test_spring_interrupt_and_settle(self):
        spring = Spring(target=1)
        spring.step(.07)
        self.assertTrue(0 < spring.value < 1)
        spring.target = 0
        for i in range(60):
            spring.step(1 / 60)
        self.assertEqual(spring.value, 0)
        spring.target = 1
        seq = []
        for i in range(60):
            spring.step(1 / 60)
            seq.append(spring.value)
        self.assertTrue(1 < max(seq) < 1.05)
        self.assertFalse(spring.moving)

    def test_hover_cancel_pin_and_drag(self):
        h = Hover()
        h.sample(True, False, 0)
        h.sample(False, False, .05)
        self.assertFalse(h.expanded)
        h.sample(True, False, .1)
        h.sample(True, False, .23)
        self.assertTrue(h.expanded)
        h.sample(False, False, .25)
        h.sample(False, False, .4)
        self.assertTrue(h.expanded)
        h.sample(False, True, 1)
        h.sample(False, True, 3)
        self.assertTrue(h.expanded)
        h.sample(False, False, 3.25)
        self.assertFalse(h.expanded)
        h.pinned = True
        h.sample(False, False, 4)
        self.assertTrue(h.expanded)
        h.fold()
        h.sample(True, False, 5)
        h.sample(True, False, 6)
        self.assertFalse(h.expanded)
        h.sample(False, False, 6.1)
        h.sample(True, False, 7)
        h.sample(True, False, 7.2)
        self.assertTrue(h.expanded)

    def test_bounds_and_anchor(self):
        for area in (QRect(-1920, 0, 1920, 1030), QRect(0, -900, 1080, 900)):
            for corner in (area.bottomLeft(), area.topLeft(), area.topRight(),
                           area.bottomRight(), area.center()):
                anchor = on_screen(corner, area)
                small, wide = frames(anchor, area)
                self.assertTrue(area.contains(wide.toRect()))
                self.assertTrue(wide.contains(small))
                self.assertEqual(small.center().x(), anchor.x())
                self.assertEqual(small.top(), anchor.y())
                self.assertEqual(small, frames(anchor, area)[0])

    def test_marquee(self):
        xs = [marquee_offset(260, i / 60) for i in range(4000)]
        self.assertEqual(min(xs), 0)
        self.assertEqual(max(xs), 260)
        self.assertLess(max(abs(a - b) for a, b in zip(xs, xs[1:])), .501)


class FakeBridge:
    def __init__(self):
        self.track = Track("demo", "Ночное небо", "Искра", b"", True,
                           True, True, True, True, 240, 16, time.monotonic())
        self.sound = Sound(True, .65, False, .1, "player", self.track.key, ("player", 42))
        self.commands = []

    def command(self, *args):
        self.commands.append(args)

    def adjust(self, action, value, snapshot):
        self.commands.append((action,) if value is None else (action, value))

    def close(self):
        pass


class WidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bridge = FakeBridge()
        self.w = Island(self.bridge, Path(self.tmp.name) / "cfg.json", use_tray=False)
        self.w.show()
        self.w.tick()
        self.w.timer.stop()

    def tearDown(self):
        self.w.shutdown()
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def send(self, kind, pos, modifiers=Qt.KeyboardModifier.NoModifier):
        local = self.w.box().topLeft() + QPointF(*pos)
        left = Qt.MouseButton.LeftButton
        none = Qt.MouseButton.NoButton
        ev = QMouseEvent(kind, local, self.w.mapToGlobal(local),
                         none if kind == QEvent.Type.MouseMove else left,
                         none if kind == QEvent.Type.MouseButtonRelease else left,
                         modifiers)
        QApplication.sendEvent(self.w, ev)

    def click(self, point):
        self.send(QEvent.Type.MouseButtonPress, point)
        self.send(QEvent.Type.MouseButtonRelease, point)

    def test_native_hover_cycles_no_drift(self):
        w = self.w
        original = w.box().translated(w.pos())
        inside = original.center().toPoint()
        outside = inside + QPoint(300, 350)
        with patch("island.QCursor") as cursor, patch("island.time.monotonic") as clock:
            now = w._last
            for i in range(10):
                for pt, size in [(inside, (W, H)), (outside, (CW, CH))]:
                    cursor.pos.return_value = pt
                    for frame in range(60):
                        now += .016
                        clock.return_value = now
                        w.tick()
                    self.assertEqual((w.box().width(), w.box().height()), size)
                self.assertEqual(w.box().translated(w.pos()), original)
        self.assertFalse(w.config.exists())

    def test_hit_targets_and_press_cancel(self):
        self.click((CW - 24, CH // 2))
        self.w.spring.snap(1)
        for key in ["prev", "toggle", "next", "mute", "pin"]:
            self.click(BUTTONS[key][:2])
        self.assertTrue(self.w.hover.pinned)
        self.send(QEvent.Type.MouseButtonPress, BUTTONS["toggle"][:2])
        self.send(QEvent.Type.MouseButtonRelease, BUTTONS["next"][:2])
        self.assertEqual(self.bridge.commands, [("toggle",), ("prev",), ("toggle",),
                                               ("next",), ("mute",)])

    def test_slider_capture_clamp_and_seek(self):
        self.w.spring.snap(1)
        before = self.w.anchor
        self.send(QEvent.Type.MouseButtonPress, (125, 193))
        self.assertEqual(self.bridge.volume_hold, self.bridge.sound.token)
        self.send(QEvent.Type.MouseMove, (430, 250))
        self.send(QEvent.Type.MouseButtonRelease, (430, 250))
        self.assertEqual(self.bridge.volume_hold, ())
        self.assertEqual(self.bridge.commands[-1], ("volume", 1.0))
        self.assertEqual(self.w.anchor, before)
        self.click((189, 104))
        self.assertEqual(self.bridge.commands[-1], ("seek", .5))
        self.assertIsNone(self.w.down_at)

    def test_selector_is_available_without_a_slider_and_persists(self):
        self.bridge.sound = Sound()
        self.w.tick()
        self.w.spring.snap(1)
        self.click((78, 193))
        self.assertTrue(self.w.volume_menu.isVisible())
        self.assertEqual(len(self.w.volume_menu.actions()), 3)
        self.w.volume_menu.choices["mixer"].trigger()
        self.w.volume_menu.close()
        self.assertEqual(self.bridge.volume_mode, "mixer")
        self.assertEqual(self.w.skin.volume_mode, "mixer")
        self.assertEqual(read_config(self.w.config)["volume_mode"], "mixer")
        self.assertFalse(self.w.skin.sound.available)
        self.assertFalse(self.bridge.commands)
        reopened = Island(self.bridge, self.w.config, use_tray=False)
        self.assertTrue(reopened.volume_menu.choices["mixer"].isChecked())
        reopened.volume_menu.choices["system"].trigger()
        self.assertEqual(read_config(self.w.config)["volume_mode"], "system")
        self.assertFalse(self.bridge.commands)
        reopened.shutdown()
        reopened.close()

    def test_bad_preference_uses_player(self):
        self.w.config.write_text('{"volume_mode":"auto"}', encoding="utf-8")
        reopened = Island(self.bridge, self.w.config, use_tray=False)
        self.assertTrue(reopened.volume_menu.choices["player"].isChecked())
        self.assertEqual(self.bridge.volume_mode, "player")
        reopened.shutdown()
        reopened.close()

    def test_tray_action_reflects_startup_and_rolls_back_on_error(self):
        self.assertIn(self.w.autostart, self.w.menu.actions())
        self.assertTrue(self.w.autostart.isCheckable())
        with patch("island.startup.enabled", return_value=False) as read, \
                patch("island.startup.set_enabled") as write:
            self.w.refresh_autostart()
            self.assertFalse(self.w.autostart.isChecked())
            read.return_value = True
            self.w.autostart.trigger()
            write.assert_called_once_with(True)
            self.assertTrue(self.w.autostart.isChecked())
            write.side_effect = PermissionError()
            self.w.autostart.trigger()
            self.assertTrue(self.w.autostart.isChecked())
            self.assertIn("автозапуск", self.w.skin.notice)
            write.side_effect = None
            read.return_value = False
            self.w.autostart.trigger()
            write.assert_called_with(False)
            self.assertFalse(self.w.autostart.isChecked())

    def test_drag_persists_compact_center(self):
        self.w.spring.snap(1)
        start = self.w.anchor
        self.send(QEvent.Type.MouseButtonPress, (105, 50))
        self.send(QEvent.Type.MouseMove, (151, 92))
        self.send(QEvent.Type.MouseButtonRelease, (105, 50))
        cfg = read_config(self.w.config)
        self.assertEqual((cfg["cx"], cfg["y"]), (start.x() + 46, start.y() + 42))
        self.assertEqual(self.bridge.commands, [])

    def test_shift_drag_center_and_release(self):
        w = self.w
        w.spring.snap(1)
        area = w.screen().availableGeometry()
        shift = Qt.KeyboardModifier.ShiftModifier
        self.send(QEvent.Type.MouseButtonPress, (105, 50))
        def at_center(kind):
            point = QPointF(w.mapFromGlobal(area.center())) - w.box().topLeft()
            self.send(kind, (point.x(), point.y()), shift)
        at_center(QEvent.Type.MouseMove)
        self.assertTrue(w.guides.isVisible())
        self.assertEqual(w.snap_slot, 4)
        at_center(QEvent.Type.MouseButtonRelease)
        self.assertFalse(w.guides.isVisible())
        self.assertEqual(read_config(w.config)["snap_slot"], 4)
        self.assertEqual(w.box().translated(w.pos()), snap.aligned(area, 4, W, H))
        self.send(QEvent.Type.MouseButtonPress, (105, 50))
        self.send(QEvent.Type.MouseMove, (150, 88))
        self.send(QEvent.Type.MouseButtonRelease, (105, 50))
        self.assertIsNone(w.snap_slot)
        self.assertIsNone(read_config(w.config)["snap_slot"])

    def test_nine_locations_scale_to_current_monitor(self):
        for area in (QRect(-1920, -180, 1920, 1080), QRect(20, 43, 1366, 728)):
            for slot in range(9):
                for width, height in ((W, H+39), (CW, CH), (112, 5)):
                    aligned = snap.aligned(area, slot, width, height)
                    self.assertTrue(area.contains(aligned.toRect()))
                    self.assertEqual(snap.location(area, aligned.center().toPoint()), slot)

    def test_snap_persists_across_size_changes(self):
        w = self.w
        w.location_actions[8].trigger()
        area = w.screen().availableGeometry()
        self.bridge.batteries = (Battery("Logitech G733", 55),)
        w.tick()
        self.assertEqual(w.wide.translated(w.pos()), snap.aligned(area, 8, W, H+39))
        w.set_fold_mode("line")
        self.assertEqual(w.small.translated(w.pos()), snap.aligned(area, 8, 112, 5))
        w.reset_position()
        self.assertIsNone(w.snap_slot)

    def test_charge_bar_preserves_volume_and_controls(self):
        w = self.w
        w.hover.expanded = w.hover.pinned = True
        w.spring.snap(1)
        for charge in (Battery("Bluetooth", 0), Battery("G733", 55, True),
                       Battery("Buds", 100), Battery("Нет данных"), None):
            self.bridge.batteries = (charge,) if charge else ()
            w.tick()
            self.assertEqual(w.box().height(), H + (39 if charge else 0))
            self.assertEqual(w.hit(w.box().topLeft()+QPointF(175, 193)), "volume")
            self.assertTrue(w.grab().toImage().hasAlphaChannel())
            if charge:
                self.assertEqual(w.hit(w.box().topLeft()+QPointF(175, 230)), "body")
        self.assertFalse(self.bridge.commands)

    @patch("island.accepts_banners", return_value=True)
    def test_low_battery_card_without_windows_notifications(self, allowed):
        w = self.w
        w.skin.reduced = True
        self.assertFalse(w.notifications)
        self.bridge.batteries = (Battery("Logitech G733", 21),)
        w.tick()
        self.assertIsNone(w.card.alert)
        self.bridge.batteries = (Battery("Logitech G733", 20),)
        w.tick()
        self.assertTrue(w.card.isVisible())
        self.assertEqual(w.card.alert.app, "Logitech G733")
        self.assertEqual(w.card.alert.title, "Пора зарядить наушники")
        self.assertIn("20%", w.card.alert.body)
        self.assertEqual(w.card.y() + PAD, w.y() + w.box().bottom() + GAP)
        self.assertTrue(w.card.grab().toImage().hasAlphaChannel())
        QTest.mouseClick(w.card, Qt.MouseButton.LeftButton)
        w.tick()
        self.bridge.batteries = (Battery("Logitech G733", 19),)
        w.tick()
        self.assertIsNone(w.card.alert)
        self.assertFalse(self.bridge.commands)
        self.assertFalse(w.updates.isVisible())

    @patch("island.accepts_banners", return_value=True)
    def test_charge_waits_for_current_card_and_skips_stale_reading(self, allowed):
        w = self.w
        w.skin.reduced = True
        w.sample_alert()
        original = w.card.alert
        self.bridge.batteries = (Battery("Buds", 18),)
        w.tick()
        self.assertIs(w.card.alert, original)
        self.bridge.batteries = (Battery("Buds", 18, True),)
        w.dismiss_alert()
        w.tick()
        w.tick()
        self.assertIsNone(w.card.alert)
        self.bridge.batteries = (Battery("Buds", 18),)
        w.tick()
        self.assertIn("18%", w.card.alert.body)
        self.bridge.batteries = (Battery("Buds", 18, True),)
        w.tick()
        self.assertIsNone(w.card.alert)

    @patch("island.accepts_banners", return_value=False)
    def test_charge_reminder_waits_for_quiet_mode_and_respects_privacy(self, allowed):
        w = self.w
        w.skin.reduced = True
        w.hide_alert_text(True)
        self.bridge.batteries = (Battery("Private device", 15),)
        w.tick()
        self.assertIsNone(w.card.alert)
        allowed.return_value = True
        w.step_alert(w.charge_retry_at + 1, .05, True)
        self.assertIsNone(w.card.alert)
        w.step_alert(w.charge_retry_at + 1, .05, False)
        self.assertEqual(w.card.alert.app, "Наушники")
        self.assertIn("15%", w.card.alert.body)
        w.step_alert(w.banner_until + 1, .05, False)
        self.assertIsNone(w.card.alert)

    @patch("island.accepts_banners", return_value=True)
    def test_charge_toggle_is_independent_and_saved(self, allowed):
        w = self.w
        w.skin.reduced = True
        self.assertTrue(w.charge_toggle.isChecked())
        w.charge_toggle.trigger()
        self.assertFalse(read_config(w.config)["charge_reminder"])
        self.bridge.batteries = (Battery("Buds", 15),)
        w.tick()
        self.assertIsNone(w.card.alert)
        w.charge_toggle.trigger()
        w.tick()
        self.assertTrue(w.card.alert.device_icon)
        self.assertFalse(w.notifications)
        w.charge_toggle.trigger()
        w.tick()
        self.assertIsNone(w.card.alert)

    @patch("island.accepts_banners", return_value=True)
    def test_device_icons_and_sequential_low_charge_alerts(self, allowed):
        w = self.w
        w.skin.reduced = w.hover.expanded = w.hover.pinned = True
        self.bridge.batteries = (Battery("G733", 20), Battery("Mic", 19, False, "microphone"),
                                 Battery("Mouse", 18, False, "mouse"),
                                 Battery("Keys", 17, False, "keyboard"))
        w.tick()
        tiles = list(w.skin.battery_tiles())
        self.assertEqual(len(tiles), 4)
        self.assertTrue(w.grab().toImage().hasAlphaChannel())
        for rect, group in tiles:
            self.assertIn(group[0].name, w.skin.battery_hint(rect.center()))
            self.assertTrue(w.box().contains(rect.translated(w.box().topLeft())))
        for kind, word in (("keyboard", "клавиатуру"), ("mouse", "мышь"),
                           ("microphone", "микрофон"), ("headphones", "наушники")):
            self.assertEqual(w.card.alert.device_icon, kind)
            self.assertIn(word, w.card.alert.title)
            self.assertTrue(w.card.grab().toImage().hasAlphaChannel())
            w.dismiss_alert()
            w.tick()
            w.tick()
        self.assertIsNone(w.card.alert)
        self.assertFalse(self.bridge.commands)

    def test_installed_update_click_requires_ready_helper(self):
        panel = self.w.updates
        panel.release = Release("1.7.0", 10, "a" * 64)
        with patch("installer.installed",return_value=True), patch("update_ui.Transfer.start") as worker:
            panel.offer()
            self.assertEqual(panel.action.text(),"Обновить")
            panel.act()
            self.assertTrue(worker.call_args.kwargs["install"])
            panel.job.result = "prepared", object()
            with patch("installer.commit",return_value=True), patch("island.QApplication") as app:
                panel.poll()
                app.instance.return_value.exit.assert_called_once_with(0)

    def test_transparency_live_and_persisted(self):
        self.w.spring.snap(1)
        for percent in (0, 37, 85, 100):
            self.w.transparency.setValue(percent)
            self.assertEqual(self.w.percent.text(), f"{percent}%")
            self.assertAlmostEqual(self.w.skin.opacity, 1-percent/100)
            im = self.w.grab().toImage()
            color = im.pixelColor(50, 140)
            self.assertLessEqual(abs(color.alpha()/255 - (1-percent/100)), .04)
        self.w.transparency.setValue(42)
        self.w.save()
        reopened = Island(self.bridge, self.w.config, use_tray=False)
        self.assertEqual(reopened.transparency.value(), 42)
        reopened.shutdown()
        reopened.close()

    def test_wrong_target_cancels_drag(self):
        self.w.spring.snap(1)
        self.send(QEvent.Type.MouseButtonPress, (210, 193))
        count = len(self.bridge.commands)
        self.bridge.sound = replace(self.bridge.sound, token=("mixer", 17), route="mixer")
        self.w.tick()
        self.assertEqual(self.bridge.volume_hold, ())
        self.send(QEvent.Type.MouseMove, (310, 193))
        self.send(QEvent.Type.MouseButtonRelease, (310, 193))
        self.assertEqual(len(self.bridge.commands), count)
        self.assertIsNone(self.w.skin.volume_preview)

    def test_accidental_click_limit_and_unavailable(self):
        self.w.spring.snap(1)
        self.click((310, 193))
        self.assertAlmostEqual(self.bridge.commands[-1][1], .70)
        self.bridge.sound = Sound()
        self.w.tick()
        self.bridge.commands.clear()
        self.click((215, 193))
        self.click(BUTTONS["mute"][:2])
        self.assertEqual(self.bridge.commands, [])

    def test_native_like_and_distinct_local_flow(self):
        self.w.spring.snap(1)
        self.bridge.sound = replace(self.bridge.sound, heart="add", service="Яндекс Музыка")
        self.w.tick()
        self.click(BUTTONS["like"][:2])
        self.assertEqual(self.bridge.commands, [("like",)])
        self.assertFalse(self.w.favorites_path.exists())
        self.bridge.sound = Sound()
        self.w.tick()
        self.click(BUTTONS["like"][:2])
        self.assertEqual(len(read_config(self.w.favorites_path)), 1)
        self.assertIn("только на этом ПК", self.w.skin.notice)
        self.click(BUTTONS["like"][:2])
        self.assertFalse(read_config(self.w.favorites_path))

    def test_yandex_click_before_discovery_never_creates_a_local_favorite(self):
        self.w.spring.snap(1)
        self.bridge.track = replace(self.bridge.track, app_id="ru.yandex.desktop-music")
        self.bridge.sound = Sound()
        self.w.tick()
        self.w.spring.snap(1)
        self.send(QEvent.Type.MouseButtonPress, BUTTONS["like"][:2])
        self.bridge.sound = Sound(key=self.bridge.track.key, token=("mixer", 1))
        self.w.tick()
        self.w.spring.snap(1)
        self.send(QEvent.Type.MouseButtonRelease, BUTTONS["like"][:2])
        self.assertEqual(self.bridge.commands, [("like",)])
        self.assertFalse(self.w.favorites_path.exists())

    def test_fold_styles_and_transparent_edge(self):
        w = self.w
        original = w.box().translated(w.pos())
        w.fold_actions["line"].trigger()
        self.assertEqual(w.box().height(), 5)
        self.assertEqual(w.hit(w.box().center()), "body")
        self.assertGreater(w.grab().toImage().pixelColor(w.box().center().toPoint()).alpha(), 180)
        for mode in ("edge", "line"):
            w.set_fold_mode(mode)
            for f in (0, .1, .6, .99, 1, 1.02):
                w.spring.snap(f)
                self.assertTrue(w.grab().toImage().hasAlphaChannel())
            w.spring.snap(1)
            self.click(BUTTONS["next"][:2])
            self.assertEqual(self.bridge.commands.pop(), ("next",))
        w.set_fold_mode("edge")
        w.spring.snap(0)
        at = w.mapFromGlobal(QPoint(w.anchor.x(), w.edge_y))
        self.assertEqual(w.hit(at), "")
        self.assertTrue(w.hover_area(at))
        self.assertFalse(w.hover_area(at + QPoint(0, 1)))
        self.assertFalse(w.hover_area(at + QPoint(300, 0)))
        self.assertEqual(w.grab().toImage().pixelColor(w.box().center().toPoint()).alpha(), 0)
        self.assertEqual(read_config(w.config)["fold_mode"], "edge")
        w.set_fold_mode("compact")
        self.assertEqual(w.box().translated(w.pos()), original)

    def test_edge_activation_open_and_return(self):
        w = self.w
        w.set_fold_mode("edge")
        at = QPoint(w.anchor.x(), w.edge_y)
        with patch("island.QCursor") as cursor, patch("island.time.monotonic") as clock:
            now = w._last
            for off, opened in ((1, False), (0, True), (3, True), (50, True), (350, False)):
                cursor.pos.return_value = at + QPoint(0, off)
                for _ in range(60):
                    now += .016
                    clock.return_value = now
                    w.tick()
                self.assertEqual(w.hover.expanded, opened)
                self.assertEqual(w.spring.value, float(opened))
        self.assertFalse(self.bridge.commands)

    def test_notification_and_background_match_track(self):
        w = self.w
        w.adaptive_action.trigger()
        with patch.object(w.backdrop, "poll", return_value=QColor("#5577aa")) as poll:
            w.tick()
            self.assertEqual(w.skin.backdrop, QColor("#5577aa"))
            w.skin.accent = QColor("#88ffcc")
            w.skin.fade = 1
            w.sample_alert()
            w.tick()
            self.assertEqual(w.card.accent, w.skin.accent)
            self.assertEqual(w.card.backdrop, w.skin.backdrop)
            w.skin.accent = QColor("#ff89aa")
            w.tick()
            self.assertEqual(w.card.accent, w.skin.accent)
            self.assertNotIn("5577aa", w.config.read_text())
            w.adaptive_action.trigger()
            poll.reset_mock()
            w.tick()
            poll.assert_not_called()
            self.assertIsNone(w.card.backdrop)

    def test_sampling_excludes_overlay_and_handles_negative_dpi_origin(self):
        area = QRect(-1920, -180, 1920, 1080)
        a, b = frames(on_screen(area.topLeft(), area), area)
        for box in (a, b):
            x, y, width = strip(box, area, 1.5)
            self.assertGreaterEqual(x, area.left())
            self.assertLessEqual(width, 320)
            self.assertGreater(y, area.top() + box.height() * 1.5)

    def test_check_menu_daily_notice_download_and_preferences(self):
        w, panel = self.w, self.w.updates
        self.assertIn(w.check_action, w.menu.actions())
        with patch("update_ui.Transfer.start") as worker:
            w.check_action.trigger()
            self.assertTrue(panel.isVisible())
            self.assertEqual(panel.mode, "checking")
            worker.assert_called_once()
            panel.job.result = "checked", None
            panel.poll()
            self.assertEqual(panel.mode, "current")
            self.assertTrue(read_config(w.config)["last_update_check"])
            panel.act()
            panel.last = 0
            panel.due()
            self.assertTrue(panel.background)
            panel.job.result = "checked", Release("1.8.0", 10, "a" * 64)
            panel.poll()
            with patch("island.accepts_banners", return_value=True):
                w.tick()
            self.assertTrue(w.update_card)
            self.assertIn("1.8.0", w.card.alert.title)
            w.card.activated.emit()
            self.assertTrue(panel.isVisible())
            self.assertEqual(panel.mode, "offer")
            self.assertEqual(worker.call_count, 2)
            panel.act()
            self.assertEqual(worker.call_count, 3)
            self.assertEqual(panel.mode, "loading")
            panel.job.result = "saved", Path(self.tmp.name) / "update.zip"
            panel.poll()
            self.assertEqual(panel.mode, "saved")
            panel.auto.setChecked(False)
            self.assertFalse(read_config(w.config)["check_updates"])
            panel.last = 0
            panel.hide()
            panel.due()
            self.assertEqual(worker.call_count, 3)

    def test_explicit_exit_does_not_invoke_hide_to_tray(self):
        with patch("island.QApplication") as app:
            self.w.menu.actions()[-1].trigger()
            app.instance.return_value.exit.assert_called_once_with(0)

    def test_banner_times_out_and_never_acts_as_transport(self):
        w = self.w
        original = w.box()
        w.present_alert(Alert("Сообщения", "Заголовок", "Текст"), preview=True)
        end = w.banner_until
        for i in range(50):
            w.step_alert(end-BANNER_TIME+i*.016, .016, False)
        self.assertEqual(w.box(), original)
        self.assertTrue(w.card.isVisible() and w.card.isWindow())
        self.assertTrue(w.card.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertEqual(w.card.y() + PAD, w.y() + original.bottom() + GAP)
        self.assertEqual(w.hit(w.box().center()), "body")
        self.assertTrue(w.card.grab().toImage().hasAlphaChannel())
        QTest.mouseClick(w.card, Qt.MouseButton.LeftButton)
        self.assertEqual(w.banner.target, 0)
        self.assertFalse(self.bridge.commands)
        self.click((215, 23))
        self.assertEqual(self.bridge.commands, [("toggle",)])
        for i in range(50):
            w.step_alert(end+i*.016, .016, False)
        self.assertIsNone(w.card.alert)
        self.assertFalse(w.card.isVisible())
        self.assertEqual(original, w.box())

    def test_notification_preserves_pinned_controls_and_clock(self):
        w = self.w
        w.hover.pinned = w.hover.expanded = True
        w.spring.snap(1)
        w.skin.reduced = True
        w.present_alert(Alert("Приложение", "Очень длинная строка " * 22, "Б" * 800), True)
        w.step_alert(w.banner_until - 1, .016, False)
        self.click(BUTTONS["next"][:2])
        self.assertEqual(self.bridge.commands, [("next",)])
        self.assertEqual(w.hit(w.box().topLeft() + QPointF(339, 66)), "like")
        self.assertEqual(w.card.y() + PAD, w.y() + w.box().bottom() + GAP)
        w.step_alert(w.banner_until + .1, .016, False)
        self.assertIsNone(w.card.alert)
        self.assertTrue(w.hover.pinned)

    def test_card_edges_and_long_text(self):
        area = QRect(-1920, -180, 1920, 1080)
        self.assertEqual(len(body_lines("Очень длинный текст " * 120)), 2)
        self.assertEqual(len(body_lines("Текст")), 1)
        self.assertFalse(body_lines(""))
        for point in (area.bottomLeft(), area.bottomRight(), area.topLeft(), area.topRight()):
            for player in frames(on_screen(point, area), area):
                card = QRect(placement(player, area, 126), QSize(W, 126))
                self.assertTrue(area.contains(card))
                self.assertFalse(card.intersects(player.toRect()))

    def test_hidden_or_disconnected_widget_releases_banners(self):
        w = self.w
        w.feed = AlertFeed()
        with patch("island.BannerGuard") as factory:
            w.guard = factory()
            w.notifications = True
            w.feed.status = "ready"
            w.feed._last_poll = time.monotonic()
            w.redirect_toggle.trigger()
            self.assertTrue(read_config(w.config)["redirect_banners"])
            self.assertTrue(w.guard.sync.call_args.args[0])
            w.present_alert(Alert("Тест"))
            w.feed.status = "denied"
            w.tick()
            self.assertFalse(w.guard.sync.call_args.args[0])
            self.assertFalse(w.card.isVisible())
            w.feed.status = "ready"
            w.sync_banners(w.feed._last_poll + 10)
            self.assertFalse(w.guard.sync.call_args.args[0])
            w.hide()
            w.reset_alerts()
            self.assertFalse(w.guard.sync.call_args.args[0])

    def test_notification_privacy_and_settings_never_save_text(self):
        w = self.w
        w.feed = AlertFeed()
        with patch("island.request_access", return_value=None):
            w.alert_toggle.trigger()
        self.assertTrue(w.notifications)
        w.present_alert(Alert("Чат", "Не записывать"), True)
        w.hide_text.trigger()
        self.assertIsNone(w.card.alert)
        w.sample_alert()
        self.assertFalse(w.card.alert.title or w.card.alert.body)
        self.assertNotIn("Не записывать", w.config.read_text(encoding="utf-8"))
        self.assertTrue(read_config(w.config)["private_notifications"])
        w.alert_toggle.trigger()
        self.assertFalse(w.notifications)
        self.assertEqual(w.feed.status, "off")
        self.assertIsNone(w.card.alert)

    def test_empty_and_long_track_paint(self):
        for track in [Track(), Track("other", "Длинное название " * 20,
                                     "Исполнитель", b"broken")]:
            self.bridge.track = track
            self.w.tick()
            for f in (0, .25, .6, 1, 1.02):
                self.w.spring.snap(f)
                im = self.w.grab().toImage()
                self.assertTrue(im.hasAlphaChannel())
                self.assertEqual(im.pixelColor(0, 0).alpha(), 0)
                c = self.w.box().center().toPoint()
                self.assertGreater(im.pixelColor(c).alpha(), 150)


class BridgeTest(unittest.TestCase):
    def test_windows_single_instance(self):
        name = "Local\\island-test-" + str(os.getpid())
        handle = instance_event(name)
        try:
            self.assertTrue(handle)
            self.assertIsNone(instance_event(name))
            self.assertEqual(ctypes.windll.kernel32.WaitForSingleObject(
                wintypes.HANDLE(handle), 0), 0)
        finally:
            ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))

    def test_numeric_status_timeline_and_transport(self):
        bridge = object.__new__(MediaBridge)
        bridge.track, bridge._timeline_key = Track(), None
        props = SimpleNamespace(title="Море", artist="Группа", thumbnail=None)
        controls = SimpleNamespace(is_play_pause_toggle_enabled=True,
                                   is_previous_enabled=True, is_next_enabled=True,
                                   is_playback_position_enabled=True)
        info = SimpleNamespace(playback_status=Status.PLAYING, controls=controls, playback_rate=1)
        timeline = SimpleNamespace(start_time=timedelta(seconds=10), end_time=timedelta(seconds=210),
                                   position=timedelta(seconds=50),
                                   last_updated_time=datetime.now(timezone.utc))
        session = SimpleNamespace(source_app_user_model_id="test-player",
                                  try_get_media_properties_async=AsyncMock(return_value=props),
                                  get_playback_info=lambda: info,
                                  get_timeline_properties=lambda: timeline,
                                  try_toggle_play_pause_async=AsyncMock(),
                                  try_change_playback_position_async=AsyncMock())
        bridge._manager = SimpleNamespace(get_current_session=lambda: session)
        bridge.track = asyncio.run(bridge._snapshot(session))
        self.assertTrue(bridge.track.playing)
        self.assertAlmostEqual(bridge.track.elapsed(bridge.track.stamp + 2), 42, delta=.3)
        asyncio.run(bridge._transport("seek", .25, bridge.track))
        session.try_change_playback_position_async.assert_awaited_once_with(600_000_000)
        asyncio.run(bridge._transport("toggle", None, bridge.track))
        session.try_toggle_play_pause_async.assert_awaited_once()
        info.playback_status = Status.PAUSED
        paused = asyncio.run(bridge._snapshot(session))
        self.assertFalse(paused.playing)
        self.assertEqual(paused.elapsed(paused.stamp + 30), 40)


if __name__ == "__main__":
    unittest.main()
