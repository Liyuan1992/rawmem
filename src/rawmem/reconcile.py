"""Read-only source-to-active-ledger checks. No capture cursor or index writes."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import time
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from .audit_sources import FORMATS, PACKED, Inspector, Position, checked, inventory, key, lines, local, record
from .config import deep_merge, default_global_config
from .ledger import default_home, resolve_ledger_path
from .privacy import CapturePolicy


class ObservationError(ValueError):
    """Fixed reason code safe to show without a file path or record content."""


def fingerprint(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def load_scope():
    home = default_home()
    raw = record(checked(home / "config.json").read_bytes())
    if raw.get("schema") != "rawmem.config.v2" or not isinstance(raw.get("daemon", {}).get("tailers"), dict):
        raise ValueError("a v2 recorder configuration is required")
    config = deep_merge(default_global_config(), raw)
    privacy = config["privacy"]
    # Do not approximate a restrictive privacy policy by parsing everything.
    if any(privacy.get(k) for k in ("path_allowlist", "path_denylist", "project_allowlist", "project_denylist")):
        raise ValueError("filtered scope requires a separate grant")
    if not isinstance(privacy["allowed_scopes"], list) or "local_only" not in privacy["allowed_scopes"]:
        raise ValueError("local scope disabled")
    ledger = resolve_ledger_path(config.get("ledger"))
    roots = {
        "codex": Path.home() / ".codex" / "sessions",
        "claude-code": Path.home() / ".claude" / "projects",
        "cursor": Path.home() / ".cursor" / "projects",
        "powershell-history": Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
        / "Microsoft/Windows/PowerShell/PSReadLine/ConsoleHost_history.txt",
    }
    sources = {}
    for name, options in config["daemon"]["tailers"].items():
        for flag in ("enabled", "include_assistant", "include_sidechain"):
            if flag in options and type(options[flag]) is not bool:
                raise ValueError("ambiguous capture option")
        if options.get("enabled") is not True:
            continue
        source = name.replace("_", "-")
        # An older config can inherit a new default without any deliberate
        # grant. Report that adapter, but never start opening its inputs.
        if source in sources:
            raise ObservationError("ambiguous_source_name")
        if (name not in raw["daemon"]["tailers"] or name != source.replace("-", "_")
                or source not in roots):
            sources[source] = (None, options)
            continue
        field = "path" if source == "powershell-history" else "root"
        root = Path(options[field]) if options.get(field) else roots[source]
        local(root)
        sources[source] = (root, options)
    if config["daemon"]["watch"].get("enabled"):
        sources["watch"] = (None, {})
    if not sources or not ledger.is_absolute():
        raise ValueError("no enabled sources or no absolute ledger")
    local(ledger)
    scope = [key(ledger), privacy, [(k, key(p) if p else None, opts) for k, (p, opts) in sorted(sources.items())]]
    return fingerprint(canonical(scope)), ledger, sources, CapturePolicy.from_config(privacy)


class Receipt(NamedTuple):
    kind: str
    body: str
    session: str | None
    stamp: str | None
    redacted: bool
    truncated: bool


def signature(file_stat):
    return file_stat.st_dev, file_stat.st_ino, file_stat.st_size, file_stat.st_mtime_ns


class Book:
    """Keep only locators and digests in memory, independent of the capture index."""

    def __init__(self):
        self.entries = defaultdict(dict)
        self.counts = Counter()
        self.ids = set()
        self.end = 0
        self.head = None
        self.identity = None
        self.mtime = None

    def add(self, event, dirty):
        claimed = event.pop("content_hash")
        if event["schema"] != "rawmem.event.v1" or event["previous_hash"] != self.head:
            raise ValueError("ledger chain")
        if fingerprint(canonical(event)) != claimed:
            raise ValueError("ledger content")
        eid = event["event_id"]
        if not isinstance(eid, str) or not eid or eid in self.ids:
            raise ValueError("ledger id")
        self.head = claimed
        self.ids.add(eid)
        source = event["source"]
        self.counts["events"] += 1
        if source not in FORMATS:
            return
        payload = event["payload"]
        position = payload.get("source_record") or {}
        path, offset = position.get("path"), position.get("offset")
        if not isinstance(path, str) or not path or type(offset) is not int or offset < 0:
            self.counts["no_locator"] += 1
            return
        origin = (source, key(path))
        locations = self.entries[origin]
        dirty.add(origin)
        if offset in locations:
            self.counts["extra_at_offset"] += 1
            locations[offset] = None
        else:
            locations[offset] = Receipt(event["event_type"], fingerprint(event["raw_text"]),
                                        payload.get("session_id"), payload.get("orig_ts"),
                                        bool(payload.get("redaction")), bool(payload.get("truncated")))

    def read(self, ledger, anchor=None):
        dirty = set()
        target = checked(ledger)
        if not target.is_file():
            raise ObservationError("invalid_ledger")
        with target.open("rb") as stream:
            before = signature(os.fstat(stream.fileno()))
            if (self.identity is not None and self.identity != before[:2]) or before[2] < self.end:
                raise ObservationError("ledger_replaced_or_shortened")
            if self.end and before[2] == self.end and self.mtime != before[3]:
                raise ObservationError("ledger_modified")
            self.identity = before[:2]
            if anchor and anchor["end"] > before[2]:
                raise ObservationError("ledger_prefix_missing")
            stream.seek(self.end)
            while self.end < before[2]:
                raw = stream.readline(before[2] - self.end)
                if not raw.endswith(b"\n"):
                    raise ObservationError("ledger_partial")
                try:
                    self.add(record(raw), dirty)
                except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
                    raise ObservationError("ledger_verification_failed") from exc
                self.end += len(raw)
                if anchor and self.end >= anchor["end"]:
                    if (self.end, self.head) != (anchor["end"], anchor["head"]):
                        raise ObservationError("ledger_anchor_mismatch")
                    anchor = None
            after = signature(target.stat())
            if after[:2] != self.identity or after[2] < self.end or (after[2] == self.end and before != after):
                raise ObservationError("ledger_unstable")
            self.mtime = after[3]
        if anchor or not self.end:
            raise ObservationError("ledger_unproven")
        return dirty


@dataclass
class Inspection:
    # No body, transcript name or message identifier is persisted.
    stat: tuple
    end: int
    digest: str
    counts: Counter
    flags: Counter
    problems: dict
    prefix: str | None


def classify(item: Position, locations: dict, offset: int, policy: CapturePolicy) -> str:
    if offset not in locations:
        if item.asynchronous:
            return "async_without_receipt"
        if item.family == "completion":
            return "completion_unresolved"
        return "no_receipt"
    saved = locations[offset]
    if not saved:
        return "duplicate_position"
    if saved.kind != "agent_" + item.role + "_turn" or saved.stamp != item.timestamp:
        return "metadata_mismatch"
    if saved.truncated:
        return "truncated"
    masked = saved.body != fingerprint(item.text)
    if masked:
        expected = policy.apply({"raw_text": item.text}).event if saved.redacted else None
        if not expected or fingerprint(expected["raw_text"]) != saved.body:
            return "body_mismatch"
    if item.conflict or item.session != saved.session:
        return "identity_conflict"
    if not item.session or item.inherited:
        return "ownership_unresolved"
    return "redacted" if masked else "confirmed"


def inspect(path, source, options, locations, policy, on_issue=None, prefix_end=None):
    target = checked(path)
    flags, counts = Counter(), Counter()
    decoder = Inspector(source, path.with_suffix("") if path.suffix.lower() in PACKED else path, options, flags)
    digest, end, number = hashlib.sha256(), 0, 0
    problems, prefix = {}, None
    views, completions = Counter(), Counter()
    with target.open("rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        for number, raw in enumerate(lines(file, path.suffix.lower()), 1):
            if not raw.endswith(b"\n"):
                flags["partial_tail"] += 1
                break
            digest.update(raw)
            offset = end
            end += len(raw)
            if end == prefix_end:
                prefix = digest.hexdigest()
            if not raw.strip():
                flags["blank_line"] += 1
                continue
            try:
                item = decoder.parse(record(raw), number)
                if item is None:
                    continue
                category = classify(item, locations, offset, policy)
            except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                flags["invalid_or_unknown"] += 1
                if on_issue:
                    on_issue(path, offset, "invalid_or_unknown")
                continue
            counts[category] += 1
            if item.family == "completion" and not item.asynchronous:
                completions[item.role] += 1
            elif item.family in ("legacy", "response"):
                views[item.role] += 1
            if item.conflict:
                flags["conflicting_claims"] += 1
            if item.inherited:
                flags["inherited"] += 1
            if category != "confirmed" or item.conflict:
                if on_issue:
                    on_issue(path, offset, category)
                if category not in ("completion_unresolved", "redacted", "ownership_unresolved"):
                    problems.setdefault(category, offset)
                if item.conflict:
                    problems.setdefault("conflicting_claims", offset)
        if signature(info) != signature(target.stat()):
            raise ValueError("source changed during scan")
    if decoder.boundary > number:
        flags["impossible_boundary"] += 1
    # A switch to completion-only messages can otherwise evade the older
    # recorder entirely. This lower bound does not assert any pairing.
    if completions - views:
        flags["excess_completions"] += sum((completions - views).values())
    return Inspection(signature(info), end, digest.hexdigest(), counts, flags, problems, prefix)


def read_json(path):
    # Older recorders publish their status using truncate/write. A single
    # sharing violation or partial read must not stop the observer.
    for delay in (0, 0.04, 0.16):
        if delay:
            time.sleep(delay)
        try:
            return record(checked(path).read_bytes())
        except (ValueError, OSError):
            pass
    raise ValueError("state unavailable")


def file_offsets(source, state):
    data = state["tailers"][source]
    if data.get("initialized") is not True or not isinstance(data.get("files"), dict):
        raise ValueError("uninitialized")
    result = {}
    for name, entry in data["files"].items():
        offset = entry["offset"]
        if type(offset) is not int or offset < 0:
            raise ValueError("invalid byte offset")
        result[key(name)] = offset
    return result


def update_counter(groups, name, counts):
    groups.setdefault(name, Counter()).update(counts)


class Reconciler:
    """Incremental polling, with regular complete rechecks of unchanged inputs."""

    def __init__(self, scope, previous=None):
        self.scope, self.ledger, self.sources, self.policy = scope
        self.book = Book()
        self.cache = {}
        if previous and previous.get("scope") != self.scope:
            raise ValueError("previous scope does not match")
        self.anchor = (previous or {}).get("ledger")
        self.previous = (previous or {}).get("files", {})

    def scan(self, *, full=True, on_issue=None):
        started = time.time()
        pin, *_ = load_scope()
        if pin != self.scope:
            raise ObservationError("scope_changed")
        if full:
            self.book = Book()
            self.cache.clear()
        try:
            dirty = self.book.read(self.ledger, self.anchor if self.book.end == 0 else None)
        except Exception:
            self.book = Book()
            self.cache.clear()
            raise
        try:
            state = read_json(default_home() / "tailer-state.json")
            if state["schema"] != "rawmem.tailer_state.v1":
                raise ValueError("unknown tail state")
        except (ValueError, OSError, KeyError):
            state = {}
        current, groups, problems = {}, {}, {}

        def flag(token, reason, value=1):
            problems[fingerprint(token + ":" + reason)] = value

        seen = set()
        for source, (root, opts) in self.sources.items():
            files, counts, flags = Counter(), Counter(), Counter()
            public = source if source in (*FORMATS, "powershell-history") else "unsupported"
            group = groups.setdefault(public, {})
            if root is None:
                category = "implicit_not_read" if source in (*FORMATS, "powershell-history") else "unsupported"
                update_counter(group, "inventory", {category: 1})
                continue
            try:
                offsets = file_offsets(source, state)
            except (ValueError, TypeError, KeyError, AttributeError):
                offsets = {}
                files["state_unavailable"] += 1
            files["registered"] = len(offsets)
            if source == "powershell-history":
                # v1 shell batches have no per-command byte locators.
                files["no_position_contract"] = 1
                try:
                    size = checked(root).stat().st_size
                    if offsets.get(key(root)) != size:
                        files["cursor_difference"] += 1
                        flag(source, "cursor_difference")
                except (OSError, ValueError):
                    files["missing_or_unreadable"] += 1
            else:
                origins = Counter()
                paths = []
                for path in inventory(root, source, files):
                    packed = path.suffix.lower() in PACKED
                    logical = key(path.with_suffix("") if packed else path)
                    if packed and logical not in offsets:
                        files["unregistered_archive"] += 1
                        continue
                    origins[logical] += 1
                    paths.append((path, packed, logical))
                for path, packed, logical in paths:
                    origin = (source, logical)
                    if origins[logical] > 1:
                        files["multiple_physical_versions"] += 1
                    # Match a repacked file to its previous uncompressed bytes
                    # only when there is a single physical representation.
                    token = fingerprint(source + "\0" + (logical if origins[logical] == 1 else key(path)))
                    prior = self.previous.get(token)
                    files["compressed" if packed else "plain"] += 1
                    if logical not in offsets:
                        files["not_registered"] += 1
                        flag(token, "not_registered")
                    seen.add(token)
                    try:
                        info = signature(checked(path).stat())
                        entry = self.cache.get(token)
                        # Late receipts must invalidate even an unchanged source.
                        repacked = prior and prior["compressed"] != packed
                        if not entry or info != entry.stat or origin in dirty or on_issue or repacked:
                            entry = inspect(path, source, opts, self.book.entries.get(origin, {}), self.policy,
                                            on_issue, prior["end"] if prior else None)
                            self.cache[token] = entry
                            files["read"] += 1
                            if prior:
                                if prior["end"] > entry.end:
                                    files["shortened"] += 1
                                elif prior["end"] and prior["digest"] != entry.prefix:
                                    change = "same_size_rewrite" if prior["end"] == entry.end else "prefix_rewrite"
                                    files[change] += 1
                                if repacked:
                                    files["repacked"] += 1
                                elif prior["file_id"] != list(entry.stat[:2]):
                                    files["replaced"] += 1
                    except (OSError, ValueError, EOFError, zlib.error):
                        self.cache.pop(token, None)
                        files["unreadable"] += 1
                        if packed:
                            files["archive_unreadable"] += 1
                        flag(token, "unreadable")
                        if prior:
                            current[token] = prior
                        continue
                    if logical in offsets and entry.end != offsets[logical]:
                        kind = "behind" if entry.end > offsets[logical] else "past_end"
                        files[kind] += 1
                        flag(token, kind, offsets[logical])
                    counts.update(entry.counts)
                    if origins[logical] > 1:
                        for kind in ("confirmed", "redacted"):
                            if entry.counts[kind]:
                                counts[kind] -= entry.counts[kind]
                                counts["ambiguous_path"] += entry.counts[kind]
                        flag(token, "multiple_physical_versions")
                    flags.update(entry.flags)
                    for issue, at in entry.problems.items():
                        flag(token, issue, [at, entry.counts[issue] + entry.flags[issue]])
                    for issue, number in entry.flags.items():
                        if number and issue not in {"inherited", "empty_text", "conflicting_claims"}:
                            flag(token, issue, number)
                    current[token] = {"file_id": list(entry.stat[:2]), "end": entry.end, "digest": entry.digest,
                                      "cursor": offsets.get(logical), "size": entry.stat[2],
                                      "source": source, "compressed": packed}
                files["missing_registered"] = len(offsets.keys() - origins)
                for missing in offsets.keys() - origins:
                    flag(fingerprint(source + "\0" + missing), "missing_registered")
            group.update(inventory=files, positions=counts, flags=flags)
        disappeared = self.previous.keys() - seen
        self.cache = {name: value for name, value in self.cache.items() if name in seen}
        self.anchor = {"end": self.book.end, "head": self.book.head}
        self.previous = current
        proof = {"scope": self.scope, "ledger": self.anchor, "files": current, "problems": problems}
        summary = dict(schema="rawmem.reconciliation.v1", started=started, finished=time.time(),
                       full=full, ledger=dict(self.book.counts), sources=groups, disappeared=len(disappeared))
        return summary, proof
