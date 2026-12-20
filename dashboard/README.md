# Usage dashboard

The collector reads a local plan meter and numeric transcript usage. The server
merges complete snapshots and serves a page on loopback. The one-shot readout
prints Cinnamon JSON, Waybar JSON or terminal text. Runtime requires Python 3.11+
with its standard library; tests require pytest.

Every cost is **API-price equivalent**, a proxy for plan drain, not a bill. The
price table comes from the design contract dated November 2026. It has not been
independently checked against the pricing site in this network-restricted build;
`PRICES_VERSION` identifies the supplied table, not a new verification date.

## Preview and install

Run these from the repository root. Previews change nothing, read no tokens and
make no systemd, gsettings or Tailscale calls:

```bash
bash dashboard/install.sh server --host example.invalid --dry-run
bash dashboard/install.sh collector --server https://example.invalid:8790 --host example.invalid --dry-run
bash dashboard/install.sh cinnamon --dry-run
```

After reviewing the preview, an owner can install the server:

```bash
sudo bash dashboard/install.sh server --host example.invalid
```

Repeat `--host` for each collector's configured name. Names are local allowlist
identifiers, not addresses. Replace all example values privately. The installer
copies runtime files to `/opt/usage-dashboard`, creates a root-only config if
absent, prints a generated shared ingest token **once**, starts the hardened
service and enables Tailscale Serve on the configured HTTPS port. Save the token
in a secret manager; the server retains only its SHA256 hash. Existing config is
preserved on reinstall. To rotate a lost token, deliberately replace the server's
hash and each collector token, then restart the server.

Tailscale must already be installed, authenticated and able to serve HTTPS. Use
the certificate-bearing DNS URL printed by the installer, including its port.
Never use a numeric tailnet address, Funnel, a public tunnel or a LAN bind.
`GET /healthz` returns `{"ok": true}`. Tailnet ACLs determine who can read the page
and summaries. The task board uses separate bearer credentials.

On each collector desktop, supply the shared token on stdin (for example, pipe it
from your secret manager), then run:

```bash
bash dashboard/install.sh collector --server https://example.invalid:8790 --host example.invalid
```

The installer reads one line from stdin without echoing it, writes the token as
0600, installs runtime files under `~/.local/share/usage-dashboard`, previews one
collection and reports its payload size and model list, then enables the user
timer. The timer runs every two minutes while the user manager is active. Enable
user lingering separately if collection while logged out is desired. The first
run may scan a week's transcripts; the service allows 15 minutes and uses idle
I/O scheduling. Subsequent runs read appended complete lines only.

Cinnamon install symlinks the separately built applet and adds a five-part panel
entry with a fresh applet id. It requires the front-end files to have been merged.
Waybar configuration is manual using the separate builder's snippets; the installer
does not edit Waybar. The readout executable is available at
`~/.local/share/usage-dashboard/readout.py`; invoke it with `python3` if needed.

## Configuration

Collector: `~/.config/usage-dashboard/collector.json`:

```json
{
  "server_url": "https://example.invalid:8790",
  "host": "example.invalid",
  "projects_dir": "REPLACE_WITH_ABSOLUTE_PROJECTS_DIRECTORY",
  "meter_file": "REPLACE_WITH_ABSOLUTE_METER_FILE",
  "token_file": "REPLACE_WITH_ABSOLUTE_TOKEN_FILE",
  "hide_projects": ["private", "client"]
}
```

Only `server_url` and `host` are required. Omit optional paths to use
`~/.claude/projects`, `~/.claude/.state/plan-usage.json` and
`~/.config/usage-dashboard/token`. Config path strings are literal paths, so use
absolute paths rather than a tilde. `hide_projects` contains Python regular
expressions matched against project basenames; matching names become `(hidden)`.
The collector refuses token files accessible by group or others. State defaults
to `~/.local/state/usage-dashboard`; `--state-dir` overrides it. The process uses
an exclusive lock; an overlapping timer run exits successfully without work.

Server: `/etc/usage-dashboard/config.json`, 0600 root:root:

```json
{
  "port": 8790,
  "thresholds": [70, 90, 93],
  "stale_minutes": 30,
  "hosts": ["example.invalid"],
  "token_sha256": "REPLACE_WITH_SHA256_HEX_DIGEST"
}
```

The installer generates a valid hash. Systemd passes the config through
`LoadCredential`; a dynamic service user cannot read the source config directly.
SQLite lives in the systemd `StateDirectory`. For controlled local runs, use
`server.py --config PATH --state-dir PATH`; binding remains loopback-only. The
server exposes only `/`, `/static/index.html`, `/static/app.js`,
`/static/style.css`, `/api/summary`, `/api/ingest` and `/healthz`.

The readout uses the collector config, a three-second HTTP timeout and a local
meter fallback. Optional collector config `thresholds` and `stale_minutes` can
match custom server display settings for offline use (defaults are 70/90/93 and
30 minutes). Zones and staleness are independent: `?` means stale, `*` means
server unavailable. An expired reading says `WK reset`; no reading says `WK --`.
The projected landing is hidden until the meter reading is at least 24 hours
into its week. Percentages always describe the shared account, not one machine.

## Other accounts

The same page can show Gemini and Codex subscriptions, read by running each
vendor's own command-line tool, plus an activity card for a service that has no
usage meter. Nothing here changes the Claude numbers, and a mistake in this part
of the config does not stop them: it shows one "Accounts config error" card
instead. Add the accounts by hand to the collector config after installing:

```json
{
  "accounts_interval_s": 600,
  "accounts": [
    {"id": "gemini-a", "label": "Gemini A", "kind": "gemini", "command": "/usr/bin/agy"},
    {"id": "gemini-b", "label": "Gemini B", "kind": "gemini", "command": "agy", "ssh_host": "laptop"},
    {"id": "codex-a", "label": "Codex A", "kind": "codex", "command": "/opt/node/bin/codex", "home": "~/.codex"},
    {"id": "grok", "label": "Grok", "kind": "activity", "log": "~/.local/state/runner/log.jsonl",
     "provider": "grok", "cooldown_file": "~/.local/state/runner/cooldown-grok"}
  ]
}
```

`command` should point at the real launcher, not a wrapper whose interpreter
lives somewhere else, because the collector only adds the launcher's own folder,
and the folder its real path resolves to, to the program's search path. Paths are expanded from `~` except where a command
is sent to another machine. After every edit, check it:

```bash
python3 dashboard/collector.py --dry-run
```

A valid config prints the snapshot and exits 0. An invalid one prints the reason
and exits 1, and the Claude data is still collected either way. `--dry-run`
reads every account each time it is run, so it shows what the programs answer
now. On the timer each Gemini and Codex account is read at most once per
`accounts_interval_s` seconds (default 600, from 120 to 86400), including
accounts whose last read failed; an activity account's log is read on every run.
To point an existing card at a different account, give it a new `id`: under the
old one, the previous account's last numbers show until the next read. A Codex account is read through `codex app-server --stdio`, a Gemini
account through its `/quota` command; neither uses any model allowance.

An activity account reads a JSON Lines run log. Each line has `ts` (local time
with a numeric offset, such as `2026-12-14T16:37:20-0700`), `provider` and `ok`;
other keys are ignored. The optional cooling-off file holds `{"until": N}` with
`N` in epoch seconds, and is simply absent when the service is not cooling off.

On the page each card shows the percent used and the reset time of every limit:
green below 70 % used, yellow from 70, orange from 90, and red once the account
is spent ("OUT until ..."). A card that could not be read, or whose reading is
older than 45 minutes, is greyed out and says since when. On a screen 2000 px
wide or more the panel sits beside the Claude panels; on narrower screens it
sits under the weekly panel.

When a card cannot be read it says why, in words: `cli-missing` "program not
found", `timeout` "no answer", `unreachable` "host unreachable", `signed-out`
"signed out", `bad-output` "unexpected answer", `failed` "could not read",
`log-missing` "run log not found", `config` "accounts config is invalid; run the
collector with --dry-run".

Upgrade the server before the collectors. A server accepts both the previous
snapshot format and this one, so an old collector keeps reporting; a new
collector sending to an old server is rejected.

## Task board and optional actions

Upgrade the server first with `sudo bash dashboard/install.sh server`. It keeps
the existing config and accepts earlier scanner payloads. A plain reinstall
preserves the current action settings. It never creates action credentials.

Configure a separate read key for the board. Store its SHA256 digest as
`read_key_sha256` in `/etc/usage-dashboard/config.json` and restart the service.
Keep the raw key in a password manager. The existing `token_sha256` authenticates
ingest. Hash the credential itself, excluding any trailing newline.

On the collector that owns the ledger, set up
`~/.config/usage-dashboard/waiting.json` with the same URL and host name as
the collector. A minimal example follows.

```json
{
  "server": "https://example.com:8790",
  "host": "example",
  "ledger": {"command": "~/bin/ledger"}
}
```

Check the scanner with `python3 dashboard/waiting.py --dry-run`. This prints
the board locally and skips all action requests. With `send_text` set to
`false`, or for private items, the scanner omits titles, next steps, details
and claim notes. Detail text is limited to 4,000 characters and 12 KiB.
The scanner retries older ledgers without the detail flag on exit 2.

### Enable one worker

Run this on just the selected collector, supplying the existing ingest token
on stdin. Adjust the redirection if you use a custom token file.

```bash
bash dashboard/install.sh collector --server https://example.com:8790 --host example --enable-actions < ~/.config/usage-dashboard/token
systemctl --user enable --now usage-waiting.timer
```

The installer creates or reuses `action-key` and `worker-token` under
`~/.config/usage-dashboard/` with mode 0600. It prints their hashes and adds
`worker_token_file` to the scanner config. Enter the action key in the
browser alongside the read key. Keep the worker token on this collector.
The installer also enables and starts the user service
`usage-waiting-actions.service`. It rereads `waiting.json` every 30 seconds.
The scanner still pulls before each live scan. Both workers use the same
nonblocking `actions.lock` in the scanner state directory. A busy worker
never delays a scan. Removing `worker_token_file` stops polling.

To return to scanner-only polling, run
`systemctl --user disable --now usage-waiting-actions.service`.
A plain collector install leaves this service alone. Collector uninstall
disables and removes it.

On the server, use the two printed hashes in the corresponding shell variables.

```bash
sudo bash dashboard/install.sh server --enable-actions \
  --action-key-sha256 "$action_key_sha256" --worker-token-sha256 "$worker_token_sha256" \
  --public-origin https://example.com:8790 --action-host example
```

This writes `action_key_sha256`, `worker_token_sha256`, `public_origin` and
`action_host` and restarts the service. All four credential hashes must be
distinct lowercase SHA256 hex digests. The origin must exactly match the
browser's HTTPS origin, including any nondefault port, with no path or
trailing slash. The host must be in `hosts`. Remove `action_key_sha256` and
restart to disable actions. Disabled action routes return 503.

| Route | Bearer credential | Purpose |
| --- | --- | --- |
| `POST /api/waiting/ingest` | Ingest token | Replace one host's scan, up to 1 MiB |
| `GET /api/waiting` | Read key | Read groups including `old`, `can_act` and recent action states without notes |
| `POST /api/waiting/action` | Action key | Queue a same-origin request for a ledger item reported by the configured host |
| `GET /api/waiting/actions` | Worker token | Pull the oldest ten queued actions |
| `POST /api/waiting/actions/ack` | Worker token | Report applied or failed results |

Send JSON with a canonical UUID `id`, full `item_id`, `action` and optional
one-line `note` of up to 280 characters. Allowed actions are `yes`, `no`,
`done`, `later`, `keep`, `file`, `reply` and `restore`. A reply requires text. The limit
is 2 KiB per request and 30 new requests per ten minutes. Retry with the same
ID and identical body. A changed body returns 409. Acknowledgment or expiry
after 24 hours clears the note. The board shows the latest action per item
for 24 hours and keeps expiry notices visible for 24 hours after expiry.
IDs are retained for 90 days.

Only `restore` takes a required `undo_id`, the UUID of a change applied
within 24 hours. File and Later qualify on any item. Done and No qualify
only on commitments. The ledger checks for intervening changes and claims.
The board returns up to 50 applied changes in `history` without notes.
The 12 KiB history limit counts against the 64 KiB action budget.
`history_more` counts omitted changes.

Workers send `X-Worker-Version: 2` on pulls and acknowledgments. Only these
workers receive restores. The service also sends `X-Worker-Mode: fast`.
The board reports `fast_apply` for 90 seconds after a fast pull and
`can_restore` for ten minutes after a version 2 pull. Both reset on restart.

## Daily task board nudge

`waiting_nudge.py` reads `GET /api/waiting` with the board's read key and pipes
a short plain-text message (at most 600 characters) to a program you choose,
which delivers it to your phone. It sends only when something is new in Do
next or a ledger ask has newly gone overdue, plus one summary a week; a quiet
day sends nothing. It never writes to the board, the ledger or any repo.

The collector install copies it and installs `usage-waiting-nudge.service` and
`usage-waiting-nudge.timer` (daily at 09:00, catching up at the next start if
the machine was off), but **does not enable them**. The nudge stays off until
the owner turns it on with `systemctl --user enable --now usage-waiting-nudge.timer`.

Config, `~/.config/usage-dashboard/nudge.json` (0600, owned by you):

```json
{
  "server": "https://example.invalid:8790",
  "read_key_file": "/path/to/read-key",
  "notify_command": "/path/to/notify-phone",
  "detail": "counts",
  "weekly_day": "sun"
}
```

- `server`: the board's origin only (no path, no credentials); HTTPS, or HTTP
  to loopback.
- `read_key_file`: absolute path to a 0600 file holding the 64-character
  lowercase hex read key. The key is never taken from arguments or the
  environment and never printed.
- `notify_command`: absolute path to an executable that reads the message on
  stdin. It runs without a shell, with only `PATH`, `HOME` and `LANG` set, its
  output discarded, and is killed after 20 seconds. It, and every folder above
  it, must be owned by you or root and not writable by group or others, with no
  symlinks on the way.
- `detail`: `counts` (default) sends counts and reasons only; `names` adds the
  repo or project and the board URL; `titles` also adds item titles. The
  message passes through your phone channel's service, so the default carries
  no names.
- `weekly_day`: `mon` to `sun` (default `sun`), the day of the weekly summary.

Unknown keys, wrong types, files open to group or others, or a malformed state
file stop the run with exit 2 before any request. State lives in
`~/.local/state/usage-dashboard/nudge.json`; a rejected key or an unreachable
board sends at most one error line a day. Preview the message without sending
it or writing state:

```bash
python3 ~/.local/share/usage-dashboard/waiting_nudge.py --dry-run
```

It exits 0 when it would send and 3 when it would stay quiet. Uninstalling the
collector removes the units and keeps the nudge config and state.

## Meter-file contract

The status-line writer supplies an object with `ts` (epoch seconds), `seven_day`
(`used_percentage`, `resets_at`, both numeric), and `five_hour` (the same shape or
`null`). Percentages must be between zero and 100. A reset time defines a fixed
seven-day window. A meter expires when its reset passes; collectors still advance
the transcript accounting window by whole weeks while waiting for a fresh meter.
Reset boundaries within one hour are treated as the same week.

Only interactive status-line rendering refreshes this file. Headless sessions and
helpers do not, so readings can be hours old. Missing or malformed files produce
no reading. Never fetch usage using OAuth credentials for this dashboard.

A minimal Python fragment inside a status-line program that already receives the
status-line input object as `data` is:

```python
import json
import os
from pathlib import Path
import tempfile
import time

limits = data.get('rate_limits', {})
reading = {'ts': time.time(), 'seven_day': limits.get('seven_day'),
           'five_hour': limits.get('five_hour')}
folder = Path.home() / '.claude' / '.state'
folder.mkdir(parents=True, exist_ok=True)
fd, temporary = tempfile.mkstemp(dir=folder, prefix='.plan-usage-')
try:
    with os.fdopen(fd, 'w') as stream:
        json.dump(reading, stream)
    os.replace(temporary, folder / 'plan-usage.json')
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
```

Normalize upstream reset strings to epoch seconds if your status-line input uses
strings. Write through a temporary file and rename atomically, never overwrite the
meter in place. The fragment deliberately emits no status-line output of its own.

## Tests and troubleshooting

```bash
python3 -m pytest dashboard/tests -q
python3 dashboard/collector.py --help
python3 dashboard/server.py --help
python3 dashboard/readout.py --help
bash dashboard/install.sh --help
```

Run the browser check from the repo root with `npm i --no-save playwright-core` then `node dashboard/tests/browser_waiting_check.mjs`.
With an existing install, use `NODE_PATH=/path/to/node_modules python3 -m pytest dashboard/tests/test_waiting_page.py -q -s`.
Set `CHROME_PATH` if Chrome is outside `/usr/bin/google-chrome`.

Tests use synthetic fixture trees and OS-assigned loopback ports. The front-end
security scan skips missing front-end files until the separate branch is merged.
The hygiene scan includes tracked and pending dashboard source files.

`collector.py --dry-run --config PATH --state-dir PATH` copies existing SQLite
state into temporary storage, prints the snapshot and makes no HTTP request.
Normal collection exits 0 after network failures or server errors (the next run
sends a fresh complete snapshot), 2 after a 4xx ingest rejection, and 1 after a
local error. Inspect the user service journal for rejected schemas or permissions.
An existing token is never printed by the collector.

Snapshots and summaries follow section 5.9 of
[the design contract](../docs/design/usage-dashboard.md). Observation timestamps
must be within nine days in the past and five minutes in the future. Reset times
and window ends are a necessary exception: they can be up to a week plus one hour
in the future. Unknown fields, negative or oversized counts and non-finite values
are rejected. No transcript content or full project path is sent.

## Rollback

Before starting an older server on the database, delete queued and finished
Put back rows with `DELETE FROM actions WHERE action='restore'`. Older servers
hand these rows to workers without the undo ID, which can stall the queue.

Preview first, then repeat without `--dry-run`:

```bash
sudo bash dashboard/install.sh server uninstall --dry-run
bash dashboard/install.sh collector uninstall --dry-run
bash dashboard/install.sh cinnamon uninstall --dry-run
```

Server uninstall disables only the configured Tailscale Serve port, stops the
service, and removes the installed runtime and unit. Collector uninstall disables
the timer, stops collection and removes its runtime and units. Cinnamon uninstall
removes only this applet's panel entries and managed symlink. Config, token and
SQLite state are deliberately retained for recovery; remove them separately only
when you intend to discard them. No other service or bar configuration is changed.

## Known limits and verification still required

The weekly projection is linear and can overestimate after a busy early day.
Copied message ids count once under the first observed session. All collectors
must use the same account; mixed accounts are not detected. Project basenames
remain visible to the tailnet unless hidden. Only recent snapshot sessions appear
in the last-hour list; a host disappears from that list after ten minutes offline.

Live transcript timing, comparison with the independent checker, real systemd and
Tailscale installation, desktop integration, and the front-end visual checks are
not verified by the synthetic suite. Verify these with the owner's authorization
after merging the front-end. The price-table source also needs an independent
check when external network access is permitted.
