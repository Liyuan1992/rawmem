"""Fictional inputs and independent receipt expectations for the v1 observer."""
from __future__ import annotations

import gzip
import io
import json
import os
import random
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from rawmem import capture_health as health
from rawmem.cli import main
from rawmem.config import default_global_config
from rawmem.daemon import run_daemon
from rawmem.diagnostics import check_observer
from rawmem.ledger import append_event, build_event
from rawmem.reconcile import Reconciler, load_scope, read_json


def encoded(row):
    return (json.dumps(row, ensure_ascii=False) + "\n").encode()


def store(path, data):
    path.write_bytes(encoded(data))


def message(text, role="user", **claims):
    return dict(type="response_item", payload=dict(type="message", role=role,
                content=[dict(type="text", text=text)], **claims))


def completion(text, **fields):
    return dict(type="event_msg", payload=dict(type="item_completed", item=dict(
        type="AgentMessage", text=text, **fields)))


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


class CheckTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name).resolve()
        self.home, self.root = self.base / "app", self.base / "session"
        self.root.mkdir()
        self.home.mkdir()
        # Restoring the entire environment on Windows can remove empty Git
        # environment values inherited from the host. Touch only these keys.
        for name in ("RAWMEM_HOME", "RAWMEM_LEDGER"):
            if name in os.environ:
                self.addCleanup(os.environ.__setitem__, name, os.environ[name])
            else:
                self.addCleanup(os.environ.pop, name, None)
        os.environ["RAWMEM_HOME"] = str(self.home)
        os.environ.pop("RAWMEM_LEDGER", None)
        self.ledger = self.home / "events.jsonl"
        self.config = default_global_config()
        self.config["ledger"] = str(self.ledger)
        for opt in self.config["daemon"]["tailers"].values():
            opt["enabled"] = False
        self.config["daemon"]["serve"]["enabled"] = False
        self.config["daemon"]["tailers"]["codex"].update(enabled=True, root=str(self.root))
        self.save_config()
        self.transcript = self.root / "fiction.jsonl"
        store(self.transcript, dict(type="session_meta", payload={"id": "fiction"}))
        self.at = self.transcript.stat().st_size
        self.cursor()
        self.beat(time.time())

    def save_config(self):
        store(self.home / "config.json", self.config)

    def beat(self, now, source_time=None):
        store(self.home / "daemon-status.json", {
            "schema": "rawmem.daemon_status.v1", "updated_ts": iso(now), "ledger": str(self.ledger),
            "tasks": [{"name": "codex", "interval_seconds": 20, "runs": 5, "last_error": None,
                       "last_run_ts": iso(now if source_time is None else source_time)}],
        })

    def cursor(self, offset=None):
        size = self.transcript.stat().st_size if offset is None else offset
        store(self.home / "tailer-state.json", dict(schema="rawmem.tailer_state.v1", tailers={
            "codex": {"files": {str(self.transcript): {"offset": size}}, "initialized": True}}))

    def write(self, obj):
        with self.transcript.open("ab") as f:
            offset = f.tell()
            f.write(encoded(obj))
        return offset

    def receipt(self, text, offset=None, sid="fiction", role="user", **payload):
        where = dict(path=str(self.transcript), offset=self.at if offset is None else offset)
        append_event(self.ledger, build_event(source="codex", event_type="agent_" + role + "_turn",
            raw_text=text, project="demo", payload=dict(source_record=where, session_id=sid, **payload)))

    def scan(self):
        return Reconciler(load_scope()).scan()[0]["sources"]["codex"]

    def test_repeated_equal_text_is_per_position_with_late_receipt(self):
        first = self.write(message("Repeated 🌏"))
        second = self.write(message("Repeated 🌏"))
        self.receipt("Repeated 🌏", first)
        self.cursor()
        checker = Reconciler(load_scope())
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.base.rglob("*") if p.is_file()}
        result, proof = checker.scan()
        self.assertEqual(result["sources"]["codex"]["positions"], {"confirmed": 1, "no_receipt": 1})
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.base.rglob("*") if p.is_file()})
        self.assertNotIn("Repeated", json.dumps(proof))
        self.assertNotIn(str(self.transcript.name), json.dumps(proof))
        self.receipt("Repeated 🌏", second)
        result, _ = checker.scan(full=False)
        self.assertEqual(result["sources"]["codex"]["positions"], {"confirmed": 2})
        self.receipt("Repeated 🌏", second)
        result, _ = checker.scan(full=False)
        self.assertEqual(result["sources"]["codex"]["positions"], {"confirmed": 1, "duplicate_position": 1})

    def test_does_not_use_capture_parser_or_its_dedupe_heuristic(self):
        a = self.write(message("echo"))
        self.write({"type": "event_msg", "payload": {"type": "user_message", "message": "echo"}})
        self.write(completion("later", delivery="async"))
        self.write(completion("ordinary"))
        self.receipt("echo", a)
        self.cursor()
        with patch("rawmem.tailers.CodexTailer.parse_line", side_effect=AssertionError), \
                patch("rawmem.tailers.CodexTailer.discover", side_effect=AssertionError):
            self.assertEqual(self.scan()["positions"], dict(confirmed=1, no_receipt=1,
                async_without_receipt=1, completion_unresolved=1))

    def test_generated_omissions_swaps_repetitions_and_unrelated_events(self):
        rng = random.Random(438)
        expected = {}
        for _ in range(180):
            text = rng.choice(["same", " ", "another", "λ\n🌏", "same"])
            offset = self.write(message(text))
            if not text.strip():
                continue
            category = rng.choice(["confirmed", "body_mismatch", "identity_conflict", "no_receipt"])
            expected[category] = expected.get(category, 0) + 1
            if category != "no_receipt":
                self.receipt(text + ("x" if category == "body_mismatch" else ""), offset,
                             sid="elsewhere" if category == "identity_conflict" else "fiction")
        self.cursor()
        self.assertEqual(self.scan()["positions"], expected)

    def test_conflicting_headers_nested_fields_and_old_bodies_cannot_pass(self):
        self.write(message("one", thread_id="other"))
        self.receipt("one")
        row = message("two", turn_id="turn-1")
        row["payload"]["content"][0]["turnId"] = "turn-2"
        self.receipt("two", self.write(row))
        self.receipt("three", self.write(message("three", id="a", message_id="b")))
        self.write(dict(type="session_meta", payload={"id": "new"}))
        self.receipt("four", self.write(message("four")), sid="new")
        self.receipt("earlier", self.write(message("changed")))
        self.receipt("six", self.write(message("six")), role="assistant")
        self.receipt("seven", self.write(message("seven")), truncated=True)
        pos = self.scan()["positions"]
        self.assertEqual(pos, dict(identity_conflict=4, body_mismatch=1, metadata_mismatch=1, truncated=1))

    def test_inheritance_and_unresolved_session_remain_visible(self):
        store(self.transcript, dict(type="session_meta", payload={"id": "fiction", "subagent_history_start_ordinal": 2}))
        self.receipt("inherited", self.write(message("inherited")))
        self.receipt("current", self.write(message("current")))
        self.assertEqual(self.scan()["positions"], dict(ownership_unresolved=1, confirmed=1))

    def test_unknown_schema_invalid_bytes_and_partial_tail_are_not_silence(self):
        self.receipt("ok", self.write(message("ok")))
        self.write({"type": "future", "payload": {}})
        with self.transcript.open("ab") as f:
            f.write(b'{"type":"future","type":"future"}\n\xff\n{"unclosed":')
        self.cursor()
        group = self.scan()
        self.assertEqual(group["flags"], dict(unknown_record=1, invalid_or_unknown=2, partial_tail=1))
        self.assertEqual(group["inventory"]["past_end"], 1)

    def test_cut_ledger_and_valid_prefix_rollback_with_fresh_heartbeat(self):
        self.receipt("one", self.write(message("one")))
        first = self.ledger.read_bytes()
        self.receipt("two", self.write(message("two")))
        checker = Reconciler(load_scope())
        _, proof = checker.scan()
        self.ledger.write_bytes(first)
        with self.assertRaises(ValueError):
            checker.scan(full=False)
        with self.assertRaises(ValueError):
            Reconciler(load_scope(), proof).scan()
        self.ledger.write_bytes(first[:-1])
        with self.assertRaises(ValueError):
            self.scan()
        self.ledger.write_bytes(first.replace(b"one", b"two"))
        with self.assertRaises(ValueError):
            self.scan()

    def test_same_stat_rewrite_detected_by_full_read_and_prefix_change_on_append(self):
        self.receipt("old", self.write(message("old")))
        self.cursor()
        scanner = Reconciler(load_scope())
        scanner.scan()
        m = self.transcript.stat().st_mtime_ns
        self.transcript.write_bytes(self.transcript.read_bytes().replace(b"old", b"new"))
        os.utime(self.transcript, ns=(m, m))
        summary, _ = scanner.scan(full=True)
        group = summary["sources"]["codex"]
        self.assertEqual(group["inventory"]["same_size_rewrite"], 1)
        self.assertEqual(group["positions"], {"body_mismatch": 1})
        self.transcript.write_bytes(self.transcript.read_bytes().replace(b"new", b"abc"))
        self.write(message("extra"))
        summary, _ = scanner.scan(full=False)
        self.assertEqual(summary["sources"]["codex"]["inventory"]["prefix_rewrite"], 1)
        self.transcript.write_bytes(b"")
        summary, _ = scanner.scan(full=False)
        self.assertEqual(summary["sources"]["codex"]["inventory"]["shortened"], 1)

    def test_new_vanished_unreadable_and_corrupt_state(self):
        self.receipt("old", self.write(message("old")))
        self.cursor()
        scanner = Reconciler(load_scope())
        scanner.scan()
        self.transcript.rename(self.root / "fresh.jsonl")
        summary, _ = scanner.scan(full=False)
        inv = summary["sources"]["codex"]["inventory"]
        self.assertEqual((inv["not_registered"], inv["missing_registered"], summary["disappeared"]), (1, 1, 1))
        with patch("rawmem.reconcile.inspect", side_effect=PermissionError):
            summary, _ = scanner.scan()
        self.assertEqual(summary["sources"]["codex"]["inventory"]["unreadable"], 1)
        (self.home / "tailer-state.json").write_bytes(b"{")
        self.assertEqual(self.scan()["inventory"]["state_unavailable"], 1)

    def test_repacked_input_requires_registration_and_never_confirms_twice(self):
        self.receipt("old", self.write(message("old")))
        self.cursor()
        scanner = Reconciler(load_scope())
        scanner.scan()
        packed = self.transcript.with_suffix(".jsonl.gz")
        packed.write_bytes(gzip.compress(self.transcript.read_bytes()))
        (self.root / "unregistered.jsonl.gz").write_bytes(b"not a gzip file")
        summary, _ = scanner.scan(full=False)
        group = summary["sources"]["codex"]
        self.assertEqual(group["positions"]["ambiguous_path"], 2)
        self.assertEqual(group["positions"]["confirmed"], 0)
        self.assertEqual(group["inventory"]["unregistered_archive"], 1)
        self.assertEqual(group["inventory"]["unreadable"], 0)
        self.transcript.unlink()
        self.assertEqual(self.scan()["positions"], {"confirmed": 1})
        packed.write_bytes(packed.read_bytes()[:-1])
        self.assertEqual(self.scan()["inventory"]["unreadable"], 1)

    def test_zstd_end_of_every_frame_is_required(self):
        try:
            import zstandard
        except ImportError:
            self.skipTest("zstd support not installed")
        self.receipt("old", self.write(message("old")))
        self.cursor()
        raw = self.transcript.read_bytes()
        self.transcript.unlink()
        compressor = zstandard.ZstdCompressor()
        packed = self.transcript.with_suffix(".jsonl.zst")
        data = compressor.compress(raw[:34]) + compressor.compress(raw[34:])
        packed.write_bytes(data)
        self.assertEqual(self.scan()["positions"], {"confirmed": 1})
        for bad in (data[:-1], data + b"\x28", b""):
            packed.write_bytes(bad)
            with self.subTest(size=len(bad)):
                self.assertEqual(self.scan()["inventory"]["unreadable"], 1)

    def test_disallowed_sources_and_roles_are_never_read(self):
        opts = self.config["daemon"]["tailers"]
        opts["codex"]["include_assistant"] = False
        opts["claude_code"]["root"] = str(self.root)
        self.save_config()
        self.write(message("not included", role="assistant"))
        self.write(message("hidden", channel="analysis"))
        self.receipt("public", self.write(message("public")))
        summary, _ = Reconciler(load_scope()).scan()
        self.assertEqual(set(summary["sources"]), {"codex"})
        self.assertEqual(summary["sources"]["codex"]["positions"], {"confirmed": 1})
        checker = Reconciler(load_scope())
        opts["codex"]["root"] = str(self.base)
        self.save_config()
        with self.assertRaises(ValueError):
            checker.scan()
        self.config["privacy"]["path_denylist"] = ["*"]
        self.save_config()
        with self.assertRaises(ValueError):
            load_scope()

    def test_real_cli_daemon_receipt_and_aggregate_privacy(self):
        (self.home / "tailer-state.json").unlink()
        self.write(message("private-fixture-text"))
        self.write(message("token example", role="assistant"))
        self.write(message("bearer " + "z" * 32))
        self.assertEqual(run_daemon(once=True, serve=False, backfill=True, config=self.config), 0)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["reconcile"]), 2)
        data = out.getvalue()
        self.assertNotIn(str(self.transcript.name), data)
        self.assertNotIn("private-fixture-text", data)
        self.assertNotIn("z" * 32, data)
        self.assertEqual(json.loads(data)["sources"]["codex"]["positions"], {"confirmed": 2, "redacted": 1})
        self.assertFalse(health.folder().exists())

    def test_claude_and_cursor_match_only_their_own_configured_shapes(self):
        options = self.config["daemon"]["tailers"]
        options["codex"]["enabled"] = False
        claude, cursor = self.base / "cc", self.base / "cx"
        where = claude / "workspace"
        transcript = cursor / "demo" / "agent-transcripts"
        where.mkdir(parents=True)
        transcript.mkdir(parents=True)
        options["claude_code"].update(enabled=True, root=str(claude))
        options["cursor"].update(enabled=True, root=str(cursor))
        self.save_config()
        data = dict(type="user", sessionId="fiction", message={"content": "demo"})
        (where / "file.jsonl").write_bytes(encoded(data) + encoded(dict(data, isSidechain=True)) +
                                          encoded(dict(data, isMeta=True)))
        store(claude / "different-layout.jsonl", data)
        store(transcript / "file.jsonl", {"role": "assistant", "content": [{"type": "text", "text": "demo"}]})
        store(cursor / "outside.jsonl", {"role": "user", "content": "not included"})
        (self.home / "tailer-state.json").unlink()
        self.assertEqual(run_daemon(once=True, serve=False, backfill=True, config=self.config), 0)
        summary, _ = Reconciler(load_scope()).scan()
        for name in ("claude-code", "cursor"):
            self.assertEqual(summary["sources"][name]["inventory"]["plain"], 1)
            self.assertEqual(summary["sources"][name]["positions"], {"confirmed": 1})

    def test_no_profile_default_on_absent_config_or_new_default_adapter(self):
        del self.config["daemon"]["tailers"]["cursor"]
        self.save_config()
        self.receipt("ok", self.write(message("ok")))
        summary, _ = Reconciler(load_scope()).scan()
        self.assertEqual(summary["sources"]["cursor"]["inventory"], {"implicit_not_read": 1})
        (self.home / "config.json").unlink()
        with self.assertRaises(OSError):
            load_scope()

    def test_health_separates_recorder_and_individual_tasks(self):
        scope = load_scope()
        now = time.time()
        self.beat(now)
        self.assertEqual(health.heartbeat(scope, now), "fresh")
        self.beat(now, now - 400)
        self.assertEqual(health.heartbeat(scope, now), "source_stale")
        self.beat(now - 95)
        self.assertEqual(health.heartbeat(scope, now), "recorder_stale")
        self.beat(now + 120)
        self.assertEqual(health.heartbeat(scope, now), "recorder_stale")
        (self.home / "daemon-status.json").write_bytes(b"{")
        self.assertEqual(health.heartbeat(scope, now), "recorder_unknown")

    def test_task_alerts_show_each_affected_adapter_and_never_show_raw_errors(self):
        now = time.time()
        self.beat(now, now - 420)
        dest = self.home / "daemon-status.json"
        stamp = read_json(dest)
        stamp["tasks"].append(dict(name="claude-code", interval_seconds=10, runs=2,
                                   last_error="private failure details", last_run_ts=iso(now)))
        store(dest, stamp)
        scope = load_scope()
        scope[2].update({"claude-code": (None, {}), "private-name": (None, {})})
        issues = []
        self.assertEqual(health.heartbeat(scope, now, issues), "source_stale")
        self.assertEqual([(i["source"], i["reason"]) for i in issues], [
            ("codex", "source_stale"), ("claude-code", "source_error"), ("unsupported", "source_not_running")])
        self.assertNotIn("private", json.dumps(issues))
        self.assertIn("codex", health._notice_label(issues, True))

    def test_status_read_denial_is_unknown_then_recovers_without_a_restart(self):
        scope = load_scope()
        path = self.home / "daemon-status.json"
        good = path.read_bytes()
        with patch.object(Path, "read_bytes", side_effect=[PermissionError(13), b"{", good]):
            self.assertEqual(read_json(path)["schema"], "rawmem.daemon_status.v1")
        with patch("rawmem.capture_health.read_json", side_effect=PermissionError(13)):
            self.assertEqual(health.heartbeat(scope, time.time()), "recorder_unknown")
        self.assertEqual(health.heartbeat(scope, time.time()), "fresh")

    def test_diagnostic_does_not_start_an_observer_or_open_transcripts(self):
        self.assertEqual(check_observer(), [])
        self.assertFalse(health.folder().exists())
        self.receipt("yes", self.write(message("yes")))
        self.cursor()
        scope = load_scope()
        summary, _ = Reconciler(scope).scan()
        now = time.time()
        dest = health._prepare(scope)
        current = dict(schema=health.SCHEMA, scope=scope[0], pulse=now, phase="fresh",
                       summary=summary, last_full=summary["finished"])
        store(dest / "status.json", current)
        with patch("rawmem.reconcile.inspect", side_effect=AssertionError):
            self.assertTrue(health.ready(health.status()))
            self.assertEqual([c.status for c in check_observer()], ["PASS", "PASS"])
            self.assertEqual(health.status(now + 4 * health.PULSE)["observer"], "stale")
            store(dest / "status.json", dict(current, last_full=now - 2 * health.SCRUB))
            self.assertFalse(health.ready(health.status()))
            self.assertEqual(check_observer()[0].status, "WARN")
            store(dest / "status.json", dict(current, scope="elsewhere"))
            self.assertEqual(health.status()["observer"], "scope_changed")
            (dest / "status.json").write_bytes(b"{")
            self.assertEqual(health.status()["observer"], "unknown")

    def test_new_issues_need_a_second_poll_and_do_not_repeat(self):
        last = {}
        def step(problems):
            nonlocal last
            proof = {"problems": problems}
            count = health.changes(last, proof)
            last = json.loads(json.dumps(proof))
            return count
        self.assertEqual(step({"old": "issue"}), 0)
        self.assertEqual(step({"old": "issue", "late": "one"}), 0)
        self.assertEqual(step({"old": "issue"}), 0)
        self.assertEqual(step({"old": "issue", "new": "two"}), 0)
        self.assertEqual(step({"old": "issue", "new": "two"}), 1)
        self.assertEqual(step({"old": "issue", "new": "three"}), 0)
        self.assertEqual(step({"old": "changed"}), 0)
        self.assertEqual(step({"old": "changed"}), 1)
        self.assertEqual(step({"old": "issue"}), 0)
        self.assertEqual(last["open"], {})

    def test_reject_overlap_and_duplicate_monitor(self):
        scope = load_scope()
        changed = (scope[0], health.folder() / "proof.json", scope[2], scope[3])
        with self.assertRaises(ValueError):
            health._prepare(changed)
        self.assertFalse(health.folder().exists())
        with self.assertRaises(ValueError):
            health.watch(expected_scope="different", stop=lambda: True)
        dest = health._prepare(scope)
        with health.exclusive_file_lock(dest / "observer.lock"):
            with self.assertRaises(TimeoutError):
                health.watch(stop=lambda: True)

    def test_denied_replace_is_retried_and_damaged_proof_is_not_overwritten(self):
        dest = health._prepare(load_scope())
        target = dest / "proof.json"
        with patch("rawmem.capture_health._atomic_write_json", side_effect=[PermissionError(13), None]) as write:
            health._publish(target, {"a": 1})
        self.assertEqual(write.call_count, 2)
        store(target, {"data": {"ledger": {}}, "checksum": "wrong"})
        before = target.read_bytes()
        with self.assertRaises(ValueError):
            health.watch(stop=lambda: True)
        self.assertEqual(target.read_bytes(), before)

    def test_downgrade_from_complete_to_unreadable_archive_is_not_fresh_evidence(self):
        self.receipt("old", self.write(message("old")))
        self.cursor()
        scanner = Reconciler(load_scope())
        _, old = scanner.scan()
        packed = self.transcript.with_suffix(".jsonl.gz")
        packed.write_bytes(gzip.compress(self.transcript.read_bytes()))
        self.transcript.unlink()
        summary, proof = scanner.scan(full=False)
        self.assertEqual(summary["disappeared"], 0)
        self.assertEqual(summary["sources"]["codex"]["inventory"]["repacked"], 1)
        self.assertEqual(proof["files"].keys(), old["files"].keys())
        packed.write_bytes(b"broken")
        summary, after = scanner.scan(full=False)
        self.assertIn("archive_unreadable", health.findings(summary))
        self.assertEqual(after["files"], proof["files"])
        self.assertFalse(summary["sources"]["codex"]["positions"])

    def test_isolated_completion_only_switch_and_analysis_exclusion(self):
        self.receipt("ok", self.write(message("ok")))
        self.write(completion("not recorded by old adapters"))
        self.write(completion("excluded", channel="analysis"))
        group = self.scan()
        self.assertEqual(group["positions"], {"confirmed": 1, "completion_unresolved": 1})
        self.assertEqual(group["flags"]["excess_completions"], 1)

    def test_fewer_gaps_does_not_raise_an_alert(self):
        old = {"problems": {"gap": [10, 3]}}
        for value in ([20, 2], [20, 2], [20, 3]):
            new = {"problems": {"gap": value}}
            self.assertEqual(health.changes(old, new), 0)
            old = new
        new = {"problems": {"gap": [20, 3]}}
        self.assertEqual(health.changes(old, new), 1)

    def test_new_tails_do_not_confirm_previous_lag(self):
        self.receipt("start", self.write(message("start")))
        self.cursor()
        scanner = Reconciler(load_scope())
        _, prior = scanner.scan()
        for n in range(8):
            # Every pass catches the previous end, but a new tail is already visible.
            self.cursor()
            self.write(dict(type="event_msg", payload=dict(type="token_count", n=n)))
            summary, proof = scanner.scan(full=False)
            self.assertIn("behind", health.findings(summary))
            self.assertEqual(health.changes(prior, proof), 0)
            self.assertFalse(proof["open"])
            prior = json.loads(json.dumps(proof))
        # Stop advancing the cursor. The same bytes are outstanding twice.
        _, proof = scanner.scan(full=False)
        self.assertEqual(health.changes(prior, proof), 1)
        _, same = scanner.scan(full=False)
        self.assertEqual(health.changes(proof, same), 0)
        self.assertEqual(len(same["open"]), 1)
        self.cursor()
        _, recovered = scanner.scan(full=False)
        self.assertEqual(health.changes(same, recovered), 0)
        self.assertFalse(recovered["open"] or recovered["waiting"])

    def test_growing_backlog_at_an_old_stalled_cursor_is_new(self):
        self.receipt("start", self.write(message("start")))
        self.cursor()
        self.write(dict(type="event_msg", payload=dict(type="token_count")))
        scanner = Reconciler(load_scope())
        _, baseline = scanner.scan()
        _, same = scanner.scan(full=False)
        self.assertEqual(health.changes(baseline, same), 0)
        self.assertFalse(same["waiting"])
        self.write(dict(type="event_msg", payload=dict(type="token_count")))
        _, growing = scanner.scan(full=False)
        self.assertEqual(health.changes(same, growing), 0)
        _, stalled = scanner.scan(full=False)
        self.assertEqual(health.changes(growing, stalled), 1)

    def test_watch_recovers_from_missing_heartbeat_and_exits_without_writing_ledger(self):
        self.receipt("alive", self.write(message("alive")))
        self.cursor()
        old = self.ledger.read_bytes()
        scope = load_scope()
        self.beat(time.time(), time.time() - 900)
        signal = threading.Event()
        def notice(causes):
            self.assertEqual(causes[0]["reason"], "source_stale")
            self.assertEqual(causes[0]["source"], "codex")
            self.assertGreater(causes[0]["age_seconds"], causes[0]["limit_seconds"])
            signal.set()
            self.beat(time.time())
        def stop():
            if time.monotonic() > limit:
                self.fail("observer did not converge")
            return signal.is_set() and health.ready(health.status())
        limit = time.monotonic() + 10
        with patch.object(health, "PULSE", 0.05), patch.object(health, "_popup", side_effect=notice) as popup:
            health.watch(expected_scope=scope[0], notify=True, stop=stop)
        self.assertEqual(popup.call_count, 1)
        result = health.status()
        self.assertEqual(result["observer"], "stopped")
        self.assertIn("source_stale", result["last_notice"]["conditions"])
        self.assertEqual(result["last_notice"]["recorder_issues"][0]["source"], "codex")
        self.assertEqual(self.ledger.read_bytes(), old)
        for path in health.folder().iterdir():
            self.assertNotIn(b"alive", path.read_bytes())
            self.assertNotIn(self.transcript.name.encode(), path.read_bytes())


if __name__ == "__main__":
    unittest.main()
