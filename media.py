"""Windows media and sound I/O. Only immutable snapshots cross the UI boundary."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
import logging
import math
import threading
import time

import comtypes
from controls import PlayerControls, Sound, VOLUME_MODES
from alerts import AlertFeed
import batteries
from player_ui import is_yandex, YANDEX
from winsdk.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
)
from winsdk.windows.storage.streams import DataReader


def clamp(value, lo=0.0, hi=1.0):
    return min(max(value, lo), max(lo, hi))


def app_name(app_id):
    if is_yandex(app_id):
        return YANDEX
    name = app_id.lower()
    for part, label in (
        ("spotify", "Spotify"), ("yandexmusic", "Яндекс Музыка"),
        ("yandex.music", "Яндекс Музыка"), ("yandex music", "Яндекс Музыка"),
        ("yandex-music", "Яндекс Музыка"), ("yandex.desktop", "Яндекс Музыка"),
        ("яндекс музыка", "Яндекс Музыка"),
        ("yandex", "Яндекс"), ("applemusic", "Apple Music"),
        ("chrome", "Chrome"), ("msedge", "Edge"), ("firefox", "Firefox"),
        ("telegram", "Telegram"), ("brave", "Brave"), ("vlc", "VLC"),
        ("zunemusic", "Медиаплеер"), ("musicbee", "MusicBee"),
    ):
        if part in name:
            return label
    short = app_id.split("!")[-1].split("\\")[-1].removesuffix(".exe")
    return short if short and len(short) < 30 and "{" not in short else "Windows"


@dataclass(frozen=True)
class Track:
    app_id: str = ""
    title: str = ""
    artist: str = ""
    cover: bytes = b""
    playing: bool = False
    previous: bool = False
    next: bool = False
    toggle: bool = False
    seek: bool = False
    length: float = 0.0
    position: float = 0.0
    stamp: float = 0.0
    rate: float = 1.0
    start: float = 0.0

    @property
    def key(self):
        return self.app_id, self.title, self.artist

    def elapsed(self, now):
        advance = max(0, now - self.stamp) * self.rate if self.playing else 0
        return clamp(self.position + advance, 0, self.length)


async def thumbnail(ref):
    stream = await ref.open_read_async()
    reader = None
    try:
        if not 0 < stream.size <= 12 * 1024 * 1024:
            return b""
        reader = DataReader(stream)
        n = await reader.load_async(stream.size)
        return bytes(reader.read_buffer(n)) if n else b""
    finally:
        if reader:
            reader.close()
        else:
            stream.close()


class MediaBridge:
    """SMTC operations never wait on the Qt thread, even for slow browsers."""

    def __init__(self):
        self.track = Track()
        self.sound = Sound()
        self.alerts = AlertFeed()
        self.batteries = ()
        self.visible = True
        self._stop = threading.Event()
        self._loop = None
        self._manager = None
        self.current_source = ""
        self._expanded = False
        self._volume_mode = "player"
        self.volume_hold = ()
        self._art_due = 0
        self._timeline_key = None
        self.controls = PlayerControls(self)
        self._thread = threading.Thread(target=self._run, daemon=True, name="Media I/O")
        self._thread.start()

    @property
    def volume_mode(self):
        return self._volume_mode

    @volume_mode.setter
    def volume_mode(self, mode):
        if mode not in VOLUME_MODES:
            raise ValueError("Invalid volume target")
        if mode != self._volume_mode:
            self._volume_mode = mode
            self.volume_hold = ()
            self.controls.view_changed()

    @property
    def expanded(self):
        return self._expanded

    @expanded.setter
    def expanded(self, value):
        if self._expanded != value:
            self._expanded = value
            self.volume_hold = ()
            self.controls.view_changed()

    def close(self):
        self._stop.set()
        self.controls.close()
        if self._loop and self._loop.is_running():
            with suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._quit.set)
        self._thread.join(timeout=1.2)

    def _run(self):
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        try:
            asyncio.run(self._main())
        except Exception:
            logging.exception("Media worker")
        finally:
            self._manager = None
            comtypes.CoUninitialize()

    async def _main(self):
        self._quit, self._refresh = asyncio.Event(), asyncio.Event()
        self._actions = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        jobs = [asyncio.create_task(fn()) for fn in
                (self._read_media, self._commands, self._batteries)]
        jobs.append(asyncio.create_task(self.alerts.listen(thumbnail)))
        if not self._stop.is_set():
            await self._quit.wait()
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    async def _batteries(self):
        while True:
            if self.visible:
                try:
                    self.batteries = await asyncio.wait_for(batteries.read(), 7)
                except Exception:
                    self.batteries = ()
            else:
                self.batteries = ()
            for _ in range(20 if self.visible else 1):
                visible = self.visible
                await asyncio.sleep(1)
                if self.visible != visible:
                    break

    def adjust(self, action, value, snapshot):
        if action in ("volume", "mute", "like"):
            self.controls.send(action, value, snapshot)

    def command(self, action, value=None):
        loop = self._loop
        if loop and loop.is_running() and not self._stop.is_set():
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(self._actions.put_nowait,
                                          (action, value, self.track))

    async def _commands(self):
        while True:
            action, value, track = await self._actions.get()
            try:
                if action == "refresh":
                    self._refresh.set()
                else:
                    await asyncio.wait_for(self._transport(action, value, track), 2)
                    self._refresh.set()
            except Exception:
                logging.debug("Command failed: %s", action, exc_info=True)

    async def _transport(self, action, value, track):
        session = self._manager.get_current_session() if self._manager else None
        if not session or session.source_app_user_model_id != track.app_id:
            return
        if action == "toggle":
            info = session.get_playback_info()
            if info.controls and not info.controls.is_play_pause_toggle_enabled:
                if info.playback_status == Status.PLAYING:
                    await session.try_pause_async()
                else:
                    await session.try_play_async()
            else:
                await session.try_toggle_play_pause_async()
        elif action == "prev":
            await session.try_skip_previous_async()
        elif action == "next":
            await session.try_skip_next_async()
        elif action == "seek" and track.seek and self.track.key == track.key:
            seconds = track.start + clamp(value) * track.length
            await session.try_change_playback_position_async(round(seconds * 10_000_000))

    async def _read_media(self):
        failures = 0
        while True:
            self._refresh.clear()
            delay = 0.48 if self.visible else 3.0
            try:
                if self._manager is None:
                    self._manager = await asyncio.wait_for(SessionManager.request_async(), 4)
                session = self._manager.get_current_session()
                self.current_source = session.source_app_user_model_id if session else ""
                self.track = (await asyncio.wait_for(self._snapshot(session), 3)
                              if session else Track())
                failures = 0
                if session is None:
                    self._timeline_key = None
                    delay = 0.95 if self.visible else 3.0
            except Exception:
                self.current_source = ""
                failures += 1
                if failures == 1:
                    logging.debug("SMTC not available", exc_info=True)
                if failures >= 3:
                    self._manager = None
                    self.track = Track()
                    delay = 3.0
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._refresh.wait(), delay)

    async def _snapshot(self, session):
        app = session.source_app_user_model_id
        props = await session.try_get_media_properties_async()
        title = " ".join((props.title or "").split())[:512]
        artist = " ".join((props.artist or props.album_artist or "").split())[:512]
        key = app, title, artist
        changed = key != self.track.key
        cover = b"" if changed else self.track.cover
        if changed or time.monotonic() >= self._art_due:
            if props.thumbnail:
                with suppress(Exception):
                    cover = await asyncio.wait_for(thumbnail(props.thumbnail), 1.3)
            else:
                cover = b""
            self._art_due = time.monotonic() + (12 if cover else 2)

        info = session.get_playback_info()
        playing = info.playback_status == Status.PLAYING
        controls = info.controls
        rate = info.playback_rate or 1.0
        toggle = not controls or controls.is_play_pause_toggle_enabled or (
            controls.is_pause_enabled if playing else controls.is_play_enabled)
        start = length = position = 0.0
        stamp = time.monotonic()
        # Some providers publish a single timestamp and leave it unchanged for minutes.
        with suppress(Exception):
            line = session.get_timeline_properties()
            start = line.start_time.total_seconds()
            duration = (line.end_time - line.start_time).total_seconds()
            if 0 < duration < 86400 * 7:
                length = duration
                raw = (line.position - line.start_time).total_seconds()
                token = key, raw, line.last_updated_time, playing, rate
                if self._timeline_key == token and not changed:
                    position, stamp = self.track.position, self.track.stamp
                else:
                    age = time.time() - line.last_updated_time.timestamp()
                    if not math.isfinite(age) or age < 0 or age > 86400:
                        age = 0
                    position = clamp(raw + (age * rate if playing else 0), 0, length)
                self._timeline_key = token

        return Track(app, title, artist, cover, playing,
                     not controls or controls.is_previous_enabled,
                     not controls or controls.is_next_enabled, toggle,
                     bool(length and controls and controls.is_playback_position_enabled),
                     length, position, stamp, rate, start)
