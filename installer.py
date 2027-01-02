"""Install a verified release next to the current portable Windows executable.

A temporary copy of the running program waits for the UI's commit signal. It
keeps the previous binary until the replacement confirms a healthy event loop.
No shell, elevation, startup changes or external updater are required.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
import zipfile

from updates import VERSION, MAX_SIZE, UpdateError, Cancelled, download, version_tuple

APP = "MediaIsland.exe"
MEMBER = "Media Island/" + APP
HELPER = "Updater.exe"
PREFIX = ".media-island-"
FILES = (HELPER, "next.exe", "restore.exe", "ready", "commit", "cancel", "starting", "started")


def installed():
    return getattr(sys, "frozen", False) and Path(sys.executable).name.casefold() == APP.casefold()


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def stage_path(parent, nonce):
    if not re.fullmatch(r"[a-f0-9]{32}", nonce):
        raise ValueError("Invalid update identifier")
    folder = parent / (PREFIX + nonce)
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("Invalid update directory")
    return folder


def clean(folder):
    """Only our files, only in a direct, non-linked staging directory."""
    if not folder.name.startswith(PREFIX):
        return False
    if stage_path(folder.parent, folder.name[len(PREFIX):]) != folder:
        return False
    try:
        for name in FILES:
            (folder / name).unlink(missing_ok=True)
        folder.rmdir()
        return True
    except OSError:
        return False


def extract(archive, release, target):
    """Never use extractall. Only one regular x64 application file is eligible."""
    with archive.open("rb") as f:
        if (os.fstat(f.fileno()).st_size != release.size or
                hashlib.file_digest(f, "sha256").hexdigest() != release.sha256):
            raise UpdateError("Архив не прошёл повторную проверку.")
        f.seek(0)
        with zipfile.ZipFile(f) as z:
            members = [m for m in z.infolist() if m.filename.casefold() == MEMBER.casefold()]
            if len(members) != 1 or members[0].filename != MEMBER:
                raise UpdateError("В выпуске нет однозначного файла MediaIsland.exe.")
            entry = members[0]
            if (not 0 < entry.file_size <= MAX_SIZE or entry.flag_bits & 1
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise UpdateError("Неожиданный формат приложения.")
            with z.open(entry) as src, target.open("xb") as dest:
                shutil.copyfileobj(src, dest, length=256 * 1024)
                dest.flush()
                os.fsync(dest.fileno())
    with target.open("rb") as exe:
        if exe.read(2) != b"MZ" or target.stat().st_size != entry.file_size:
            raise UpdateError("Неполный файл приложения.")
        exe.seek(60)
        exe.seek(int.from_bytes(exe.read(4), "little"))
        if exe.read(6) != b"PE\x00\x00\x64\x86":
            raise UpdateError("Для обновления нужна версия Windows x64.")


def launch(exe, *args):
    # A PyInstaller process surviving its parent must unpack its own libraries.
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    return subprocess.Popen([str(exe), *args], cwd=str(exe.parent), env=env,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def wait_for(predicate, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(.1)
    return False


def prepare(release, job, progress):
    if not installed() or version_tuple(release.version) <= version_tuple(VERSION):
        raise UpdateError("Этот выпуск нельзя установить поверх текущей версии.")
    original = Path(sys.executable).resolve()
    folder = stage_path(original.parent, uuid.uuid4().hex)
    try:
        folder.mkdir()
    except OSError as e:
        raise UpdateError("Нет доступа к папке приложения. Перенесите его в личную папку.") from e
    archive = folder / release.filename
    process = None
    try:
        if shutil.disk_usage(folder).free < release.size * 3 + 32 * 1024 * 1024:
            raise UpdateError("Недостаточно места на диске для обновления и резервной копии.")
        download(release, folder, job.cancel, progress)
        job.phase = "verify"
        candidate = folder / "next.exe"
        extract(archive, release, candidate)
        archive.unlink()
        if job.cancel.is_set():
            raise Cancelled()
        helper = folder / HELPER
        shutil.copyfile(original, helper)
        process = launch(helper, "--apply-update", release.version, sha(candidate))
        if not wait_for(lambda: (folder / "ready").exists() or process.poll() is not None
                        or job.cancel.is_set(), 30) or process.poll() is not None:
            raise UpdateError("Не удалось запустить установщик. Текущая версия работает.")
        if job.cancel.is_set():
            raise Cancelled()
        return folder, process
    except Exception:
        if process and process.poll() is None:
            (folder / "cancel").touch()
            wait_for(lambda: process.poll() is not None, 4)
        archive.unlink(missing_ok=True)
        clean(folder)
        raise


def commit(prepared):
    folder, process = prepared
    if process.poll() is not None or not (folder / "ready").is_file():
        return False
    try:
        (folder / "commit").touch(exist_ok=False)
        return True
    except OSError:
        return False


def cancel_prepared(prepared):
    folder, process = prepared
    try:
        (folder / "cancel").touch()
        wait_for(lambda: process.poll() is not None, 5)
        clean(folder)
    except OSError:
        pass


def replace_when_closed(candidate, target):
    def replace():
        try:
            os.replace(candidate, target)
            return True
        except PermissionError:
            return False
    return wait_for(replace, 18)


def stop_failed_start(process, target):
    """Stop only a failed launch we own, never another copy of the widget."""
    if process.poll() is not None:
        return
    import psutil
    try:
        parent = psutil.Process(process.pid)
        for child in reversed(parent.children(recursive=True)):
            if Path(child.exe()).resolve() == target:
                child.terminate()
        if not wait_for(lambda: process.poll() is not None, 3):
            process.terminate()
            process.wait(5)
    except (psutil.Error, OSError, subprocess.TimeoutExpired):
        pass


def switch(folder, target, version, digest):
    candidate, helper = folder / "next.exe", folder / HELPER
    nonce = folder.name[len(PREFIX):]
    started = folder / "started"
    process = None
    replaced = False
    try:
        if sha(candidate) != digest or sha(target) != sha(helper):
            raise OSError("Update files changed")
        replaced = replace_when_closed(candidate, target)
        if not replaced or sha(target) != digest:
            raise OSError("Could not replace the application")
        process = launch(target, "--finish-update", nonce, "updated")
        wait_for(lambda: process.poll() is not None or started.is_file(), 35)
        if (process.poll() is None and started.is_file()
                and started.read_text(encoding="ascii") == version):
            return True
    except OSError:
        pass
    if replaced:
        if process:
            stop_failed_start(process, target)
        # The helper is an independent byte-for-byte copy of the previous release.
        restore = folder / "restore.exe"
        shutil.copyfile(helper, restore)
        if not replace_when_closed(restore, target):
            return False
    if sha(target) == sha(helper):
        launch(target, "--finish-update", nonce, "rollback")
    return False


def apply_update(version, digest):
    helper = Path(sys.executable).resolve()
    folder = helper.parent
    if (not getattr(sys, "frozen", False) or helper.name != HELPER
            or not folder.name.startswith(PREFIX) or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or version_tuple(version) <= version_tuple(VERSION)):
        return 2
    if stage_path(folder.parent, folder.name[len(PREFIX):]) != folder:
        return 2
    target = folder.parent / APP
    if (target.is_symlink() or not target.is_file() or sha(target) != sha(helper)
            or sha(folder / "next.exe") != digest):
        return 2
    (folder / "ready").touch(exist_ok=False)
    if not wait_for(lambda: (folder / "commit").is_file() or (folder / "cancel").exists(), 40):
        return 2
    if (folder / "cancel").exists():
        return 2
    return 0 if switch(folder, target, version, digest) else 1


def acknowledge(nonce, status, notify, later):
    """Only called from the running replacement's Qt event loop."""
    if not installed() or status not in ("updated", "rollback"):
        return
    try:
        folder = stage_path(Path(sys.executable).resolve().parent, nonce)
        if not (folder / "commit").is_file():
            return
        if status == "updated":
            (folder / "starting").write_text(VERSION, encoding="ascii")
            os.replace(folder / "starting", folder / "started")
            notify("Обновление установлено", f"Media Island {VERSION}")
        else:
            notify("Обновление отменено", "Запущена предыдущая версия.")
    except (OSError, ValueError):
        return

    def cleanup(attempt=0):
        if not clean(folder) and attempt < 18:
            later(1500, lambda: cleanup(attempt + 1))

    later(3500, cleanup)
