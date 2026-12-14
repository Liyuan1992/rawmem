"""Codex writer. The file's own header and embedded history have different roles."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from .ledger import build_event

_ROLLOUT = re.compile(r"^rollout-.*?([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$", re.I)


def _identifier(value):
    return value if isinstance(value, str) and value.strip() else None


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field in Codex source")
        result[key] = value
    return result


def _collaboration(q):
    """A contradictory provenance label cannot grant access to other output."""
    details = q.get("internal_chat_message_metadata_passthrough")
    if details is None:
        return True
    if not isinstance(details, dict):
        return False
    metadata = details.get("content_item_metadata")
    if metadata is None:
        return True
    if not isinstance(metadata, list):
        return False
    for item in metadata:
        if not isinstance(item, dict):
            return False
        provenance = item.get("provenance")
        if provenance is not None and (not isinstance(provenance, dict)
                                       or provenance.get("namespace") != "collaboration"):
            return False
    return True


def _claims(payload, path):
    """Keep the carrier thread, family and parent separate. Never infer an ID from a path."""
    source = payload.get("source")
    sub = source.get("subagent") if isinstance(source, dict) else None
    spawn = sub.get("thread_spawn") if isinstance(sub, dict) else None
    nested = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
    candidates = (payload.get("id"), payload.get("thread_id"))
    parents = (payload.get("parent_thread_id"), nested)
    fork = payload.get("forked_from_id")
    family = payload.get("session_id")
    ambiguous = any(v is not None and not _identifier(v) for v in (*candidates, *parents, fork, family))
    thread = _identifier(candidates[0]) or _identifier(candidates[1])
    parent = _identifier(parents[0]) or _identifier(nested)
    if not thread and not parent and not fork:
        thread = _identifier(family)
    if any(v and v != thread for v in candidates) or any(v and v != parent for v in parents):
        ambiguous = True
    # An explicit relationship can explain a second identifier. A difference alone cannot.
    if family and family != thread and family not in (parent, fork):
        ambiguous = True
    match = _ROLLOUT.match(path.stem)
    if thread and (thread in (parent, fork) or (match and match[1].lower() != thread.lower())):
        ambiguous = True
    boundary = payload.get("subagent_history_start_ordinal")
    if boundary is None:
        boundary = 0
    if type(boundary) is not int or boundary < 0:
        ambiguous, boundary = True, 0
    return dict(thread_id=thread, source_session_id=_identifier(family), parent_thread_id=parent,
                forked_from_id=_identifier(fork), boundary=boundary, conflict=ambiguous)


def prime(f, meta):
    """Reconstruct a legacy cursor from the first line, without replaying any messages."""
    path = Path(f.name)
    first = f.readline()
    try:
        row = json.loads(first.decode("utf-8"), object_pairs_hook=_object) if first.endswith(b"\n") else {}
    except (UnicodeError, ValueError):
        row = {}
    data = row.get("payload") if isinstance(row, dict) and row.get("type") == "session_meta" else None
    header = data if isinstance(data, dict) else {}
    origin = _claims(header, path)
    digest = hashlib.sha256(first).hexdigest()
    prior = meta.get("codex_origin") or {}
    if prior.get("header") != digest and (prior or meta.get("session_id") != origin["thread_id"]):
        for key in ("last_message_representation", "turn", "witnesses", "extra_header"):
            meta.pop(key, None)
    # The boundary counts physical JSONL lines, including the carrier's own header.
    # Compute the byte boundary even when resuming halfway through a UTF-8 transcript.
    remaining = max(0, origin["boundary"] - 1)
    while remaining:
        line = f.readline()
        if not line.endswith(b"\n"):
            break
        remaining -= 1
    meta["codex_origin"] = dict(origin, header=digest, pending=bool(remaining),
                                history_end=f.tell() if origin["boundary"] else 0)
    meta["cwd"] = header.get("cwd") if isinstance(header.get("cwd"), str) else None
    meta["session_id"] = None if origin["conflict"] else origin["thread_id"]


def _witness(meta, payload):
    # Only compare explicit IDs, never nearby timestamps or equal text.
    item = payload.get("item")
    if not isinstance(item, dict) or item.get("type") not in ("UserMessage", "AgentMessage"):
        return
    if item.get("channel") == "analysis":
        return
    msg_id = _identifier(item.get("id"))
    if msg_id:
        witness = meta.setdefault("witnesses", {}).setdefault(msg_id, {})
        for name, alternative in (("thread_id", "threadId"), ("turn_id", "turnId")):
            for claim in (payload.get(name), item.get(name), payload.get(alternative), item.get(alternative)):
                if claim is None:
                    continue
                if not _identifier(claim) or witness.setdefault(name, claim) != claim:
                    witness["conflict"] = True


def _body(blocks, *, completion=False):
    if isinstance(blocks, str):
        return blocks
    if not isinstance(blocks, list):
        return ""
    allowed = ("input_text", "output_text", "text", "Text") if completion else ("input_text", "output_text", "text")
    return "\n\n".join(b["text"] for b in blocks if isinstance(b, dict)
                        and b.get("type") in allowed and b.get("channel") != "analysis"
                        and isinstance(b.get("text"), str))


def _questions(item):
    """Only keep the public prompt and ordered choices. Never copy internal metadata."""
    rows = item.get("questions")
    if not isinstance(rows, list):
        return None
    visible = []
    for row in rows:
        if not isinstance(row, dict) or row.get("channel") == "analysis":
            continue
        if not isinstance(row.get("title"), str):
            continue
        data = {"title": row["title"]}
        if "options" in row:
            choices = row["options"]
            if choices is None or isinstance(choices, list) and all(isinstance(v, str) for v in choices):
                data["options"] = choices
        visible.append(data)
    return visible


def _mirror(meta, role, text, kind, stamp, inherited, message_id):
    signature = hashlib.sha256((role + "\0" + text).encode("utf-8")).hexdigest()
    previous = meta.get("last_message_representation", {})
    near = bool(stamp) and stamp == previous.get("timestamp")
    if stamp and previous.get("timestamp") and not near:
        try:
            near = abs((datetime.fromisoformat(stamp.replace("Z", "+00:00")) -
                        datetime.fromisoformat(previous["timestamp"].replace("Z", "+00:00"))).total_seconds()) <= 2
        except (AttributeError, TypeError, ValueError):
            pass
    distinct = message_id and previous.get("id") and previous["id"] != message_id
    if (not distinct and previous.get("signature") == signature and previous.get("kind") != kind and near
            and previous.get("inherited", False) == inherited):
        meta.pop("last_message_representation", None)
        return True
    meta["last_message_representation"] = dict(signature=signature, kind=kind, timestamp=stamp,
                                              inherited=inherited, id=message_id)
    return False


def parse(data, meta, path, position, *, include_assistant, include_agent_messages):
    data = json.loads(data, object_pairs_hook=_object)
    if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
        return None
    q = data["payload"]
    if q.get("channel") == "analysis" or data.get("channel") == "analysis":
        return None
    kind, action = data.get("type"), q.get("type")
    origin = meta.get("codex_origin", {})
    inherited = origin.get("pending", False) or position < origin.get("history_end", 0)
    if kind == "session_meta":
        if not origin:  # Also support an adapter parsing individual in-memory lines.
            origin = _claims(q, path)
            meta.update(codex_origin=origin, cwd=q.get("cwd"),
                        session_id=None if origin["conflict"] else origin["thread_id"])
        elif position and not inherited:
            other = _claims(q, path)
            if other["conflict"] or other["thread_id"] != origin.get("thread_id"):
                meta["extra_header"] = True
        return None
    if not inherited:
        if kind == "turn_context" or (kind == "event_msg" and action in ("turn_started", "task_started")):
            if _identifier(q.get("turn_id")) and q["turn_id"] != meta.get("turn"):
                meta.pop("last_message_representation", None)
                meta.pop("witnesses", None)
            meta["turn"] = _identifier(q.get("turn_id")) or meta.get("turn")
            return None
        if kind == "event_msg" and action in ("turn_complete", "task_complete", "turn_aborted"):
            meta.pop("turn", None)
            meta.pop("witnesses", None)
            meta.pop("last_message_representation", None)
            return None
    communication = questions = None
    item = q
    asynchronous = kind == "event_msg" and action == "item_completed"
    if asynchronous:
        item = q.get("item")
        if not isinstance(item, dict) or item.get("channel") == "analysis":
            return None
        if item.get("delivery") != "async":
            if not inherited:
                _witness(meta, q)
            return None
        # Only typed, visible messages have a delivery contract. In particular,
        # a completed tool, reasoning block or command is never a conversation.
        role = {"usermessage": "user", "agentmessage": "assistant"}.get(str(item.get("type")).lower())
        if (not role or role == "assistant" and not include_assistant
                or item.get("phase") not in (None, "commentary", "final_answer")
                or item.get("recipient") not in (None, "user", "all")):
            return None
        text = item.get("text")
        if not isinstance(text, str):
            text = _body(item.get("content"), completion=True)
        questions = _questions(item)
    elif kind == "response_item" and action == "agent_message":
        if not include_agent_messages or not _collaboration(q):
            return None
        sender, recipient = _identifier(q.get("author")), _identifier(q.get("recipient"))
        if not sender or not recipient or (q.get("id") is not None and not _identifier(q["id"])):
            return None
        communication = dict(sender=sender, recipient=recipient, id=_identifier(q.get("id")))
        role, text = "communication", _body(q.get("content"))
    elif kind == "event_msg":
        role = {"user_message": "user", "agent_message": "assistant"}.get(action)
        text = q.get("message")
    elif kind == "response_item" and action == "message":
        role, text = q.get("role"), _body(q.get("content"))
    else:
        return None
    if not communication and (role not in ("user", "assistant") or (role == "assistant" and not include_assistant)):
        return None
    if not isinstance(text, str) or not (text.strip() or questions):
        return None
    stamp = data.get("timestamp")
    msg = _identifier(item.get("id")) or _identifier(item.get("message_id")) or _identifier(item.get("messageId"))
    if not communication and not asynchronous and _mirror(meta, role, text, kind, stamp, inherited, msg):
        return None
    owner = origin.get("thread_id")
    identity = {k: origin[k] for k in ("thread_id", "source_session_id", "parent_thread_id", "forked_from_id")
                if origin.get(k)}
    conflict = bool(origin.get("conflict") or meta.get("extra_header"))
    if msg:
        identity["message_id"] = msg
    if asynchronous:
        identity["delivery"] = "async"
        if questions is not None:
            identity["questions"] = questions
        if _identifier(q.get("thread_id")):
            identity["completion_thread_id"] = q["thread_id"]
    if not inherited:
        witness = (meta.get("witnesses") or {}).pop(msg, {})
        if witness.get("thread_id"):
            identity["completion_thread_id"] = witness["thread_id"]
            conflict |= witness["thread_id"] != owner
        if witness.get("turn_id") and meta.get("turn"):
            conflict |= witness["turn_id"] != meta["turn"]
        conflict |= bool(witness.get("conflict"))
        blocks = item.get("content")
        turns = set()
        for field in (data, q, item, *(blocks if isinstance(blocks, list) else [])):
            if not isinstance(field, dict):
                continue
            if any(field.get(n) not in (None, msg) for n in ("message_id", "messageId")):
                conflict = True
            for n in ("turn_id", "turnId"):
                if field.get(n) is not None:
                    if _identifier(field[n]):
                        turns.add(field[n])
                    else:
                        conflict = True
            for name in ("thread_id", "threadId"):
                if field.get(name) is not None and field[name] != owner:
                    conflict = True
            for name in ("session_id", "sessionId"):
                if field.get(name) is not None and field[name] not in (owner, origin.get("source_session_id")):
                    conflict = True
        # A delivered notification can belong to an earlier turn. Only its
        # own declarations can establish a contradiction between turn IDs.
        if not asynchronous and meta.get("turn"):
            turns.add(meta["turn"])
        conflict |= len(turns) > 1
    identity.update(inherited=inherited, ownership="inherited" if inherited else
                    "unresolved" if conflict or not owner else "declared")
    session = owner if identity["ownership"] == "declared" else None
    cwd = meta.get("cwd")
    payload = dict(session_id=session, codex=identity, orig_ts=stamp, transcript=str(path), truncated=False)
    if communication:
        payload["communication"] = communication
    return build_event(source="codex", event_type="agent_communication" if communication else f"agent_{role}_turn",
                       project=Path(cwd).name if cwd else "unknown", cwd=cwd or Path.home(), raw_text=text,
                       tags=["agent", "codex", role], payload=payload)
