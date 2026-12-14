"""Passive tailers: pull evidence from files other tools already write.

The design principle is "capture without asking": agents and shells should not
have to self-report. Each tailer keeps a byte offset per source file in a
shared state file, and only complete new lines are consumed. On the first run
a tailer baselines existing files (offset = size) so a fresh install does not
flood the ledger with months of history; pass backfill=True to ingest history.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from . import codex
from .ledger import _atomic_write_json, build_event, summarize

STATE_SCHEMA = "rawmem.tailer_state.v1"
MAX_READ_BYTES = 8 * 1024 * 1024


class TailState:
    """Persistent per-tailer file offsets and scalar values."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.data: dict[str, Any] = {"schema": STATE_SCHEMA, "tailers": {}}
        for delay in (0.02, 0.05, 0.15, None):
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                if delay == 0.02:
                    break
                raise
            except (PermissionError, json.JSONDecodeError):
                if delay is None:
                    raise
                time.sleep(delay)
                continue
            if (not isinstance(loaded, dict) or loaded.get("schema") != STATE_SCHEMA
                    or not isinstance(loaded.get("tailers"), dict)):
                raise ValueError("invalid tail state; refusing to start a new baseline")
            for name, tracker in loaded["tailers"].items():
                if (not isinstance(tracker, dict) or type(tracker.get("initialized")) is not bool
                        or not isinstance(tracker.get("files"), dict)):
                    raise ValueError("invalid tailer checkpoint")
                # Snapshot and database adapters have non-byte checkpoints.
                if name not in {"codex", "claude-code", "cursor", "powershell-history", "deepseek-harness", "openclaw"}:
                    continue
                for item in tracker["files"].values():
                    if (not isinstance(item, dict) or type(item.get("offset")) is not int or item["offset"] < 0
                            or not isinstance(item.get("meta", {}), dict)):
                        raise ValueError("invalid file checkpoint")
            self.data = loaded
            break

    def tailer(self, name: str) -> dict[str, Any]:
        tailers = self.data.setdefault("tailers", {})
        entry = tailers.setdefault(name, {})
        entry.setdefault("initialized", False)
        entry.setdefault("files", {})
        entry.setdefault("values", {})
        return entry

    def save(self) -> None:
        _atomic_write_json(self.path, self.data)


def read_new_lines(path: Path, entry: dict[str, Any], *, max_bytes: int = MAX_READ_BYTES,
                   prepare=None) -> list[str]:
    """Return complete new lines since the stored offset, advancing it."""
    try:
        size = path.stat().st_size
    except OSError:
        return []
    offset = int(entry.get("offset", 0))
    if size < offset:
        offset = 0
    if size == offset:
        entry["offset"] = offset
        return []
    try:
        with path.open("rb") as handle:
            if prepare is not None:
                prepare(handle, entry.setdefault("meta", {}))
            handle.seek(offset)
            chunk = handle.read(max_bytes)
            # A batch budget must never split a source record. Read through
            # the newline of an oversized record; incomplete records wait.
            if len(chunk) == max_bytes and b"\n" not in chunk:
                chunk += handle.readline()
    except OSError:
        return []
    newline_index = chunk.rfind(b"\n")
    if newline_index < 0:
        entry["offset"] = offset
        return []
    consumed = chunk[: newline_index + 1]
    entry["offset"] = offset + len(consumed)
    lines = []
    positions = []
    position = offset
    for raw in consumed.splitlines(keepends=True):
        text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if text.strip():
            lines.append(text)
            positions.append(position)
        position += len(raw)
    entry["_line_offsets"] = positions
    return lines


class FileTailer:
    """Base class: discover files, baseline on first run, parse new lines."""

    name = "file-tailer"

    def __init__(self, *, backfill: bool = False) -> None:
        self.backfill = backfill

    def discover(self) -> Iterable[Path]:  # pragma: no cover - overridden
        return []

    def parse_line(self, line: str, entry: dict[str, Any], path: Path) -> dict[str, Any] | None:
        raise NotImplementedError

    prepare_batch = None

    def parse_at(self, line, entry, path, position):
        return self.parse_line(line, entry, path)

    def register_file(self, path: Path, entry: dict[str, Any]) -> None:
        """Hook for one-time metadata extraction when a file is first seen."""

    def poll(self, state: TailState) -> list[dict[str, Any]]:
        tstate = state.tailer(self.name)
        first_run = not tstate["initialized"]
        files: dict[str, Any] = tstate["files"]
        events: list[dict[str, Any]] = []
        for path in self.discover():
            key = str(path)
            entry = files.get(key)
            if entry is None:
                entry = {"offset": 0, "meta": {}}
                files[key] = entry
                self.register_file(path, entry)
                if first_run and not self.backfill:
                    try:
                        entry["offset"] = path.stat().st_size
                    except OSError:
                        pass
                    continue
            lines = read_new_lines(path, entry, prepare=self.prepare_batch)
            positions = entry.pop("_line_offsets", [])
            for line, position in zip(lines, positions):
                try:
                    event = self.parse_at(line, entry, path, position)
                except (ValueError, KeyError, TypeError):
                    event = None
                if event is not None:
                    event["payload"]["source_record"] = {"path": str(path), "offset": position}
                    events.append(event)
        tstate["initialized"] = True
        return events

    def coverage(self, state: TailState) -> dict[str, int]:
        files = state.tailer(self.name).get("files") or {}
        tracked = len(files)
        available = sum(1 for path in files if Path(path).is_file())
        return {"tracked_files": tracked, "available_files": available}


def _extract_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
        return "\n\n".join(parts)
    return ""


class ClaudeCodeTailer(FileTailer):
    """Tail Claude Code session transcripts under ~/.claude/projects."""

    name = "claude-code"

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        include_assistant: bool = True,
        include_sidechain: bool = False,
        max_chars: int | None = None,
        backfill: bool = False,
    ) -> None:
        super().__init__(backfill=backfill)
        self.root = Path(root) if root else Path.home() / ".claude" / "projects"
        self.include_assistant = include_assistant
        self.include_sidechain = include_sidechain
        # Legacy max_chars is accepted for compatibility, never used to cut evidence.

    def discover(self) -> Iterable[Path]:
        if not self.root.is_dir():
            return []
        return sorted(self.root.glob("*/*.jsonl"))

    def parse_line(self, line: str, entry: dict[str, Any], path: Path) -> dict[str, Any] | None:
        data = json.loads(line)
        if not isinstance(data, dict) or data.get("isMeta"):
            return None
        kind = data.get("type")
        if kind not in ("user", "assistant"):
            return None
        sidechain = bool(data.get("isSidechain"))
        if sidechain and not self.include_sidechain:
            return None
        if kind == "assistant" and not self.include_assistant:
            return None
        message = data.get("message") or {}
        text = _extract_text_blocks(message.get("content"))
        if not text.strip():
            return None
        truncated = False
        cwd = data.get("cwd")
        project = Path(cwd).name if cwd else "unknown"
        tags = ["agent", "claude-code"]
        if sidechain:
            tags.append("sidechain")
        return build_event(
            source="claude-code",
            event_type=f"agent_{kind}_turn",
            project=project,
            cwd=cwd or Path.home(),
            summary=summarize(text),
            raw_text=text,
            tags=tags,
            payload={
                "session_id": data.get("sessionId"),
                "uuid": data.get("uuid"),
                "orig_ts": data.get("timestamp"),
                "git_branch": data.get("gitBranch"),
                "transcript": str(path),
                "truncated": truncated,
            },
        )


class CodexTailer(FileTailer):
    """Tail Codex transcripts; collaboration is an independent opt-in."""

    name = "codex"

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        include_assistant: bool = True,
        include_agent_messages: bool = False,
        max_chars: int | None = None,
        backfill: bool = False,
    ) -> None:
        super().__init__(backfill=backfill)
        if type(include_agent_messages) is not bool:
            raise ValueError("include_agent_messages must be a boolean")
        self.root = Path(root) if root else Path.home() / ".codex" / "sessions"
        self.include_assistant = include_assistant
        self.include_agent_messages = include_agent_messages

    def discover(self) -> Iterable[Path]:
        return sorted(self.root.rglob("*.jsonl")) if self.root.is_dir() else []

    # Reuse the exact file handle at the current cursor. A legacy cursor
    # may hold only the last embedded parent's metadata.
    prepare_batch = staticmethod(codex.prime)

    def parse_line(self, line, entry, path, *, position=0):
        return codex.parse(line, entry["meta"], path, position,
                           include_assistant=self.include_assistant,
                           include_agent_messages=self.include_agent_messages)

    def parse_at(self, line, entry, path, position):
        return self.parse_line(line, entry, path, position=position)


class CursorTailer(FileTailer):
    """Tail Cursor agent transcripts under ~/.cursor/projects."""

    name = "cursor"

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        include_assistant: bool = True,
        max_chars: int | None = None,
        backfill: bool = False,
    ) -> None:
        super().__init__(backfill=backfill)
        self.root = Path(root) if root else Path.home() / ".cursor" / "projects"
        self.include_assistant = include_assistant
        # Legacy max_chars is accepted for compatibility, never used to cut evidence.

    def discover(self) -> Iterable[Path]:
        if not self.root.is_dir():
            return []
        paths: list[Path] = []
        for project_dir in self.root.iterdir():
            transcripts = project_dir / "agent-transcripts"
            if transcripts.is_dir():
                paths.extend(transcripts.rglob("*.jsonl"))
        return sorted(paths)

    def register_file(self, path: Path, entry: dict[str, Any]) -> None:
        project_dir = next(
            (parent for parent in path.parents if parent.parent == self.root),
            None,
        )
        entry["meta"]["project"] = project_dir.name if project_dir else path.parent.name
        entry["meta"]["session_id"] = path.stem

    def parse_line(self, line: str, entry: dict[str, Any], path: Path) -> dict[str, Any] | None:
        data = json.loads(line)
        if not isinstance(data, dict):
            return None
        message = data.get("message") if isinstance(data.get("message"), dict) else data
        role = str(data.get("role") or message.get("role") or "").lower()
        if role not in ("user", "assistant"):
            return None
        if role == "assistant" and not self.include_assistant:
            return None
        text = _extract_text_blocks(message.get("content"))
        if not text.strip():
            return None
        truncated = False
        project = str(entry["meta"].get("project") or "unknown")
        session_id = (
            data.get("sessionId")
            or data.get("session_id")
            or message.get("sessionId")
            or entry["meta"].get("session_id")
        )
        return build_event(
            source="cursor",
            event_type=f"agent_{role}_turn",
            project=project,
            cwd=Path.home(),
            summary=summarize(text),
            raw_text=text,
            tags=["agent", "cursor"],
            payload={
                "session_id": session_id,
                "orig_ts": data.get("timestamp") or data.get("ts") or message.get("timestamp"),
                "transcript": str(path),
                "workspace_key": project,
                "truncated": truncated,
            },
        )


class DeepSeekHarnessTailer(FileTailer):
    """Tail DeepSeek Harness JSONL session persistence.

    Harness stores logical JSONL either directly or as concatenated,
    independently checksummed Zstandard frames.  Compressed support is an
    optional dependency so rawmem's core remains dependency-free.
    """

    name = "deepseek-harness"

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        include_assistant: bool = True,
        include_tool_metadata: bool = True,
        max_chars: int | None = None,
        backfill: bool = False,
    ) -> None:
        super().__init__(backfill=backfill)
        if root:
            self.root = Path(root).expanduser()
        else:
            dsh_home = os.environ.get("DSH_HOME")
            home = Path(dsh_home).expanduser() if dsh_home else Path.home() / ".dsh"
            self.root = home / "sessions"
        self.include_assistant = include_assistant
        self.include_tool_metadata = include_tool_metadata
        # Legacy max_chars is accepted for compatibility, never used to cut evidence.

    def discover(self) -> Iterable[Path]:
        if not self.root.is_dir():
            return []
        return sorted(
            path
            for path in self.root.rglob("session.jsonl*")
            if path.is_file()
            and path.name in {"session.jsonl", "session.jsonl.zstd"}
        )

    def register_file(self, path: Path, entry: dict[str, Any]) -> None:
        first = self._read_lines(path, 0, first_line_only=True)
        if first:
            self._update_session_meta(first[0], entry)

    def poll(self, state: TailState) -> list[dict[str, Any]]:
        tstate = state.tailer(self.name)
        first_run = not tstate["initialized"]
        files: dict[str, Any] = tstate["files"]
        events: list[dict[str, Any]] = []
        for path in self.discover():
            key = str(path)
            entry = files.get(key)
            if entry is None:
                entry = {"offset": 0, "meta": {}}
                files[key] = entry
                self.register_file(path, entry)
                if first_run and not self.backfill:
                    try:
                        entry["offset"] = path.stat().st_size
                    except OSError:
                        pass
                    continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            offset = int(entry.get("offset", 0))
            if size < offset:
                offset = 0
            if size == offset:
                continue
            lines = self._read_lines(path, offset)
            if lines is None:
                # A missing decoder or an incomplete final frame is retryable.
                continue
            parsed: list[dict[str, Any]] = []
            try:
                for line in lines:
                    event = self.parse_line(line, entry, path)
                    if event is not None:
                        parsed.append(event)
            except (ValueError, KeyError, TypeError):
                # Do not advance the compressed-frame boundary on malformed
                # input; the writer may not have completed the final frame.
                continue
            events.extend(parsed)
            entry["offset"] = size
            entry["meta"].pop("decoder_error", None)
        tstate["initialized"] = True
        return events

    def _read_lines(
        self,
        path: Path,
        offset: int,
        *,
        first_line_only: bool = False,
    ) -> list[str] | None:
        if path.suffix != ".zstd":
            try:
                with path.open("rb") as handle:
                    handle.seek(offset)
                    raw = handle.readline() if first_line_only else handle.read()
            except OSError:
                return None
            if not raw:
                return []
            if not first_line_only and not raw.endswith(b"\n"):
                return None
            text = raw.decode("utf-8", errors="strict")
            return [line for line in text.splitlines() if line.strip()]

        try:
            import zstandard  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "DeepSeek Harness compressed sessions require the optional "
                "dependency: pip install rawmem[deepseek-harness]"
            ) from exc
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                with zstandard.ZstdDecompressor().stream_reader(
                    handle,
                    read_across_frames=not first_line_only,
                ) as reader:
                    raw = reader.readline() if first_line_only else reader.read()
        except (OSError, zstandard.ZstdError):
            return None
        if not raw:
            return []
        if not first_line_only and not raw.endswith(b"\n"):
            return None
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return None
        return [line for line in text.splitlines() if line.strip()]

    @staticmethod
    def _update_session_meta(line: str, entry: dict[str, Any]) -> bool:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            return False
        if not isinstance(item, dict) or item.get("type") != "session":
            return False
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        entry["meta"]["cwd"] = data.get("cwd")
        entry["meta"]["session_id"] = data.get("id") or data.get("sessionId")
        entry["meta"]["agent_preset"] = data.get("agentPreset")
        return True

    def parse_line(
        self,
        line: str,
        entry: dict[str, Any],
        path: Path,
    ) -> dict[str, Any] | None:
        item = json.loads(line)
        if not isinstance(item, dict):
            return None
        if self._update_session_meta(line, entry):
            return None
        kind = item.get("type")
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        role: str | None = None
        text = ""
        payload: dict[str, Any] = {}

        if kind == "user/message":
            source = data.get("source") if isinstance(data.get("source"), dict) else {}
            if source.get("kind") != "user":
                return None
            role = "user"
            text = _extract_text_blocks(data.get("content"))
            payload["message_id"] = data.get("id")
        elif kind == "assistant/message":
            if not self.include_assistant:
                return None
            message = (
                data.get("message") if isinstance(data.get("message"), dict) else {}
            )
            source = (
                message.get("source")
                if isinstance(message.get("source"), dict)
                else {}
            )
            if source.get("kind") != "model":
                return None
            role = "assistant"
            text = _extract_text_blocks(message.get("content"))
            payload["turn"] = data.get("turn")
            payload["step"] = data.get("step")
        elif kind == "tool/call" and self.include_tool_metadata:
            name = str(data.get("name") or "unknown")
            text = f"Tool call: {name}"
            role = "tool_call"
            payload.update({"tool_name": name, "call_id": data.get("callId")})
        elif kind == "tool/result" and self.include_tool_metadata:
            message = (
                data.get("message") if isinstance(data.get("message"), dict) else {}
            )
            blocks = (
                message.get("content")
                if isinstance(message.get("content"), list)
                else []
            )
            block = blocks[0] if blocks and isinstance(blocks[0], dict) else {}
            is_error = bool(block.get("isError"))
            text = "Tool result: error" if is_error else "Tool result: success"
            role = "tool_result"
            payload.update({"call_id": block.get("toolCallId"), "is_error": is_error})
        else:
            return None

        if not text.strip():
            return None
        truncated = False
        cwd = entry["meta"].get("cwd")
        project = Path(cwd).name if cwd else "unknown"
        payload.update(
            {
                "session_id": entry["meta"].get("session_id") or path.parent.name,
                "agent_preset": entry["meta"].get("agent_preset"),
                "orig_ts": item.get("timestamp") or data.get("timestamp"),
                "transcript": str(path),
                "truncated": truncated,
            }
        )
        return build_event(
            source="deepseek-harness",
            event_type=(
                f"agent_{role}_turn"
                if role in {"user", "assistant"}
                else f"agent_{role}"
            ),
            project=project,
            cwd=cwd or Path.home(),
            summary=summarize(text),
            raw_text=text,
            tags=["agent", "deepseek-harness"],
            payload=payload,
        )


class PowerShellHistoryTailer(FileTailer):
    """Tail the PSReadLine history file; covers every shell with no profile edit."""

    name = "powershell-history"

    def __init__(
        self,
        *,
        path: str | Path | None = None,
        batch_threshold: int = 20,
        backfill: bool = False,
    ) -> None:
        super().__init__(backfill=backfill)
        if path:
            self.history_path = Path(path)
        else:
            appdata = os.environ.get("APPDATA")
            base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
            self.history_path = (
                base / "Microsoft" / "Windows" / "PowerShell" / "PSReadLine" / "ConsoleHost_history.txt"
            )
        self.batch_threshold = batch_threshold

    def discover(self) -> Iterable[Path]:
        return [self.history_path] if self.history_path.is_file() else []

    def poll(self, state: TailState) -> list[dict[str, Any]]:
        tstate = state.tailer(self.name)
        first_run = not tstate["initialized"]
        files: dict[str, Any] = tstate["files"]
        events: list[dict[str, Any]] = []
        for path in self.discover():
            key = str(path)
            entry = files.get(key)
            if entry is None:
                entry = {"offset": 0, "meta": {}}
                files[key] = entry
                if first_run and not self.backfill:
                    try:
                        entry["offset"] = path.stat().st_size
                    except OSError:
                        pass
                    continue
            commands = join_continuations(read_new_lines(path, entry))
            commands = [cmd for cmd in commands if cmd.strip() and "rawmem" not in cmd]
            if not commands:
                continue
            if len(commands) > self.batch_threshold:
                raw_text = "\n".join(commands)
                events.append(
                    build_event(
                        source="powershell-history",
                        event_type="shell_history_batch",
                        project="shell",
                        cwd=Path.home(),
                        summary=f"Shell history batch: {len(commands)} commands",
                        raw_text=raw_text,
                        tags=["shell", "history"],
                        payload={"count": len(commands), "history_file": key},
                    )
                )
            else:
                for cmd in commands:
                    events.append(
                        build_event(
                            source="powershell-history",
                            event_type="shell_command",
                            project="shell",
                            cwd=Path.home(),
                            summary=summarize(cmd),
                            raw_text=cmd,
                            tags=["shell", "history"],
                            payload={"history_file": key},
                        )
                    )
        tstate["initialized"] = True
        return events


def join_continuations(lines: list[str]) -> list[str]:
    """PSReadLine stores multi-line commands as lines ending with a backtick."""
    commands: list[str] = []
    buffer: list[str] = []
    for line in lines:
        if line.endswith("`"):
            buffer.append(line[:-1])
            continue
        buffer.append(line)
        commands.append("\n".join(buffer))
        buffer = []
    if buffer:
        commands.append("\n".join(buffer))
    return commands


def build_tailers_from_config(
    tailer_config: dict[str, Any],
    *,
    backfill: bool = False,
) -> list[Any]:
    """Instantiate enabled tailers from the daemon.tailers config section."""
    tailers: list[Any] = []
    from .opencode import OpenCodeTailer
    from .cline import ClineTailer
    for key, adapter in (("opencode", OpenCodeTailer), ("cline", ClineTailer)):
        section = tailer_config.get(key) or {}
        if section.get("enabled", False):
            tailers.append(adapter(root=section.get("root"), backfill=backfill))
    kimi_cfg = tailer_config.get("kimi_code") or {}
    if kimi_cfg.get("enabled", False):
        from .kimi import KimiCodeTailer
        tailers.append(KimiCodeTailer(root=kimi_cfg.get("root"), backfill=backfill))
    workbuddy_cfg = tailer_config.get("workbuddy") or {}
    if workbuddy_cfg.get("enabled", False):
        from .workbuddy import WorkBuddyTailer
        tailers.append(WorkBuddyTailer(root=workbuddy_cfg.get("root"), backfill=backfill))
    openclaw_cfg = tailer_config.get("openclaw") or {}
    if openclaw_cfg.get("enabled", False):
        from .openclaw import OpenClawTailer
        tailers.append(OpenClawTailer(root=openclaw_cfg.get("root"), backfill=backfill))
    claude_cfg = tailer_config.get("claude_code") or {}
    if claude_cfg.get("enabled", True):
        tailers.append(
            ClaudeCodeTailer(
                root=claude_cfg.get("root"),
                include_assistant=claude_cfg.get("include_assistant", True),
                include_sidechain=claude_cfg.get("include_sidechain", False),
                backfill=backfill,
            )
        )
    codex_cfg = tailer_config.get("codex") or {}
    if codex_cfg.get("enabled", True):
        tailers.append(
            CodexTailer(
                root=codex_cfg.get("root"),
                include_assistant=codex_cfg.get("include_assistant", True),
                include_agent_messages=codex_cfg.get("include_agent_messages", False),
                backfill=backfill,
            )
        )
    cursor_cfg = tailer_config.get("cursor") or {}
    if cursor_cfg.get("enabled", True):
        tailers.append(
            CursorTailer(
                root=cursor_cfg.get("root"),
                include_assistant=cursor_cfg.get("include_assistant", True),
                backfill=backfill,
            )
        )
    deepseek_cfg = tailer_config.get("deepseek_harness") or {}
    if deepseek_cfg.get("enabled", False):
        tailers.append(
            DeepSeekHarnessTailer(
                root=deepseek_cfg.get("root"),
                include_assistant=deepseek_cfg.get("include_assistant", True),
                include_tool_metadata=deepseek_cfg.get(
                    "include_tool_metadata", True
                ),
                backfill=backfill,
            )
        )
    ps_cfg = tailer_config.get("powershell_history") or {}
    if ps_cfg.get("enabled", True):
        tailers.append(
            PowerShellHistoryTailer(
                path=ps_cfg.get("path"),
                batch_threshold=int(ps_cfg.get("batch_threshold", 20)),
                backfill=backfill,
            )
        )
    return tailers
