import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rawmem.desktop import background_main, desktop_command, prepare_config, service_url, set_startup, install_shortcut, RUN_KEY, RUN_NAME


class DesktopTests(unittest.TestCase):
    def test_storage_choice_and_explicit_capture_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "fictional records"
            cfg = prepare_config(folder, startup=True, port=18000)
            # Windows CI may expose TEMP through an 8.3 short-path alias.
            # prepare_config deliberately stores the resolved absolute path.
            self.assertEqual(cfg["ledger"], str(folder.resolve() / "events.jsonl"))
            self.assertFalse((folder / "events.jsonl").exists())
            self.assertTrue(cfg["desktop"]["startup"])
            self.assertFalse(cfg["desktop"]["backfill"])
            self.assertFalse(cfg["daemon"]["tailers"]["clipboard"]["enabled"])
            self.assertFalse(cfg["daemon"]["tailers"]["powershell_history"]["enabled"])
            self.assertFalse(cfg["daemon"]["watch"]["enabled"])
            self.assertTrue(cfg["daemon"]["serve"]["token"])
            self.assertEqual(service_url(cfg, "/check"), "http://127.0.0.1:18000/check")

    def test_packaged_startup_uses_exe_and_explicit_state_directory(self):
        with patch("sys.frozen", True, create=True):
            state = Path("fictional state").resolve()
            cmd = desktop_command(state, background=True, executable=Path("fictional app/rawmem.exe"))
        self.assertEqual(cmd, [str(Path("fictional app/rawmem.exe")), "--state-dir", str(state), "--background"])

    def test_background_without_consent_does_not_create_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(background_main(Path(tmp)), 1)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows registration contract")
    def test_startup_registers_quoted_current_user_command_and_can_remove_it(self):
        from unittest.mock import MagicMock
        import winreg
        key = MagicMock()
        command = [r"C:\fictional app\rawmem.exe", "--background", "--state-dir", r"C:\fictional state"]
        with patch("winreg.CreateKey") as create, patch("winreg.SetValueEx") as write, patch("winreg.DeleteValue") as delete:
            create.return_value.__enter__.return_value = key
            set_startup(True, command)
            create.assert_called_with(winreg.HKEY_CURRENT_USER, RUN_KEY)
            self.assertEqual(write.call_args.args[1], RUN_NAME)
            self.assertIn('"C:\\fictional app\\rawmem.exe"', write.call_args.args[4])
            self.assertIn('"C:\\fictional state"', write.call_args.args[4])
            set_startup(False, command)
            delete.assert_called_once_with(key, RUN_NAME)

    @unittest.skipUnless(os.name == "nt", "Windows shortcut contract")
    def test_shortcut_paths_are_data_not_powershell_code(self):
        from types import SimpleNamespace
        executable = Path("fictional app & notes/rawmem.exe")
        state = Path("fictional user's state")
        with patch("sys.frozen", True, create=True), patch("rawmem.desktop.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            install_shortcut(executable, state)
            script = run.call_args.args[0][-1]
            self.assertNotIn(str(executable), script)
            self.assertNotIn(str(state), script)
            self.assertEqual(run.call_args.kwargs["env"]["RAWMEM_APP"], str(executable))
