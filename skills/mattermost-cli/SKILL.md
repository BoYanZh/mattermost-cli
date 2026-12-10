---
name: mattermost-cli
description: 本地 Mattermost CLI：登录、频道、历史同步、离线搜索、导出与显式确认发送。
---

# Mattermost Local CLI

Executable: `mm` (alias `mattermost-cli`). Python package: `mattermost-local-cli`.
Do not install PyPI `mattermost-cli` expecting this implementation: that is a different project.

## Before using

```powershell
mm status --yaml
mm cache-info --yaml
```

If unauthenticated, ask the user to run `mm auth --url SERVER_URL --save` in their terminal
(hidden PAT prompt), or `mm auth --url SERVER_URL --password --save`.
Do not request tokens/passwords in chat, inspect browser/Desktop cookies, or print environment credentials.
Automation can inject both `MATTERMOST_URL` and `MATTERMOST_TOKEN` from a secret manager.
Windows saved tokens use DPAPI; other platforms use OS keyring.

## Commands

```powershell
mm teams --yaml
mm channels --team TEAM --yaml
mm history TEAM/CHANNEL -n 100 --yaml
mm sync TEAM/CHANNEL --yaml
mm refresh --yaml
mm search "keyword" -c TEAM/CHANNEL -n 20 --yaml
mm recent --hours 24 -n 20 --yaml
mm today -n 20 --yaml
mm stats --yaml
mm thread POST_ID -n 20 --yaml
mm remote-search "in:channel keyword" --team TEAM -n 20 --yaml
mm export TEAM/CHANNEL -f json -o NEW_FILE.json
```

- Prefer YAML and small `-n`; exports prevent dumping long histories into context.
- `history` fetches and caches; `search/recent/today/stats/export` are offline.
- Offline queries read the **last active account cache**, not necessarily env credentials; check `cache-info`.
- `refresh` syncs only cached joined ordinary channels. `--all` opts into uncached channels;
  `--include-dms` explicitly includes direct/group messages. Do not bulk-fetch all chats unnecessarily.
- Incremental sync includes edits. On `sync_overflow`, `mm sync CHANNEL --full` reconciles the entire
  visible history. Full sync may be large. Deletion reconciliation needs `--full` unless server returns tombstones.
- Use `team/channel` or exact ID to resolve ambiguity; DMs use IDs.
- Sending requires user authorization first, then `mm send CHANNEL "message" --yes`.
  Reply with `--reply-to ROOT_POST_ID`. Never use sending as a connectivity test.
- Local deletion: `mm purge CHANNEL --yes`, only after user approval. It does not delete server messages.
- No attachment download, WebSocket listener, browser login, or Desktop session import in v0.1.

## Output contract

Success: `{ok: true, schema_version: "1", data: ...}`.
Failure: `{ok: false, schema_version: "1", error: {code: ..., message: ...}}`.
`--json` is available. Non-TTY stdout defaults to YAML. Runtime errors exit 1, CLI usage errors exit 2.
Partial refresh failures exit 1 and carry `error.details.synced/failed`.
Exports refuse to overwrite existing files. Never upload local caches, exported chats, or credentials.
