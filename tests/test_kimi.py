import json
from pathlib import Path
import tempfile
import unittest

from rawmem.capture import append_capture
from rawmem.kimi import KimiCodeTailer
from rawmem.tailers import TailState


class KimiTests(unittest.TestCase):
    def test_full_records_restart_and_replay_dedupe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "sessions/work/session/agents/main/wire.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text('{"type":"metadata","protocol_version":"1.5"}\n')
            state = TailState(root / "state.json")
            tailer = KimiCodeTailer(root=root)
            self.assertEqual(tailer.poll(state), [])
            record = json.dumps({"type": "future.event", "text": "完整" * 100000, "tool": {"result": "end"}}, ensure_ascii=False)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(record)  # In-flight JSONL must wait for newline.
            self.assertEqual(tailer.poll(state), [])
            with path.open("a", encoding="utf-8") as stream:
                stream.write("\n")
            event = tailer.poll(state)[0]
            self.assertEqual(event["raw_text"], record)
            self.assertEqual(event["payload"]["session_id"], "session")
            state.save()
            self.assertEqual(tailer.poll(TailState(state.path)), [])
            ledger = root / "ledger.jsonl"
            first = append_capture(ledger, event)
            replay = append_capture(ledger, event)
            self.assertEqual(first["event_id"], replay["event_id"])
            self.assertTrue(replay["_capture_duplicate"])

    def test_subagent_and_repeated_identical_events_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for agent in ("main", "agent-0"):
                path = root / f"sessions/work/session/agents/{agent}/wire.jsonl"
                path.parent.mkdir(parents=True)
                path.write_text('{"type":"test","text":"same"}\n' * 2)
            tailer = KimiCodeTailer(root=root, backfill=True)
            events = tailer.poll(TailState(root / "state.json"))
            self.assertEqual(len(events), 4)
            receipts = [append_capture(root / "ledger.jsonl", e)["event_id"] for e in events]
            self.assertEqual(len(set(receipts)), 4)


if __name__ == "__main__":
    unittest.main()
