# Independent v1 receipt checks

A fresh recorder heartbeat answers “did a task run?” This opt-in check also asks
“which eligible source positions have a receipt in the active ledger?” It never
starts a recorder, changes a capture cursor, updates a capture index, opens
a sealed ledger, or writes a correction. No network or model is involved.

## Run from a source installation

Use a separate environment if appropriate. Install `.[reconcile]` for Zstandard
input. Plain JSONL and gzip use the standard library. These commands are in
the current source tree. An older executable or package with the same version
string may lack them. Check `rawmem reconcile --help`.

```powershell
rawmem reconcile
rawmem reconcile --details
rawmem reconcile --watch --notify
```

The first two commands are separate one-off reads of the existing v2
configuration, enabled inputs, v1 tailer state and active ledger. Both write
to stdout only. The default returns JSON aggregates. **Keep `--details`
private**. It also prints individual path, zero-based uncompressed byte offset
and reason records before the summary. No message text is printed. Do not put
its output under a watched directory or in an issue report.

The last command explicitly runs a companion in the foreground. Use Ctrl+C
to stop it. Omit `--notify` to suppress the local popup. No startup task, login
entry, external recipient, API, shell hook or new capture source is installed.
If you arrange startup separately, keep the recorder and companion independent
and use the same authorized home and ledger. A change in scope requires review.

From another terminal run the following.

```powershell
rawmem reconcile --status
rawmem doctor --json
```

`--status` reads the recorder heartbeat and the companion's small status file.
It does not launch a scan. Doctor adds independent checks when the observer's
directory exists. Its other diagnostics remain unchanged. The following exit
codes describe `reconcile`. Doctor retains its existing strict-mode behavior.

| Exit | Meaning |
| --- | --- |
| 0 | Checks in the requested scope completed without a reported finding |
| 2 | An observation completed with differences or limits to review. A one-off read also uses 2 for a stale recorder |
| 1 | No usable result, failed ledger verification, incompatible options, or observer health unavailable |
| 130 | Interrupted at the console |

## Scope, privacy and interpretation

A real `config.json` with `rawmem.config.v2` and a daemon tailer section is
required. Missing settings cannot expand the audit into a newly defaulted
source. Explicit source and role flags, including Claude sidechain policy,
apply. A nonempty project/path filter or policy excluding local evidence
stops the inspection because this independent reader cannot safely reconstruct
that authorization. Relative roots, linked paths, reparse points and Windows
network/device roots are unsupported. Directories are trusted local inputs.
Run with the same user that owns them.

| Input | Independent comparison |
| --- | --- |
| Codex | JSONL under the configured root, including legacy, response and completed-message positions. Analysis is excluded. Addressed communications require a separate grant |
| Claude Code | Direct workspace transcripts under the configured projects root. Metadata is excluded |
| Cursor | JSONL below each project's agent-transcripts directory |
| Compressed transcripts | Only a sibling `.jsonl.zst`, `.jsonl.zstd` or `.jsonl.gz` whose logical JSONL path is registered in v1 state. No search outside the configured root |
| PowerShell history | File presence and size against the cursor only. The v1 batch contract has no per-command byte locator |
| Other adapters | Reported as unsupported or implicit. No content scan. Explicit browser clicks have no independently enumerable inventory |

Inventory records new, missing, unreadable, unrecognized and incomplete inputs.
An unregistered archive is counted without decompression. Archive byte offsets
refer to the uncompressed stream. Independent enumeration and parsing use
`audit_sources.py` rather than the writer's tailers. The verifier recomputes
the active ledger's hash chain and rejects duplicate event IDs, incomplete
ledger lines and a missing prior anchor. It reads a bounded prefix while
appends continue. The cross-check is a series of observations over the reported
time range, not an atomic snapshot of every upstream producer.

**Count positions, not unique turns.** A single logical message may have
multiple representations. A position receives one classification. Flags
can overlap. No position is credited because another line contains the same
words. Never sum the flags or call every unmatched position a missing message.

| Field | Meaning |
| --- | --- |
| `confirmed` | Source, normalized path, byte offset, role, original timestamp, body and unopposed session declaration agree. Upstream authorship is not independently proven |
| `redacted` | The configured privacy transformation reproduces the stored body. The original is not recoverable from that body |
| `identity_conflict`, `conflicting_claims`, `ownership_unresolved` | Different declarations, inheritance or insufficient evidence. Filename UUIDs are hints. Resolving an alias requires separate evidence |
| `no_receipt`, `async_without_receipt` | No matching location in the active ledger. Baselines, mirrors, transfers, sealed history and intentional omissions may contribute |
| `async_payload_mismatch` | Asynchronous delivery, message identifier, question titles or ordered choices differ, even if the rendered body matches |
| `unknown_delivery` | A delivery mode or visibility declaration needs review. An ordinary completion is never automatically treated as a delivered message |
| `structured_questions` | Number of asynchronous message positions with questions. Informational, independent of receipt status |
| `communication_disabled` | Agent messages are outside the grant. No text comparison is attempted |
| `communication_without_receipt` | No receipt for a recognized communication. The observer's `before_opt_in` counts the subset before a known prospective boundary |
| `communication_address_mismatch`, `unknown_provenance` | Stored route or message ID differs, or the source gives an unexpected provenance label |
| `awaiting_cursor` | Subset of unmatched positions for which consumption has yet to be established |
| `completion_unresolved` | A completed-message position without its own receipt. It can accompany a normal response. Extra completions are separately flagged without pairing them |
| `behind`, `past_end` | Last complete byte position and recorder cursor differ. Never assume this is safe to rewind |
| `invalid_or_unknown`, `unknown_record`, `archive_unreadable` | Incomplete evidence. A provider can also change meaning without changing structure |
| `implicit_not_read`, `no_position_contract` | No content proof for this input |

## Prospective communication grant

An already pinned companion rejects an unapproved scope change. To expand
only the [Codex communication option](WINDOWS_RECORDER.md#codex-threads-and-agent-messages),
stop both processes and preserve the old configuration, proof, status and
launcher. Validate the previous proof envelope and ledger prefix. With the
new option enabled, `rawmem.reconcile.communication_opt_in(previous)` returns
a new proof dictionary from the prior envelope's `data`. It checks the old
scope against the new settings with just this option disabled. It reads the
committed v1 file cursors, retains the prior ledger anchor and records
per-file starting offsets. The helper performs no writes.

The local operator must publish a checksummed envelope, update the status
scope and any launch pin together while stopped, verify them and restart.
The checksum is `fingerprint(canonical(data))` from `rawmem.reconcile`.
Retain a rollback copy and refuse unrelated changes. The first full scan
must still verify the original ledger anchor. Never restore an old ledger
or rewind the capture state to change a grant.

The boundary governs new alerts only. All pre-grant positions without
receipts remain visible in the counts. A standalone scan has no prior proof
and therefore cannot distinguish a historical grant boundary. A source
rewrite invalidates the old starting offset for that file.

## Freshness and recovery

The companion polls recorder and task health every 30 seconds, allowing 90
seconds for the recorder and at least three task intervals. It also checks
for less than 256 MiB free beside the ledger or status directory. The initial
scan reads the full authorized inputs. It then checks for changed files and
new receipts every five minutes after a pass finishes. At startup and every
seven days it re-reads unchanged inputs. A same-size rewrite with a restored
mtime may be invisible until the full read. A transient change between reads
can be entirely invisible.

`observer`, `recorder`, `inventory` and `full_check` are separate freshness
indicators. A recent pass can still contain unreadable inputs or unresolved
positions. Read `findings` and `conditions` together. Times are UTC epoch
seconds. Missing or invalid heartbeats are unknown. A status older than 90
seconds cannot represent a healthy observer. A silent computer cannot notify
you while it is off. The next known gap is noted on resumption.

The initial report preserves existing findings. The reader takes a cursor
snapshot before the ledger and checks a bounded source prefix. Concurrent
appends are accepted only after that prefix matches a second read. A missing
receipt requires a cursor past the record and observations of the same file
generation, byte position and reason on two successful checks. Replacing an
old gap with another of equal size cannot confirm the new one. An unreadable
source does not close or confirm an existing case. Older aggregate proofs
require a fresh position check. For a lagging cursor, reaching
the previous complete byte boundary clears that backlog even if newer bytes
are already pending. Growth at a stalled cursor starts a new check even
when the old backlog was part of the baseline.

`active_issues` and `pending_issues` report source adapter, reason, affected
groups and position counts. A group may cover multiple positions. A file
condition may have zero position counts. New positions of an ongoing kind
are logged locally. A new file and reason combination triggers a popup,
even when the same reason is already active on another file.
An unchanged open issue does not generate a popup on every poll.
`recorder_issues` identifies affected adapters. A stale task includes its
age and the applicable threshold. Unrecognized adapter names are hidden.
Task error strings are excluded from this output and notices.
A local Tk popup is best effort in an
interactive session. The private `reconciliation` directory in the recorder
home contains `status.json`, a checksummed `proof.json` with file fingerprints,
cursors, inspection boundaries and problem offsets, `notices.ndjson` for changes
and gaps, and a single-instance lock. They are sensitive metadata. Local
checksums protect against accidental damage. They cannot establish trust if
someone can replace both data and proofs.

If a prefix is missing, the scope changed or a proof cannot be read, preserve
the files and investigate before accepting a new baseline. Do not delete a
ledger, roll back a recorder cursor, or substitute an old copy of the active
ledger. To stop using the companion, stop only its process and remove only
any launch integration you explicitly added. The original recorder needs no
migration. Retain the observer folder for review or move it outside the home
once the companion is stopped. A new folder begins a new observation history.

## 本机查看要点

先看 `rawmem reconcile --status` 中的四个时钟。`fresh` 表示最近有观测，
仍需查看 `findings`。`conditions` 是当前需处理的情况，`last_notice` 保留最近一次异常，
`active_issues` 是已复核的异常，`pending_issues` 仍在等待复核。
`awaiting_cursor` 表示尚不能证明采集器已越过这些位置。`before_opt_in` 是
启用前没有回执的通信位置数，包含在通信差异总数中。`last_observation_gap`
标记检查器未能观测的时间。退出码 2 表示有差异或证据边界。
一条消息的多种表示分别计数，不能把这些数字相加当成漏录总量。定位时可在本机运行
`rawmem reconcile --details`，输出含私人路径，禁止上传。
