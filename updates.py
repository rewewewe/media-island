"""Check the project's public GitHub release and download only the verified Windows ZIP."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

VERSION = "1.5.1"
REPO = "rewewewe/media-island"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"
MANIFEST = f"{RELEASES}/latest/download/MediaIsland-update.json"
ASSET = "MediaIsland-Windows-x64.zip"
HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com",
         "objects.githubusercontent.com", "github-releases.githubusercontent.com"}
MAX_SIZE = 256 * 1024 * 1024
DAY = 86400


class UpdateError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    sha256: str

    @property
    def url(self):
        return f"{RELEASES}/download/v{self.version}/{ASSET}"

    @property
    def filename(self):
        return f"MediaIsland-{self.version}-Windows-x64.zip"


def program_folder():
    source = sys.executable if getattr(sys, "frozen", False) else __file__
    return Path(source).resolve().parent


def version_tuple(text):
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", text):
        raise UpdateError("Не удалось определить версию на GitHub.")
    return tuple(map(int, text.split(".")))


def parse_release(data, installed=VERSION):
    if not isinstance(data, dict) or data.get("prerelease") is not False or data.get("draft") is not False:
        raise UpdateError("Стабильный выпуск недоступен.")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise UpdateError("Не удалось определить версию на GitHub.")
    if version_tuple(tag[1:]) <= version_tuple(installed):
        return None
    for entry in data.get("assets") or ():
        if not isinstance(entry, dict) or entry.get("name") != ASSET or entry.get("state") != "uploaded":
            continue
        size, digest = entry.get("size"), entry.get("digest")
        if type(size) is not int or not 0 < size <= MAX_SIZE:
            break
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            break
        candidate = Release(tag[1:], size, digest[7:])
        if entry.get("browser_download_url") == candidate.url:
            return candidate
    raise UpdateError("Архив Windows ещё не готов или для него нет контрольной суммы.")


class GitHubOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.netloc not in HOSTS:
            raise UpdateError("GitHub вернул неожиданный адрес загрузки.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url, timeout):
    req = Request(url, headers={"User-Agent": f"MediaIsland-Windows/{VERSION}",
                                "Accept": "application/vnd.github+json" if url == LATEST
                                else "application/octet-stream"})
    return build_opener(GitHubOnly()).open(req, timeout=timeout)


def read_release(url, installed):
    with request(url, 12) as response:
        payload = response.read(1024 * 1024 + 1)
    if len(payload) > 1024 * 1024:
        raise UpdateError("Ответ GitHub слишком большой.")
    return parse_release(json.loads(payload), installed)


def check(installed=VERSION):
    try:
        return read_release(LATEST, installed)
    except OSError:
        # Anonymous GitHub API quotas may be shared by an entire network.
        return read_release(MANIFEST, installed)


def download(release, folder, cancel, progress):
    """Use a unique partial file in the destination directory. Never execute a download."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / release.filename
    if target.exists():
        if target.is_file() and target.stat().st_size == release.size:
            with target.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == release.sha256:
                    return target
        raise FileExistsError("Choose another directory")
    temp = None
    received = 0
    digest = hashlib.sha256()
    start = time.monotonic()
    try:
        if cancel.is_set():
            raise Cancelled()
        with tempfile.NamedTemporaryFile(dir=folder, delete=False, prefix=".island-", suffix=".part") as f:
            temp = Path(f.name)
            with request(release.url, 35) as response:
                while True:
                    if cancel.is_set():
                        raise Cancelled()
                    if time.monotonic() - start > 1200:
                        raise UpdateError("Загрузка заняла слишком много времени. Повторите попытку.")
                    block = response.read(128 * 1024)
                    if not block:
                        break
                    received += len(block)
                    if received > release.size:
                        raise UpdateError("Размер архива отличается от данных GitHub.")
                    digest.update(block)
                    f.write(block)
                    progress(received)
        if received != release.size or digest.hexdigest() != release.sha256:
            raise UpdateError("Архив не прошёл проверку. Попробуйте скачать его ещё раз.")
        if cancel.is_set():
            raise Cancelled()
        # On Windows rename fails if the destination appeared during the transfer.
        os.rename(temp, target)
        temp = None
        return target
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class Transfer:
    """One background operation at a time. The UI polls simple immutable results."""
    def __init__(self):
        self.cancel = threading.Event()
        self.received = 0
        self.result = None
        self.phase = "download"

    def start(self, release=None, folder=None, install=False):
        def run():
            try:
                if release is None:
                    result = ("checked", check())
                else:
                    def progress(value):
                        self.received = value
                    if install:
                        from installer import prepare
                        result = ("prepared", prepare(release, self, progress))
                    else:
                        result = ("saved", download(release, folder, self.cancel, progress))
            except Cancelled:
                result = ("cancelled", None)
            except UpdateError as e:
                result = ("error", str(e))
            except (FileExistsError, PermissionError, NotADirectoryError):
                result = (("error", "Не удалось подготовить замену файла. Плеер продолжает работать.")
                          if install else ("folder", "Не удалось записать файл. Выберите другую папку."))
            except Exception:
                result = ("error", "Не удалось завершить запрос. Проверьте соединение и место на диске.")
            if self.cancel.is_set() and result[0] == "prepared":
                from installer import cancel_prepared
                cancel_prepared(result[1])
            self.result = ("cancelled", None) if self.cancel.is_set() else result
        threading.Thread(target=run, daemon=True, name="GitHub update").start()
