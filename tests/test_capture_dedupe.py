import concurrent.futures
import tempfile
import unittest
from pathlib import Path

from rawmem.capture import append_capture
from rawmem.ledger import build_event, read_events, verify_ledger


class CaptureDedupeTests(unittest.TestCase):
    def test_page_retry_survives_index_rebuild_and_changed_content_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "events.jsonl"
            def page(text, url="https://example.test/fictional"):
                return build_event(source="browser", event_type="web_page", raw_text=text, payload={"url": url})
            first = append_capture(ledger, page("fictional page"))
            self.assertEqual(first["event_id"], append_capture(ledger, page("fictional page"))["event_id"])
            ledger.with_name(ledger.name + ".capture.sqlite3").unlink()
            self.assertTrue(append_capture(ledger, page("fictional page"))["_capture_duplicate"])
            append_capture(ledger, page("edited page"))
            append_capture(ledger, page("fictional page", "https://example.test/another"))
            self.assertEqual(len(read_events(ledger)), 3)
            self.assertTrue(verify_ledger(ledger).valid)

    def test_shared_record_identity_dedupes_across_channels_but_not_different_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "events.jsonl"
            def event(channel, record, text="yes"):
                return build_event(source=channel, event_type="agent_user_turn", raw_text=text,
                    payload={"record_identity": {"provider": "fictional", "conversation": "session-one", "record": record}})
            first = append_capture(ledger, event("local", "message-one"))
            self.assertEqual(first["event_id"], append_capture(ledger, event("browser", "message-one"))["event_id"])
            append_capture(ledger, event("local", "message-two"))
            append_capture(ledger, event("local", "message-one", "edited"))
            self.assertEqual(len(read_events(ledger)), 3)

    def test_concurrent_clicks_append_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "events.jsonl"
            def capture(_):
                return append_capture(ledger, build_event(source="browser", event_type="web_page", raw_text="same page",
                    payload={"url": "https://example.test/fictional"}))["event_id"]
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                ids = list(pool.map(capture, range(8)))
            self.assertEqual(len(set(ids)), 1)
            self.assertEqual(len(read_events(ledger)), 1)

    def test_unidentified_identical_text_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "events.jsonl"
            for _ in range(2):
                append_capture(ledger, build_event(source="manual", event_type="note", raw_text="yes"))
            self.assertEqual(len(read_events(ledger)), 2)
