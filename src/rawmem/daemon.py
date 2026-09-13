"""Single resident process that runs every background capture surface.

One daemon = capture endpoint (serve) + AI-session/shell-history tailers +
clipboard poller + optional file watchers. Each surface is a periodic task
with its own interval inside one scheduler loop, so "background capture"
needs exactly one process and one autostart entry.
"""

from __future__ import annotations

import hashlib
import copy
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, TextIO

from .clipboard import ClipboardTailer
from .capture import append_capture as append_event
from .config import load_global_config, new_capture_token
from .ledger import build_event, default_home, resolve_ledger_path, utc_now_iso
from .privacy import CapturePolicy
from .tailers import TailState, build_tailers_from_config
from .watcher import watch_once
from .web_capture import create_capture_server


@dataclass
class CaptureRunResult:
    events: int = 0
    skipped: int = 0
    redactions: int = 0
    tracked_files: int = 0
    available_files: int = 0


@dataclass
class PeriodicTask:
    name: str
    interval_seconds: float
    run: Callable[[], int | CaptureRunResult]
    next_due: float = 0.0
    runs: int = 0
    events: int = 0
    skipped: int = 0
    redactions: int = 0
    tracked_files: int = 0
    available_files: int = 0
    errors: int = 0
    last_error: str | None = None
    last_run_ts: str | None = None

    def tick(self, now: float) -> None:
        if now < self.next_due:
            return
        self.next_due = now + self.interval_seconds
        self.runs += 1
        self.last_run_ts = utc_now_iso()
        try:
            result = self.run()
            self.last_error = None
            if isinstance(result, CaptureRunResult):
                self.events += result.events
                self.skipped += result.skipped
                self.redactions += result.redactions
                self.tracked_files = result.tracked_files
                self.available_files = result.available_files
            else:
                self.events += result
        except Exception as exc:  # noqa: BLE001 - one surface must not kill the daemon
            self.errors += 1
            self.last_error = f"{type(exc).__name__}: {exc}"


def status_path() -> Path:
    return default_home() / "daemon-status.json"


def tail_state_path() -> Path:
    return default_home() / "tailer-state.json"


def build_tasks(
    config: dict[str, Any],
    *,
    ledger: Path,
    state: TailState,
    backfill: bool = False,
    policy: CapturePolicy | None = None,
) -> list[PeriodicTask]:
    daemon_cfg = config.get("daemon") or {}
    tailer_cfg = daemon_cfg.get("tailers") or {}
    tasks: list[PeriodicTask] = []
    capture_policy = policy or CapturePolicy.from_config(config.get("privacy"))

    def make_tailer_task(tailer: Any, interval: float) -> PeriodicTask:
        def run() -> CaptureRunResult:
            checkpoint = copy.deepcopy(state.data)
            try:
                return capture()
            except Exception:
                # Failed writes must not acknowledge unread evidence. A retry
                # may repeat an already appended event (at-least-once capture).
                state.data = checkpoint
                raise

        def capture() -> CaptureRunResult:
            events = tailer.poll(state)
            saved = 0
            skipped = 0
            redactions = 0
            for event in events:
                decision = capture_policy.apply(event)
                if not decision.accepted or decision.event is None:
                    skipped += 1
                    continue
                result = append_event(ledger, decision.event)
                saved += int(not result.get("_capture_duplicate"))
                redactions += decision.redaction_count
            state.save()
            coverage = tailer.coverage(state)
            return CaptureRunResult(
                events=saved,
                skipped=skipped,
                redactions=redactions,
                tracked_files=coverage["tracked_files"],
                available_files=coverage["available_files"],
            )

        return PeriodicTask(name=tailer.name, interval_seconds=interval, run=run)

    for tailer in build_tailers_from_config(tailer_cfg, backfill=backfill):
        section = tailer_cfg.get(tailer.name.replace("-", "_")) or {}
        interval = float(section.get("interval_seconds", 20))
        tasks.append(make_tailer_task(tailer, interval))

    clip_cfg = tailer_cfg.get("clipboard") or {}
    if clip_cfg.get("enabled", True):
        clip_tailer = ClipboardTailer()
        tasks.append(make_tailer_task(clip_tailer, float(clip_cfg.get("interval_seconds", 4))))

    watch_cfg = daemon_cfg.get("watch") or {}
    if watch_cfg.get("enabled", False):
        interval = float(watch_cfg.get("interval_seconds", 120))
        ignore_globs = watch_cfg.get("ignore_globs")
        for root in watch_cfg.get("roots") or []:
            root_path = Path(root).expanduser()
            if not root_path.is_dir():
                continue
            digest = hashlib.sha256(str(root_path.resolve()).lower().encode("utf-8")).hexdigest()[:12]
            watch_state = default_home() / f"watch-state-{digest}.json"

            def run(root_path: Path = root_path, watch_state: Path = watch_state) -> int:
                saved = watch_once(
                    root=root_path,
                    ledger_path=ledger,
                    state_path=watch_state,
                    ignore_globs=ignore_globs,
                    event_policy=lambda event: capture_policy.apply(event).event,
                )
                return 1 if saved else 0

            tasks.append(
                PeriodicTask(name=f"watch:{root_path.name}", interval_seconds=interval, run=run)
            )

    return tasks


def write_status(
    tasks: list[PeriodicTask],
    *,
    ledger: Path,
    serve_info: dict[str, Any] | None,
    started_ts: str,
) -> None:
    data = {
        "schema": "rawmem.daemon_status.v1",
        "pid": os.getpid(),
        "started_ts": started_ts,
        "updated_ts": utc_now_iso(),
        "ledger": str(ledger),
        "serve": serve_info,
        "source_coverage": {
            "enabled_sources": [task.name for task in tasks],
            "source_count": len(tasks),
            "healthy_source_count": sum(1 for task in tasks if task.errors == 0),
            "events": sum(task.events for task in tasks),
            "skipped": sum(task.skipped for task in tasks),
            "redactions": sum(task.redactions for task in tasks),
            "tracked_files": sum(task.tracked_files for task in tasks),
            "available_files": sum(task.available_files for task in tasks),
        },
        "tasks": [
            {
                "name": task.name,
                "interval_seconds": task.interval_seconds,
                "runs": task.runs,
                "events": task.events,
                "skipped": task.skipped,
                "redactions": task.redactions,
                "tracked_files": task.tracked_files,
                "available_files": task.available_files,
                "errors": task.errors,
                "last_error": task.last_error,
                "last_run_ts": task.last_run_ts,
            }
            for task in tasks
        ],
    }
    target = status_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def open_log(log_file: str | Path | None) -> TextIO:
    # Under pythonw.exe there is no console; stdout is None.
    if log_file:
        path = Path(log_file).expanduser()
    elif sys.stdout is None:
        path = default_home() / "daemon.log"
    else:
        return sys.stdout
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("a", encoding="utf-8")


def run_daemon(
    *,
    once: bool = False,
    serve: bool = True,
    backfill: bool = False,
    log_file: str | Path | None = None,
    config: dict[str, Any] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> int:
    cfg = config or load_global_config()
    ledger = resolve_ledger_path(cfg.get("ledger"))
    state = TailState(tail_state_path())
    policy = CapturePolicy.from_config(cfg.get("privacy"))
    log = open_log(log_file)

    def emit(message: str) -> None:
        print(f"{utc_now_iso()} {message}", file=log, flush=True)

    daemon_cfg = cfg.get("daemon") or {}
    serve_cfg = daemon_cfg.get("serve") or {}
    server = None
    serve_info: dict[str, Any] | None = None
    if serve and serve_cfg.get("enabled", True) and not once:
        host = serve_cfg.get("host", "127.0.0.1")
        port = int(serve_cfg.get("port", 8765))
        require_token = bool(serve_cfg.get("require_token", True))
        token = serve_cfg.get("token")
        if require_token and (not isinstance(token, str) or not token.strip()):
            token = new_capture_token()
            emit("daemon: generated ephemeral capture token; run `rawmem config --show-browser-token` after setup for extension use")
        try:
            server = create_capture_server(
                host=host,
                port=port,
                ledger_path=ledger,
                token=token if isinstance(token, str) else None,
                require_token=require_token,
                allowed_origins=serve_cfg.get("allowed_origins"),
                event_policy=lambda event: policy.apply(event).event,
            )
        except OSError as exc:
            emit(f"daemon: port {port} unavailable ({exc}); another daemon is likely running")
            return 1
        thread = threading.Thread(target=server.serve_forever, name="rawmem-serve", daemon=True)
        thread.start()
        serve_info = {"host": host, "port": port, "auth": "required" if require_token else "disabled"}
        emit(f"daemon: capture endpoint on http://{host}:{port}")

    tasks = build_tasks(cfg, ledger=ledger, state=state, backfill=backfill, policy=policy)
    if not tasks:
        emit("daemon: no capture tasks enabled; check ~/.rawmem/config.json")
        return 1
    started_ts = utc_now_iso()
    emit(f"daemon: {len(tasks)} tasks -> {ledger}")

    if not once:
        append_event(
            ledger,
            build_event(
                source="rawmem",
                event_type="daemon_start",
                project="rawmem",
                cwd=Path.home(),
                summary=f"rawmem daemon started with {len(tasks)} tasks",
                raw_text="\n".join(task.name for task in tasks),
                tags=["daemon"],
                payload={"tasks": [task.name for task in tasks], "serve": serve_info},
            ),
        )

    cycle = float(daemon_cfg.get("cycle_seconds", 1.0))
    try:
        if once:
            total = 0
            for task in tasks:
                task.tick(time.monotonic())
                if task.last_error:
                    emit(f"daemon: task {task.name} error: {task.last_error}")
                total += task.events
            state.save()
            write_status(tasks, ledger=ledger, serve_info=serve_info, started_ts=started_ts)
            emit(f"daemon: single pass captured {total} event(s)")
            return 0
        last_status = 0.0
        reported_errors: dict[str, str] = {}
        while not (stop_requested and stop_requested()):
            now = time.monotonic()
            for task in tasks:
                task.tick(now)
                if task.last_error and reported_errors.get(task.name) != task.last_error:
                    reported_errors[task.name] = task.last_error
                    emit(f"daemon: task {task.name} error: {task.last_error}")
            if now - last_status >= 10:
                last_status = now
                write_status(tasks, ledger=ledger, serve_info=serve_info, started_ts=started_ts)
            time.sleep(cycle)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        state.save()
        write_status(tasks, ledger=ledger, serve_info=serve_info, started_ts=started_ts)
        if log_file:
            log.close()
    return 0


def read_status() -> dict[str, Any] | None:
    target = status_path()
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
