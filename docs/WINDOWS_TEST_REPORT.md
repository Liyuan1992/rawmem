# Windows recorder and source verification

## Asynchronous delivery and monitor follow-up, 2026-12-14

The next Windows source run passed 171 unittest cases. Generated deliveries
include repeated Unicode text, empty bodies with structured questions,
ordered or null options, separate permissions and late arrival in another
turn. The independent check rejected reordered or missing choices with
unchanged text. Tests also cover redaction, hidden items, tool exclusion,
malformed options, a new gap during an existing incident on another file,
and per-task diagnostics without raw error messages.

## Codex attribution and incident checks, 2026-12-14

Windows source checks used Python 3.12, synthetic fixtures, temporary homes
and isolated Git configuration. The recorder and independent reader were
checked against expected roles, text, source positions and routes.

| Check | Observed |
| --- | --- |
| Python unittest discovery | 162 passed, including 24 new regression and generated cases |
| Additional privacy and benchmark functions | 4 passed |
| Browser fixtures | 8 passed |
| Controlled recorder | Six synthetic events, all verified |
| Thread attribution | Branched histories across polls, sibling threads, conflicting declarations, completion evidence and legacy cursor resumption |
| Communication scope | Off by default, explicit prospective grant, routed events, redaction, contradictory provenance and analysis exclusion |
| Persistent incidents | Moving gaps, delayed cursors and receipts, rewrites, disappearance, temporary read denial and observer restart |
| Checkpoint failures | Transient and persistent rename denial, unchanged prior state and retry without duplicate events |

The notification test intercepted the popup, checked its reasons against
the private notice stream and verified that neither contained fixture text
or filenames. These tests cannot prove future upstream semantics, actual
Windows login behavior or the delivery of a particular graphical notice.

## Independent v1 receipt checks, 2026-12-14

Source installation on Windows with Python 3.12, local Zstandard support and
Node 24. Tests use fictional inputs, a temporary recorder home and separate
Git configuration. The initial full run caught a test fixture restoring the
entire Windows environment and losing empty inherited Git values. Its cleanup
now restores only the two variables it changes.

| Check | Observed |
| --- | --- |
| Python unittest discovery | 138 passed, including 27 independent check tests |
| Additional privacy and benchmark functions | 4 passed |
| Browser fixtures | 8 passed |
| Controlled recorder | Six events across three sources, verified |
| Independent receipt cases | Late and duplicate receipts, partial and corrupt inputs, missing sources, prefix rollback, conflicting identifiers and inherited turns |
| Observer lifecycle | Delayed and unavailable heartbeats, transient permission errors, stale observer, single instance, notice and recovery |
| Cursor lag | Successive fresh tails cleared the prior lag. New growth at an already stalled cursor triggered a notice decision on the second poll |

The synthetic observer test intercepts the popup. It checks the notification
decision and durable local notice. It does not establish that a user saw a
notification or that a future login starts the companion. No preview EXE
rebuild or package publication is implied by these source checks.

## Source reliability baseline: 2026-09-20

Scope: existing capture reliability and an explicit handoff, without adding
sources, importing historical user data, changing startup configuration or
publishing a release. This section describes the source revision containing it;
it does not certify the previously built EXE.

| Check | Result |
| --- | --- |
| `python -m unittest discover -s tests` | 111 passed, no skips; project virtual environment, isolated Git configuration and default test home |
| `node --test tests/browser_capture.test.cjs` | 8 passed |
| `python scripts/smoke_daemon.py` | Six synthetic events from Codex, Claude Code and Cursor; valid ledger |
| Temporary-ledger CLI capture, verify and cursor export | Two fictional notes; valid chain; consecutive export batch sizes 1, 1, 0 with original text preserved |
| `python scripts/open_source_audit.py` | Passed |
| `git diff --check` | Passed |

The daemon regression starts four separate CLI processes against one synthetic
Codex source and persisted state: skip existing history, capture new user and
assistant messages, suppress the legacy mirror after restart, and preserve a
later repeated assistant message. The final ledger verifies. This exercises
process restart and incremental capture, not Windows logon or a live third-party
login. Source-only checks do not establish current downstream consumer intake.

Two diagnostic failures observed during the earlier recovery were reproduced:
tests for a stopped installation contacted an unrelated running daemon on the
default port, which correctly rejected their temporary token. Those tests now
simulate an unreachable endpoint; the separate ephemeral-port HTTP test still
checks both accepted and rejected credentials against a real server. No production
authentication behavior was weakened. Full regression passed with the live
installation left running.

The preexisting pytest Git-hook guard is retained. A real synthetic Git commit
records evidence normally; a second commit with `PYTEST_CURRENT_TEST` skips the
capture step while still executing the repository-local hook. This does not
automatically upgrade already-installed hooks on other machines.

Current scope and remaining acceptance are maintained in
[the recorder document](WINDOWS_RECORDER.md#current-stage). Private runtime
metadata and raw command output stay in ignored local verification storage.

## Historical EXE preview verification: 2026-09-13

Verification date: 2026-09-13. This records engineering evidence for the
unreleased preview, not a claim of compatibility with every external version.
All generated conversations and stress-test ledgers are synthetic.

### Automated checks

| Check | Result |
| --- | --- |
| `python -m unittest discover -s tests` | 108 passed |
| `node --test tests/browser_capture.test.cjs` | 8 passed |
| `python -m compileall -q src tests scripts` | Passed |
| `python scripts/open_source_audit.py` | Passed, including untracked non-ignored files |
| `python scripts/smoke_daemon.py` | Codex, Claude Code and Cursor synthetic sources; valid six-event ledger |
| `python scripts/smoke_desktop.py dist/rawmem.exe` | Installed EXE, 9 MiB record including its Unicode footer, Kimi, OpenCode, Cline, WorkBuddy, OpenClaw JSONL/SQLite, browser receipt and dedupe, singleton, stop/restart/resume and valid ledger |
| `python scripts/smoke_kimi.py <installed-main.mjs>` | Real Kimi Code 0.42.0 produced 18 wire records through a local synthetic provider; all captured verbatim |
| Temporary-ledger CLI capture and verify | Passed |
| CLI setup/uninstall dry-run with isolated Git configuration | Passed; no configuration created |
| Wheel, sdist and EXE content inspection | No private runtime data; EXE contains exactly the four allowlisted extension assets |

The one-million-event benchmark verified 1,000,030 events. Measured append
latency was 6.44 ms median and 7.485 ms p95; a 100-event cursor batch peaked at
275,339 bytes of traced allocation. These are local measurements, not hardware-
independent performance guarantees or a benchmark of every source adapter.

The real installed OpenCode 1.18.30 and Cline CLI 3.0.61 also completed local
synthetic-provider conversations during adapter development. Their generated
SQLite rows / JSON documents were captured. See the compatibility documents for
the distinction between these runs and fixture-only source formats.

### Clean Windows Sandbox and real Edge

The offline Sandbox had no Python or rawmem configuration preinstalled.
The following actions were exercised through its actual UI:

- Open the packaged EXE, choose a different storage folder, and start recording.
- Open the supplied extension folder and local connection page.
- Load the unpacked extension in Edge and click to pair. The page confirmed
  connection and the credential fragment disappeared from the address bar.
- Save the loaded local page, then click again. The extension reported that
  the page was already saved instead of appending another copy.
- Stop recording and try saving: the extension reported failure.
- Resume without pairing again, close the rawmem window, and save again:
  the existing-record receipt confirmed that the background service continued.
- Inspect the selected folder: the ledger and its state/index files existed.

The sandbox ledger was not exported for an independent byte-level verification;
the packaged smoke test performs that verification in a separate isolated run.
The tested page was the local connection page after its credential was removed.
This does not establish extraction fidelity for every public AI website.

### Remaining preview release acceptance

- Actual Windows logoff/logon has not been exercised with this installed preview.
  Startup command quoting/registration has mocked contract coverage; worker
  process restart has real EXE coverage. Sandbox startup selection alone does
  not prove execution at a future Windows logon.
- WorkBuddy storage was inspected in its official distribution; its live
  authenticated desktop workflow has not been exercised. OpenClaw JSONL/SQLite
  and legacy Cline IDE formats have synthetic fixture coverage.
- Authenticated DeepSeek, WorkBuddy, OpenClaw and other public web pages require
  separate site acceptance. Unloaded/virtualized text and referenced attachments
  are outside the current loaded-text capture contract.
- The EXE remains unsigned; the browser extension requires developer-mode
  installation. No store publication or public release was performed.

The verified implementation is suitable for a preview commit with these
boundaries documented. No commit or push is part of this verification task.
