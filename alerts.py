"""Read-only Windows toast feed. Notification text never goes to disk or logs."""
import asyncio
from collections import deque
from contextlib import suppress
import ctypes
from dataclasses import dataclass, field
import threading
import time

from winsdk.windows.foundation import AsyncStatus, Size
from winsdk.windows.ui.notifications import KnownNotificationBindings, NotificationKinds
from winsdk.windows.ui.notifications.management import (
    UserNotificationListener, UserNotificationListenerAccessStatus as Access,
)

BANNER_TIME = 5.0
LIMIT = 30
MAX_AGE = 90


@dataclass(frozen=True)
class Alert:
    app: str
    title: str = field(default="", repr=False)
    body: str = field(default="", repr=False)
    logo: bytes = field(default=b"", repr=False)
    device_icon: str = ""


def request_access():
    """Only invoked by the user's menu action, on the Qt main thread."""
    listener = UserNotificationListener.current
    if listener.get_access_status() == Access.UNSPECIFIED:
        return listener.request_access_async()
    return None


def request_done(operation):
    if operation.status == AsyncStatus.STARTED:
        return False
    if operation.status == AsyncStatus.COMPLETED:
        operation.get_results()
    return True


def accepts_banners():
    # QUNS_ACCEPTS_NOTIFICATIONS. Suppress banners during presentation,
    # full-screen games, away/locked desktop, or when state is unknown.
    state = ctypes.c_int()
    with suppress(Exception):
        return (ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0
                and state.value == 5)
    return False


def line(text, limit):
    return " ".join((text or "").split())[:limit]


async def extract(item, private, load_image):
    # Classic Win32 apps may provide valid toast content without AppInfo.
    info = None
    name = "Windows"
    with suppress(Exception):
        info = item.app_info.display_info
        name = line(info.display_name, 80) or name
    title = body = ""
    if not private:
        with suppress(Exception):
            binding = item.notification.visual.get_binding(KnownNotificationBindings.toast_generic)
            parts = [line(el.text, 256) for el in binding.get_text_elements()]
            parts = [part for part in parts if part]
            if parts:
                title = parts[0]
                body = " · ".join(parts[1:])[:360]
    logo = b""
    with suppress(Exception):
        ref = info.get_logo(Size(64, 64)) if info else None
        if ref:
            logo = await asyncio.wait_for(load_image(ref), .45)
            if len(logo) > 512 * 1024:
                logo = b""
    return Alert(name, title, body, logo)


class AlertFeed:
    """Snapshot IDs on startup, enqueue only new toasts in chronological order."""
    def __init__(self):
        self._lock = threading.Lock()
        self._queue = deque(maxlen=LIMIT)
        self._generation = 0
        self._enabled = False
        self._private = True
        self._seen = None
        self.status = "off"
        self._last_poll = 0.0

    def healthy(self, now):
        return self.status == "ready" and now - self._last_poll < 5

    def duration(self):
        with self._lock:
            return 2.0 if len(self._queue) >= 3 else BANNER_TIME

    def configure(self, enabled, private):
        with self._lock:
            self._generation += 1
            self._enabled, self._private = enabled, private
            self._queue.clear()
            self._seen = None
            self.status = "starting" if enabled else "off"

    def take(self, now):
        with self._lock:
            while self._queue:
                when, alert = self._queue.popleft()
                if now - when <= MAX_AGE:
                    return alert
        return None

    def _reset(self, generation, status):
        with self._lock:
            if generation == self._generation:
                self.status = status
                self._seen = None
                self._queue.clear()

    async def poll(self, listener, load_image, generation):
        if listener.get_access_status() != Access.ALLOWED:
            self._reset(generation, "denied")
            return
        items = await asyncio.wait_for(listener.get_notifications_async(NotificationKinds.TOAST), 3)
        latest = {}
        for item in items:
            with suppress(Exception):
                key = (item.creation_time.timestamp(), item.id)
                latest[key] = item
        with self._lock:
            if generation != self._generation or not self._enabled:
                return
            keys = set(latest)
            new = keys - self._seen if self._seen is not None else set()
            self._seen = keys
            self._last_poll = time.monotonic()
            self.status = "ready"
            private = self._private
        wall = time.time()
        for key in sorted(new)[-LIMIT:]:
            if not -3 <= wall - key[0] <= MAX_AGE:
                continue
            with suppress(Exception):
                alert = await extract(latest[key], private, load_image)
                with self._lock:
                    if generation != self._generation:
                        return
                    self._queue.append((time.monotonic(), alert))

    async def listen(self, load_image):
        while True:
            generation = self._generation
            if self._enabled:
                try:
                    if accepts_banners():
                        await self.poll(UserNotificationListener.current, load_image, generation)
                    else:
                        self._reset(generation, "quiet")
                except Exception:
                    # An app may close or Windows may revoke permission mid-query.
                    # Never serialize a WinRT exception containing message data.
                    self._reset(generation, "error")
            delay = .45 if self._enabled else .85
            await asyncio.sleep(3 if self.status in ("denied", "error") else delay)
