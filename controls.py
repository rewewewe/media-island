"""Manual audio target selection and player library integration."""
from contextlib import suppress
from dataclasses import dataclass
import logging
import math
import threading
import time
import comtypes
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

from player_ui import PlayerUI, MUSIC, YANDEX, players_for, is_yandex, norm, single, invoke_button

PLAYER_RETRY = 1.5
VOLUME_MODES = ("player", "mixer", "system")


@dataclass(frozen=True)
class Sound:
    available: bool = False
    volume: float = 0
    muted: bool = False
    peak: float | None = None
    route: str = ""
    key: tuple = ()
    token: tuple = ()
    can_mute: bool = True
    heart: str = ""
    service: str = ""
    message: str = ""


def session_for(app_id, sessions):
    names = players_for(app_id) & MUSIC
    if not names:
        return None
    found = []
    for item in sessions:
        with suppress(Exception):
            if item.ProcessId and item.State in (0, 1) and item.Process and norm(item.Process.name()) in names:
                found.append(item)
    return single([a for a in found if a.State == 1]) or single(found)


class Mixer:
    """ISimpleAudioVolume is bound to this one audio session, never an endpoint."""
    def __init__(self, session):
        self.session = session
        self.id = session.InstanceIdentifier
        self.volume = session.SimpleAudioVolume
        self.meter = None
        with suppress(Exception):
            self.meter = session._ctl.QueryInterface(IAudioMeterInformation)

    def peak(self):
        if self.meter:
            with suppress(Exception):
                return max(0.0, min(1.0, self.meter.GetPeakValue()))

    def read(self):
        return self.volume.GetMasterVolume(), bool(self.volume.GetMute()), True

    def adjust(self, value):
        self.volume.SetMasterVolume(max(0.0, min(1.0, value)), None)

    def toggle_mute(self):
        self.volume.SetMute(not self.volume.GetMute(), None)


class SystemVolume:
    """One explicitly selected playback endpoint. Never follows a drag to a new device."""
    def __init__(self):
        self.device = AudioUtilities.GetSpeakers()
        self.id = self.device.id
        self.volume = self.device.EndpointVolume

    def read(self):
        return self.volume.GetMasterVolumeLevelScalar(), bool(self.volume.GetMute()), True

    def _verify_output(self):
        if AudioUtilities.GetSpeakers().id != self.id:
            raise RuntimeError("Default playback device changed")

    def adjust(self, value):
        self._verify_output()
        self.volume.SetMasterVolumeLevelScalar(max(0.0, min(1.0, value)), None)

    def toggle_mute(self):
        self._verify_output()
        self.volume.SetMute(not self.volume.GetMute(), None)


class PlayerControls:
    """All COM objects stay on this worker. Requests are bound to a specific track
    and volume control. On a change of destination, discard pending writes.
    """
    def __init__(self, bridge):
        self.bridge = bridge
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._pending = {}
        self._quit = False
        self._view = 0
        self._last_view = 0
        self.ui = None
        self._key = None
        self._panel = self._mixer = self._system = None
        self._due = 0
        self._message = ""
        self._until = 0
        self._confirmed = False
        self._like_pending = None
        self._bad_slider = False
        self._verify = None
        self._was_open = False
        self._worker = threading.Thread(target=self._run, daemon=True, name="Player controls")
        self._worker.start()

    def close(self):
        self._quit = True
        self._wake.set()
        self._worker.join(timeout=.9)

    def view_changed(self):
        # A compact view has no active slider. Never expose a previous mixer
        # value during the next opening while UI Automation is still scanning.
        with self._lock:
            self._view += 1
            self._pending.pop("mute", None)
            self._pending.pop("volume", None)
            self.bridge.sound = Sound(peak=self.bridge.sound.peak, key=self.bridge.track.key)
        self._wake.set()

    def send(self, action, value, snapshot):
        if action in ("volume", "mute") and not snapshot.available:
            return
        with self._lock:
            self._pending[action] = (time.monotonic(), value, snapshot)
        self._wake.set()

    def _run(self):
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        try:
            self._work()
        finally:
            comtypes.CoUninitialize()

    def _work(self):
        while not self._quit:
            with self._lock:
                self._wake.clear()
                actions, self._pending = self._pending, {}
            try:
                self._step(actions)
            except Exception:
                logging.debug("Player controls unavailable", exc_info=True)
                self.bridge.sound = Sound()
                self._panel = self._mixer = self._system = None
                self._due = time.monotonic() + 1
            self._wake.wait(.04 if self.bridge.visible and self.bridge.track.playing
                            else .15 if self.bridge.visible else .6)
        self._panel = self._mixer = self._system = self.ui = None

    def _refresh(self, track, opened):
        self._mixer = self._panel = self._system = None
        if opened and self.bridge.volume_mode == "system":
            with suppress(Exception):
                self._system = SystemVolume()
        if players_for(track.app_id) & MUSIC:
            with suppress(Exception):
                session = session_for(track.app_id, AudioUtilities.GetAllSessions())
                if session:
                    self._mixer = Mixer(session)
        if opened and track.app_id:
            with suppress(Exception):
                if self.ui is None:
                    self.ui = PlayerUI()
                self._panel = self.ui.find(track)
        # A rejected write disqualifies only the old control, not the song.
        # A fresh discovery may expose a working slider on the very same HWND.
        self._bad_slider = False
        delay = 3.4 if self._panel else PLAYER_RETRY if opened else 2.4
        self._due = time.monotonic() + delay

    def _reject_slider(self):
        self._verify = None
        self._bad_slider = True
        self._due = time.monotonic() + PLAYER_RETRY

    def _volume_busy(self, current, actions):
        return current.available and (
            self.bridge.volume_hold == current.token or
            any(name in ("volume", "mute") and request[2].token == current.token
                for name, request in actions.items()))

    def _route(self):
        mode = self.bridge.volume_mode
        previous = self.bridge.sound.token

        def token(kind, identity):
            # Do not reuse stale writes after a selection or identity change.
            if previous[:2] == (kind, identity):
                return previous
            return (kind, identity, object())

        if mode == "player" and self._panel and not self._bad_slider:
            try:
                result = self._panel.read()
                return self._panel, token("player", self._panel.hwnd), result
            except Exception:
                self._reject_slider()
        elif mode == "mixer" and self._mixer:
            with suppress(Exception):
                return self._mixer, token("mixer", self._mixer.id), self._mixer.read()
        elif mode == "system" and self._system:
            with suppress(Exception):
                return self._system, token("system", self._system.id), self._system.read()
        return None, (), (0.0, False, False)

    def _notice(self, text, duration=2.9):
        self._message, self._until = text, time.monotonic() + duration

    def _current(self, track):
        return (not self._quit and self.bridge.visible and self.bridge.track.key == track.key
                and self.bridge.current_source == track.app_id)

    def _like(self, track, snapshot):
        if self._like_pending:
            return  # A second click must never undo a slow first one.
        if self.ui is None:
            self.ui = PlayerUI()
        panel = self.ui.find(track)
        ya = is_yandex(track.app_id) or snapshot.service == YANDEX
        if not panel or not self._current(track):
            self._notice("Разверните Яндекс Музыку" if ya else "Откройте плеер и повторите")
            return
        if (snapshot.service and snapshot.service != panel.service) or (ya and panel.service != YANDEX):
            self._notice("Плеер изменился")
            return
        self._panel = panel
        kind = panel.state()
        if kind == "saved" or self._confirmed:
            self._notice("Уже в «Мне нравится»" if ya else "Уже в любимых")
            return
        if kind == "chooser" and panel.service == "Spotify":
            if invoke_button(panel.heart):
                self._notice("Выберите «Любимые треки» в Spotify")
            else:
                self._notice("Откройте Spotify")
            return
        if kind != "add" or not self._current(track) or not panel.add():
            self._notice("Лайк недоступен в Яндекс Музыке" if ya else "Лайк недоступен в плеере")
            return
        now = time.monotonic()
        self._like_pending = (panel.service, panel.hwnd, now + 4.0, now + .18)
        self._notice("Проверяю лайк…", 4.0)

    def _check_like(self, track):
        if not self._like_pending:
            return
        service, hwnd, deadline, poll = self._like_pending
        now = time.monotonic()
        if now < poll:
            return
        # Re-read the same panel rather than sending another toggle. Do not
        # block volume processing with sleeps while waiting for the client.
        self._like_pending = (service, hwnd, deadline, now + .55)
        panel = None
        state = ""
        with suppress(Exception):
            panel = self.ui.find(track)
            if panel and panel.service == service and panel.hwnd == hwnd:
                state = panel.state()
        if not self._current(track):
            self._like_pending = None
            return
        if state == "saved":
            self._panel = panel
            self._like_pending = None
            self._confirmed = True
            self._notice("В «Мне нравится»" if service == YANDEX else "Добавлено в любимые")
        elif now >= deadline:
            self._like_pending = None
            self._notice("Яндекс не подтвердил лайк" if service == YANDEX else "Проверьте лайк в плеере")

    def _step(self, actions):
        view = self._view
        track = self.bridge.track
        now = time.monotonic()
        if not self._current(track) or (not track.app_id and self.bridge.volume_mode != "system"):
            self.bridge.sound = Sound()
            self._key, self._due = None, 0
            self._like_pending = None
            return
        if track.key != self._key:
            self._key, self._due = track.key, 0
            self._confirmed = self._bad_slider = False
            self._like_pending = None
            self._verify = None
            self._until = 0
            self.bridge.sound = Sound()
        opened = self.bridge.expanded
        # A routine scan can take longer than a drag. While a live player
        # slider is captured, keep validating it directly on each read/write.
        current = self.bridge.sound
        dragging_player = (current.route == "player" and self._panel is not None
                           and self._volume_busy(current, actions))
        if (opened != self._was_open or view != self._last_view or
                (now >= self._due and not dragging_player)):
            self._was_open = opened
            if view != self._last_view:
                self._verify = None
            self._last_view = view
            self._refresh(track, opened)
        if not self._current(track):
            return
        self._check_like(track)
        request = actions.pop("like", None)
        if request and request[2].key == track.key and time.monotonic() - request[0] <= 3.0:
            try:
                self._like(track, request[2])
            except Exception:
                logging.debug("Cannot confirm the player button", exc_info=True)
                self._notice("Проверьте лайк в плеере")
        if view != self._view or not self._current(track):
            return
        peak = self._mixer.peak() if self._mixer and track.playing else None
        if not opened:
            self._verify = None
            self.bridge.sound = Sound(peak=peak, key=track.key)
            return
        target, token, values = self._route()
        if self._verify:
            due, previous, wanted, destination = self._verify
            if destination != token:
                self._verify = None
            elif now >= due and "volume" not in actions:
                self._verify = None
                if abs(values[0] - previous) < .004 and abs(values[0] - wanted) > .015:
                    self._reject_slider()
                    self._notice("Плеер не принял изменение", PLAYER_RETRY)
                    target, token, values = self._route()
        for action, (created, value, snapshot) in actions.items():
            if (snapshot.key != track.key or not self._current(track) or view != self._view
                    or time.monotonic() - created > 1.2):
                continue
            if (not target or snapshot.token != token or not snapshot.available
                    or snapshot.route != self.bridge.volume_mode or snapshot.route != token[0]):
                continue
            try:
                if action == "volume" and math.isfinite(value):
                    target.adjust(value)
                    if target is self._panel:
                        self._verify = (time.monotonic() + .42, values[0], value, token)
                elif action == "mute" and snapshot.can_mute:
                    target.toggle_mute()
            except Exception:
                # A failed write must never be replayed against a different mixer.
                if target is self._panel and action == "volume":
                    self._reject_slider()
                else:
                    self._due = 0
                self._notice("Громкость не изменилась", PLAYER_RETRY)
                break
        if actions:
            target, token, values = self._route()
        volume, muted, can_mute = values
        if not self._current(track):
            self.bridge.sound = Sound()
            return
        heart = ""
        if self._panel:
            with suppress(Exception):
                heart = self._panel.state()
        if self._like_pending:
            heart = "pending"
        elif heart == "add":
            self._confirmed = False
        elif self._confirmed:
            heart = "saved"
        with self._lock:
            if self._view == view and self._current(track):
                self.bridge.sound = Sound(bool(token), volume, muted, peak,
                                          token[0] if token else "", track.key, token, can_mute,
                                          heart, self._panel.service if self._panel else "",
                                          self._message if now < self._until else "")
