"""Update integrity and rollback tests using temporary files, no real app starts."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile

import installer
from package_windows import package
from updates import Release, UpdateError


def payload():
    return b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\x00\x00\x64\x86"


class Installation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = installer.stage_path(self.root, "a" * 32)
        self.folder.mkdir()
        self.app = self.root / installer.APP
        self.app.write_bytes(b"previous")
        self.helper = self.folder / installer.HELPER
        self.helper.write_bytes(self.app.read_bytes())
        self.archive = self.folder / "test.zip"
        self.next = self.folder / "next.exe"

    def make_archive(self, names, contents):
        with zipfile.ZipFile(self.archive, "w") as archive:
            for name in names:
                archive.writestr(name, contents)
        return Release("9.1.0", self.archive.stat().st_size, installer.sha(self.archive))

    def test_extract_only_known_file(self):
        release = self.make_archive([installer.MEMBER, "../outside", "other.exe"], payload())
        installer.extract(self.archive, release, self.next)
        self.assertEqual(self.next.read_bytes(), payload())
        self.assertFalse((self.root / "outside").exists())
        self.assertFalse((self.folder / "other.exe").exists())

    def test_duplicate_executables_and_invalid_header(self):
        release = self.make_archive([installer.MEMBER, installer.MEMBER.lower()], payload())
        with self.assertRaises(UpdateError):
            installer.extract(self.archive, release, self.next)
        release = self.make_archive([installer.MEMBER], b"not a program")
        with self.assertRaises(UpdateError):
            installer.extract(self.archive, release, self.next)
        self.assertEqual(self.app.read_bytes(), b"previous")

    def test_archive_changed_after_download(self):
        release = self.make_archive([installer.MEMBER], payload())
        self.archive.write_bytes(b"x" * release.size)
        with self.assertRaises(UpdateError):
            installer.extract(self.archive, release, self.next)
        self.assertFalse(self.next.exists())

    def test_windows_package_has_one_entry_point_and_can_be_installed(self):
        self.app.write_bytes(payload())
        archive = package(self.root)
        with zipfile.ZipFile(archive) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual([name for name in z.namelist() if not name.endswith(".txt")],
                             [installer.MEMBER])
            self.assertIn("Media Island/licenses/Components.txt", z.namelist())
        release = Release("1.8.0", archive.stat().st_size, installer.sha(archive))
        installer.extract(archive, release, self.next)
        self.assertEqual(self.next.read_bytes(), self.app.read_bytes())

    def test_update_cannot_escape_directory(self):
        for bad in (".", "..", "a" * 31, "a" * 30 + "\\x", "/tmp", "a" * 33):
            with self.assertRaises(ValueError):
                installer.stage_path(self.root, bad)
        self.assertFalse(installer.clean(self.root))
        self.assertTrue(self.app.exists())

    def test_requires_user_commit_and_live_helper(self):
        proc = Mock()
        proc.poll.return_value = None
        self.assertFalse(installer.commit((self.folder, proc)))
        (self.folder / "ready").touch()
        self.assertTrue(installer.commit((self.folder, proc)))
        self.assertFalse(installer.commit((self.folder, proc)))

    def test_success_requires_matching_acknowledgement(self):
        self.next.write_bytes(payload())
        def started(target, flag, nonce, status):
            self.assertEqual(status, "updated")
            (self.folder / "started").write_text("9.1.0")
            return Mock(poll=lambda: None)
        with patch("installer.launch", side_effect=started):
            self.assertTrue(installer.switch(self.folder, self.app, "9.1.0", installer.sha(self.next)))
        self.assertEqual(self.app.read_bytes(), payload())

    def test_bad_launch_restores_previous_binary_and_restarts(self):
        self.next.write_bytes(payload())
        for_failure = Mock(poll=lambda: 1)
        with patch("installer.launch", return_value=for_failure) as run:
            self.assertFalse(installer.switch(self.folder, self.app, "9.1.0", installer.sha(self.next)))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[-1], "rollback")
        self.assertEqual(self.app.read_bytes(), b"previous")

    def test_changed_candidate_never_installed(self):
        self.next.write_bytes(payload())
        with patch("installer.launch") as run:
            self.assertFalse(installer.switch(self.folder, self.app, "9.1.0", "0" * 64))
        self.assertEqual(self.app.read_bytes(), b"previous")
        self.assertEqual(run.call_args.args[-1], "rollback")

    def test_start_new_bootloader_environment(self):
        with patch("installer.subprocess.Popen") as popen:
            installer.launch(self.app, "--finish-update", "a" * 32, "updated")
        self.assertEqual(popen.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertEqual(popen.call_args.args[0][0], str(self.app))
