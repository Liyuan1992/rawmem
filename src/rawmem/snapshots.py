"""Observe mutable source records without rewriting captured evidence."""
import hashlib
from pathlib import Path

from .ledger import build_event


class SnapshotTailer:
    def __init__(self, *, backfill=False):
        self.backfill = backfill

    def capture(self, state, path, records, *, baseline):
        entry = state.tailer(self.name)["files"].setdefault(str(path), {})
        events = []
        for session, record, text in records:
            key = f"{session}/{record}"
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if entry.get(key) == digest:
                continue
            entry[key] = digest
            if baseline:
                continue
            events.append(build_event(source=self.name, event_type="agent_source_record",
                project=self.name, cwd=path.parent, raw_text=text,
                summary=f"{self.name}: {record}", tags=["agent", self.name],
                payload={"session_id": session, "transcript": str(path), "truncated": False,
                    "record_identity": {"provider": self.name, "conversation": session, "record": record},
                    "external_resources_copied": False}))
        return events

    def coverage(self, state):
        paths = state.tailer(self.name)["files"]
        return {"tracked_files": len(paths), "available_files": sum(Path(p).is_file() for p in paths)}
