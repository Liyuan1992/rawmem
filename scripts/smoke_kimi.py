"""Run an installed Kimi Code against a local synthetic streaming provider.

Usage: python scripts/smoke_kimi.py PATH_TO_KIMI_MAIN_MJS
No account or remote model is used. All session records are temporary.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from rawmem.capture import append_capture
from rawmem.kimi import KimiCodeTailer
from rawmem.ledger import verify_ledger
from rawmem.tailers import TailState


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in [({"role": "assistant", "content": "Synthetic Kimi reply 完整记录"}, None), ({}, "stop")]:
            item = {"id": "synthetic-completion", "object": "chat.completion.chunk", "created": 1,
                    "model": "synthetic", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            self.wfile.write(("data: " + json.dumps(item) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def main():
    entrypoint = str(Path(sys.argv[1]).resolve())
    Path("build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kimi-smoke-", dir="build") as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        home.mkdir()
        skills = root / "skills"
        skills.mkdir()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        (home / "config.toml").write_text(f'''default_model = "synthetic"
[providers.synthetic]
type = "openai"
base_url = "http://127.0.0.1:{server.server_port}/v1"
api_key = "fake-test"
[models.synthetic]
provider = "synthetic"
model = "synthetic"
max_context_size = 32000
''', encoding="utf-8")
        env = dict(os.environ, KIMI_CODE_HOME=str(home), HOME=str(home), USERPROFILE=str(home),
                   DO_NOT_TRACK="1", OTEL_SDK_DISABLED="true")
        tailer = KimiCodeTailer(root=home)
        state = TailState(root / "offsets.json")
        assert tailer.poll(state) == []
        try:
            run = subprocess.run(["node", entrypoint, "--skills-dir", str(skills),
                                  "-p", "Reply with a synthetic greeting only. Do not use tools."],
                                 cwd=root, env=env, capture_output=True, timeout=90,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if run.returncode:
                raise AssertionError(run.stderr.decode("utf-8", errors="replace")[-3000:])
            events = tailer.poll(state)
            lines = [line for path in tailer.discover() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            assert events and [e["raw_text"] for e in events] == lines
            assert any("Synthetic Kimi reply" in line for line in lines)
            ledger = root / "ledger.jsonl"
            for event in events:
                append_capture(ledger, event)
            assert tailer.poll(state) == []
            assert verify_ledger(ledger).valid
            print(f"PASS: real Kimi Code wrote {len(lines)} wire records; all captured verbatim; ledger valid.")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    main()
