"""Capture Kimi Code's durable wire journal without interpreting it as memory."""
import json
import os
from pathlib import Path

from .ledger import build_event
from .tailers import FileTailer


class KimiCodeTailer(FileTailer):
    name = "kimi-code"

    def __init__(self, *, root=None, backfill=False):
        super().__init__(backfill=backfill)
        self.root = Path(root or os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code").expanduser()

    def discover(self):
        return sorted((self.root / "sessions").glob("*/*/agents/*/wire.jsonl"))

    def parse_line(self, line, entry, path):
        item = json.loads(line)
        if not isinstance(item, dict) or not isinstance(item.get("type"), str):
            return None
        # Keep the complete serialized record, including tool results, unknown
        # future event fields, compaction markers and metadata. Wire records are
        # evidence fragments, not necessarily complete assistant messages.
        session = path.parents[2].name
        agent = path.parent.name
        return build_event(
            source=self.name, event_type="agent_wire_record", project=path.parents[3].name,
            cwd=path.parents[2], raw_text=line,
            summary=f"Kimi Code: {item['type']}", tags=["agent", self.name, "wire"],
            payload={"session_id": session, "agent_id": agent,
                     "wire_type": item["type"], "transcript": str(path),
                     "truncated": False, "capture_format": "kimi-code.wire.jsonl",
                     "external_resources_copied": False},
        )
