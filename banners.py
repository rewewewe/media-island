"""Temporary, per-sender Windows banner preferences for the current desktop user.

The guard lives only while the widget needs it. A closed pipe or missing
heartbeat releases the overrides even if the UI process crashes or hangs.
The small recovery journal also survives a power loss. No notification
contents, global notification switch or action center entries are touched.
"""
import ctypes
from ctypes import wintypes as wt
import msvcrt
from pathlib import Path
import subprocess
import sys
import time
import winreg as reg

SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings"
JOURNAL = r"Software\Media Island\BannerRestore"
BANNER = "ShowBanner"
MISSING = 2  # Journal values 1 and 2 mean explicit on and absent respectively.
WRITE = reg.KEY_QUERY_VALUE | reg.KEY_SET_VALUE
KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
KERNEL.GetStdHandle.restype = wt.HANDLE
KERNEL.CreateMutexW.restype = wt.HANDLE


def value(key, name):
    try:
        v, kind = reg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    return v if kind == reg.REG_DWORD else -1


class Overrides:
    def __init__(self, path=SETTINGS, journal=JOURNAL):
        self.path, self.journal = path, journal
        self.excluded = set()
        self.owned = set()

    def pending(self):
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, self.journal) as log:
                return reg.QueryInfoKey(log)[1] > 0
        except FileNotFoundError:
            return False

    def apply(self):
        success = True
        with reg.OpenKey(reg.HKEY_CURRENT_USER, self.path) as root, \
                reg.CreateKeyEx(reg.HKEY_CURRENT_USER, self.journal, 0, WRITE) as log:
            for i in range(reg.QueryInfoKey(root)[0]):
                try:
                    name = reg.EnumKey(root, i)
                    if name in self.excluded:
                        continue
                    with reg.OpenKey(root, name, 0, WRITE) as key:
                        current = value(key, BANNER)
                        if name in self.owned:
                            if current != 0:
                                # The user or Windows changed this sender mid-session.
                                self.excluded.add(name)
                                reg.DeleteValue(log, name)
                                self.owned.remove(name)
                            continue
                        if current == 0 or value(key, "Enabled") == 0:
                            continue
                        if current not in (None, 1) or value(key, "ShowInActionCenter") == 0:
                            success = False
                            continue
                        reg.SetValueEx(log, name, 0, reg.REG_DWORD, MISSING if current is None else 1)
                        self.owned.add(name)
                        reg.SetValueEx(key, BANNER, 0, reg.REG_DWORD, 0)
                        if value(key, BANNER) != 0:
                            success = False
                except OSError:
                    success = False
        return success

    def restore(self):
        try:
            log = reg.OpenKey(reg.HKEY_CURRENT_USER, self.journal, 0, WRITE)
        except FileNotFoundError:
            return True
        with log:
            for i in reversed(range(reg.QueryInfoKey(log)[1])):
                name, original, kind = reg.EnumValue(log, i)
                if (not name or "\\" in name or kind != reg.REG_DWORD
                        or original not in (1, MISSING)):
                    continue
                try:
                    try:
                        with reg.OpenKey(reg.HKEY_CURRENT_USER, self.path + "\\" + name, 0, WRITE) as key:
                            if value(key, BANNER) == 0:
                                if original == MISSING:
                                    reg.DeleteValue(key, BANNER)
                                else:
                                    reg.SetValueEx(key, BANNER, 0, reg.REG_DWORD, original)
                    except FileNotFoundError:
                        pass  # Do not recreate an uninstalled sender.
                    reg.DeleteValue(log, name)
                    self.owned.discard(name)
                except OSError:
                    continue  # Keep the original value for a later recovery.
            return reg.QueryInfoKey(log)[1] == 0


def available(handle):
    count = wt.DWORD()
    if not KERNEL.PeekNamedPipe(handle, None, 0, None, ctypes.byref(count), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return count.value


def guard(overrides=None, lock_name=r"Local\MediaIsland.Banners.v1", timeout=4):
    # Keep registry access in one owner even if the executable is relaunched.
    mutex = wt.HANDLE(KERNEL.CreateMutexW(None, False, lock_name))
    if not mutex or KERNEL.WaitForSingleObject(mutex, 2500) not in (0, 0x80):
        return 1
    overrides = overrides or Overrides()
    try:
        reader = wt.HANDLE(KERNEL.GetStdHandle(-10))
        writer = wt.HANDLE(KERNEL.GetStdHandle(-11))
        if not overrides.restore():
            return 1
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            count = available(reader)
            if not count:
                time.sleep(.08)
                continue
            buf, size = ctypes.create_string_buffer(min(128, count)), wt.DWORD()
            if not KERNEL.ReadFile(reader, buf, len(buf), ctypes.byref(size), None):
                break
            if not size.value or buf.raw[:size.value] != b"+" * size.value:
                break
            deadline = time.monotonic() + timeout
            reply = b"+" if overrides.apply() else b"?"
            if not KERNEL.WriteFile(writer, reply, 1, ctypes.byref(size), None):
                break
    except OSError:
        pass  # Normal when the widget closes its pipe.
    finally:
        try:
            overrides.restore()
        finally:
            KERNEL.ReleaseMutex(mutex)
            KERNEL.CloseHandle(mutex)
    return 0


class BannerGuard:
    def __init__(self):
        self.proc = None
        self.next = 0
        self.status = "Подключение…"
        self.recover()

    def recover(self):
        try:
            if Overrides().pending():
                self.start()
                self.close(recover=False)
        except OSError:
            self.status = "Проверьте баннеры Windows"

    def start(self):
        args = [sys.executable]
        if not getattr(sys, "frozen", False):
            args.append(str(Path(__file__).with_name("island.py")))
        self.proc = subprocess.Popen(
            args + ["--banner-guard"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, bufsize=0, creationflags=subprocess.CREATE_NO_WINDOW)

    def sync(self, active, now):
        if not active:
            if self.proc:
                self.close()
            return
        if now < self.next:
            return
        self.next = now + .8
        try:
            if self.proc is None:
                self.start()
            if self.proc.poll() is not None:
                raise OSError("Banner guard exited")
            count = available(wt.HANDLE(msvcrt.get_osfhandle(self.proc.stdout.fileno())))
            if count:
                response = self.proc.stdout.read(count)
                self.status = ("Баннеры перенаправлены" if response.endswith(b"+") else
                               "Часть баннеров может дублироваться")
            self.proc.stdin.write(b"+")
        except OSError:
            self.close()
            self.status = "Не удалось скрыть баннеры Windows"
            self.next = now + 10

    def close(self, recover=True):
        if self.proc is None:
            return
        proc, self.proc = self.proc, None
        proc.stdin.close()
        try:
            proc.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            pass  # Never kill the guard while restoring settings.
        proc.stdout.close()
        self.next = 0
        self.status = "Подключение…"
        if recover and proc.returncode is not None:
            self.recover()
