"""Per-user Windows sign-in entry. No registry writes until the user opts in."""
from pathlib import Path
import sys
import winreg

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "Media Island"


def command(executable=None):
    if executable is not None or getattr(sys, "frozen", False):
        program = Path(executable or sys.executable).absolute()
        return f'"{program}" --autostart'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    script = Path(__file__).with_name("island.py").absolute()
    return f'"{pythonw}" "{script}" --autostart'


def current():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, kind = winreg.QueryValueEx(key, VALUE)
    except FileNotFoundError:
        return None
    if kind != winreg.REG_SZ:
        raise OSError("Unexpected startup entry type")
    return value


def enabled(executable=None):
    return (current() or "").casefold() == command(executable).casefold()


def set_enabled(on, executable=None):
    expected = command(executable)
    existing = current()
    if existing is not None and existing.casefold() != expected.casefold():
        # Allow a portable copy to take over an older Media Island entry
        # only when the user explicitly enables this copy.
        if not on or not existing.casefold().endswith(r'\mediaisland.exe" --autostart'):
            raise OSError("Another program owns this startup entry")
    if on:
        if len(expected) > 260 or not Path(executable or sys.executable).is_file():
            raise OSError("Unsupported path for startup")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, VALUE, 0, winreg.REG_SZ, expected)
    elif existing is not None:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE)
    if enabled(executable) != on:
        raise OSError("Startup preference did not persist")
