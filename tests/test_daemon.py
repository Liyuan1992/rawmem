from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rawmem.config import default_global_config, deep_merge, load_global_config, write_global_config
from rawmem.daemon import run_daemon
from rawmem.ledger import read_events, verify_ledger


class ConfigTests(unittest.TestCase):
    def test_deep_merge_overrides_nested_keys(self) -> None:
        merged = deep_merge(
            default_global_config(),
            {"daemon": {"serve": {"port": 9999}, "tailers": {"clipboard": {"enabled": False}}}},
        )
        self.assertEqual(merged["daemon"]["serve"]["port"], 9999)
        self.assertEqual(merged["daemon"]["serve"]["host"], "127.0.0.1")
        self.assertFalse(merged["daemon"]["tailers"]["clipboard"]["enabled"])
        self.assertTrue(merged["daemon"]["tailers"]["claude_code"]["enabled"])

    def test_load_global_config_without_file_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = load_global_config(Path(tmp) / "missing.json")
            self.assertEqual(config["schema"], "rawmem.config.v2")
            self.assertFalse(config["daemon"]["tailers"]["clipboard"]["enabled"])
            self.assertFalse(config["daemon"]["tailers"]["deepseek_harness"]["enabled"])
            self.assertTrue(config["daemon"]["serve"]["require_token"])
            self.assertIsNone(config["daemon"]["serve"]["token"])

    def test_write_global_config_can_toggle_clipboard_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            write_global_config(path, include_clipboard=True)
            config = load_global_config(path)
            self.assertTrue(config["daemon"]["tailers"]["clipboard"]["enabled"])
            self.assertIsInstance(config["daemon"]["serve"]["token"], str)
            write_global_config(path, disable_clipboard=True)
            self.assertFalse(load_global_config(path)["daemon"]["tailers"]["clipboard"]["enabled"])


class DaemonOnceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._old_home = os.environ.get("RAWMEM_HOME")
        os.environ["RAWMEM_HOME"] = str(self.home)

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("RAWMEM_HOME", None)
        else:
            os.environ["RAWMEM_HOME"] = self._old_home
        self._tmp.cleanup()

    def _config(self, claude_root: Path) -> dict:
        config = default_global_config()
        daemon = config["daemon"]
        daemon["serve"]["enabled"] = False
        daemon["tailers"]["claude_code"]["root"] = str(claude_root)
        daemon["tailers"]["codex"]["enabled"] = False
        daemon["tailers"]["cursor"]["enabled"] = False
        daemon["tailers"]["powershell_history"]["enabled"] = False
        daemon["tailers"]["clipboard"]["enabled"] = False
        return config

    def test_once_baselines_then_captures_new_turns(self) -> None:
        claude_root = self.home / "claude-projects"
        project = claude_root / "demo"
        project.mkdir(parents=True)
        transcript = project / "s.jsonl"
        line = {
            "type": "user",
            "message": {"role": "user", "content": "old"},
            "cwd": str(project),
            "sessionId": "s1",
            "timestamp": "t",
        }
        transcript.write_text(json.dumps(line) + "\n", encoding="utf-8")
        config = self._config(claude_root)

        self.assertEqual(run_daemon(once=True, serve=False, config=config), 0)
        ledger = self.home / "events.jsonl"
        self.assertEqual(read_events(ledger), [])

        line["message"]["content"] = "new turn after baseline"
        with transcript.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
        self.assertEqual(run_daemon(once=True, serve=False, config=config), 0)
        events = read_events(ledger)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["raw_text"], "new turn after baseline")
        self.assertEqual(events[0]["source"], "claude-code")

        status = json.loads((self.home / "daemon-status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["ledger"], str(ledger))
        self.assertTrue(any(task["name"] == "claude-code" for task in status["tasks"]))
        self.assertIn("source_coverage", status)
        self.assertGreaterEqual(status["source_coverage"]["tracked_files"], 1)

    def test_project_allowlist_skips_disallowed_tailer_events(self) -> None:
        claude_root = self.home / "claude-projects"
        project = claude_root / "blocked-project"
        project.mkdir(parents=True)
        transcript = project / "s.jsonl"
        transcript.write_text(
            json.dumps(
                {
                    "type": "user",
                    "message": {"role": "user", "content": "should be skipped"},
                    "cwd": str(project),
                    "sessionId": "s1",
                    "timestamp": "t",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        config = self._config(claude_root)
        config["privacy"]["project_allowlist"] = ["allowed-*"]
        self.assertEqual(run_daemon(once=True, serve=False, backfill=True, config=config), 0)
        self.assertEqual(read_events(self.home / "events.jsonl"), [])
        status = json.loads((self.home / "daemon-status.json").read_text(encoding="utf-8"))
        claude = next(task for task in status["tasks"] if task["name"] == "claude-code")
        self.assertEqual(claude["skipped"], 1)

    def test_codex_cli_restart_preserves_checkpoint_and_mirror_dedupe(self) -> None:
        source = self.home / "synthetic-codex"
        source.mkdir()
        rollout = source / "rollout.jsonl"
        config = self._config(self.home / "unused-claude")
        config["daemon"]["tailers"]["claude_code"]["enabled"] = False
        config["daemon"]["tailers"]["codex"].update(enabled=True, root=str(source))
        (self.home / "config.json").write_text(json.dumps(config), encoding="utf-8")

        def append(record: dict) -> None:
            with rollout.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")

        def message(role: str, text: str, timestamp: str) -> dict:
            return {"type": "response_item", "timestamp": timestamp,
                    "payload": {"type": "message", "role": role,
                                "content": [{"type": "text", "text": text}]}}

        def restart() -> None:
            env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
            result = subprocess.run(
                [sys.executable, "-m", "rawmem", "daemon", "--once", "--no-serve"],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        append({"type": "session_meta", "payload": {
            "id": "fictional-restart-session", "cwd": str(source)}})
        append(message("user", "old history stays out", "2026-01-01T00:00:00Z"))
        restart()
        ledger = self.home / "events.jsonl"
        self.assertEqual(read_events(ledger), [])
        append(message("user", "new question", "2026-01-01T00:00:01Z"))
        append(message("assistant", "new answer", "2026-01-01T00:00:02Z"))
        restart()
        events = read_events(ledger)
        self.assertEqual([e["raw_text"] for e in events], ["new question", "new answer"])
        self.assertEqual([e["event_type"] for e in events],
                         ["agent_user_turn", "agent_assistant_turn"])
        self.assertTrue(all(e["payload"]["session_id"] == "fictional-restart-session" for e in events))
        append({"type": "event_msg", "timestamp": "2026-01-01T00:00:02.100Z",
                "payload": {"type": "agent_message", "message": "new answer"}})
        restart()
        self.assertEqual(read_events(ledger), events)
        append(message("assistant", "new answer", "2026-01-01T00:00:04Z"))
        restart()
        self.assertEqual([e["raw_text"] for e in read_events(ledger)],
                         ["new question", "new answer", "new answer"])
        self.assertTrue(verify_ledger(ledger).valid)

    def test_watch_task_records_changes(self) -> None:
        claude_root = self.home / "claude-projects"
        claude_root.mkdir(parents=True)
        watch_root = self.home / "workspace"
        watch_root.mkdir()
        (watch_root / "a.txt").write_text("hello", encoding="utf-8")
        config = self._config(claude_root)
        config["daemon"]["watch"] = {
            "enabled": True,
            "roots": [str(watch_root)],
            "interval_seconds": 1,
            "ignore_globs": [],
        }
        self.assertEqual(run_daemon(once=True, serve=False, config=config), 0)
        events = read_events(self.home / "events.jsonl")
        self.assertTrue(any(event["event_type"] == "watch_baseline" for event in events))


if __name__ == "__main__":
    unittest.main()
