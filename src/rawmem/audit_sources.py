"""Independent observation of explicitly enabled v1 text inputs.

Do not call a tailer, chase paths from the ledger, read a tool result as a
message, or use equal text as evidence that two positions are one occurrence.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import stat
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

FORMATS = ("codex", "claude-code", "cursor")
PACKED = (".zst", ".zstd", ".gz")
_UUID = re.compile(r"(?<![a-f0-9])[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}(?![a-f0-9])", re.I)
_TEXT = {"text", "input_text", "output_text"}
_MEDIA = {"image", "input_image", "local_image", "tool_use", "tool_result", "file",
          "thinking", "redacted_thinking", "document", "image_url", "audio", "attachment",
          "tool_reference", "mention", "skill", "encrypted_content", "server_tool_use",
          "web_search_tool_result"}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ambiguous JSON")
    return obj


def _invalid(_):
    raise ValueError("non-finite JSON number")


def record(raw: bytes) -> dict:
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid)
    if not isinstance(obj, dict):
        raise ValueError("expected object")
    return obj


def key(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path).removeprefix("\\\\?\\")))


def local(path: Path) -> Path:
    """Use extended local paths on Windows. No UNC or device namespaces."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("an absolute local path is required")
    if os.name == "nt":
        if not re.fullmatch(r"[A-Za-z]:", path.drive) or ":" in str(path)[2:]:
            raise ValueError("a local drive is required")
        return Path("\\\\?\\" + str(path))
    return path


def plain(info: os.stat_result) -> bool:
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024)


def checked(path: Path) -> Path:
    target = local(path)
    for p in reversed(target.parents):
        if not plain(p.lstat()):
            raise ValueError("linked parent")
    if not plain(target.lstat()):
        raise ValueError("linked input")
    return target


def inventory(root: Path, source: str, issues: Counter) -> Iterator[Path]:
    """Independently enumerate only the registered directory pattern."""
    try:
        base = checked(root)
    except FileNotFoundError:
        issues["root_missing"] += 1
        return
    except (OSError, ValueError):
        issues["root_inaccessible"] += 1
        return
    pending = [(base, 0)]
    while pending:
        folder, depth = pending.pop()
        try:
            # A directory may have been exchanged since its parent was read.
            checked(Path(str(folder).removeprefix("\\\\?\\")))
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        attrs = entry.stat(follow_symlinks=False)
                    except OSError:
                        issues["entry_unreadable"] += 1
                        continue
                    if not plain(attrs):
                        issues["link_skipped"] += 1
                        continue
                    if stat.S_ISDIR(attrs.st_mode):
                        if source == "claude-code" and depth:
                            continue
                        if source == "cursor" and depth == 1 and entry.name != "agent-transcripts":
                            continue
                        pending.append((Path(entry.path), depth + 1))
                        continue
                    if (source == "claude-code" and depth != 1) or (source == "cursor" and depth < 2):
                        continue
                    if ".jsonl" not in entry.name.lower():
                        continue
                    if not stat.S_ISREG(attrs.st_mode):
                        issues["irregular_file"] += 1
                    elif entry.name.lower().endswith((".jsonl", *(".jsonl" + s for s in PACKED))):
                        yield Path(str(entry.path).removeprefix("\\\\?\\"))
                    else:
                        issues["unrecognized_suffix"] += 1
        except (OSError, ValueError):
            issues["directory_unreadable"] += 1


def _zstd_chunks(file: BinaryIO) -> Iterator[bytes]:
    try:
        import zstandard
    except ImportError as exc:
        raise ValueError("zstd unavailable") from exc
    # Streaming readers can return a valid prefix at EOF of a cut frame.
    # Require every frame to finish, including the last concatenated one.
    decoder = None
    try:
        while data := file.read(4096):
            while data:
                if decoder is None:
                    decoder = zstandard.ZstdDecompressor().decompressobj()
                yield decoder.decompress(data)
                data = decoder.unused_data
                if decoder.eof:
                    decoder = None
        if decoder is not None or file.tell() == 0:
            raise ValueError("incomplete zstd frame")
    except zstandard.ZstdError as exc:
        raise ValueError("unreadable zstd") from exc


def lines(file: BinaryIO, suffix: str) -> Iterator[bytes]:
    if suffix == ".jsonl":
        yield from file
    elif suffix == ".gz":
        if not file.peek(1):
            raise ValueError("empty gzip input")
        with gzip.GzipFile(fileobj=file) as decoded:
            yield from decoded
    else:
        pending = bytearray()
        for data in _zstd_chunks(file):
            start = 0
            while (end := data.find(b"\n", start)) >= 0:
                pending.extend(data[start:end + 1])
                yield bytes(pending)
                pending.clear()
                start = end + 1
            pending.extend(data[start:])
        if pending:
            yield bytes(pending)


@dataclass(frozen=True)
class Position:
    role: str
    text: str
    family: str
    timestamp: str | None
    session: str | None
    conflict: bool
    inherited: bool
    asynchronous: bool
    communication: tuple[str, str, str | None] | None = None
    delivery: dict | None = None


def claims(objects, fields) -> set[str]:
    values = set()
    for obj in objects:
        for name in fields:
            value = obj.get(name)
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("invalid identifier")
                values.add(value)
    return values


class Inspector:
    """Per-file declarations are claims. Never pick a winner on conflict."""

    def __init__(self, source: str, path: Path, options: dict, issues: Counter):
        self.source, self.options, self.issues = source, options, issues
        self.session = None
        self.turn = None
        self.boundary = 0
        self.headers: set[str] = set()
        self.family_ids: set[str] = set()
        self.header_conflict = False
        self.completed: dict[str, set[str]] = {}
        if source == "codex" and path.name.lower().startswith("rollout-"):
            self.headers.update(_UUID.findall(path.name))
        self.fallback = path.stem if source == "cursor" else None

    def _header(self, p, number):
        """Construct independent sets of thread, family and ancestry claims."""
        if number > 1 and number <= self.boundary:
            return  # An ancestor's historical declaration is not a change of speaker.
        if number == 1:
            boundary = p.get("subagent_history_start_ordinal")
            if boundary is not None and (type(boundary) is not int or boundary < 0):
                self.header_conflict = True
                raise ValueError("invalid boundary")
            self.boundary = boundary or 0
        thread = claims([p], ("id", "thread_id"))
        families = claims([p], ("session_id",))
        lineage = [p]
        node = p
        for name in ("source", "subagent", "thread_spawn"):
            node = node.get(name) if isinstance(node, dict) else None
        if isinstance(node, dict):
            lineage.append(node)
        parents = claims(lineage, ("parent_thread_id",))
        ancestors = parents | claims([p], ("forked_from_id",))
        if not thread and not ancestors:
            thread.update(families)
        self.headers.update(thread)
        if number == 1:
            self.session = next(iter(thread)) if len(thread) == 1 else None
            self.family_ids = families & ancestors
        if (len(thread) != 1 or len(parents) > 1 or thread & ancestors or
                families - thread - ancestors or self.headers != {self.session}):
            self.header_conflict = True
            self.issues["ambiguous_header"] += 1

    def parse(self, data: dict, number: int) -> Position | None:
        kind = data.get("type")
        family, asynchronous = self.source, False
        communication = delivery = None
        if self.source == "codex":
            p = data.get("payload")
            if kind in ("compacted", "token_usage_record", "world_state", "inter_agent_communication_metadata"):
                return None
            if not isinstance(p, dict):
                raise ValueError("unknown envelope")
            action = p.get("type")
            if p.get("channel") == "analysis" or data.get("channel") == "analysis":
                return None
            if number == self.boundary + 1:
                self.turn = None
                self.completed.clear()
            if kind == "session_meta":
                self._header(p, number)
                return None
            if kind == "turn_context" or kind == "event_msg" and action in ("task_started", "turn_started"):
                self.turn = p.get("turn_id") or self.turn
                return None
            if kind == "event_msg" and action in ("turn_complete", "task_complete", "turn_aborted"):
                self.turn = None
                self.completed.clear()
                return None
            if kind == "response_item" and action == "agent_message":
                if not self.options.get("include_agent_messages", False):
                    self.issues["communication_disabled"] += 1
                    return None
                if not claims([p], ("author",)) or not claims([p], ("recipient",)):
                    raise ValueError("missing communication address")
                extra = p.get("internal_chat_message_metadata_passthrough")
                if extra is not None:
                    evidence = extra.get("content_item_metadata") if isinstance(extra, dict) else False
                    if evidence is not None:
                        if not isinstance(evidence, list) or not all(isinstance(v, dict) for v in evidence):
                            raise ValueError("unknown communication metadata")
                        sources = [v["provenance"] for v in evidence if v.get("provenance") is not None]
                        if any(not isinstance(v, dict) or v.get("namespace") != "collaboration" for v in sources):
                            self.issues["unknown_provenance"] += 1
                            return None
                claims([p], ("id",))
                communication = (p["author"], p["recipient"], p.get("id"))
                msg, role, family = p, "communication", "communication"
                content = p.get("content")
            elif kind == "response_item" and action == "message":
                if p.get("role") in ("developer", "system", "tool"):
                    return None
                msg, role, family = p, p.get("role"), "response"
                content = p.get("content")
            elif kind == "event_msg" and action in ("user_message", "agent_message"):
                msg, role, family = p, ("user" if action == "user_message" else "assistant"), "legacy"
                content = p.get("message")
            elif kind == "event_msg" and action == "item_completed":
                msg = p.get("item")
                if not isinstance(msg, dict):
                    raise ValueError("missing completion")
                if msg.get("channel") == "analysis":
                    return None
                role = {"usermessage": "user", "agentmessage": "assistant"}.get(str(msg.get("type")).lower())
                if not role:
                    if msg.get("type") not in {"CommandExecution", "ContextCompaction", "CollabAgentToolCall",
                            "DynamicToolCall", "Extension", "FileChange", "FunctionCallOutput", "ImageView",
                            "McpToolCall", "Plan", "Reasoning", "SubAgentActivity", "WebSearch"}:
                        self.issues["unknown_completion"] += 1
                    return None
                family, asynchronous = "completion", msg.get("delivery") == "async"
                if msg.get("delivery") not in (None, "sync", "async"):
                    self.issues["unknown_delivery"] += 1
                    return None
                if role == "assistant" and not self.options.get("include_assistant", True):
                    return None
                if asynchronous:
                    if (msg.get("recipient") not in (None, "all", "user")
                            or msg.get("phase") not in (None, "commentary", "final_answer")):
                        self.issues["unknown_delivery"] += 1
                        return None
                    # The observer compares the original ordered fields separately
                    # from the rendered body, including absent vs null options.
                    delivery = {"delivery": "async"}
                    identifier = msg.get("id") or msg.get("message_id") or msg.get("messageId")
                    if identifier is not None:
                        delivery["message_id"] = identifier
                    prompts = msg.get("questions")
                    if prompts is not None:
                        if not isinstance(prompts, list):
                            raise ValueError("unknown questions")
                        visible = []
                        for prompt in prompts:
                            if not isinstance(prompt, dict):
                                raise ValueError("unknown question")
                            if prompt.get("channel") == "analysis":
                                continue
                            options = prompt.get("options")
                            if not isinstance(prompt.get("title"), str) or (
                                    options is not None and (not isinstance(options, list)
                                    or any(not isinstance(s, str) for s in options))):
                                raise ValueError("invalid question or choices")
                            visible.append({key: prompt[key] for key in ("title", "options") if key in prompt})
                        delivery["questions"] = visible
                    if msg.get("text") is not None and msg.get("content"):
                        self.issues["multiple_text_forms"] += 1
                elif isinstance(msg.get("id"), str) and msg["id"] and number > self.boundary:
                    self.completed.setdefault(msg["id"], set()).update(claims([p, msg], ("thread_id", "threadId")))
                content = msg.get("text") if isinstance(msg.get("text"), str) else msg.get("content")
                if msg.get("questions"):
                    self.issues["structured_questions" if asynchronous else "unknown_delivery"] += 1
            else:
                if not (kind == "event_msg" and action in {"item_started", "token_count", "thread_settings_applied",
                        "thread_goal_updated", "context_compacted", "turn_diff", "user_message_delivered"}
                        or kind == "response_item" and action in {"reasoning", "function_call", "function_call_output",
                        "custom_tool_call", "custom_tool_call_output", "additional_tools", "image_generation_call",
                        "web_search_call", "tool_search_call", "tool_search_output", "configuration_update"}):
                    self.issues["unknown_record"] += 1
                return None
        else:
            p = data
            if self.source == "claude-code":
                if data.get("isMeta") or data.get("isSidechain") and not self.options.get("include_sidechain", False):
                    return None
                role = kind
                if role in {"system", "attachment", "queue-operation", "file-history-snapshot", "summary",
                            "progress", "last-prompt", "ai-title", "pr-link", "agent-name", "mode", "permission-mode",
                            "custom-title", "api-request", "api-request-shape", "file-history-delta", "frame-link",
                            "api-request-blob", "atis-latch", "agent-color", "bridge-session", "tools-used", "cost-state",
                            "artifact-autoreact-ledger", "artifact-comment-monitor"}:
                    return None
                msg = data.get("message")
            else:
                msg = data.get("message", data)
                role = str(data.get("role") or msg.get("role")).lower() if isinstance(msg, dict) else None
            if not isinstance(msg, dict):
                raise ValueError("unknown message")
            content = msg.get("content")

        if not communication and role not in ("user", "assistant"):
            raise ValueError("unknown role")
        if role == "assistant" and not self.options.get("include_assistant", True):
            return None
        fields = [data, p, msg]
        questions = delivery and delivery.get("questions")
        if questions and content is None:
            content = ""
        if isinstance(content, str):
            body = content
        elif isinstance(content, list):
            parts = []
            for block in content:
                if not isinstance(block, dict):
                    raise ValueError("invalid block")
                token = block.get("type")
                if token in _MEDIA or self.source == "codex" and block.get("channel") == "analysis":
                    continue
                if token not in _TEXT and not (family == "completion" and token == "Text"):
                    self.issues["unknown_block"] += 1
                    continue
                if not isinstance(block.get("text"), str):
                    raise ValueError("missing text")
                fields.append(block)
                if self.source == "codex" or block["text"].strip():
                    parts.append(block["text"])
            if not parts and not questions:
                if asynchronous and not content:
                    self.issues["empty_text"] += 1
                return None
            body = "\n\n".join(parts)
        else:
            raise ValueError("missing body")
        if not body.strip() and not questions:
            self.issues["empty_text"] += 1
            return None

        sessions = claims(fields, ("thread_id", "threadId")) | self.headers
        sessions.update(claims(fields, ("session_id", "sessionId")) - self.family_ids)
        session = self.session if self.source == "codex" else data.get("sessionId") or msg.get("sessionId") or data.get("session_id") or self.fallback
        if session:
            sessions.add(session)
        turns = claims(fields, ("turn_id", "turnId"))
        if self.turn is not None and not asynchronous:
            turns.add(self.turn)
        messages = claims(fields, ("message_id", "messageId"))
        if self.source == "codex":
            messages.update(claims([msg], ("id",)))
            for identifier in messages:
                sessions.update(self.completed.get(identifier, ()))
        inherited = number <= self.boundary
        conflict = not inherited and (self.header_conflict or
                    any(len(group) > 1 for group in (sessions, turns, messages)))
        stamp = data.get("timestamp")
        if self.source == "cursor":
            stamp = stamp or data.get("ts") or msg.get("timestamp")
        if stamp is not None and not isinstance(stamp, str):
            raise ValueError("unsupported timestamp")
        return Position(role, body, family, stamp, session, conflict, inherited, asynchronous, communication, delivery)
