"""A separate, explicitly started v1 recorder observer. Never starts a recorder."""
from __future__ import annotations

import json
import locale
import math
import os
import shutil
import stat
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .audit_sources import FORMATS, checked, key, plain
from .incidents import explain
from .ledger import _atomic_write_json, default_home
from .locking import exclusive_file_lock
from .reconcile import ObservationError, Reconciler, canonical, fingerprint, load_scope, read_json

PULSE = 30
POLL = 300
SCRUB = 7 * 86400
WARMUP = 1800
SCHEMA = "rawmem.capture_health.v1"


def folder() -> Path:
    return default_home() / "reconciliation"


def _time(value):
    if not isinstance(value, str):
        raise ValueError("invalid timestamp")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("expected time zone")
    return stamp.timestamp()


def _age(now, stamp):
    if type(stamp) not in (int, float) or not math.isfinite(stamp):
        raise ValueError("invalid clock")
    return int(now - stamp)


def _reason(exc):
    return str(exc) if isinstance(exc, ObservationError) else type(exc).__name__


def _publish(path, data):
    # In particular, a brief Windows sharing violation is not a reason to
    # discard an observation or let an error reporting path kill the watcher.
    for attempt in range(4):
        try:
            checked(path.parent)
            _atomic_write_json(path, data)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.1 * (2 ** attempt))


def heartbeat(scope, now, issues=None):
    """Return a compact health code and optionally collect safe per-task evidence."""
    try:
        data = read_json(default_home() / "daemon-status.json")
        if data["schema"] != "rawmem.daemon_status.v1" or key(data["ledger"]) != key(scope[1]):
            return "wrong_recorder"
        if not 0 <= _age(now, _time(data["updated_ts"])) <= 90:
            return "recorder_stale"
        tasks = {r["name"]: r for r in data["tasks"]}
        findings = []
        for name in scope[2]:
            task = tasks.get(name)
            details = {"source": name if name in (*FORMATS, "powershell-history", "clipboard") else "unsupported"}
            if task is None:
                details["reason"] = "source_not_running"
            else:
                delay = task["interval_seconds"]
                if type(delay) not in (int, float) or not math.isfinite(delay) or delay <= 0:
                    details["reason"] = "invalid_task"
                elif not task["runs"] or task["last_error"]:
                    details["reason"] = "source_error"
                else:
                    age = _age(now, _time(task["last_run_ts"]))
                    limit = max(90, 3 * delay)
                    if 0 <= age <= limit:
                        continue
                    details.update(reason="source_stale", age_seconds=age, limit_seconds=limit)
            findings.append(details)
        if issues is not None:
            issues.extend(findings)
        return findings[0]["reason"] if findings else "fresh"
    except (OSError, KeyError, ValueError, AttributeError, TypeError, OverflowError):
        return "recorder_unknown"


def findings(summary):
    """Coverage gaps and uncertainty are distinct from process availability."""
    codes = set()
    if summary["disappeared"]:
        codes.add("disappeared")
    for name in ("no_locator", "extra_at_offset"):
        if summary["ledger"].get(name):
            codes.add(name)
    for group in summary["sources"].values():
        for name, number in group["inventory"].items():
            if number and name not in ("registered", "plain", "compressed", "read", "repacked"):
                codes.add(name)
        for name, number in group.get("flags", {}).items():
            if number and name not in ("communication_disabled", "structured_questions"):
                codes.add(name)
        for name, number in group.get("positions", {}).items():
            if number and name != "confirmed":
                codes.add(name)
    return sorted(codes)


def status(now=None):
    """Read-only. Stopped, unreadable, stale and unproved are never healthy."""
    now = time.time() if now is None else now
    result = {"schema": SCHEMA, "observer": "unknown", "recorder": "unknown",
              "inventory": "unknown", "full_check": "unknown", "findings": []}
    try:
        scope = load_scope()
        result["recorder_issues"] = []
        result["recorder"] = heartbeat(scope, now, result["recorder_issues"])
        data = read_json(folder() / "status.json")
        if data["schema"] != SCHEMA or data["scope"] != scope[0]:
            result["observer"] = "scope_changed"
            return result
        age = _age(now, data["pulse"])
        result["observer"] = data["phase"] if 0 <= age <= 3 * PULSE else "stale"
        result["pulse_age_seconds"] = age
        result["last_notice"] = data.get("last_notice")
        result["last_recorder_ok"] = data.get("last_recorder_ok")
        result["conditions"] = data.get("conditions", [])
        result["active_issues"] = data.get("active_issues", [])
        result["pending_issues"] = data.get("pending_issues", [])
        result["last_observation_gap"] = data.get("last_observation_gap")
        if data.get("last_error"):
            result["last_error"] = data["last_error"]
        if not data.get("summary"):
            return result
        result["summary"] = data["summary"]
        result["findings"] = findings(data["summary"])
        for name, stamp, maximum in (("inventory", data["summary"]["finished"], 3 * POLL),
                                     ("full_check", data["last_full"], SCRUB + WARMUP)):
            age = _age(now, stamp)
            result[name] = "fresh" if 0 <= age <= maximum else "stale"
            result[name + "_age_seconds"] = age
    except (ValueError, OSError, KeyError, AttributeError, TypeError, OverflowError):
        result["observer"] = "unknown"
    return result


def ready(report):
    return (all(report.get(k) == "fresh" for k in ("observer", "recorder", "inventory", "full_check"))
            and not ({"storage_unknown", "storage_low"} & set(report.get("conditions", ()))))


def _prepare(scope):
    """Reject aliases before creating any private monitoring files."""
    dest = folder()
    if any(p and (p.is_relative_to(dest) or dest.is_relative_to(p)) for p in
           (scope[1], *(root for root, _ in scope[2].values()))):
        raise ValueError("state and inputs overlap")
    checked(dest.parent)
    dest.mkdir(mode=0o700, exist_ok=True)
    checked(dest)
    for p in dest.iterdir():
        info = p.lstat()
        if not plain(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe monitor directory")
    return dest


def _notice_label(causes, chinese):
    labels = {
        "identity_conflict": "会话归属不一致", "ambiguous_header": "会话声明有冲突",
        "no_receipt": "已越过的记录缺回执", "communication_without_receipt": "代理通信缺回执",
        "communication_address_mismatch": "通信收发方不一致", "body_mismatch": "原文不一致",
        "metadata_mismatch": "记录属性不一致", "behind": "采集游标持续落后",
        "unreadable": "来源无法读取", "source_changed": "核对时来源发生改写",
        "unknown_record": "未识别记录类型", "invalid_or_unknown": "无法解析来源",
        "async_without_receipt": "异步消息缺回执", "missing_registered": "登记来源消失",
        "async_payload_mismatch": "异步消息标识、题目或选项不一致",
        "unknown_delivery": "消息送达方式有变化", "multiple_text_forms": "同一消息有多种正文表示",
        "partial_tail": "来源末行不完整", "ownership_unresolved": "会话归属待核实",
        "unknown_provenance": "通信来源标识有变化", "unknown_block": "未识别正文格式",
        "recorder_stale": "采集器心跳超时", "recorder_unknown": "无法读取采集器状态",
        "source_stale": "采集任务超时", "source_error": "采集任务报错",
        "source_not_running": "采集任务未运行", "check_failed": "独立核对失败",
        "check_stale": "独立核对超时", "state_unavailable": "采集游标无法读取",
        "storage_low": "可用磁盘空间不足", "storage_unknown": "无法核实可用磁盘空间",
        "disappeared": "曾核对的来源消失", "same_size_rewrite": "来源内容有改写",
        "prefix_rewrite": "来源的既有内容有变更", "shortened": "来源缩短",
        "replaced": "来源被替换", "not_registered": "来源尚未登记",
    }
    parts = []
    for item in causes[:3]:
        reason = item["reason"]
        name = labels.get(reason, reason) if chinese else reason.replace("_", " ")
        if not item.get("groups"):
            prefix = f"{item['source']} · " if "source" in item else ""
            suffix = f" · {item['age_seconds']}s" if "age_seconds" in item else ""
            parts.append(prefix + name + suffix)
            continue
        count = item["positions"] or item["groups"]
        unit = ("处" if item["positions"] else "组") if chinese else (" positions" if item["positions"] else " groups")
        parts.append(f"{item['source']} · {name} · {count}{unit}")
    return "\n".join(parts)


def _popup(causes=()):
    """Local, non-modal, self-closing notice. No source data or paths."""
    try:
        import tkinter as tk
        app = tk.Tk()
        app.withdraw()
        app.overrideredirect(True)
        app.attributes("-topmost", True)
        language = (locale.getlocale()[0] or "").lower()
        chinese = language.startswith(("zh", "chinese"))
        title = "rawmem · 采集核对有新异常" if chinese else "rawmem · Check recording"
        if causes:
            title += "\n" + _notice_label(causes, chinese)
        label = tk.Label(app, text=title + "\nrawmem reconcile --status",
                         justify="left", bg="#103d40", fg="#ffffff", font=("Microsoft YaHei UI", 11),
                         padx=20, pady=16)
        label.pack()
        label.bind("<Button-1>", lambda _: app.destroy())
        app.update_idletasks()
        app.geometry("-20-65")
        app.after(12000, app.destroy)
        app.deiconify()
        app.mainloop()
    except Exception:
        # The durable notice remains available without a graphical session.
        return


def _append(dest, event):
    path = dest / "notices.ndjson"
    if path.exists() and (checked(path).stat().st_nlink != 1 or not path.is_file()):
        raise ValueError("unsafe notice file")
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
        out.flush()
        os.fsync(out.fileno())


def _read_optional(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return {}
    return read_json(path)


def _proof(dest):
    envelope = _read_optional(dest / "proof.json")
    if not envelope:
        return {}
    data = envelope["data"]
    if fingerprint(canonical(data)) != envelope["checksum"]:
        raise ObservationError("proof_damaged")
    return data


def changes(previous, proof):
    """Allow one poll for a late receipt. Keep the original baseline on restart."""
    current = proof["problems"]
    before = previous.get("problems", {})
    waiting = previous.get("waiting", {})
    open_issues = previous.get("open", {})
    proof["waiting"], proof["open"] = {}, {}
    if not previous:
        explain(previous, proof)
        return 0
    # A "behind" value is a byte cursor, not a count of missing receipts.
    # Use the preceding file boundaries already stored in the last proof.
    lag = {fingerprint(file_id + ":behind"): (file_id, row)
           for file_id, row in previous.get("files", {}).items()
           if row["cursor"] is not None and row["cursor"] < row["end"]}
    opened = 0

    def worsened(value, baseline):
        if isinstance(value, list) and isinstance(baseline, list):
            return value[1] > baseline[1] or (value[1] == baseline[1] and value[0] != baseline[0])
        if isinstance(value, int) and isinstance(baseline, int):
            return value > baseline
        return value != baseline

    for token, value in current.items():
        if token in lag and token in before:
            file_id, prior = lag[token]
            if value >= prior["end"]:
                # The previous tail was consumed. Give the new bytes their own grace period.
                proof["waiting"][token] = None
            elif token in waiting or token in open_issues:
                proof["open"][token] = None
                opened += int(token not in open_issues)
            elif value < prior["cursor"] or proof["files"][file_id]["end"] > prior["end"]:
                proof["waiting"][token] = None
        elif token in open_issues:
            if worsened(value, open_issues[token]):
                proof["open"][token] = open_issues[token]
        elif token in waiting:
            if worsened(value, waiting[token]):
                proof["open"][token] = waiting[token]
                opened += 1
        elif worsened(value, before.get(token)):
            proof["waiting"][token] = before.get(token)
    return opened + explain(previous, proof)


def _worker(scope, dest, previous, state, done):
    """Only this thread reads sources. A blocking source must not mask a stale recorder."""
    scanner = Reconciler(scope, previous)
    full_at = 0.0
    while not done.is_set():
        full = time.monotonic() >= full_at
        state["scan_start"] = time.time()
        try:
            summary, proof = scanner.scan(full=full)
            if done.is_set():
                return
            if scope[0] != load_scope()[0]:
                raise ObservationError("scope_changed")
            opened = changes(previous, proof)
            if proof != previous:
                _publish(dest / "proof.json", {"data": proof, "checksum": fingerprint(canonical(proof))})
            if full:
                full_at = time.monotonic() + SCRUB
            state["latest"] = (summary, opened, proof["incidents"])
            previous = proof
            state["error"] = None
        except Exception as exc:
            state["error"] = _reason(exc)
            scanner = Reconciler(scope, previous)
            full_at = 0.0
        finally:
            state["scan_start"] = None
        done.wait(POLL)


def watch(*, notify=False, expected_scope=None, stop=lambda: False):
    """Explicit foreground companion. No service, registry or startup changes."""
    scope = load_scope()
    if expected_scope is not None and scope[0] != expected_scope:
        raise ValueError("new authorization required")
    dest = _prepare(scope)
    with exclusive_file_lock(dest / "observer.lock", timeout_seconds=0):
        _observe(scope, dest, notify, stop)


def _observe(scope, dest, notify, stop):
    proof = _proof(dest)
    old = _read_optional(dest / "status.json")
    if any(v and v.get("scope") != scope[0] for v in (old, proof)):
        raise ValueError("scope changed")
    if old.get("summary") and not proof:
        raise ValueError("prior proof unavailable")
    done = threading.Event()
    work = {"scan_start": time.time(), "latest": None, "error": None}
    worker = threading.Thread(target=_worker, args=(scope, dest, proof, work, done), daemon=True)
    first = time.time()
    pulse = dict(schema=SCHEMA, scope=scope[0], pid=os.getpid(), started=first, phase="starting",
                 last_recorder_ok=old.get("last_recorder_ok"), last_notice=old.get("last_notice"),
                 active_issues=old.get("active_issues", []), pending_issues=old.get("pending_issues", []),
                 last_observation_gap=old.get("last_observation_gap"),
                 last_full=old.get("last_full"), summary=old.get("summary"))
    last_conditions = set(old.get("conditions", ()))
    last_summary = pulse["summary"]
    last_success = None
    coverage_conditions = last_conditions - {"recorder_stale", "recorder_unknown", "source_stale",
                                            "source_error", "source_not_running", "invalid_task",
                                            "wrong_recorder", "check_failed", "check_stale"}
    processed = None
    worker.start()
    try:
        while not stop():
            now = time.time()
            tasks = []
            recorder = heartbeat(scope, now, tasks)
            old_tasks = {(t["source"], t["reason"]) for t in old.get("recorder_issues", ())}
            new_tasks = [t for t in tasks if (t["source"], t["reason"]) not in old_tasks]
            pulse["recorder_issues"] = tasks
            problems = set()
            try:
                if min(shutil.disk_usage(p).free for p in (scope[1].parent, dest)) < 256 * 1024 ** 2:
                    problems.add("storage_low")
            except OSError:
                problems.add("storage_unknown")
            if recorder == "fresh":
                pulse["last_recorder_ok"] = now
            else:
                problems.add(recorder)
                problems.update(task["reason"] for task in tasks)
            snapshot = work["latest"]
            opened = 0
            causes = []
            new_causes = set()
            alerts = []
            if snapshot and snapshot is not processed:
                summary, opened, incidents = snapshot
                processed = snapshot
                prior = {(v["source"], v["reason"]) for v in pulse["active_issues"]}
                pulse["active_issues"] = incidents["active"]
                pulse["pending_issues"] = incidents["pending"]
                causes = incidents["opened"]
                alerts = incidents["alerts"]
                new_causes = {(v["source"], v["reason"]) for v in incidents["active"]} - prior
                pulse["summary"] = summary
                if summary["full"]:
                    pulse["last_full"] = summary["finished"]
                coverage_conditions = set(findings(summary)) & {
                    "state_unavailable", "root_inaccessible", "directory_unreadable",
                    "shortened", "replaced", "same_size_rewrite", "prefix_rewrite", "disappeared",
                    "entry_unreadable", "missing_or_unreadable",
                }
                if incidents["active"]:
                    coverage_conditions.add("position_changed")
                if last_summary:
                    problems.update((set(findings(summary)) - set(findings(last_summary))) &
                                    {"root_missing", "link_skipped", "implicit_not_read", "unrecognized_suffix"})
                last_summary = summary
                last_success = summary["finished"]
            problems.update(coverage_conditions)
            previous_pulse = old.get("pulse")
            if previous_pulse and not 0 <= now - previous_pulse <= 3 * PULSE:
                pulse["last_observation_gap"] = [previous_pulse, now]
                _append(dest, {"at": now, "unobserved_since": previous_pulse})
            slow = work["scan_start"]
            if work["error"] or not worker.is_alive():
                pulse["phase"] = "check_failed"
            elif (slow and now - slow > WARMUP) or (last_success and now - last_success > 3 * POLL):
                pulse["phase"] = "check_stale"
            elif not last_success:
                pulse["phase"] = "starting"
            else:
                pulse["phase"] = "fresh"
            pulse.update(pulse=now, recorder=recorder, last_error=work["error"])
            if pulse["phase"] not in ("starting", "fresh"):
                problems.add(pulse["phase"])
            if now - first < 90:
                # A login can precede the first recorder heartbeat.
                problems.discard("recorder_stale")
                problems.discard("recorder_unknown")
            pulse["conditions"] = sorted(problems)
            new = problems - last_conditions
            if new or opened or new_causes or new_tasks or (last_conditions and not problems):
                notice = {"at": now, "conditions": sorted(problems), "new_position_groups": opened,
                          "reasons": causes, "active_issues": pulse["active_issues"], "recorder_issues": tasks,
                          "prior_good_pulse": old.get("last_recorder_ok")}
                _append(dest, notice)
                if problems:
                    pulse["last_notice"] = notice
            _publish(dest / "status.json", pulse)
            old, last_conditions = pulse.copy(), problems
            if notify and (new or new_causes or new_tasks or alerts):
                general = new - {"position_changed"} - {t["reason"] for t in tasks}
                reasons = alerts or (pulse["active_issues"] if new_causes else [])
                _popup(new_tasks + [{"reason": reason} for reason in sorted(general)] + reasons)
            done.wait(PULSE)
    finally:
        done.set()
        pulse.update(pulse=time.time(), phase="stopped")
        _publish(dest / "status.json", pulse)


def command(args):
    try:
        if args.watch:
            watch(notify=args.notify)
            return 0
        if args.notify or args.status and args.details:
            raise ValueError("incompatible options")
        if args.status:
            report = status()
            code = 2 if report["findings"] or report.get("conditions") else 0
            if not ready(report):
                code = 1
        else:
            def show(path, offset, reason):
                print(json.dumps({"path": str(path), "offset": offset, "reason": reason}, ensure_ascii=False))

            scope = load_scope()
            report, _ = Reconciler(scope).scan(on_issue=show if args.details else None)
            report["findings"] = findings(report)
            report["recorder"] = heartbeat(scope, time.time())
            code = 2 if report["findings"] or report["recorder"] != "fresh" else 0
    except Exception as exc:
        if args.watch and args.notify and not isinstance(exc, TimeoutError):
            _popup()
        report = {"schema": SCHEMA, "observer": "unknown", "error": _reason(exc)}
        code = 1
    if sys.stdout:
        print(json.dumps(report, indent=None if args.details else 2, ensure_ascii=False, sort_keys=True))
    return code
