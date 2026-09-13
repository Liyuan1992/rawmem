from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from rawmem.capture import append_capture
from rawmem.ledger import read_events
from rawmem.openclaw import OpenClawTailer
from rawmem.workbuddy import WorkBuddyTailer
from rawmem.tailers import TailState


class NewAdapterTests(unittest.TestCase):
    def test_workbuddy_baseline_full_blocks_and_source_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "projects" / "fictional-workspace"
            source.mkdir(parents=True)
            path = source / "fictional-session.jsonl"
            path.write_text(json.dumps({"type":"message","role":"user","id":"old","content":"old"})+"\n")
            tailer = WorkBuddyTailer(root=root)
            state = TailState(root / "state.json")
            self.assertEqual(tailer.poll(state), [])
            text = "原始文字" * 10000 + "END"
            with path.open("a",encoding="utf-8") as f:
                f.write(json.dumps({"type":"message","role":"assistant","id":"message-new","sessionId":"fictional-session",
                    "content":[{"type":"output_text","text":text},{"type":"output_text","text":"second block"}]})+"\n")
            event = tailer.poll(state)[0]
            self.assertEqual(event["raw_text"],text+"\n\nsecond block")
            self.assertEqual(event["payload"]["record_identity"]["record"],"message-new")
            self.assertEqual(tailer.poll(state),[])

    def test_openclaw_sqlite_and_jsonl_share_record_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "agents" / "fictional-agent" / "sessions"
            legacy.mkdir(parents=True)
            sql_dir = legacy.parent / "agent"
            sql_dir.mkdir()
            database = sql_dir / "openclaw-agent.sqlite"
            event = {"type":"message","id":"message-one","message":{"role":"user","content":[{"type":"text","text":"fictional complete text"}]}}
            (legacy / "fictional-session.jsonl").write_text(json.dumps(event)+"\n")
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("CREATE TABLE transcript_events(session_id TEXT,seq INTEGER,event_json TEXT,created_at INTEGER,PRIMARY KEY(session_id,seq))")
                db.execute("INSERT INTO transcript_events VALUES (?,?,?,?)",("fictional-session",1,json.dumps(event),0))
            original=database.read_bytes()
            tailer=OpenClawTailer(root=root,backfill=True)
            state=TailState(root/'state.json')
            events=tailer.poll(state)
            self.assertEqual(len(events),2)
            ledger=root/'events.jsonl'
            for item in events:append_capture(ledger,item)
            self.assertEqual(len(read_events(ledger)),1)
            self.assertEqual(database.read_bytes(),original)
            self.assertEqual(tailer.poll(state),[])

    def test_sqlite_baseline_then_new_message_keeps_same_text_at_new_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'agents'/'fictional'/'agent';folder.mkdir(parents=True)
            path=folder/'openclaw-agent.sqlite'
            def message(record):return json.dumps({'type':'message','id':record,'message':{'role':'user','content':'yes'}})
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE transcript_events(session_id TEXT,seq INTEGER,event_json TEXT)')
                db.execute('INSERT INTO transcript_events VALUES (?,?,?)',('session',1,message('one')))
            tailer=OpenClawTailer(root=root);state=TailState(root/'state.json')
            self.assertEqual(tailer.poll(state),[])
            with closing(sqlite3.connect(path)) as db, db:db.execute('INSERT INTO transcript_events VALUES (?,?,?)',('session',2,message('two')))
            events=tailer.poll(state)
            self.assertEqual(len(events),1)
            self.assertEqual(events[0]['payload']['message_id'],'two')
