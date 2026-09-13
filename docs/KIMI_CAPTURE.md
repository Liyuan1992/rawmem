# Kimi Code recording

The desktop recorder discovers new Kimi Code wire records after the user starts
recording. The CLI daemon adapter is opt-in via `daemon.tailers.kimi_code.enabled`.
Its root can be configured with `daemon.tailers.kimi_code.root`; otherwise it uses
`KIMI_CODE_HOME`, then `~/.kimi-code`.

The adapter reads only `sessions/*/*/agents/*/wire.jsonl`, including subagents.
Each complete JSON line is stored verbatim as `raw_text` with event type
`agent_wire_record`. Source metadata includes session, agent, wire event type and
byte position. Tool results and unfamiliar event fields are retained without
character truncation. Repeated polling does not duplicate records; replaying the
same source position and content uses the shared capture dedupe. Identical events
at distinct positions are preserved. No cross-browser identity is inferred.

This is a wire journal capture, not a reconstruction of assistant turns. It does
not copy external blobs, images or referenced files, and it cannot recover records
the upstream application removed before capture. Project labels use the storage
bucket; the recorded cwd identifies the session directory, not an inferred working
directory. Legacy Python `kimi-cli` under `~/.kimi` is not covered by this adapter.

Compatibility baseline: official npm `@moonshot-ai/kimi-code` 0.42.0, wire protocol
1.5. Data format was inspected in the installed distribution. The smoke script
runs the actual CLI with isolated home/configuration and a synthetic local
streaming provider, then compares every emitted wire record with captured content.
It needs Node and a separately installed Kimi Code, but no real model account.

```powershell
python scripts/smoke_kimi.py <path-to-kimi-code-dist/main.mjs>
```

This verifies local recording, not Kimi account authentication or website capture.
Kimi Code is not bundled into rawmem.

Official references:
- https://moonshotai.github.io/kimi-code/en/configuration/data-locations.html
- https://moonshotai.github.io/kimi-code/en/configuration/providers.html
