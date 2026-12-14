"""Synthetic incident families. No recorder parser is used as an oracle."""
from __future__ import annotations

import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rawmem import capture_health as health
from rawmem.capture import append_capture
from rawmem.config import default_global_config
from rawmem.daemon import write_status
from rawmem.ledger import _atomic_write_json, append_event, build_event
from rawmem.reconcile import ObservationError, Reconciler, inspect, load_scope, read_json
from rawmem.tailers import CodexTailer, TailState, build_tailers_from_config


def header(thread, **extra):
    return dict(type="session_meta", payload=dict(id=thread, **extra))


def reply(body, **extra):
    return dict(type="response_item", payload=dict(type="message", role="assistant",
                content=[dict(type="output_text", text=body)], **extra))


def mail(body, **extra):
    fields = dict(type="agent_message", author="/root/research", recipient="/root",
                  content=[dict(type="input_text", text=body)], id="synthetic")
    fields.update(extra)
    return dict(type="response_item", payload=fields)


def completion(key, owner):
    return dict(type="event_msg", payload=dict(type="item_completed", thread_id=owner,
                item=dict(type="AgentMessage", id=key, text="answer")))


def delivered(**fields):
    item = dict(type="AgentMessage", id="synthetic", delivery="async", phase="final_answer",
                content=[dict(type="Text", text="message")])
    item.update(fields)
    return dict(type="event_msg", payload=dict(type="item_completed", thread_id="branch", item=item))


class ContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "sources"
        self.root.mkdir()
        self.path = self.root / "example.jsonl"
        self.state_path = self.home / "tailer-state.json"
        self.ledger = self.home / "events.jsonl"
        for name in ("RAWMEM_HOME", "RAWMEM_LEDGER"):
            if name in os.environ:
                self.addCleanup(os.environ.__setitem__, name, os.environ[name])
            else:
                self.addCleanup(os.environ.pop, name, None)
        os.environ["RAWMEM_HOME"] = str(self.home)
        os.environ.pop("RAWMEM_LEDGER", None)
        self.cfg = default_global_config()
        self.cfg["ledger"] = str(self.ledger)
        for adapter in self.cfg["daemon"]["tailers"].values():
            adapter["enabled"] = False
        self.opts = self.cfg["daemon"]["tailers"]["codex"]
        self.opts.update(enabled=True, root=str(self.root), include_agent_messages=True)
        self.configure()
        append_event(self.ledger, build_event(source="test", event_type="start",
                                              raw_text="fixture", project="fiction"))

    def configure(self):
        _atomic_write_json(self.home / "config.json", self.cfg)

    def add(self, data):
        with self.path.open("ab") as f:
            at = f.tell()
            f.write((json.dumps(data, ensure_ascii=False) + "\n").encode())
        return at

    def poll(self):
        state = TailState(self.state_path)
        adapter, = build_tailers_from_config(self.cfg["daemon"]["tailers"], backfill=True)
        events = adapter.poll(state)
        state.save()
        return events

    def cursor(self, offset=None, **meta):
        state = TailState(self.state_path)
        tracker = state.tailer("codex")
        tracker["initialized"] = True
        tracker["files"][str(self.path)] = {
            "meta": meta, "offset": self.path.stat().st_size if offset is None else offset,
        }
        state.save()

    def receipt(self, at, text="example", session="branch"):
        append_event(self.ledger, build_event(source="codex", event_type="agent_assistant_turn",
            raw_text=text, project="fiction", payload=dict(session_id=session,
            source_record=dict(path=str(self.path), offset=at))))

    def scan(self, prior=None):
        summary, proof = Reconciler(load_scope(), prior).scan()
        count = health.changes(prior or {}, proof)
        return summary["sources"]["codex"], json.loads(json.dumps(proof)), count

    def test_forks_with_arbitrary_inherited_headers_and_restarts(self):
        rng = random.Random(41)
        for trial in range(16):
            self.path = self.root / f"branch-{trial}.jsonl"
            count = rng.randrange(1, 8)
            name = f"leaf-{trial}"
            self.add(header(name, parent_thread_id="parent", session_id="parent",
                            subagent_history_start_ordinal=1 + count * 2))
            for n in range(count):
                self.add(header(f"ancestor-{n}"))
                self.add(reply("相同的原话"))
            self.add(completion("result", name))
            prior = self.poll()
            self.assertEqual(len(prior), count)
            self.assertTrue(all(e["payload"]["session_id"] is None and
                                e["payload"]["codex"]["inherited"] for e in prior))
            self.add(reply("answer", id="result"))
            event, = self.poll()
            self.assertEqual(event["payload"]["session_id"], name)
            self.assertEqual(event["payload"]["codex"]["completion_thread_id"], name)
            for item in [*prior, event]:
                append_capture(self.ledger, item)
            self.assertEqual(self.poll(), [])
        group, _, _ = self.scan()
        self.assertNotIn("identity_conflict", group["positions"])
        self.assertEqual(group["positions"]["confirmed"], 16)

    def test_resume_legacy_cursor_uses_source_and_does_not_replay_parent(self):
        self.add(header("branch", session_id="family", parent_thread_id="family",
                        subagent_history_start_ordinal=3))
        self.add(header("family"))
        self.add(reply("old"))
        self.cursor(session_id="family", cwd="ancestor")
        at = self.add(reply("new"))
        event, = self.poll()
        self.assertEqual(event["payload"]["source_record"]["offset"], at)
        self.assertEqual(event["payload"]["session_id"], "branch")
        # Simulate the old writer. Independent verification must reject its attribution.
        self.receipt(at, "new", "family")
        group, _, _ = self.scan()
        self.assertEqual(group["positions"]["identity_conflict"], 1)

    def test_partial_history_is_not_assumed_to_be_new(self):
        self.add(header("branch", subagent_history_start_ordinal=4))
        self.add(reply("old one"))
        old, = self.poll()
        self.assertTrue(old["payload"]["codex"]["inherited"])
        self.add(header("other"))
        self.add(reply("old two"))
        self.add(reply("new"))
        old, new = self.poll()
        self.assertIsNone(old["payload"]["session_id"])
        self.assertEqual(new["payload"]["session_id"], "branch")

    def test_unproven_relations_and_disagreeing_witness_never_become_owners(self):
        self.add(header("branch", session_id="unrelated"))
        self.add(reply("unproved"))
        self.assertIsNone(self.poll()[0]["payload"]["session_id"])
        self.path = self.root / "other.jsonl"
        self.add(header("branch", session_id="parent", parent_thread_id="parent"))
        self.add(completion("x", "wrong"))
        self.add(completion("y", "branch"))
        self.add(reply("answer", id="x"))
        event, = self.poll()
        self.assertIsNone(event["payload"]["session_id"])
        event["payload"]["session_id"] = "branch"
        append_capture(self.ledger, event)
        group, _, _ = self.scan()
        self.assertEqual(group["positions"]["identity_conflict"], 1)

    def test_one_family_does_not_merge_siblings(self):
        for child in ("red", "blue"):
            self.path = self.root / (child + ".jsonl")
            self.add(header(child, session_id="root", source={"subagent": {
                "thread_spawn": {"parent_thread_id": "root"}}}))
            self.add(reply("equal", id="same"))
        events = self.poll()
        self.assertEqual({e["payload"]["session_id"] for e in events}, {"red", "blue"})
        for event in events:
            append_capture(self.ledger, event)
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"confirmed": 2})
        self.assertNotIn("ambiguous_header", group["flags"])

    def test_communication_is_separately_authorized_and_counted_per_occurrence(self):
        self.add(header("branch"))
        self.add(mail("before opt-in"))
        self.opts["include_agent_messages"] = False
        self.configure()
        original = load_scope()[0]
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.scan()[0]["flags"]["communication_disabled"], 1)
        self.opts.update(include_agent_messages=True, include_assistant=False)
        self.configure()
        self.assertNotEqual(original, load_scope()[0])
        self.add(mail("equal"))
        self.add(mail("equal"))
        self.add(mail("hidden", channel="analysis"))
        self.add(reply("not included"))
        self.add(dict(type="response_item", payload=dict(type="function_call_output", output="private")))
        events = self.poll()
        self.assertEqual([e["raw_text"] for e in events], ["equal", "equal"])
        for evt in events:
            self.assertEqual(evt["event_type"], "agent_communication")
            self.assertEqual(evt["payload"]["communication"]["recipient"], "/root")
            append_capture(self.ledger, evt)
            self.assertTrue(append_capture(self.ledger, evt)["_capture_duplicate"])
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"communication_without_receipt": 1, "confirmed": 2})
        self.assertEqual(self.poll(), [])
        self.opts["include_agent_messages"] = "false"
        self.configure()
        with self.assertRaises(ValueError):
            self.poll()
        with self.assertRaises(ValueError):
            load_scope()

    def test_wrong_address_and_unrecognized_inputs_remain_visible(self):
        self.add(header("branch"))
        self.add(mail("forwarded"))
        self.add(mail("unknown", author=None))
        self.add(dict(type="response_item", payload=dict(type="new_format")))
        event, = self.poll()
        event["payload"]["communication"]["sender"] = "/root/other"
        append_event(self.ledger, event)
        group, _, _ = self.scan()
        self.assertEqual(group["positions"]["communication_address_mismatch"], 1)
        self.assertEqual(group["flags"]["invalid_or_unknown"], 1)
        self.assertEqual(group["flags"]["unknown_record"], 1)

    def test_invalid_cursor_file_is_not_silently_reinitialized(self):
        for text in ("{", "[]", '{"tailers":{}}'):
            self.state_path.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                TailState(self.state_path)
            self.assertEqual(self.state_path.read_text(encoding="utf-8"), text)

    def test_same_count_at_different_positions_is_not_confirmation(self):
        self.add(header("branch"))
        self.cursor()
        _, proof, _ = self.scan()
        for n in range(5):
            text = f"example {n}"
            where = self.add(reply(text))
            self.cursor()
            group, proof, opened = self.scan(proof)
            self.assertEqual(group["positions"]["no_receipt"], 1)
            self.assertFalse(opened or proof["open_positions"])
            self.assertNotIn(text, json.dumps(proof))
            self.receipt(where, text)
        _, proof, _ = self.scan(proof)
        self.assertFalse(proof["waiting_positions"] or proof["open_positions"])

    def test_cursor_lag_uses_the_same_cache_and_only_confirms_consumed_positions(self):
        self.add(header("branch"))
        self.cursor()
        scanner = Reconciler(load_scope())
        _, prior = scanner.scan()
        health.changes({}, prior)
        at = self.add(reply("late"))

        def step(previous):
            summary, current = scanner.scan(full=False)
            opened = health.changes(previous, current)
            return summary["sources"]["codex"], current, opened

        group, lag, _ = step(prior)
        self.assertEqual(group["awaiting_cursor"], 1)
        self.assertFalse(lag["waiting_positions"])
        self.cursor()
        group, wait, opened = step(lag)
        self.assertNotIn("read", group["inventory"])
        self.assertNotIn("awaiting_cursor", group)
        self.assertEqual(opened, 0)
        self.assertTrue(wait["waiting_positions"])
        # A process restart preserves a pending case and its chain anchor.
        _, active, opened = self.scan(wait)
        self.assertEqual(opened, 1)
        reason = dict(source="codex", reason="no_receipt", groups=1, positions=1)
        self.assertEqual(active["incidents"]["opened"], [reason])
        self.assertIn("1处", health._notice_label([reason], True))
        _, unchanged, opened = self.scan(active)
        self.assertFalse(opened)
        self.assertEqual(unchanged["incidents"]["active"], [reason])
        self.receipt(at, "late")
        group, settled, _ = step(unchanged)
        self.assertEqual(group["positions"], {"confirmed": 1})
        self.assertFalse(settled["incidents"]["active"] or settled["incidents"]["pending"])

    def test_rewrite_resets_confirmation_and_read_failure_does_not_resolve_it(self):
        self.add(header("branch"))
        self.cursor()
        _, prior, _ = self.scan()
        self.add(reply("before"))
        self.cursor()
        _, pending, _ = self.scan(prior)
        self.path.write_bytes(self.path.read_bytes().replace(b"before", b"edited"))
        group, changed, opened = self.scan(pending)
        self.assertEqual(group["inventory"]["same_size_rewrite"], 1)
        self.assertEqual(opened, 0)
        _, active, opened = self.scan(changed)
        self.assertEqual(opened, 1)
        with patch("rawmem.reconcile.inspect", side_effect=PermissionError(13)):
            _, fault, opened = self.scan(active)
        self.assertEqual(fault["open_positions"], active["open_positions"])
        _, after, opened = self.scan(fault)
        self.assertFalse(opened)
        self.assertEqual(after["open_positions"], active["open_positions"])

    def test_randomized_arrivals_swaps_and_recoveries_against_set_oracle(self):
        rng = random.Random(103)
        prior, last, active = {}, set(), set()
        for n in range(80):
            current = {i for i in range(40) if n and rng.randrange(3) == 1}
            proof = {"files": {"fake": {"source": "codex", "generation": 1, "cursor": 90, "end": 90}},
                     "problems": {}, "records": {"fake": {"no_receipt": sorted(current)}}}
            count = health.changes(prior, proof)
            expected = last & current
            self.assertEqual(count, int(bool(expected - active)))
            actual = proof["open_positions"].get("fake", {}).get("no_receipt", [])
            self.assertEqual(set(actual), expected)
            self.assertEqual(sum(r["positions"] for r in proof["incidents"]["opened"]), len(expected - active))
            prior, last, active = json.loads(json.dumps(proof)), current, expected

    def test_reading_a_growing_source_certifies_exactly_one_prefix(self):
        from rawmem.audit_sources import record
        self.add(header("branch"))
        self.add(reply("earlier"))
        end = self.path.stat().st_size
        policy = load_scope()[-1]
        original = self.path.read_bytes()

        def grow(line):
            if self.path.stat().st_size == end:
                self.add(reply("later"))
            return record(line)

        with patch("rawmem.reconcile.record", side_effect=grow):
            entry = inspect(self.path, "codex", self.opts, {}, policy)
        self.assertEqual(entry.end, end)
        self.assertEqual(entry.counts, {"no_receipt": 1})
        self.assertEqual(inspect(self.path, "codex", self.opts, {}, policy).counts["no_receipt"], 2)
        self.path.write_bytes(original)

        def rewrite(line):
            if self.path.stat().st_size == end:
                self.path.write_bytes(original.replace(b"earlier", b"changed"))
                self.add(reply("later"))
            return record(line)

        with patch("rawmem.reconcile.record", side_effect=rewrite), self.assertRaises(ObservationError):
            inspect(self.path, "codex", self.opts, {}, policy)

    def test_transient_rename_reuses_same_durable_bytes_and_never_reappends(self):
        original = os.replace
        seen = []

        def retry(src, dst):
            seen.append((src, Path(src).read_bytes()))
            if len(seen) < 3:
                raise PermissionError(13)
            original(src, dst)

        with patch("rawmem.ledger.os.replace", side_effect=retry):
            write_status([], ledger=self.ledger, serve_info=None, started_ts="synthetic")
        self.assertEqual(len(seen), 3)
        self.assertEqual(len(set(seen)), 1)
        self.assertEqual(read_json(self.home / "daemon-status.json")["started_ts"], "synthetic")
        self.assertEqual(len(self.ledger.read_bytes().splitlines()), 1)

    def test_permanent_state_failure_preserves_prior_checkpoint_and_replay_is_idempotent(self):
        from rawmem.daemon import build_tasks
        self.add(header("branch"))
        self.cursor()
        before = self.state_path.read_bytes()
        self.add(mail("private"))
        state = TailState(self.state_path)
        task, = build_tasks(self.cfg, ledger=self.ledger, state=state)
        original = os.replace

        def reject(src, dst):
            if Path(dst) == self.state_path:
                raise PermissionError(13)
            original(src, dst)

        with patch("rawmem.ledger.os.replace", side_effect=reject), self.assertRaises(PermissionError):
            task.run()
        self.assertEqual(self.state_path.read_bytes(), before)
        self.assertEqual(state.data, json.loads(before))
        saved = self.ledger.read_bytes()
        self.assertEqual(task.run().events, 0)
        self.assertEqual(self.ledger.read_bytes(), saved)
        self.assertEqual(self.scan()[0]["positions"], {"confirmed": 1})

    def test_explicit_opt_in_keeps_the_anchor_and_separates_old_omissions_from_new_ones(self):
        from rawmem.reconcile import communication_opt_in
        self.opts["include_agent_messages"] = False
        self.configure()
        self.add(header("branch"))
        self.add(mail("not enrolled"))
        self.cursor()
        _, prior, _ = self.scan()
        previous = json.loads(json.dumps(prior))
        with self.assertRaises(ValueError):
            communication_opt_in(prior)
        # A new source or new bytes between the last check and cutover
        # also belong to the old scope up to the final committed cursor.
        self.add(mail("still outside scope"))
        self.cursor()
        self.path = self.root / "second.jsonl"
        self.add(header("other"))
        self.add(mail("pre-existing"))
        self.cursor()
        self.opts.update(include_agent_messages=True, include_assistant=False)
        self.configure()
        with self.assertRaises(ValueError):
            communication_opt_in(prior)
        self.opts.update(include_assistant=True)
        self.configure()
        moved = communication_opt_in(prior)
        self.assertEqual(previous, prior)
        self.assertEqual(prior["ledger"], moved["ledger"])
        self.assertEqual(prior["files"], moved["files"])
        self.add(mail("new missing"))
        self.cursor()
        group, first, opened = self.scan(moved)
        self.assertEqual(group["positions"]["communication_without_receipt"], 4)
        self.assertEqual(group["before_opt_in"], 3)
        self.assertEqual(opened, 0)
        _, after, opened = self.scan(first)
        self.assertEqual(opened, 1)
        self.assertEqual(after["incidents"]["active"], [
            dict(source="codex", reason="communication_without_receipt", groups=1, positions=1)])
        self.assertNotIn("pre-existing", json.dumps(after))

    def test_old_aggregate_needs_fresh_position_evidence(self):
        self.add(header("branch"))
        self.cursor()
        _, previous, _ = self.scan()
        previous.pop("records")
        previous.pop("waiting_positions")
        previous.pop("open_positions")
        self.add(reply("newly crossed"))
        self.cursor()
        _, first, count = self.scan(previous)
        self.assertFalse(count)
        self.assertTrue(first["waiting_positions"])
        _, second, count = self.scan(first)
        self.assertEqual(count, 1)
        self.assertEqual(second["incidents"]["active"][0]["reason"], "no_receipt")

    def test_unknown_provenance_duplicate_keys_and_hidden_blocks_are_never_accepted_as_mail(self):
        self.add(header("branch"))
        self.add(mail("unsafe", internal_chat_message_metadata_passthrough=dict(
            content_item_metadata=[dict(provenance=dict(namespace="tool"))])))
        self.add(mail("safe", content=[
            dict(type="text", channel="analysis", text="hidden"),
            dict(type="tool_result", text="hidden"), dict(type="input_text", text="permitted")]))
        with self.path.open("ab") as file:
            file.write(json.dumps(mail("ambiguous")).replace('"author":', '"author":"other","author":').encode() + b"\n")
        event, = self.poll()
        self.assertEqual(event["raw_text"], "permitted")
        append_capture(self.ledger, event)
        group, _, _ = self.scan()
        self.assertEqual(group["flags"], {"unknown_provenance": 1, "invalid_or_unknown": 1})
        self.assertEqual(group["positions"], {"confirmed": 1})

    def test_redacted_sender_and_body_are_compared_under_active_policy(self):
        from rawmem.daemon import build_tasks
        self.cfg["privacy"]["redaction"]["patterns"] = [r"synthetic-mask"]
        self.configure()
        self.add(header("branch"))
        self.add(mail("public", author="synthetic-mask"))
        self.add(mail("synthetic-mask"))
        task, = build_tasks(self.cfg, ledger=self.ledger, state=TailState(self.state_path), backfill=True)
        self.assertEqual(task.run().events, 2)
        self.assertNotIn(b"synthetic-mask", self.ledger.read_bytes())
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"redacted": 2})

    def test_disappearing_source_does_not_reset_old_baseline_when_it_returns(self):
        self.add(header("branch"))
        self.add(reply("historic absence"))
        self.cursor()
        _, prior, _ = self.scan()
        temporary = self.path.with_suffix(".unavailable")
        self.path.rename(temporary)
        _, absent, _ = self.scan(prior)
        self.assertEqual(absent["records"], prior["records"])
        temporary.rename(self.path)
        _, restored, opened = self.scan(absent)
        self.assertFalse(opened or restored["waiting_positions"])
        self.assertFalse(self.scan(restored)[2])

    def test_equal_text_does_not_override_distinct_message_or_turn_ids(self):
        self.add(header("branch"))
        stamp = "2026-01-01T00:00:00Z"
        self.add(dict(reply("same", id="first"), timestamp=stamp))
        self.add(dict(timestamp=stamp, type="event_msg",
                      payload=dict(type="agent_message", message="same", id="second")))
        self.add(dict(type="turn_context", payload=dict(turn_id="another")))
        self.add(dict(reply("same"), timestamp=stamp))
        self.assertEqual([evt["raw_text"] for evt in self.poll()], ["same"] * 3)

    def test_invalid_nested_cursor_fails_closed_without_rejecting_non_byte_adapters(self):
        state = TailState(self.state_path)
        state.tailer("openclaw-sqlite")["files"]["store"] = {"sessions": {}}
        state.tailer("cline")["files"]["store"] = {"name": "value"}
        state.save()
        self.assertEqual(TailState(self.state_path).data, state.data)
        for bad in (None, -1, 1.5, True, "12"):
            state.tailer("codex")["files"]["fiction"] = {"offset": bad}
            state.save()
            with self.assertRaises(ValueError):
                TailState(self.state_path)

    def test_unreadable_cursor_cannot_confirm_or_close_an_active_hole(self):
        self.add(header("branch"))
        self.cursor()
        _, orig, _ = self.scan()
        self.add(reply("omitted"))
        self.cursor()
        _, first, _ = self.scan(orig)
        _, second, _ = self.scan(first)
        self.assertTrue(second["open_positions"])
        with patch("rawmem.reconcile.read_json", side_effect=PermissionError(13)):
            group, failed, opened = self.scan(second)
        self.assertFalse(opened)
        self.assertEqual(group["inventory"]["state_unavailable"], 1)
        self.assertNotIn("not_registered", group["inventory"])
        self.assertEqual(failed["open_positions"], second["open_positions"])

    def test_notice_distinguishes_new_cause_from_more_positions_and_has_no_raw_text(self):
        import time
        self.add(header("branch"))
        self.cursor()
        self.add(reply("unpublished body"))
        self.cursor()
        scope = load_scope()
        dest = health._prepare(scope)
        # A previous clean baseline for this virtual observer.
        _, proof, _ = self.scan()
        proof["records"] = {}
        health._publish(dest / "proof.json", {"data": proof, "checksum": health.fingerprint(health.canonical(proof))})
        # The same stream records missed heartbeats. Force one so the test
        # covers both shapes even on hosts with very fast filesystem writes.
        previous_pulse = time.time() - 60
        health._publish(dest / "status.json", {"scope": scope[0], "pulse": previous_pulse})
        limit = time.monotonic() + 10
        sent = []
        advances = set()

        def popup(causes):
            sent.append(causes)

        def stop():
            self.assertLess(time.monotonic(), limit)
            if not (dest / "status.json").exists():
                return False
            status = read_json(dest / "status.json")
            active = status.get("active_issues", [])
            n = sum(i["positions"] for i in active)
            if n in (1, 2) and n not in advances:
                advances.add(n)
                self.add(reply("second gap") if n == 1 else mail("new cause"))
                self.cursor()
            return n == 3
        with patch.object(health, "PULSE", 0.02), patch.object(health, "POLL", 0.08), \
                patch.object(health, "heartbeat", return_value="fresh"), patch.object(health, "_popup", side_effect=popup):
            health.watch(notify=True, expected_scope=scope[0], stop=stop)
        self.assertEqual([v[0]["reason"] for v in sent], ["no_receipt", "communication_without_receipt"])
        log = (dest / "notices.ndjson").read_text(encoding="utf-8")
        rows = [json.loads(line) for line in log.splitlines()]
        self.assertEqual(rows[0]["unobserved_since"], previous_pulse)
        changes = []
        for item in rows:
            if "unobserved_since" in item:
                self.assertEqual(set(item), {"at", "unobserved_since"})
                self.assertLess(item["unobserved_since"], item["at"])
            else:
                changes.append(item)
        self.assertEqual([item["new_position_groups"] for item in changes], [1, 1, 1])
        self.assertEqual(changes[-1]["reasons"], sent[-1])
        for file in dest.iterdir():
            for sensitive in (b"unpublished body", b"second gap", b"new cause", self.path.name.encode()):
                self.assertNotIn(sensitive, file.read_bytes())

    def test_generated_deliveries_preserve_blocks_choices_and_repeated_occurrences(self):
        self.opts["include_agent_messages"] = False
        self.configure()
        self.add(header("branch"))
        rng = random.Random(74)
        expected = {}
        for n in range(48):
            title = f"Which one {n}?\n"
            options = rng.choice([[], None, ["same", "same", " 中文 ", "x\ny"]])
            questions = [dict(title=title, options=options), {"title": "Free text"}]
            parts = [rng.choice(["", "same", "☃", "\u2028", "🧵\r\n"]) for _ in range(rng.randrange(1, 4))]
            where = self.add(delivered(questions=questions, content=[dict(type="Text", text=t) for t in parts]))
            expected[where] = ("\n\n".join(parts), questions)
        events = self.poll()
        self.assertEqual(len(events), len(expected))
        for event in events:
            self.assertEqual(event["event_type"], "agent_assistant_turn")
            payload = event["payload"]
            text, questions = expected.pop(payload["source_record"]["offset"])
            self.assertEqual(event["raw_text"], text)
            self.assertEqual(payload["codex"]["questions"], questions)
            self.assertNotIn("communication", payload)
            self.assertEqual(payload["session_id"], "branch")
            append_capture(self.ledger, event)
            self.assertTrue(append_capture(self.ledger, event)["_capture_duplicate"])
        self.assertFalse(expected or self.poll())
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"confirmed": 48})
        self.assertNotIn("excess_completions", group["flags"])

    def test_ordinary_completions_tools_and_hidden_messages_are_not_deliveries(self):
        self.add(header("branch"))
        self.add(completion("normal", "branch"))
        self.add(reply("answer", id="normal"))
        self.add(delivered(channel="analysis"))
        self.add(delivered(type="Reasoning"))
        self.add(delivered(type="CommandExecution"))
        self.add(delivered(phase="internal"))
        self.add(delivered(delivery="future"))
        self.add(delivered(recipient="tool"))
        self.add(delivered(type="agentMessage", content=[dict(type="Text", text="safe"),
            dict(type="Text", channel="analysis", text="hidden"), dict(type="tool_result", text="hidden")],
            questions=[dict(title="public", extra="hidden"), dict(title="hidden", channel="analysis")]))
        events = self.poll()
        self.assertEqual([event["raw_text"] for event in events], ["answer", "safe"])
        self.assertNotIn("hidden", json.dumps(events))
        for evt in events:
            append_capture(self.ledger, evt)
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"confirmed": 2, "completion_unresolved": 1})
        self.assertEqual(group["flags"]["unknown_delivery"], 3)

    def test_assistant_permission_is_independent_of_agent_communications(self):
        self.opts.update(include_assistant=False)
        self.configure()
        self.add(header("branch"))
        self.add(delivered(questions=[dict(title="skip", options=None)]))
        self.add(delivered(type="UserMessage", text="user reply", content=None))
        self.add(mail("separate"))
        events = self.poll()
        self.assertEqual([evt["event_type"] for evt in events], ["agent_user_turn", "agent_communication"])
        for event in events:
            append_capture(self.ledger, event)
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"confirmed": 2})
        self.assertEqual(group["flags"], {})

    def test_independent_inspection_rejects_lost_choice_order_even_when_body_matches(self):
        self.add(header("branch"))
        self.add(delivered(questions=[dict(title="select", options=["first", "second"])]))
        self.add(delivered(questions=[dict(title="free answer")], content=[]))
        event, other = self.poll()
        event["payload"]["codex"]["questions"][0]["options"].reverse()
        other["payload"]["codex"].pop("questions")
        append_capture(self.ledger, event)
        append_capture(self.ledger, other)
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"async_payload_mismatch": 2})

    def test_changed_prompt_with_identical_body_is_not_suppressed(self):
        self.add(header("branch"))
        self.add(delivered(questions=[dict(title="old")]))
        item, = self.poll()
        append_capture(self.ledger, item)
        self.path.write_bytes(self.path.read_bytes().replace(b"old", b"new"))
        self.cursor(0)
        replacement, = self.poll()
        self.assertNotEqual(replacement["event_id"], item["event_id"])
        self.assertFalse(append_capture(self.ledger, replacement).get("_capture_duplicate"))
        self.assertEqual(self.scan()[0]["positions"], {"duplicate_position": 1})

    def test_asynchronous_turn_can_arrive_late_but_cannot_override_thread_conflict(self):
        self.add(header("branch"))
        self.add(dict(type="turn_context", payload=dict(turn_id="present")))
        good = delivered(text="late", content=None, turn_id="past")
        good["payload"]["turn_id"] = "past"
        self.add(good)
        self.add(delivered(thread_id="elsewhere"))
        events = self.poll()
        self.assertEqual([evt["payload"]["session_id"] for evt in events], ["branch", None])
        for evt in events:
            append_capture(self.ledger, evt)
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"confirmed": 1, "identity_conflict": 1})

    def test_question_redaction_preserves_user_scope_and_malformed_choices_remain_visible(self):
        from rawmem.daemon import build_tasks
        self.cfg["privacy"]["redaction"]["patterns"] = ["synthetic-mask"]
        self.configure()
        self.add(header("branch"))
        self.add(delivered(questions=[dict(title="Question", options=["synthetic-mask"])]))
        self.add(delivered(questions=[dict(title="Question", options=[{"tool": "hidden"}])]))
        task, = build_tasks(self.cfg, ledger=self.ledger, state=TailState(self.state_path), backfill=True)
        self.assertEqual(task.run().events, 2)
        for word in (b"synthetic-mask", b"hidden"):
            self.assertNotIn(word, self.ledger.read_bytes())
        group, _, _ = self.scan()
        self.assertEqual(group["positions"], {"redacted": 1})
        self.assertEqual(group["flags"]["invalid_or_unknown"], 1)

    def test_an_old_open_case_cannot_mute_another_file(self):
        self.add(header("branch"))
        self.cursor()
        _, original, _ = self.scan()
        self.add(delivered())
        self.cursor()
        _, first, _ = self.scan(original)
        _, ongoing, _ = self.scan(first)
        self.path = self.root / "new.jsonl"
        self.add(header("branch"))
        self.add(delivered())
        self.cursor()
        _, again, _ = self.scan(ongoing)
        _, confirmed, _ = self.scan(again)
        self.assertEqual(confirmed["incidents"]["alerts"],
                         [dict(source="codex", reason="async_without_receipt", groups=1, positions=1)])
        self.assertEqual(confirmed["incidents"]["active"][0]["positions"], 2)
        _, same, _ = self.scan(confirmed)
        self.assertFalse(same["incidents"]["alerts"])
