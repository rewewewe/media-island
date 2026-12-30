"""All writes go to fakes, never to an audio device or a user's account."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from controls import Mixer, PLAYER_RETRY, session_for
from media import MediaBridge, Track, app_name
from player_ui import YANDEX, like_state
from player_ui import (Panel, PlayerUI, UIA, is_track, like_kind, players_for,
                       slider_bounds, volume_name)


def session(name, state=1):
    return NS(Process=NS(name=lambda: name), State=state, ProcessId=50,
              InstanceIdentifier="mix:"+name, SimpleAudioVolume=Mock())


class PlayerTest(unittest.TestCase):
    def test_sessions_exclude_chat_browser_and_ambiguous_audio(self):
        discord = session("Discord.exe")
        chrome = session("chrome.exe")
        spotify = session("Spotify.exe")
        ya = session("Яндекс Музыка.exe")
        sessions = [discord, chrome, spotify, ya]
        self.assertIs(session_for("Spotify.exe", sessions), spotify)
        for app in ("ru.yandex.music", "Яндекс Музыка.exe", "YandexMusic.exe",
                    "Yandex Music.exe", "ru.yandex.desktop-music"):
            self.assertIs(session_for(app, sessions), ya)
        for app in ("", "Discord.exe", "Chrome", "Yandex", "fakeSpotify.exe", "unknown"):
            self.assertIsNone(session_for(app, sessions))
        self.assertIsNone(session_for("Spotify", sessions+[session("spotify.exe")]))
        self.assertNotIn("browser.exe", players_for("Яндекс Музыка.exe"))

    def test_mixer_targets_one_session_only(self):
        chat, music = session("Discord.exe"), session("Spotify.exe")
        target = Mixer(session_for("Spotify.exe", [chat, music]))
        target.adjust(.35)
        target.toggle_mute()
        music.SimpleAudioVolume.SetMasterVolume.assert_called_once_with(.35, None)
        music.SimpleAudioVolume.SetMute.assert_called_once()
        self.assertFalse(chat.SimpleAudioVolume.mock_calls)

    def test_correct_transport_and_track(self):
        self.assertTrue(volume_name("Управление громкостью"))
        self.assertFalse(volume_name("Управление таймкодом"))
        self.assertTrue(volume_name("Изменение громкости"))
        self.assertFalse(volume_name("Изменение позиции трека"))
        self.assertTrue(is_track({"лето", "лев", "миша"}, "Лето", "Лев, Миша"))
        self.assertFalse(is_track({"лето", "лев"}, "Лето", "Миша"))
        self.assertFalse(is_track({"лето", "лев"}, "Зима", "Лев"))

    def test_yandex_panel_real_labels_checked_like_mute_and_volume(self):
        slider = NS(CurrentName="Управление громкостью", CurrentIsEnabled=True)
        seek = NS(CurrentName="Управление таймкодом")
        rng = NS(CurrentIsReadOnly=False, CurrentMinimum=0., CurrentMaximum=1.,
                 CurrentValue=.52, SetValue=Mock())
        like = NS(CurrentName="Нравится", CurrentIsEnabled=True)
        dislike = NS(CurrentName="Не нравится", CurrentIsEnabled=True)
        mute = NS(CurrentName="Выключить звук", CurrentIsEnabled=True)
        objects = [like, dislike, mute, NS(CurrentName="Следующая песня"),
                   NS(CurrentName="Предыдущая песня")]
        flags = NS(CurrentToggleState=0)
        like_action, mute_action = Mock(), Mock()
        def controls(el, kind):
            if el is slider and kind=="RangeValue": return rng
            if el is like: return flags if kind=="Toggle" else like_action
            if el is mute: return mute_action
        player = object.__new__(PlayerUI)
        group = NS(CurrentControlType=UIA.UIA_GroupControlTypeId)
        player.walker = NS(GetParentElement=lambda x:group)
        player.client = NS(CompareElements=lambda a,b:False)
        player.elements = lambda root, name, *other, **kwargs: {
            "Slider":[seek, slider], "Button":objects,
            "Text":[NS(CurrentName="Море"), NS(CurrentName="Зима")]}[name]
        track = Track("Яндекс Музыка.exe", "Море", "Зима")
        panel = player.panel(object(), 25, "Яндекс Музыка", track)
        with patch("player_ui.pattern", side_effect=controls):
            self.assertIs(panel.heart, like)
            self.assertEqual(panel.read(), (.52,False,True))
            panel.adjust(.21)
            rng.SetValue.assert_called_once_with(.21)
            panel.toggle_mute()
            mute_action.Invoke.assert_called_once()
            self.assertTrue(panel.add())
            flags.CurrentToggleState = 1
            self.assertFalse(panel.add())
            like_action.Invoke.assert_called_once()
            self.assertEqual(panel.state(),"saved")
            self.assertEqual(like_kind("Яндекс Музыка", "Не нравится"),"")

    def test_spotify_range_and_playlist_picker(self):
        rng = NS(CurrentIsReadOnly=False,CurrentMinimum=0,CurrentMaximum=100,
                 CurrentValue=43,SetValue=Mock())
        slider = NS(CurrentName="Изменение громкости", CurrentIsEnabled=True)
        panel = Panel("Spotify", 1, slider, None, None)
        with patch("player_ui.pattern", return_value=rng):
            self.assertEqual(panel.read(), (.43,False,False))
            panel.adjust(.18)
            rng.SetValue.assert_called_once_with(18)
            rng.CurrentIsReadOnly=True
            with self.assertRaises(ValueError):
                slider_bounds(rng)
        self.assertEqual(like_kind("Spotify", "Добавить в плейлист «Любимые треки»"), "add")
        self.assertEqual(like_kind("Spotify", "Добавить в плейлист"), "chooser")
        self.assertEqual(like_kind("Spotify", "Remove from Liked Songs"), "saved")


class YandexTest(unittest.TestCase):
    def test_store_session_and_desktop_are_separate(self):
        store = "A025C540.Yandex.Music_vfvw9svesycw6!App"
        self.assertEqual(players_for(store), {"y.music.exe"})
        self.assertEqual(app_name(store), YANDEX)
        uwp, desktop = session("Y.Music.exe"), session("Яндекс Музыка.exe")
        self.assertIs(session_for(store, [uwp, desktop]), uwp)
        self.assertIs(session_for("ru.yandex.desktop-music", [uwp, desktop]), desktop)
        self.assertFalse(players_for("ApplicationFrameHost.exe"))
        self.assertFalse(players_for("malware.y.music.exe"))

    def test_state_from_toggle_tooltip_aria_and_ids(self):
        button = NS(CurrentName="", CurrentAutomationId="LikeButton", CurrentIsEnabled=True,
                    CurrentHelpText="Добавить трек в «Мою музыку»", GetCurrentPropertyValue=Mock())
        with patch("player_ui.pattern", return_value=None):
            self.assertEqual(like_state(YANDEX, button), "add")
            button.CurrentName = "Нравится"
            button.CurrentHelpText = "Убрать лайк (L)"
            self.assertEqual(like_state(YANDEX, button), "saved")
            button.CurrentHelpText = ""
            for props, expected in [("pressed=false", "add"), ("pressed=true", "saved"),
                                    ("atomic=true;checked=true;", "saved"),
                                    ("pressed=mixed", ""), ("", "")]:
                button.GetCurrentPropertyValue.return_value = props
                self.assertEqual(like_state(YANDEX, button), expected)
            button.CurrentName = "Не нравится"
            button.GetCurrentPropertyValue.return_value = "checked=false"
            self.assertEqual(like_state(YANDEX, button), "")
            button.CurrentName = "Поставить лайк"
            button.CurrentAutomationId = "DislikeButton"
            self.assertEqual(like_state(YANDEX, button), "")

    def test_hidden_volume_finds_only_matching_transport_heart(self):
        player = object.__new__(PlayerUI)
        group = NS(CurrentControlType=UIA.UIA_GroupControlTypeId)
        root = NS(CurrentControlType=UIA.UIA_WindowControlTypeId)
        player.walker = NS(GetParentElement=lambda x: root if x is group else group)
        player.client = NS(CompareElements=lambda a, b: a is b)
        track = Track("Y.Music.exe", "Зима", "Группа")
        next_btn = NS(CurrentName="Включить следующий трек")
        prev = NS(CurrentName="", CurrentAutomationId="PreviousButton")
        heart = NS(CurrentName="Поставить лайк", CurrentIsEnabled=True)
        other = NS(CurrentName="Поставить лайк")
        controls = [prev, next_btn, heart, NS(CurrentName="Не нравится")]
        player._next_button = lambda x: next_btn
        player.elements = lambda x, kind, *args, **kw: {
            "Slider": [], "Button": controls if x is group else controls + [other],
            "Text": [NS(CurrentName="Исполнитель: Группа"), NS(CurrentName="Зима")]}[kind]
        panel = player.panel(root, 77, YANDEX, track)
        self.assertIs(panel.heart, heart)
        self.assertIsNone(panel.slider)
        self.assertIsNone(player.panel(root, 77, YANDEX, replace(track, title="Лето")))
        self.assertIsNone(player.panel(root, 77, YANDEX, replace(track, artist="Другие")))
        controls.append(other)
        self.assertIsNone(player.panel(root, 77, YANDEX, track).heart)
        controls.pop()
        group.CurrentControlType = UIA.UIA_ListItemControlTypeId
        self.assertIsNone(player.panel(root, 77, YANDEX, track))

    def test_legacy_only_and_already_liked(self):
        heart = NS(CurrentName="Добавить в коллекцию", CurrentIsEnabled=True)
        legacy = NS(CurrentState=0, CurrentDefaultAction="Нажать", DoDefaultAction=Mock())
        panel = Panel(YANDEX, 20, None, None, heart)
        with patch("player_ui.pattern", side_effect=lambda e, k: legacy if k == "LegacyIAccessible" else None):
            self.assertTrue(panel.add())
            legacy.CurrentState = 16
            self.assertFalse(panel.add())
            legacy.DoDefaultAction.assert_called_once()


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        # Use the actual bridge and manually step its worker with fake backends.
        with patch("threading.Thread.start"):
            self.bridge = MediaBridge()
        self.ctrl = self.bridge.controls
        self.clock = self.enterContext(patch("controls.time.monotonic", return_value=100.))
        self.outputs = self.enterContext(patch("controls.AudioUtilities.GetSpeakers"))
        self.endpoint = Mock()
        self.endpoint.GetMasterVolumeLevelScalar.return_value = .18
        self.endpoint.GetMute.return_value = False
        self.outputs.return_value = NS(id="speakers", EndpointVolume=self.endpoint)
        self.sessions = self.enterContext(patch("controls.AudioUtilities.GetAllSessions"))
        self.ctrl.ui = Mock()
        self.panel = Mock(service="Spotify", hwnd=42)
        self.panel.read.return_value = (.31, False, True)
        self.panel.state.return_value = "add"
        self.ctrl.ui.find.return_value = self.panel
        self.select("Spotify.exe")
        self.bridge.expanded = True

    def select(self, exe):
        self.bridge.track = Track(exe, "Север", "Группа")
        self.bridge.current_source = exe
        music = session(exe)
        self.sessions.return_value = [music, session("Discord.exe")]
        self.level = music.SimpleAudioVolume
        self.level.GetMasterVolume.return_value = .84
        self.level.GetMute.return_value = False

    def step(self, elapsed=0, **actions):
        self.clock.return_value += elapsed
        self.ctrl._step({key: (self.clock(), value, snapshot)
                         for key, (value, snapshot) in actions.items()})
        return self.bridge.sound

    def test_worker_stale_write_and_failed_slider_no_replay(self):
        s = self.step()
        self.assertEqual(s.route, "player")
        self.step(volume=(.6, replace(s, key=("other",))))
        self.panel.adjust.assert_not_called()
        self.panel.adjust.side_effect = ValueError()
        fallback = self.step(volume=(.2, s))
        self.panel.adjust.assert_called_once_with(.2)
        self.level.SetMasterVolume.assert_not_called()
        self.assertFalse(fallback.available)
        self.bridge.current_source = "Discord.exe"
        self.assertFalse(self.step(mute=(None, fallback)).available)
        self.level.SetMute.assert_not_called()

    def test_spotify_failed_write_recovers_same_song_and_window(self):
        original = self.step()
        self.panel.adjust.side_effect = ValueError()
        self.assertFalse(self.step(volume=(.2, original)).available)
        self.panel.adjust.side_effect = None
        self.panel.read.return_value = (.22, False, True)
        self.assertFalse(self.step(.1).available)
        self.ctrl.ui.find.assert_called_once()
        recovered = self.step(PLAYER_RETRY)
        self.assertEqual((recovered.route, recovered.volume), ("player", .22))
        self.assertNotEqual(recovered.token, original.token)
        self.step(volume=(.7, original))
        self.panel.adjust.assert_called_once_with(.2)
        self.level.SetMasterVolume.assert_not_called()
        self.step(volume=(.19, recovered))
        self.panel.adjust.assert_called_with(.19)

    def test_yandex_unacknowledged_write_recovers_on_quick_reopen(self):
        self.select("Яндекс Музыка.exe")
        self.panel.service = "Яндекс Музыка"
        self.step(volume=(.2, self.step()))
        fallback = self.step(.45)
        self.assertFalse(fallback.available)
        self.assertEqual(self.bridge.volume_mode, "player")
        self.ctrl.send("volume", .7, fallback)
        # Complete a close/open cycle between worker ticks.
        self.bridge.expanded = False
        self.bridge.expanded = True
        self.assertFalse(self.bridge.sound.available)
        self.assertFalse(self.ctrl._pending)
        self.assertTrue(self.ctrl._wake.is_set())
        self.panel.read.return_value = (.27, False, True)
        recovered = self.step(.01)
        self.assertEqual((recovered.route, recovered.volume), ("player", .27))
        self.panel.adjust.assert_called_once_with(.2)
        self.level.SetMasterVolume.assert_not_called()

    def test_read_failure_compact_meter_only_then_reopen(self):
        self.panel.read.side_effect = ValueError()
        self.assertFalse(self.step().available)
        self.panel.read.side_effect = None
        self.assertEqual(self.step(PLAYER_RETRY).route, "player")
        self.bridge.expanded = False
        self.assertFalse(self.step().available)
        self.bridge.expanded = True
        self.assertFalse(self.bridge.sound.available)
        self.assertEqual(self.step().route, "player")
        self.panel.adjust.assert_not_called()
        self.level.SetMasterVolume.assert_not_called()

    def test_mixer_persists_when_player_becomes_available(self):
        self.bridge.volume_mode = "mixer"
        self.ctrl.ui.find.return_value = None
        mixer = self.step()
        self.assertEqual(mixer.route, "mixer")
        self.bridge.volume_hold = mixer.token
        self.ctrl.ui.find.return_value = self.panel
        self.assertEqual(self.step(PLAYER_RETRY).token, mixer.token)
        self.bridge.volume_hold = ()
        final = self.step(volume=(.59, mixer))
        self.assertEqual(final.token, mixer.token)
        self.assertEqual(self.step(5).route, "mixer")
        self.panel.adjust.assert_not_called()
        self.level.SetMasterVolume.assert_called_once_with(.59, None)
        self.outputs.assert_not_called()

    def test_no_session_no_volume_even_with_functional_panel(self):
        self.bridge.volume_mode = "mixer"
        self.sessions.return_value = []
        self.assertFalse(self.step().available)
        self.sessions.return_value = [session("Spotify.exe"), session("Spotify.exe")]
        self.assertFalse(self.step(5).available)
        self.panel.adjust.assert_not_called()
        self.outputs.assert_not_called()

    def test_manual_switch_cancels_pending_writes_and_preview(self):
        player = self.step()
        self.assertEqual(self.bridge.volume_mode, "player")
        self.ctrl.send("volume", .99, player)
        self.ctrl.send("mute", None, player)
        self.bridge.volume_hold = player.token
        self.bridge.volume_mode = "mixer"
        self.assertFalse(self.ctrl._pending)
        self.assertFalse(self.bridge.volume_hold)
        self.assertFalse(self.bridge.sound.available)
        mixer = self.step(volume=(.98, player))
        self.assertEqual((mixer.route, mixer.volume), ("mixer", .84))
        self.bridge.volume_mode = "system"
        system = self.step(volume=(.98, mixer), mute=(None, mixer))
        self.assertEqual((system.route, system.volume), ("system", .18))
        self.bridge.volume_mode = "player"
        again = self.step(volume=(.99, player))
        self.assertNotEqual(again.token, player.token)
        self.assertEqual(again.volume, .31)
        self.endpoint.SetMasterVolumeLevelScalar.assert_not_called()
        self.endpoint.SetMute.assert_not_called()
        self.level.SetMasterVolume.assert_not_called()
        self.panel.adjust.assert_not_called()

    def test_system_requires_explicit_selection_and_output_identity(self):
        self.step()
        self.outputs.assert_not_called()
        with self.assertRaises(ValueError):
            self.bridge.volume_mode = "auto"
        self.bridge.volume_mode = "system"
        sound = self.step()
        self.step(volume=(.17, sound), mute=(None, sound))
        self.endpoint.SetMasterVolumeLevelScalar.assert_called_once_with(.17, None)
        self.endpoint.SetMute.assert_called_once_with(True, None)
        self.outputs.return_value = NS(id="headphones", EndpointVolume=Mock())
        self.step(volume=(.95, sound))
        self.endpoint.SetMasterVolumeLevelScalar.assert_called_once()
        self.outputs.return_value.EndpointVolume.SetMasterVolumeLevelScalar.assert_not_called()
        self.panel.adjust.assert_not_called()
        self.level.SetMasterVolume.assert_not_called()

    def test_system_without_track_and_disconnected_device(self):
        self.bridge.track = Track()
        self.bridge.current_source = ""
        self.assertFalse(self.step().available)
        self.bridge.volume_mode = "system"
        self.assertEqual(self.step().route, "system")
        self.outputs.side_effect = OSError("Unplugged")
        self.assertFalse(self.step(5).available)
        self.outputs.side_effect = None
        self.assertEqual(self.step(5).route, "system")
        self.endpoint.SetMasterVolumeLevelScalar.assert_not_called()

    def test_selection_during_scan_disables_stale_actions(self):
        def switch(track):
            self.bridge.volume_mode = "system"
            return self.panel
        self.ctrl.ui.find.side_effect = switch
        self.assertFalse(self.step().available)
        self.ctrl.ui.find.side_effect = None
        self.assertEqual(self.step().route, "system")
        self.endpoint.SetMasterVolumeLevelScalar.assert_not_called()

    def test_active_player_drag_does_not_rediscover_until_release(self):
        original = self.step()
        self.bridge.volume_hold = original.token
        self.ctrl.ui.find.return_value = None
        self.assertEqual(self.step(4, volume=(.17, original)).token, original.token)
        self.panel.adjust.assert_called_once_with(.17)
        self.ctrl.ui.find.assert_called_once()
        self.bridge.volume_hold = ()
        self.assertEqual(self.step(volume=(.14, original)).token, original.token)
        self.panel.adjust.assert_called_with(.14)
        self.assertFalse(self.step().available)
        self.level.SetMasterVolume.assert_not_called()

    def test_reopen_during_discovery_discards_old_result(self):
        def reopen(track):
            self.bridge.expanded = False
            self.bridge.expanded = True
            return None

        self.ctrl.ui.find.side_effect = reopen
        self.assertFalse(self.step().available)
        self.ctrl.ui.find.side_effect = None
        self.assertEqual(self.step().route, "player")
        self.assertEqual(self.ctrl.ui.find.call_count, 2)

    def test_like_slow_confirmation_and_repeat_does_not_remove(self):
        self.select("Y.Music.exe")
        self.panel.service = YANDEX
        self.panel.read.side_effect = ValueError()
        self.bridge.volume_mode = "mixer"
        first = self.step()
        self.assertEqual(first.route, "mixer")
        self.assertEqual(self.step(like=(None, first)).heart, "pending")
        self.step(.5, like=(None, first))
        self.panel.add.assert_called_once()
        self.panel.state.return_value = "saved"
        confirmed = self.step(1.7)
        self.assertEqual(confirmed.heart, "saved")
        self.assertIn("Мне нравится", confirmed.message)
        self.step(.2, like=(None, confirmed))
        self.panel.add.assert_called_once()
        self.level.SetMasterVolume.assert_not_called()

    def test_unsupported_heart_or_wrong_track_never_writes(self):
        self.select("ru.yandex.desktop-music")
        self.panel.service = YANDEX
        s = self.step()
        self.panel.state.return_value = ""
        failed = self.step(like=(None, s))
        self.assertIn("недоступен", failed.message)
        self.panel.state.return_value = "add"
        self.bridge.track = replace(self.bridge.track, title="Другой")
        self.step(.1, like=(None, s))
        self.panel.add.assert_not_called()

    def test_like_timeout_never_claims_success_or_repeats(self):
        self.select("Y.Music.exe")
        self.panel.service = YANDEX
        first = self.step()
        self.step(like=(None, first))
        self.panel.state.return_value = "chooser"
        timeout = self.step(4.5)
        self.assertIn("не подтвердил", timeout.message)
        self.panel.add.assert_called_once()

    def test_like_survives_pointer_leaving_before_worker(self):
        self.select("Y.Music.exe")
        self.panel.service = YANDEX
        first = self.step()
        self.ctrl.send("like", None, first)
        self.bridge.expanded = False
        actions, self.ctrl._pending = self.ctrl._pending, {}
        self.ctrl._step(actions)
        self.panel.add.assert_called_once()

    def test_browser_has_no_mixer_fallback(self):
        self.select("chrome.exe")
        self.ctrl.ui.find.return_value = None
        self.assertFalse(self.step().available)
        self.sessions.assert_not_called()
        self.ctrl.ui.find.return_value = self.panel
        self.assertEqual(self.step(PLAYER_RETRY).route, "player")
        self.sessions.assert_not_called()


if __name__ == "__main__":
    unittest.main()
