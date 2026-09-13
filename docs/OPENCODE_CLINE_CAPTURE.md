# OpenCode and Cline capture

Desktop first-run consent enables these adapters; the CLI daemon requires
`daemon.tailers.opencode.enabled` and/or `daemon.tailers.cline.enabled`.
Both support an explicit `root` and the standard first-run skip-history policy.

OpenCode compatibility baseline: installed official `opencode-ai` 1.18.30 on
Windows. The adapter opens `opencode.db` read-only, using a consistent transaction,
and retains all fields from `message` and `part` rows. Changed rows become new
append-only evidence; unchanged rows are skipped. Default root is
`$XDG_DATA_HOME/opencode` or `~/.local/share/opencode`. An explicit root may also
point to a database file. OpenCode 2.x and pre-SQLite storage are not yet verified.

Cline compatibility baseline: installed official CLI 3.0.61. It captures complete
`sessions/*/*.messages.json` documents under `CLINE_DATA_DIR` or
`$CLINE_DIR/data` (default `~/.cline/data`). Full documents preserve system prompts,
tool content and unfamiliar fields. Each changed snapshot is appended; therefore
growing conversations contain overlapping history and consume additional space.
Identical snapshots are skipped. Failed/incomplete JSON rewrites are retried.

The adapter also discovers legacy IDE `tasks/*/api_conversation_history.json` and
`tasks/*/ui_messages.json` under the Cline extension's globalStorage directory in
Windows Code, Code Insiders, VSCodium and Cursor. Those paths have synthetic fixture
coverage, not a live IDE extension acceptance test. A custom root points directly
to the directory containing `tasks` or `sessions`.

Capture is polling, not interception. Versions deleted or overwritten between
polls cannot be reconstructed. Linked images/files are not copied. UI and API
representations are retained separately; cross-browser equivalence is not guessed.
Record identity plus exact content deduplicates replay into the active ledger.
The core package does not depend on or bundle either application.

Verification: actual installed OpenCode and Cline both completed a synthetic
conversation using a local streaming provider, and their generated SQLite rows /
JSON files were captured. Unit tests cover updates, incomplete rewrites, restart,
long content, replay dedupe and read-only SQLite access. Packaged EXE tests use
synthetic sources. No real account login was used.

Sources:
- https://opencode.ai/docs/cli/
- https://docs.cline.bot/cli/cli-reference
- https://docs.cline.bot/enterprise-solutions/monitoring/prompt-storage

Current installed formats take precedence over older documentation. In particular,
Cline CLI 3.x uses `sessions/*.messages.json`, not the older task-history layout.
