import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from rawmem.cline import ClineTailer
from rawmem.opencode import OpenCodeTailer
from rawmem.tailers import TailState
from rawmem.capture import append_capture


class SnapshotTests(unittest.TestCase):
    def test_opencode_updates_and_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = sqlite3.connect(root / "opencode.db")
            try:
                for table in ("message", "part"):
                    db.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY,session_id TEXT,data TEXT)")
                db.execute("INSERT INTO part VALUES ('p','s','old')")
                db.commit()
                tailer = OpenCodeTailer(root=root)
                state = TailState(root / "state.json")
                self.assertEqual(tailer.poll(state), [])
                large = "完整" * 50000
                db.execute("UPDATE part SET data=?", (large,))
                db.commit()
                before = (root / "opencode.db").read_bytes()
                event = tailer.poll(state)[0]
                self.assertEqual(json.loads(event["raw_text"])["data"], large)
                self.assertEqual((root / "opencode.db").read_bytes(), before)
                self.assertEqual(tailer.poll(state), [])
                first = append_capture(root / "ledger.jsonl", event)
                replay = append_capture(root / "ledger.jsonl", event)
                self.assertEqual(first["event_id"], replay["event_id"])
            finally:
                db.close()

    def test_cline_partial_rewrite_full_snapshot_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "sessions/session/session.messages.json"
            file.parent.mkdir(parents=True)
            file.write_text('{"sessionId":"session","messages":[]}')
            state = TailState(root / "state.json")
            tailer = ClineTailer(root=root)
            self.assertEqual(tailer.poll(state), [])
            file.write_text('{"messages":')
            self.assertEqual(tailer.poll(state), [])
            text = json.dumps({"sessionId":"session", "messages":[{"role":"assistant","content":"x"*100000}],"system_prompt":"preserve"})
            file.write_text(text)
            self.assertEqual(tailer.poll(state)[0]["raw_text"], text)
            state.save()
            self.assertEqual(tailer.poll(TailState(state.path)), [])

    def test_new_source_after_empty_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tailer = ClineTailer(root=root)
            state = TailState(root / "state.json")
            tailer.poll(state)
            path = root / "tasks/task/ui_messages.json"
            path.parent.mkdir(parents=True)
            path.write_text('[{"text":"synthetic"}]')
            self.assertEqual(len(tailer.poll(state)), 1)
