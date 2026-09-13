"""Read OpenCode 1.x message and part rows from a read-only SQLite snapshot."""
import json
import os
import sqlite3
from pathlib import Path

from .snapshots import SnapshotTailer


class OpenCodeTailer(SnapshotTailer):
    name = "opencode"

    def __init__(self, *, root=None, backfill=False):
        super().__init__(backfill=backfill)
        self.root = Path(root or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode").expanduser()

    def poll(self, state):
        status = state.tailer(self.name)
        baseline = not status["initialized"] and not self.backfill
        events = []
        path = self.root if self.root.suffix == ".db" else self.root / "opencode.db"
        if path.is_file():
            db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                for table in ("message", "part"):
                    columns = {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}
                    if not {"id", "session_id", "data"}.issubset(columns):
                        raise ValueError(f"Unsupported OpenCode {table} schema")
                    records = ((row["session_id"], f"{table}/{row['id']}",
                                json.dumps(dict(row), ensure_ascii=False, sort_keys=True))
                               for row in db.execute(f'SELECT * FROM "{table}" ORDER BY id'))
                    events.extend(self.capture(state, path, records, baseline=baseline))
            finally:
                db.close()
        status["initialized"] = True
        return events
