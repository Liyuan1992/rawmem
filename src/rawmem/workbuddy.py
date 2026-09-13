"""WorkBuddy 5.1 JSONL history adapter; no dependency on the desktop app."""
import json
import os
from pathlib import Path

from .ledger import build_event, summarize
from .tailers import FileTailer


class WorkBuddyTailer(FileTailer):
    name = "workbuddy"

    def __init__(self, *, root=None, backfill=False):
        super().__init__(backfill=backfill)
        self.root = Path(root or os.environ.get("WORKBUDDY_CONFIG_DIR") or Path.home() / ".workbuddy").expanduser()

    def discover(self):
        return sorted((self.root / "projects").glob("*/*.jsonl"))

    def register_file(self, path, entry):
        entry["meta"]["session_id"] = path.stem

    def parse_line(self, line, entry, path):
        item = json.loads(line)
        if not isinstance(item, dict):
            return None
        if item.get("cwd"):
            entry["meta"]["cwd"] = item["cwd"]
        if item.get("type") != "message" or item.get("role") not in ("user", "assistant"):
            return None
        content = item.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n\n".join(block["text"] for block in content if isinstance(block, dict)
                and block.get("type") in ("text", "input_text", "output_text") and isinstance(block.get("text"), str))
        else:
            text = ""
        if not text.strip():
            return None
        session = item.get("sessionId") or entry["meta"].get("session_id") or path.stem
        payload = {"session_id": session, "message_id": item.get("id"), "orig_ts": item.get("timestamp"),
            "transcript": str(path), "truncated": False}
        if item.get("id"):
            payload["record_identity"] = {"provider": self.name, "conversation": session, "record": item["id"]}
        # Preserve explicit source flags as evidence, not an inferred user claim.
        provider = item.get("providerData") or {}
        if isinstance(provider, dict):
            payload["source_flags"] = {k: provider[k] for k in ("agent", "skipRun", "isCompactInternal") if k in provider}
        cwd = entry["meta"].get("cwd") or self.root
        return build_event(source=self.name, event_type=f"agent_{item['role']}_turn", project=Path(cwd).name,
            cwd=cwd, raw_text=text, summary=summarize(text), tags=["agent", self.name], payload=payload)
