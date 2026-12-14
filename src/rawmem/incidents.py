"""Independent local incident lifetimes, keyed by physical evidence coordinates."""
from __future__ import annotations

from collections import Counter

from .reconcile import fingerprint


def _store(index, token, cause, positions):
    if positions:
        index.setdefault(token, {})[cause] = sorted(positions)


def track_positions(previous, proof):
    """Confirm only the same reason at the same offset in the same generation.

    Old aggregate proofs cannot prove continuity at any given position. Carry
    their live cases into an explicit recheck and keep the old chain anchor.
    """
    waiting, active, opened = {}, {}, {}
    proof["waiting_positions"] = waiting
    proof["open_positions"] = active
    if not previous:
        return opened
    prior_files = previous.get("files", {})
    before = previous.get("records", {})
    pending = previous.get("waiting_positions", {})
    ongoing = previous.get("open_positions", {})
    unavailable = set(proof.get("unavailable", ()))
    for token in unavailable:
        # An unsuccessful observation is neither a recovery nor a confirmation.
        if token in before:
            proof["records"][token] = before[token]
        if token in pending:
            waiting[token] = pending[token]
        if token in ongoing:
            active[token] = ongoing[token]
    for token, cases in proof.get("records", {}).items():
        if token in unavailable:
            continue
        old_file = prior_files.get(token)
        changed = not old_file or old_file.get("generation", 0) != proof["files"][token]["generation"]
        for cause, offsets in cases.items():
            if changed:
                _store(waiting, token, cause, offsets)
                continue
            if "records" not in previous:
                old_key = fingerprint(token + ":" + cause)
                legacy = old_key in previous.get("open", {}) or old_key in previous.get("waiting", {})
                start = old_file["end"]
                if cause == "communication_without_receipt":
                    start = proof.get("communication_starts", {}).get(token, start)
                elif cause in ("no_receipt", "async_without_receipt") and old_file.get("cursor") is not None:
                    start = min(start, old_file["cursor"])
                _store(waiting, token, cause, [at for at in offsets if legacy or at >= start])
                continue
            old = before.get(token, {}).get(cause, ())
            new = pending.get(token, {}).get(cause, ())
            keep = ongoing.get(token, {}).get(cause, ())
            if old == offsets and not new:
                _store(active, token, cause, keep)
                continue
            current = set(offsets)
            confirmed = current.intersection(new)
            _store(opened, token, cause, confirmed)
            _store(active, token, cause, current.intersection(keep) | confirmed)
            _store(waiting, token, cause, current.difference(old))
    return opened


def aggregate(proof, issues, positions):
    """Only public adapter names, reason codes and totals go to status or notices."""
    groups, counts = Counter(), Counter()
    for token in issues:
        description = proof.get("descriptions", {}).get(token)
        if description:
            groups[tuple(description)] += 1
    for token, causes in positions.items():
        for cause, offsets in causes.items():
            name = proof["files"][token]["source"], cause
            groups[name] += 1
            counts[name] += len(offsets)
    return [dict(source=source, reason=cause, groups=groups[source, cause], positions=counts[source, cause])
            for source, cause in sorted(groups)]


def explain(previous, proof):
    opened = track_positions(previous, proof)
    new_files = proof["open"].keys() - previous.get("open", {}).keys()
    # A long-lived historical finding must not mute the same problem on a
    # different file. Only group positions with an ongoing case in this file.
    alerts = {}
    for token, reasons in opened.items():
        for cause, offsets in reasons.items():
            old = previous.get("open_positions", {}).get(token, {}).get(cause, ())
            if not set(old).intersection(proof["open_positions"][token][cause]):
                _store(alerts, token, cause, offsets)
    report = {
        "opened": aggregate(proof, new_files, opened),
        "alerts": aggregate(proof, new_files, alerts),
        "active": aggregate(proof, proof["open"], proof["open_positions"]),
        "pending": aggregate(proof, proof["waiting"], proof["waiting_positions"]),
    }
    proof["incidents"] = report
    return sum(len(causes) for causes in opened.values())
