"""Read-only adapters for OpenClaw transcript JSONL and transcript_events SQLite."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from .ledger import build_event, summarize
from .tailers import FileTailer, TailState, _extract_text_blocks


class OpenClawTailer(FileTailer):
    name = "openclaw"

    def __init__(self, *, root: str | Path | None = None, backfill: bool = False):
        super().__init__(backfill=backfill)
        self.root = Path(root or os.environ.get("OPENCLAW_STATE_DIR") or Path.home() / ".openclaw").expanduser()

    def discover(self):
        return sorted((self.root / "agents").glob("*/sessions/*.jsonl"))

    def register_file(self, path, entry):
        entry["meta"]["session_id"] = path.stem
        entry["meta"]["agent_id"] = path.parent.parent.name

    def parse_line(self, line, entry, path):
        data = json.loads(line)
        if not isinstance(data, dict):
            return None
        if data.get("type") == "session":
            entry["meta"]["session_id"] = data.get("id") or path.stem
            entry["meta"]["cwd"] = data.get("cwd")
            return None
        message = data.get("message")
        if data.get("type") != "message" or not isinstance(message, dict):
            return None
        role = message.get("role")
        if role not in ("user", "assistant"):
            return None
        text = _extract_text_blocks(message.get("content"))
        if not text.strip():
            return None
        meta = entry["meta"]
        session = str(meta.get("session_id") or path.stem)
        agent = str(meta.get("agent_id") or "unknown")
        payload: dict[str, Any] = {"session_id": session, "agent_id": agent,
            "message_id": data.get("id"), "orig_ts": data.get("timestamp") or message.get("timestamp"),
            "transcript": str(path), "truncated": False}
        if data.get("id"):
            payload["record_identity"] = {"provider": "openclaw", "conversation": f"{agent}/{session}", "record": data["id"]}
        return build_event(source=self.name, event_type=f"agent_{role}_turn", project=agent,
            cwd=meta.get("cwd") or self.root, summary=summarize(text), raw_text=text,
            tags=["agent", "openclaw"], payload=payload)

    def poll(self, state: TailState):
        # Each surface has an independent first-run baseline.
        events = super().poll(state)
        sql = state.tailer("openclaw-sqlite")
        first_run = not sql["initialized"]
        for path in sorted((self.root / "agents").glob("*/agent/openclaw-agent.sqlite")):
            entry = sql["files"].setdefault(str(path), {"sessions": {}})
            connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
            try:
                connection.execute("PRAGMA query_only = ON")
                columns = {row[1] for row in connection.execute("PRAGMA table_info(transcript_events)")}
                if not {"session_id", "seq", "event_json"}.issubset(columns):
                    raise ValueError("Unsupported OpenClaw transcript_events schema")
                # A consistent read snapshot; never modify the source database.
                connection.execute("BEGIN")
                sessions = connection.execute("SELECT session_id, MAX(seq) FROM transcript_events GROUP BY session_id").fetchall()
                for session, maximum in sessions:
                    previous = entry["sessions"].get(session)
                    if previous is None and first_run and not self.backfill:
                        entry["sessions"][session] = maximum
                        continue
                    previous = previous if previous is not None and previous <= maximum else -1
                    rows = connection.execute("SELECT seq, event_json FROM transcript_events WHERE session_id=? AND seq>? ORDER BY seq LIMIT 500", (session, previous))
                    for seq, raw in rows:
                        meta = {"session_id": session, "agent_id": path.parent.parent.name}
                        event = self.parse_line(raw, {"meta": meta}, path)
                        if event is not None:
                            event["payload"]["source_record"] = {"session": session, "seq": seq}
                            event["payload"]["storage"] = "sqlite"
                            events.append(event)
                        entry["sessions"][session] = seq
            finally:
                connection.close()
        sql["initialized"] = True
        return events

    def coverage(self, state):
        paths = set(state.tailer(self.name)["files"]) | set(state.tailer("openclaw-sqlite")["files"])
        return {"tracked_files": len(paths), "available_files": sum(Path(p).is_file() for p in paths)}
