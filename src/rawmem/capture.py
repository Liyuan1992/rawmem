"""Conservative recording dedupe. The SQLite index is rebuildable, never evidence."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .ledger import append_event, canonical_json, ledger_identity
from .locking import exclusive_file_lock


def capture_key(event: dict[str, Any]) -> str | None:
    payload = event.get("payload") or {}
    if not isinstance(payload, dict):
        return None
    identity = payload.get("record_identity")
    if isinstance(identity, dict) and all(identity.get(k) for k in ("provider", "conversation", "record")):
        locator = {key: identity[key] for key in ("provider", "conversation", "record")}
    elif event.get("source") == "browser" and payload.get("url"):
        # A page snapshot is scoped to its exact URL, including SPA fragments.
        locator = {"source": "browser", "url": payload["url"], "kind": event.get("event_type")}
    else:
        session = payload.get("session_id") or payload.get("transcript")
        record = payload.get("uuid") or payload.get("message_id") or payload.get("source_record")
        if record is None and payload.get("turn") is not None and payload.get("step") is not None:
            record = [payload["turn"], payload["step"]]
        if record is None:
            record = payload.get("call_id")
        if session is None or record is None:
            # Identical text at unknown positions is not proof of duplication.
            return None
        locator = {"source": event.get("source"), "session": session, "record": record, "kind": event.get("event_type")}
        if event.get("source") == "codex" and event.get("event_type") == "agent_communication":
            locator["communication"] = payload.get("communication")
        origin = payload.get("codex")
        if event.get("source") == "codex" and isinstance(origin, dict) and origin.get("delivery") == "async":
            locator["async"] = [origin.get("message_id"), origin.get("questions")]
    body = {"locator": locator, "text": event.get("raw_text", "")}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def append_capture(ledger_path: str | Path, event: dict[str, Any]) -> dict[str, Any]:
    key = capture_key(event)
    if key is None:
        return append_event(ledger_path, event)
    path = Path(ledger_path)
    with exclusive_file_lock(path.with_name(path.name + ".capture.lock")):
        identity = ledger_identity(path)
        index = path.with_name(path.name + ".capture.sqlite3")
        db = sqlite3.connect(index)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS meta (id INTEGER PRIMARY KEY, ledger_id TEXT, offset INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS captures (key TEXT PRIMARY KEY, offset INTEGER NOT NULL)")
            meta = db.execute("SELECT ledger_id, offset FROM meta WHERE id=1").fetchone()
            size = path.stat().st_size if path.exists() else 0
            if not meta or meta[0] != identity or meta[1] > size:
                db.execute("DELETE FROM captures")
                db.execute("INSERT OR REPLACE INTO meta VALUES (1, ?, 0)", (identity,))
                offset = 0
            else:
                offset = meta[1]
            offset = _index_new_records(db, path, offset)
            found = db.execute("SELECT offset FROM captures WHERE key=?", (key,)).fetchone()
            if found:
                with path.open("rb") as handle:
                    handle.seek(found[0])
                    saved = json.loads(handle.readline())
                if capture_key(saved) != key:
                    raise ValueError("Capture index does not match the ledger; remove the derived capture index to rebuild")
                db.commit()
                return {**saved, "_capture_duplicate": True}
            saved = append_event(path, event)
            _index_new_records(db, path, offset)
            db.commit()
            return saved
        finally:
            db.close()


def _index_new_records(db: sqlite3.Connection, path: Path, offset: int) -> int:
    if not path.exists():
        return 0
    with path.open("rb") as handle:
        handle.seek(offset)
        while True:
            start = handle.tell()
            raw = handle.readline()
            if not raw or not raw.endswith(b"\n"):
                break
            event = json.loads(raw)
            key = capture_key(event)
            if key:
                db.execute("INSERT OR IGNORE INTO captures VALUES (?, ?)", (key, start))
            offset = handle.tell()
    db.execute("UPDATE meta SET offset=? WHERE id=1", (offset,))
    return offset
