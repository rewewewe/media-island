"""Sample a narrow strip next to the window. Only one RGB triple leaves the worker."""
import ctypes
from ctypes import wintypes as wt
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtGui import QColor

user = ctypes.WinDLL("user32")
gdi = ctypes.WinDLL("gdi32")
user.GetDC.restype = gdi.CreateCompatibleDC.restype = wt.HDC
gdi.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi.SelectObject.restype = wt.HANDLE
gdi.GetPixel.restype = wt.DWORD


def sample_line(x, y, width):
    """Read from a memory DC to avoid multiple GPU round trips per sample."""
    source = wt.HDC(user.GetDC(None))
    if not source:
        return None
    dc = wt.HDC(gdi.CreateCompatibleDC(source))
    bitmap = wt.HBITMAP(gdi.CreateCompatibleBitmap(source, width, 1))
    old = None
    try:
        if not dc or not bitmap:
            return None
        old = wt.HANDLE(gdi.SelectObject(dc, bitmap))
        if not old or not gdi.BitBlt(dc, 0, 0, width, 1, source, x, y, 0x00CC0020):
            return None
        values = [gdi.GetPixel(dc, i, 0) for i in range(0, width, max(1, width // 24))]
        pixels = [v for v in values if v != 0xffffffff]
        if pixels:
            return tuple(sum((v >> shift) & 255 for v in pixels) // len(pixels)
                         for shift in (0, 8, 16))
    finally:
        if old:
            gdi.SelectObject(dc, old)
        if bitmap:
            gdi.DeleteObject(bitmap)
        if dc:
            gdi.DeleteDC(dc)
        user.ReleaseDC(None, source)


def strip(box, bounds, scale):
    # Qt leaves each monitor's origin in desktop coordinates on Windows.
    width = max(1, min(320, round(box.width() * scale)))
    left = bounds.x() + round((box.center().x() - bounds.x()) * scale) - width // 2
    y = box.top() - 13
    if y < bounds.top():
        y = min(bounds.bottom(), box.bottom() + 17)
    return left, bounds.y() + round((y - bounds.y()) * scale), width


class Backdrop:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Window tint")
        self.next = 0
        self.job = None
        self.color = None

    def reset(self):
        if self.job:
            self.job.cancel()
        self.color = self.job = None
        self.next = 0

    def close(self):
        self.reset()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def poll(self, now, box, screen):
        if self.job and self.job.done():
            try:
                rgb = self.job.result()
                if rgb:
                    self.color = QColor(*rgb)
            except (OSError, ValueError):
                self.color = None
            self.job = None
        if not self.job and now >= self.next:
            coords = strip(box, screen.geometry(), screen.devicePixelRatio())
            self.job = self.pool.submit(sample_line, *coords)
            self.next = now + 1.6
        return self.color
