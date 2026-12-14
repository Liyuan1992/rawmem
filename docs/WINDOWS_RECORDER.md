# Windows recorder preview

rawmem records original text. It does not summarize conversations into memory,
answer questions, or continuously monitor browser pages.

## Current stage

Updated 2026-12-14. The v1 recorder and its capture policy remain in place.
[Independent checks](RECONCILIATION.md) compare authorized transcript
positions with active-ledger receipts and report observer health separately
from recording. The optional companion does not backfill, modify cursors,
assign a session or install itself. Private results stay outside public files.

The source recorder separates Codex thread identity from a related family ID,
marks embedded history and supports optional, separately typed agent messages.
The observer distinguishes a pending cursor from a persistent receipt gap and
retains the reasons for notifications.

- The source reliability baseline includes modern Codex `response_item` messages,
  persisted legacy/modern mirror suppression, and the pytest Git-hook capture
  guard. See the [dated checks](WINDOWS_TEST_REPORT.md#source-reliability-baseline-2026-09-20).
- This is a source baseline. The existing EXE preview was not rebuilt for it.
  The public v0.7.1 release also predates these changes; its version string does
  not identify the newer source implementation. No new release was published.
- The next acceptance remains a normal Windows logon with an opted-in
  capture installation: confirm a fresh heartbeat and process, then compare a
  new user/assistant exchange with the ledger and a bounded export. An unchanged
  source must not append another copy when polled again. Verify the ledger chain.
  When a companion was enabled, check `rawmem reconcile --status` after the
  first scan. Confirm both clocks advance and investigate gaps separately.
  Do not force a logoff during ongoing work. Process-restart tests do not prove
  actual Windows logon startup.
- After that acceptance, use this project in maintenance mode. Reopen development
  for observed capture/retrieval failures; preview distribution and additional
  compatibility work remain deferred.

Maintain this section at a stage delivery, a scope decision or a main-task
handoff. Replace stale current statements; retain dated checks in the test
report. Design and storage contracts remain in [ARCHITECTURE.md](ARCHITECTURE.md)
and [LEDGER_PROTOCOL.md](LEDGER_PROTOCOL.md). A new task must compare this snapshot
with Git changes, runtime source location and artifact dates before proceeding.
Use one main task; a temporary acceptance task, if needed, returns its evidence
here before ending. Do not append progress logs to agent entry rules.

## First run

1. Open `rawmem.exe`. Python and a terminal are not required.
2. Choose the folder for `events.jsonl` and whether to start recording at logon.
3. Click **开始记录**. This explicitly enables the local conversation sources
   named on that screen. Existing history is baselined; new records are captured.
4. Optionally click **安装 / 连接浏览器插件**. Load the supplied
   `browser-extension` folder in Chrome or Edge, return to the connection page,
   and click the rawmem toolbar icon. No token copying is required.

Closing the settings window leaves the recorder running. Reopen rawmem from
the Windows Start menu
to stop recording or change the logon setting. Stopping now does not uncheck
logon startup. The initial storage location is fixed after setup; this preview
does not move an existing ledger or silently switch its location.

The executable installs a versioned copy of itself under
`%LOCALAPPDATA%/rawmem/app/`, the browser extension under
`%LOCALAPPDATA%/rawmem/browser-extension/`, and configuration, cursors and
operational logs under `%LOCALAPPDATA%/rawmem/state/`. The evidence ledger and
its integrity sidecars go to the user-selected folder. The desktop uses a
separate state directory and localhost port from an existing CLI installation.
Selecting the same sources in both installations can record them twice.

Logon startup uses the current user's Windows Run entry `RawmemRecorder`.
The Start menu shortcut points to the installed copy and its explicit state directory.
No administrator access, global PATH change or global Git hook is needed.
The stable installed copy lets the user remove the original download.
To remove startup, uncheck it and save settings before removing the application.
The application does not remove saved evidence.

## What is recorded

| Source | Current boundary |
| --- | --- |
| Codex | Supported local JSONL user/assistant events and separately authorized agent messages |
| Claude Code | Supported local JSONL user/assistant turns; existing sidechain policy remains |
| Cursor | Supported local JSONL agent transcripts, not every Cursor storage version |
| DeepSeek Harness | Supported plain/compressed local sessions; separate from DeepSeek web chat |
| WorkBuddy | 5.1-style `projects/<workspace>/<session>.jsonl` message events with string, input_text and output_text blocks |
| OpenClaw | Local legacy JSONL and SQLite `transcript_events` records, including a configured local state directory |
| Browser, including web/remote AI tools | Explicit click captures loaded text, open shadow roots and accessible same-origin frames; selection uses context menu or shortcut |

There is no capture-time character limit. Old `max_chars` settings and legacy
constructor arguments are ignored. Original supported text stays in `raw_text`;
the existing small `summary` field does not replace it. Read/export/MCP budgets
still apply when someone retrieves evidence. Existing privacy filtering and
credential redaction still apply before append.

The toolbar always saves the loaded page, even if some text happens to be
selected. The extension has no page polling, navigation capture, or background
content script. It reports success only after receiving an event receipt from
the local ledger. Credentials are kept in extension-local storage, not synced
to a browser account. A previous synced configuration migrates on capture.

This is text capture, not a full website or attachment archive. Virtualized or
unloaded chat history, hidden content, images, inaccessible frames and deleted
upstream text are not reconstructed. No site-specific DeepSeek completeness
claim is made by the generic extractor. Browser transport/runtime limits can
still cause an explicit failure; rawmem does not silently shorten a page.

WorkBuddy's local adapter was derived from the storage contract in the official
5.1.2 Windows distribution (`main/index.js`, history migration and session index
implementations). The archive was inspected without installing or running it.
Only independent adapter code and fictional fixtures belong in rawmem; the
third-party distribution and extracted implementation are not bundled.

OpenClaw's local adapter reads legacy JSONL and the official per-agent SQLite
`transcript_events(session_id, seq, event_json)` contract. SQLite reads use
read-only connections and a consistent read transaction, with a row batch
budget that never shortens a message. Unknown schemas fail visibly. The adapter
captures newly appended rows; edits of previously read SQLite rows are not
currently tracked. No SSH connection, remote credentials or automatic remote
capture is configured: the web/remote surface uses the explicit browser click.

References checked for this implementation:

- [WorkBuddy troubleshooting](https://cloud.tencent.com/document/faq/1831/134405)
- [WorkBuddy versioned official downloads](https://www.codebuddy.cn/docs/workbuddy/Download-History)
- [OpenClaw session storage](https://docs.openclaw.ai/reference/session-management-compaction/store)
- [OpenClaw SQLite schema](https://github.com/openclaw/openclaw/blob/main/src/state/openclaw-agent-schema.sql)

## Codex threads and agent messages

For a configured Codex tailer, `daemon.tailers.codex.include_agent_messages`
defaults to `false`. Set it to the JSON boolean `true` only with permission to
record agent-to-agent messages. Stop the recorder and any pinned observer
before changing a grant. Preserve state and follow the
[scope transition](RECONCILIATION.md#prospective-communication-grant) for an
existing companion. Restart the existing recorder without `--backfill`.
Do not replace the complete tailer section or reset cursors.

An addressed `response_item` with type `agent_message` produces a separate
`agent_communication` event. The text is in `raw_text`. The
`payload.communication` object stores `sender`, `recipient` and the optional
source `id`. A source address describes the route reported by the producer.
It does not authenticate an author or prove delivery. The usual privacy and
redaction rules apply. The setting is independent of `include_assistant`.
Internal analysis, arbitrary tool output and non-text blocks are excluded.
Legacy `event_msg.agent_message` still denotes an assistant turn.

An explicitly asynchronous Codex `item_completed` message can be the only
visible representation of a question or notice. A supported `UserMessage`
or `AgentMessage` with `delivery=async` uses the existing user or assistant
permission, independently of the agent communication option. It retains the
message body and `payload.codex.delivery`. If questions are present,
`payload.codex.questions` retains ordered titles and choices, including
repeated options and the distinction between missing, null and empty choices.
A question without a text block keeps an empty body. No question is inserted
into the body by the recorder. Ordinary completions still provide comparison
evidence only. Tool completions and internal reasoning are excluded.

`payload.codex` retains available thread, family, parent and fork declarations.
The first session header establishes the carrier. An explicitly related parent
may share the source session ID. Embedded headers within the declared history
cannot take over the carrier. The current reader interprets
`subagent_history_start_ordinal` as a physical JSONL prefix length including
the first header. Inherited text remains a distinct occurrence with
`ownership=inherited` and a null top-level `payload.session_id`. Contradictory
claims also leave the session unassigned. A matching completion ID can
contradict an attribution. Similar text and close timestamps cannot establish
one. Resuming a legacy cursor re-reads the carrier header without emitting
previously consumed messages. These are producer-specific evidence rules,
subject to review if the producer changes its format.

## Dedupe without losing distinct records

- Repeated clicks on the same URL with the same loaded text return the existing
  event receipt. A changed page is a new record.
- Local adapters use source message IDs or exact file-record locations. The
  same sentence in different messages or conversations is retained.
- Codex's legacy/modern mirror suppression additionally compares consecutive
  message candidates with the same role and text within two seconds. This is a
  compatibility heuristic, not a shared message ID: ambiguous mixed-format
  repetitions may be conflated, and nonadjacent mirrors may remain duplicated.
  Different explicit message IDs and turn boundaries prevent this suppression.
  Same-format repetitions and separately addressed agent messages at different
  byte positions are retained. Older evidence is unchanged.
- OpenClaw JSONL and SQLite use the same provider, conversation and message
  identity, so overlapping migrated records are deduplicated.
- The generic `payload.record_identity` contract contains `provider`,
  `conversation`, and `record`. Two adapters providing the same identity and
  complete text share a stored record. Changed text is retained as a new version.
- Generic browser page text does not expose verified native message identities.
  It is not automatically treated as equivalent to a local conversation. Those
  captures remain separate rather than guessing a cross-channel match.

The adjacent `events.jsonl.capture.sqlite3` index stores hashes and ledger
offsets. It is derived, can be removed and rebuilt, and is not the evidence
authority. Concurrent duplicate captures are serialized. Repeated capture does
not rewrite old events or add duplicate bodies to the active ledger. Sealed
archives are not opened implicitly for deduplication.

## Build and verify

Use a local virtual environment with PyInstaller and zstandard installed.
The core library remains dependency-free; zstandard is bundled for Harness
compressed sessions. Tkinter is provided by the Windows Python build.

```powershell
$env:PYTHONPATH = "src"
python scripts/build_windows.py
python -m unittest discover -s tests
node --test tests/browser_capture.test.cjs
python scripts/smoke_desktop.py dist/rawmem.exe
python scripts/open_source_audit.py
```

The build uses an explicit extension resource allowlist. Do not bundle an
entire working directory, user profile, state directory or real ledger.

The packaged smoke test uses isolated synthetic sources: a new record exceeding
8 MiB, a browser capture, duplicate process startup, ledger verification and
graceful shutdown. It neither registers logon startup nor reads real sessions.
Browser tests exercise the extension with a synthetic API environment; they
are not a live Chrome/Edge installation or site-specific compatibility test.

This first preview is unsigned and not published to a browser extension store.
Developer-mode extension loading is still a manual browser step. Windows may
show an unknown-publisher prompt. Actual Windows logon and live website
acceptance remain separate from the isolated smoke test.

See [the preview test report](WINDOWS_TEST_REPORT.md) for actual clean-Sandbox
Edge installation, pairing, saving, failure feedback, and resume evidence.

## Recording failure behavior

Source batch limits do not split a JSONL record: an oversized line is read
through its newline, and an incomplete line waits without advancing the cursor.
Tailer state is written atomically. If appending fails, the in-memory source
checkpoint rolls back for a retry. Replayed records with a stable capture
identity deduplicate against the ledger. Unidentified sources retain
at-least-once behavior rather than silently acknowledge evidence that never
reached the ledger. Previously truncated records are not
rewritten or automatically recovered by this update.
# Kimi Code compatibility update

The desktop preview also records new Kimi Code wire journals, including subagents.
See [Kimi capture boundaries and verification](KIMI_CAPTURE.md). This support targets
the new Kimi Code implementation, not the legacy Python kimi-cli.
