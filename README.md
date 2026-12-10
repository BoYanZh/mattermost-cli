# Mattermost Local CLI

[简体中文](README.zh-CN.md)

A local-first Mattermost command-line client: fetch messages, sync them incrementally to SQLite, and search or export them offline. You can also check unread counts and read a channel's unread messages without marking them as read.

Requires Python 3.10 or newer. The executables are `mm` and `mattermost-cli`; neither replaces the Mattermost Desktop app. A regular Mattermost account is sufficient.

## Install

From the source checkout:

```sh
uv tool install .
mm --version
mm --help
```

To update from a newer checkout, run `uv tool install --reinstall .`. You can also use `pipx install .` or `pip install .`. If another tool already provides `mm`, use a separate virtual environment rather than overwriting it. The package name is `mattermost-local-cli`, not the unrelated `mattermost-cli` package on PyPI.

## Authenticate

If your server enables personal access tokens (PATs), create one in your Mattermost account's security settings. A PAT inherits your account's permissions; it is not inherently read-only.

```sh
mm auth --url https://chat.example.com/mm --save
mm status --yaml
```

Enter the token at the hidden prompt, not on the command line or in chat. Keep any server URL prefix, such as `/mm`. The CLI requires HTTPS except for loopback development servers and always verifies TLS for HTTPS connections.

- **Windows:** saved tokens use DPAPI under the current Windows user.
- **macOS and Linux:** saved tokens use the OS keyring. The CLI will not fall back to plaintext if a keyring is unavailable.
- Passwords are never saved. The CLI does not import Desktop sessions or read browser cookies.

For username, password, and optional MFA, use `mm auth --url https://chat.example.com/mm --password --save` in an interactive terminal. For SSO-only servers, use a PAT or existing session token if the server permits it.

For automation, inject both `MATTERMOST_URL` and `MATTERMOST_TOKEN` from a secret manager. They override saved credentials and must be set together, so a saved token is not sent to a different server. You can also use `mm auth --url URL --token-stdin --save`. Without `--save`, `auth` verifies the token but does not persist it.

## Common commands

```sh
mm teams --yaml
mm channels --team demo --yaml
mm info demo/town-square --yaml

# Fetch and cache recent messages (-n counts messages, not pages).
mm history demo/town-square -n 1000 --yaml
mm sync demo/town-square --yaml

# Refresh cached channels that you still belong to. DMs are excluded by default.
mm refresh --yaml
mm refresh --all -n 500 --yaml
mm refresh --all --include-dms --yaml

# Read the active local cache offline.
mm search "keyword" -c demo/town-square -n 20 --yaml
mm recent --hours 24 -n 20 --yaml
mm today -n 50 --yaml
mm stats --yaml
mm cache-info --yaml

# Online queries that do not cache messages or mark them as read.
mm thread POST_ID -n 100 --yaml
mm remote-search "in:town-square keyword" --team demo -n 20 --yaml

# Export cached messages without overwriting an existing file.
mm export demo/town-square -f json -o messages.json
mm export demo/town-square -f yaml -o messages.yaml
mm export demo/town-square -f csv -o messages.csv

# Sending requires explicit confirmation. Purging affects the local cache only.
mm send demo/town-square "Hello" --yes
mm send demo/town-square "Reply" --reply-to ROOT_POST_ID --yes
mm purge demo/town-square --yes
```

Aliases: `login` = `auth`, `messages` = `history`, `chats` = `channels`, `sync-all` = `refresh`.

Use `team/channel`, `--team`, or an exact channel ID to disambiguate duplicate channel names. For one-to-one DMs (`type: D`) and group DMs (`type: G`), use the channel ID from `mm channels`. For example, `mm history DM_CHANNEL_ID -n 20` reads and caches recent messages from an existing DM; it does not create a new conversation.

## Unread messages

```sh
mm unread --yaml                             # Counts only; no message bodies
mm unread --team demo --yaml                 # Limit team channels to one team
mm unread demo/town-square -n 20 --yaml       # One channel's unread messages
mm unread DM_CHANNEL_ID -n 20 --yaml          # An existing one-to-one or group DM
```

- Counts-only mode lists channels with unread messages or unread mentions. It covers the same channels as `mm channels`: channels returned for joined teams, including DMs, deduplicated by ID. `--team` limits team channels; DMs are not team-scoped.
- With a channel argument, `mm unread` starts at the oldest unread position and returns that batch newest first. The default limit is 20; the maximum is 200. `count` is the number returned. `limit_reached: true` means the batch reached the requested limit, not that every unread message was returned.
- `unread_messages` and `unread_mentions` come from Mattermost and may reflect mute or mention-only settings. The channel window is not a separate unread feed for collapsed threads or a mentions-only list. If the CLI cannot establish the channel's read position, it reports an error rather than substituting recent history.
- Neither mode marks messages as read or writes them to the local cache. Other clients can change unread state during a query, so counts and messages are not an atomic snapshot.

## Sync and cache behavior

- The initial `history` or `sync` fetches at most the requested number of recent posts. It is not a full backup. Incremental sync fetches posts changed after the checkpoint, including edits, and upserts by post ID. An ad hoc `history` fetch does not jump an existing sync checkpoint.
- Mattermost's `since` endpoint cannot be paginated and returns at most 1,000 posts. At that limit, the CLI exits with an error and leaves the checkpoint unchanged. Run `mm sync demo/town-square --full` to recover.
- `sync --full` paginates through all visible history and replaces that channel's cache in a transaction. It can reconcile deletions, but it is not a point-in-time server snapshot. Regular accounts may not receive deletion records during incremental sync.
- Leaving a channel or losing access does not erase downloaded data. `refresh` reports cached channels you no longer belong to. Run `mm purge CHANNEL_ID --yes` to remove those local copies.
- Caches are separated by server URL and user ID. Offline commands use the last cache selected by `auth` or a history/sync operation; `mm cache-info` identifies it. `status` and `whoami` do not change it.
- `platformdirs` selects the data directory (usually `%LOCALAPPDATA%\mattermost-cli` on Windows). Set `MM_HOME` to override it. Chat databases and exports contain plaintext and should not be committed or shared publicly. Unix files use mode `0600`; Windows inherits directory ACLs. DPAPI protects tokens, not message data.
- Local search matches literal substrings, including Unicode. `%` and `_` are not wildcards. SQLite's default case folding is ASCII-only. `today` starts at midnight in the local time zone.
- Attachment downloads, real-time WebSocket listening, scheduling, and full backup guarantees are out of scope.

## Structured output

Use `--yaml` or `--json` on individual commands. Non-interactive output defaults to YAML. Set `OUTPUT=yaml|json|human|auto` to choose a default; human mode currently also prints YAML.

```yaml
ok: true
schema_version: '1'
data: []
```

Runtime failures exit with code 1 and replace `data` with `error: {code: ..., message: ...}`. Partial `refresh` failures also exit 1 and report both successful and failed channels in `error.details`. Usage errors exit 2 with Click's usage message. Post fields follow the Mattermost API, and timestamps are Unix milliseconds. Local query results also include a `channel` reference.

## Security

- Tokens are not accepted as command-line arguments. Errors do not print authorization headers or server response bodies.
- The CLI rejects remote HTTP, URLs with embedded credentials, and redirects. GETs retry selected transient statuses; writes are never automatically retried.
- Queries do not mark messages as read, join channels, or create DMs. `send` does not make a network request without `--yes`.
- Exports never overwrite existing files. CSV exports escape leading spreadsheet formula characters.
- Source and tests contain no real Mattermost server addresses, account data, credentials, or chat logs. Automated tests use synthetic fixtures only.

## Develop and test

```sh
uv sync --locked --group dev
uv run pytest -q
uv run ruff check .
uv build

# After installing mm, exercise the actual executable against a loopback server.
python scripts/smoke.py --executable mm
```

CI runs on Linux and Windows with Python 3.10 and 3.13. The smoke test uses a synthetic server and temporary data directory, not a real Mattermost account. To verify your own login and unread counts, run `mm status`, `mm channels`, and `mm unread`.

## Related projects

- [Official `mmctl`](https://github.com/mattermost/mattermost/tree/master/server/cmd/mmctl) is for Mattermost administration.
- [rhnvrm/mattermost-cli](https://github.com/rhnvrm/mattermost-cli) is an alternative for online reading. The evaluated version, v0.0.4, does not provide local SQLite sync or YAML output.
- This is an independent client for the [Mattermost REST v4 API](https://docs.mattermost.com/api). See the [posts API definition](https://github.com/mattermost/mattermost/blob/master/api/v4/source/posts.yaml) for server-side behavior.

[MIT License](LICENSE).
