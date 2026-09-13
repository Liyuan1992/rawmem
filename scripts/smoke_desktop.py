"""Exercise the real packaged worker against synthetic, isolated sources."""
import json
import os
import subprocess
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from rawmem.config import save_config
from rawmem.desktop import available_port, connected, install_files, prepare_config, service_url
from rawmem.ledger import read_events, verify_ledger


def wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.2)
    raise AssertionError("Timed out waiting for packaged recorder")


def main():
    exe = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/rawmem.exe").resolve()
    with tempfile.TemporaryDirectory(prefix="desktop-smoke-", dir="build") as tmp:
        root = Path(tmp).resolve()
        with patch("sys.frozen", True, create=True), patch("sys._MEIPASS", str(Path.cwd()), create=True), patch("sys.executable", str(exe)):
            installed = install_files(root / "installed")
        assert installed.read_bytes() == exe.read_bytes()
        assert (root / "installed" / "browser-extension" / "manifest.json").exists()
        state = root / "state"
        source = root / "source" / "fictional-project"
        source.mkdir(parents=True)
        transcript = source / "session.jsonl"
        transcript.write_text(json.dumps({"type": "user", "message": {"content": "old synthetic history"}}) + "\n", encoding="utf-8")
        cfg = prepare_config(root / "records", startup=False, port=available_port())
        for item in cfg["daemon"]["tailers"].values():
            item["enabled"] = False
        cfg["daemon"]["tailers"]["claude_code"].update(enabled=True, root=str(source.parent), interval_seconds=0.1)
        buddy = root / "workbuddy" / "projects" / "fictional-workspace"
        buddy.mkdir(parents=True)
        buddy_file = buddy / "fictional-session.jsonl"
        buddy_file.touch()
        cfg["daemon"]["tailers"]["workbuddy"].update(enabled=True, root=str(buddy.parent.parent), interval_seconds=0.1)
        claw = root / "openclaw" / "agents" / "fictional-agent"
        (claw / "sessions").mkdir(parents=True)
        (claw / "agent").mkdir()
        claw_file = claw / "sessions" / "fictional-session.jsonl"
        claw_file.touch()
        claw_db = claw / "agent" / "openclaw-agent.sqlite"
        db = sqlite3.connect(claw_db)
        db.execute("CREATE TABLE transcript_events(session_id TEXT,seq INTEGER,event_json TEXT)")
        db.commit()
        db.close()
        cfg["daemon"]["tailers"]["openclaw"].update(enabled=True, root=str(root / "openclaw"), interval_seconds=0.1)
        kimi_root = root / "kimi"
        kimi_wire = kimi_root / "sessions/work/session/agents/main/wire.jsonl"
        kimi_wire.parent.mkdir(parents=True)
        kimi_wire.touch()
        cfg["daemon"]["tailers"]["kimi_code"].update(enabled=True, root=str(kimi_root), interval_seconds=0.1)
        cline_root = root / "cline"
        cline_file = cline_root / "sessions/s/s.messages.json"
        cline_file.parent.mkdir(parents=True)
        cfg["daemon"]["tailers"]["cline"].update(enabled=True, root=str(cline_root), interval_seconds=0.1)
        opencode_root = root / "opencode"
        opencode_root.mkdir()
        ocdb = sqlite3.connect(opencode_root / "opencode.db")
        for table in ("message", "part"):
            ocdb.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY,session_id TEXT,data TEXT)")
        ocdb.commit()
        ocdb.close()
        cfg["daemon"]["tailers"]["opencode"].update(enabled=True, root=str(opencode_root), interval_seconds=0.1)
        cfg["daemon"]["cycle_seconds"] = 0.1
        save_config(state / "config.json", cfg)
        command = [str(installed), "--state-dir", str(state), "--background"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        process = subprocess.Popen(command, creationflags=flags)
        ledger = Path(cfg["ledger"])
        try:
            wait_for(lambda: connected(cfg))
            wait_for(lambda: (state / "tailer-state.json").exists())
            wait_for(lambda: "openclaw-sqlite" in json.loads((state / "tailer-state.json").read_text())["tailers"])
            # Larger than the previous 8 MiB source batch. Footer must survive.
            text = "x" * (9 * 1024 * 1024) + "\n虚构记录结尾"
            with transcript.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"type": "user", "message": {"content": text}}, ensure_ascii=False) + "\n")
            wait_for(lambda: any(e.get("raw_text") == text for e in read_events(ledger)))
            with buddy_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"type":"message","id":"buddy-one","role":"user","content":[{"type":"input_text","text":"fictional WorkBuddy text"}]}) + "\n")
            claw_event = {"type":"message","id":"claw-one","message":{"role":"user","content":"fictional OpenClaw text"}}
            with claw_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(claw_event) + "\n")
            db = sqlite3.connect(claw_db)
            db.execute("INSERT INTO transcript_events VALUES (?,?,?)", ("fictional-session", 1, json.dumps(claw_event)))
            db.commit()
            db.close()
            wait_for(lambda: {"workbuddy", "openclaw"}.issubset({e["source"] for e in read_events(ledger)}))
            kimi_line = json.dumps({"type": "content.part", "text": "fictional Kimi full record"})
            kimi_wire.write_text(kimi_line + "\n", encoding="utf-8")
            wait_for(lambda: any(e["source"] == "kimi-code" and e["raw_text"] == kimi_line for e in read_events(ledger)))
            cline_file.write_text('{"messages":[{"role":"user","content":"synthetic Cline"}]}')
            ocdb = sqlite3.connect(opencode_root / "opencode.db")
            ocdb.execute("INSERT INTO part VALUES ('p','s','synthetic OpenCode')")
            ocdb.commit()
            ocdb.close()
            wait_for(lambda: {"cline", "opencode"}.issubset({e["source"] for e in read_events(ledger)}))
            request = Request(service_url(cfg, "/capture"), data=json.dumps({"source": "browser", "raw_text": "synthetic webpage " * 2000, "payload":{"url":"https://example.test/fictional"}}).encode(), headers={"X-Rawmem-Token": cfg["daemon"]["serve"]["token"]})
            with urlopen(request, timeout=15) as response:
                assert json.load(response)["ok"]
            with urlopen(request, timeout=15) as response:
                assert json.load(response)["duplicate"]
            duplicate = subprocess.run(command, timeout=20, creationflags=flags)
            assert duplicate.returncode == 0
            events = read_events(ledger)
            assert sum(e["event_type"] == "daemon_start" for e in events) == 1
            assert sum(e["source"] == "openclaw" for e in events) == 1
            assert sum(e["source"] == "browser" for e in events) == 1
            assert not any(e["raw_text"] == "old synthetic history" for e in events)
            assert verify_ledger(ledger).valid
            (state / "stop-request").touch()
            assert process.wait(timeout=30) == 0
            assert not connected(cfg)
            process = subprocess.Popen(command, creationflags=flags)
            wait_for(lambda: connected(cfg))
            with urlopen(request, timeout=15) as response:
                assert json.load(response)["duplicate"]
            with transcript.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"type": "user", "message": {"content": "synthetic after restart"}}) + "\n")
            wait_for(lambda: any(e.get("raw_text") == "synthetic after restart" for e in read_events(ledger)))
            events = read_events(ledger)
            assert sum(e.get("raw_text") == text for e in events) == 1
            assert sum(e["source"] == "browser" for e in events) == 1
            assert verify_ledger(ledger).valid
            (state / "stop-request").touch()
            assert process.wait(timeout=30) == 0
            print("PASS: installed EXE, 9 MiB source, Kimi Code, OpenCode, Cline, WorkBuddy, OpenClaw JSONL/SQLite, browser dedupe, singleton, intact ledger, stop/restart/resume")
        finally:
            if process.poll() is None:
                (state / "stop-request").touch()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=10)


if __name__ == "__main__":
    main()
