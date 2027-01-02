"""Local, deterministic update checks without contacting GitHub."""
import hashlib
import ssl
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from updates import (ASSET, Cancelled, GitHubOnly, LATEST, MANIFEST, Release, UpdateError,
                     check, download, parse_release)


def metadata(version="1.10.0", payload=b"zip"):
    release = Release(version, len(payload), hashlib.sha256(payload).hexdigest())
    return {"draft": False, "prerelease": False, "tag_name": "v" + version, "assets": [
        {"name": ASSET, "size": len(payload), "state": "uploaded",
         "digest": "sha256:" + release.sha256, "browser_download_url": release.url}]}


class UpdateChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.cancel = threading.Event()
        self.progress = []
        self.release = parse_release(metadata(), "1.9.9")

    def get(self, data):
        with patch("updates.request", return_value=BytesIO(data)):
            return download(self.release, self.folder, self.cancel, self.progress.append)

    def test_numeric_version_and_no_downgrades(self):
        self.assertEqual(self.release.version, "1.10.0")
        for version in ("1.10.0", "2.0.0"):
            self.assertIsNone(parse_release(metadata(), version))
        for bad in ("v1.2.3-beta", "1.2.0", "v../app", "v1.2.-1"):
            with self.assertRaises(UpdateError):
                parse_release(dict(metadata(), tag_name=bad))

    def test_https_context_requires_verification(self):
        context = ssl.create_default_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_draft_prerelease_and_unexpected_assets(self):
        for item in (dict(metadata(), draft=True), dict(metadata(), prerelease=True)):
            with self.assertRaises(UpdateError):
                parse_release(item)
        for key, value in (("name", "some.exe"), ("digest", ""), ("size", -1),
                           ("state", "open"), ("browser_download_url", "https://example.org")):
            item = metadata()
            item["assets"][0][key] = value
            with self.assertRaises(UpdateError):
                parse_release(item)

    def test_forbidden_redirect(self):
        for url in ("http://github.com/x", "https://example.org", "https://github.com.evil.example"):
            with self.assertRaises(UpdateError):
                GitHubOnly().redirect_request(None, None, 302, "", None, url)

    def test_alternate_release_metadata_on_api_limit(self):
        with patch("updates.read_release", side_effect=[OSError(), self.release]) as reader:
            self.assertEqual(check(), self.release)
            self.assertEqual([call.args[0] for call in reader.call_args_list], [LATEST, MANIFEST])

    def test_verified_download_and_reuse(self):
        path = self.get(b"zip")
        self.assertEqual(path.read_bytes(), b"zip")
        self.assertEqual(self.progress, [3])
        self.assertEqual(self.get(b"unused"), path)
        self.assertEqual(self.progress, [3])

    def test_wrong_digest_or_size_leaves_no_files(self):
        for payload in (b"bad", b"zi", b"more"):
            with self.assertRaises(UpdateError):
                self.get(payload)
            self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancellation_between_writes(self):
        self.progress = type("Progress", (), {"append": lambda _, n: self.cancel.set()})()
        with self.assertRaises(Cancelled):
            self.get(b"zip")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_preserve_existing_nonmatching_file(self):
        path = self.folder / self.release.filename
        path.write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            self.get(b"zip")
        self.assertEqual(path.read_bytes(), b"old")
