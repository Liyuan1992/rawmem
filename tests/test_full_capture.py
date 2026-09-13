"""Synthetic regressions for recording completeness, independent of read budgets."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from rawmem.config import default_global_config
from rawmem.daemon import build_tasks
from rawmem.ledger import read_events
from rawmem.tailers import ClaudeCodeTailer, CodexTailer, CursorTailer, DeepSeekHarnessTailer, TailState, read_new_lines
from rawmem.web_capture import create_capture_server


class FullCaptureTests(unittest.TestCase):
    def test_all_transcript_parsers_keep_long_unicode_with_legacy_limits(self):
        text = "虚构资料 🌳\n" * 10000 + "END-OF-RECORD"
        cases = [
            (ClaudeCodeTailer(max_chars=1), {"type": "user", "message": {"content": text}}),
            (CodexTailer(max_chars=1), {"type": "event_msg", "payload": {"type": "user_message", "message": text}}),
            (CursorTailer(max_chars=1), {"role": "user", "content": text}),
            (DeepSeekHarnessTailer(max_chars=1), {"type": "user/message", "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": text}]}}),
        ]
        for parser, payload in cases:
            with self.subTest(source=parser.name):
                event = parser.parse_line(json.dumps(payload), {"meta": {}}, Path("fictional.jsonl"))
                self.assertEqual(event["raw_text"], text)
                self.assertFalse(event["payload"]["truncated"])

    def test_oversized_line_and_incomplete_utf8_record_do_not_advance_early(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fictional.jsonl"
            text = json.dumps({"text": "假" * 10000}, ensure_ascii=False)
            raw = text.encode("utf-8")
            path.write_bytes(raw[:-1])
            entry = {"offset": 0}
            self.assertEqual(read_new_lines(path, entry, max_bytes=17), [])
            self.assertEqual(entry["offset"], 0)
            with path.open("ab") as handle:
                handle.write(raw[-1:] + b"\n" + b'{"next":true}\n')
            self.assertEqual(read_new_lines(path, entry, max_bytes=17), [text])
            self.assertEqual(read_new_lines(path, entry, max_bytes=17), ['{"next":true}'])
            self.assertEqual(read_new_lines(path, entry, max_bytes=17), [])

    def test_http_capture_over_old_transport_limit_is_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "events.jsonl"
            server = create_capture_server(port=0, ledger_path=ledger, token="fictional-token")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                text = "原始资料" * 100000 + "THE-END"
                request = Request(f"http://127.0.0.1:{server.server_port}/capture", data=json.dumps({"source": "browser", "raw_text": text}, ensure_ascii=False).encode(), headers={"X-Rawmem-Token": "fictional-token"})
                with urlopen(request, timeout=15) as response:
                    self.assertTrue(json.load(response)["ok"])
                self.assertEqual(read_events(ledger)[0]["raw_text"], text)
                with urlopen(f"http://127.0.0.1:{server.server_port}/connect", timeout=5) as response:
                    self.assertNotIn(b"fictional-token", response.read())
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)

    def test_failed_append_retries_same_source_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "source" / "project"
            root.mkdir(parents=True)
            (root / "session.jsonl").write_text(json.dumps({"type": "user", "message": {"content": "fictional intact text"}}) + "\n", encoding="utf-8")
            cfg = default_global_config()
            for source in cfg["daemon"]["tailers"].values():
                source["enabled"] = False
            cfg["daemon"]["tailers"]["claude_code"].update(enabled=True, root=str(root.parent))
            state = TailState(base / "state.json")
            tasks = build_tasks(cfg, ledger=base / "events.jsonl", state=state, backfill=True)
            with patch("rawmem.daemon.append_event", side_effect=OSError("fictional disk failure")):
                tasks[0].tick(100)
            self.assertIsNotNone(tasks[0].last_error)
            tasks[0].tick(200)
            self.assertIsNone(tasks[0].last_error)
            self.assertEqual(read_events(base / "events.jsonl")[0]["raw_text"], "fictional intact text")
