"""Test the Run entry using a fake registry only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import startup


class StartupTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.exe = Path(folder) / "Моя музыка" / "MediaIsland.exe"
        self.exe.parent.mkdir()
        self.exe.touch()
        self.reg = self.enterContext(patch("startup.winreg"))
        self.reg.REG_SZ = 1
        self.reg.QueryValueEx.side_effect = FileNotFoundError

    def test_enable_and_disable_own_quoted_run_entry(self):
        cmd = f'"{self.exe}" --autostart'
        self.assertEqual(startup.command(self.exe), cmd)
        self.assertFalse(startup.enabled(self.exe))
        self.reg.QueryValueEx.side_effect = [FileNotFoundError(), (cmd, 1)]
        startup.set_enabled(True, self.exe)
        self.reg.CreateKeyEx.assert_called_once_with(
            self.reg.HKEY_CURRENT_USER, startup.RUN_KEY, 0, self.reg.KEY_SET_VALUE)
        self.reg.SetValueEx.assert_called_once_with(
            self.reg.CreateKeyEx.return_value.__enter__.return_value, "Media Island", 0, 1, cmd)
        self.reg.QueryValueEx.side_effect = [(cmd, 1), FileNotFoundError()]
        startup.set_enabled(False, self.exe)
        self.reg.DeleteValue.assert_called_once_with(
            self.reg.OpenKey.return_value.__enter__.return_value, "Media Island")

    def test_does_not_replace_unrelated_command_or_register_missing_file(self):
        with self.assertRaises(OSError):
            startup.set_enabled(True, self.exe.with_name("missing.exe"))
        self.reg.QueryValueEx.side_effect = None
        self.reg.QueryValueEx.return_value = ('"AnotherApp.exe"', 1)
        for state in (True, False):
            with self.assertRaises(OSError):
                startup.set_enabled(state, self.exe)
        self.reg.DeleteValue.assert_not_called()
        self.reg.SetValueEx.assert_not_called()


if __name__ == "__main__":
    unittest.main()
