"""Capture Cline 3.x CLI snapshots and legacy IDE task histories."""
import json
import os
from pathlib import Path

from .snapshots import SnapshotTailer


class ClineTailer(SnapshotTailer):
    name = "cline"

    def __init__(self, *, root=None, backfill=False):
        super().__init__(backfill=backfill)
        if root:
            self.roots = [Path(root).expanduser()]
        else:
            self.roots = [Path(os.environ.get("CLINE_DATA_DIR") or Path(os.environ.get("CLINE_DIR") or Path.home() / ".cline") / "data")]
            appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
            self.roots.extend(appdata / product / "User/globalStorage/saoudrizwan.claude-dev" for product in ("Code", "Code - Insiders", "VSCodium", "Cursor"))

    def discover(self):
        paths = set()
        for root in self.roots:
            for pattern in ("sessions/*/*.messages.json", "tasks/*/api_conversation_history.json", "tasks/*/ui_messages.json"):
                paths.update(root.glob(pattern))
        return sorted(paths)

    def poll(self, state):
        status = state.tailer(self.name)
        baseline = not status["initialized"] and not self.backfill
        events = []
        for path in self.discover():
            try:
                text = path.read_text(encoding="utf-8")
                data = json.loads(text)
            except (OSError, ValueError):
                # An incomplete rewrite is retried without acknowledging it.
                continue
            if not isinstance(data, (dict, list)):
                continue
            session = str(data.get("sessionId") or path.parent.name) if isinstance(data, dict) else path.parent.name
            # Preserve the entire source document, including system prompt and
            # fields unknown to this adapter; changing snapshots are new evidence.
            events.extend(self.capture(state, path, [(session, path.name, text)], baseline=baseline))
        status["initialized"] = True
        return events
