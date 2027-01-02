"""Temporary test keys only. Never change real Windows notification preferences."""
import os
import subprocess
import sys
import time
import unittest
import uuid
import winreg as reg

from banners import BANNER, Overrides, value


class BannerTests(unittest.TestCase):
    def setUp(self):
        self.base = r"Software\MediaIslandTest-" + uuid.uuid4().hex
        self.path = self.base + r"\Apps"
        self.journal = self.base + r"\Backup"
        self.guard = Overrides(self.path, self.journal)
        self.names = []
        self.sender("Default")
        self.sender("On", 1)
        self.sender("Off", 0)

    def tearDown(self):
        keys = [self.path + "\\" + name for name in self.names]
        for path in keys + [self.path, self.journal, self.base]:
            try:
                reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
            except FileNotFoundError:
                pass

    def sender(self, name, banner=None, **options):
        with reg.CreateKey(reg.HKEY_CURRENT_USER, self.path + "\\" + name) as key:
            if name not in self.names:
                self.names.append(name)
            if banner is not None:
                options[BANNER] = banner
            for key_name, setting in options.items():
                reg.SetValueEx(key, key_name, 0, reg.REG_DWORD, setting)

    def read(self, name, entry=BANNER):
        with reg.OpenKey(reg.HKEY_CURRENT_USER, self.path + "\\" + name) as key:
            return value(key, entry)

    def test_roundtrip_and_new_sender(self):
        self.assertFalse(self.guard.pending())
        self.assertTrue(self.guard.apply())
        self.assertTrue(self.guard.pending())
        self.assertEqual(self.read("On"), 0)
        self.assertEqual(self.read("Default"), 0)
        self.sender("New")
        self.assertTrue(self.guard.apply())
        self.assertEqual(self.read("New"), 0)
        self.assertTrue(self.guard.restore())
        self.assertIsNone(self.read("Default"))
        self.assertIsNone(self.read("New"))
        self.assertEqual(self.read("On"), 1)
        self.assertEqual(self.read("Off"), 0)
        self.assertFalse(self.guard.pending())

    def test_recover_after_interruption_and_respect_external_edits(self):
        self.guard.apply()
        self.sender("Default", 1)
        self.guard.apply()
        self.guard.apply()
        self.assertEqual(self.read("Default"), 1)
        other = Overrides(self.path, self.journal)
        self.assertTrue(other.restore())
        self.assertFalse(other.pending())
        self.assertEqual(self.read("Default"), 1)
        self.assertEqual(self.read("On"), 1)
        self.assertEqual(self.read("Off"), 0)

    def test_skip_disabled_unsupported_or_banner_only_apps(self):
        self.sender("NoHistory", 1, ShowInActionCenter=0)
        self.sender("Unknown", 8)
        self.sender("Disabled", Enabled=0)
        self.assertFalse(self.guard.apply())
        self.assertEqual(self.read("NoHistory"), 1)
        self.assertEqual(self.read("NoHistory", "ShowInActionCenter"), 0)
        self.assertIsNone(self.read("Disabled"))
        self.assertEqual(self.read("Disabled", "Enabled"), 0)
        self.assertEqual(self.read("Unknown"), 8)
        self.assertTrue(self.guard.restore())

    def test_no_resurrection_of_removed_app(self):
        self.guard.apply()
        reg.DeleteKey(reg.HKEY_CURRENT_USER, self.path + r"\On")
        self.assertTrue(self.guard.restore())
        with self.assertRaises(FileNotFoundError):
            self.read("On")

    def test_stalled_or_disconnected_widget_releases_overrides(self):
        run = ("import banners as b; "
               f"data=b.Overrides({self.path!r}, {self.journal!r}); "
               f"raise SystemExit(b.guard(data, 'Test{os.getpid()}', 1))")
        for stall in (False, True):
            with subprocess.Popen([sys.executable, "-c", run], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, bufsize=0) as proc:
                proc.stdin.write(b"+")
                for _ in range(60):
                    if self.read("Default") == 0 or proc.poll() is not None:
                        break
                    time.sleep(.04)
                self.assertEqual(self.read("Default"), 0)
                if not stall:
                    proc.stdin.close()
                self.assertEqual(proc.wait(timeout=7), 0)
                self.assertEqual(proc.stdout.read(), b"+")
                self.assertIsNone(self.read("Default"))
                self.assertEqual(self.read("On"), 1)
                self.assertFalse(self.guard.pending())
