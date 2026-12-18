# Usage dashboard: plan and test list

Status: v2, 2026-12-11. Outside plan review (Gemini 4 Neon) returned APPROVE WITH CHANGES; the confirmed findings are applied (see the change log at the end).

## 1. Goal

An always-visible readout and a full dashboard page that show where a shared Claude subscription stands against its weekly limit, so the people who run sessions on it never run it dry.

Done looks like:

- A small readout in each desktop's taskbar shows the weekly plan percent, colored by zone, and where it will land at the weekly reset at the current pace. Clicking it opens the full page.
- The full page is served by an always-on home server, reachable from the desktops and a phone over the tailnet only.
- The page shows: weekly percent (huge), how fast it is climbing, the projected landing at the reset, when the pace crosses the hard-stop line, the 5-hour window, this week's usage split by model, the sessions using the most right now, and when each machine last checked in.
- The look is psychedelic (animated color background, neon accents) while every number stays large and high contrast: 18 px minimum body text, WCAG AA contrast or better on every text and background pair.

## 2. Decisions already made

| # | Decision |
|---|---|
| D1 | Top of the page: weekly plan percent, climb rate, projected landing at the reset, colored by three lines: 70 (switch to cheaper models), 90 (no new helper agents), 93 (hard stop). Defaults, configurable. |
| D2 | Below: this week split by model family and exact model, and the sessions using the most right now. |
| D3 | Always-visible taskbar readout on each desktop plus the full page on click; the page also works on a phone over the tailnet. |
| D4 | The always-on home server ("server") hosts the page and stores the data. Each desktop ("collector host") runs a small collector that pushes its own numbers to the server. |
| D5 | Alerts in v1: colors on screens only. No phone pushes. |
| D6 | Runtime code is stdlib-only Python 3.11+ (matches the existing checker; nothing to install on the server). Tests use pytest. |
| D7 | This repo is public. No usage numbers, transcript data, tokens, host names, tailnet names or addresses are ever committed. Real config lives outside the repo. |
| D8 | One shared ingest token for all collector hosts (two machines owned by one person); the server keeps only its hash and an allowlist of host names. |
| D9 | The laptop gets the same readout through a Waybar snippet installed by hand once the laptop is online and its bar is confirmed. No automatic editing of its bar config. |

## 3. Architecture

Data flow, collectors to server to screens:

```mermaid
flowchart LR
  subgraph desk1[desktop A]
    M1[meter file] --> C1[collector<br/>timer, 2 min]
    T1[transcripts] --> C1
    R1[readout] --> A1[Cinnamon applet]
  end
  subgraph desk2[desktop B]
    M2[meter file] --> C2[collector]
    T2[transcripts] --> C2
    R2[readout] --> W2[Waybar module]
  end
  C1 -- POST /api/ingest --> S[(server<br/>127.0.0.1 only)]
  C2 -- POST /api/ingest --> S
  TS[tailscale serve HTTPS] --> S
  R1 -- GET /api/summary --> TS
  R2 -- GET /api/summary --> TS
  P[phone / browser] -- GET / --> TS
```

Files (all new, under `dashboard/`):

```
dashboard/
├── usage_core.py ........ pure logic: prices, line parsing, pricing, zones, projection, payload validation
├── collector.py ......... runs on each desktop: meter + new transcript bytes -> SQLite -> snapshot -> POST
├── server.py ............ runs on the server: ingest, storage, /api/summary, static page, /healthz
├── readout.py ........... one-shot: prints the readout for cinnamon | waybar | text, local fallback
├── static/ .............. index.html, app.js, style.css (no external assets)
├── cinnamon/claude-usage@ryandakine/ ... metadata.json, applet.js, stylesheet.css
├── waybar/ .............. config snippet + CSS snippet (installed by hand)
├── systemd/ ............. usage-dashboard.service (server), usage-collector.service + .timer (user)
├── install.sh ........... server | collector | cinnamon, each with --dry-run and uninstall
├── README.md ............ setup, config format, meter-file contract, rollback
└── tests/ ............... pytest, synthetic fixtures only
```

The existing `scripts/verify_models.py` stays as is. It is used once, during verification, as an independent cross-check of token totals (section 10, V3).

## 4. Data sources (verified 2026-12-11)

### 4.1 Plan meter file

`~/.claude/.state/plan-usage.json`, written by the user's own status-line script from Claude Code's status-line input (`rate_limits`). Shape:

```json
{"five_hour": null, "seven_day": {"used_percentage": 1, "resets_at": 1797620400}, "ts": 1797018498}
```

- `used_percentage` is account-wide: it comes from the subscription's server-side limit, so it already includes every machine and every person on the plan.
- `resets_at` is a fixed weekly boundary (epoch seconds); the window is `[resets_at - 7 days, resets_at)`.
- `five_hour` can be `null`.
- The file is rewritten only while an interactive Claude Code session renders its status line on that machine (headless `claude -p` runs and subagents never refresh it). A reading can be hours old. Every display of the percent carries its age.
- Once `now >= resets_at`, the reading belongs to a finished week: it is expired and is never shown as the current percent ("reset passed, waiting for a new reading").
- Two `resets_at` values within one hour of each other are the same window (windows are a week apart, so small jitter can never merge two weeks).
- The writer must replace the file atomically (temp file, then rename); the existing status-line script does.
- The README documents this contract and a minimal status-line snippet that writes the file, for other users of the fork.

### 4.2 Transcripts

`~/.claude/projects/<project-folder>/<session-id>.jsonl`, subagents under `<session-id>/subagents/**/agent-*.jsonl` (including workflow runs). Relevant fields on assistant lines:

```
type: "assistant", sessionId, timestamp (ISO, UTC), cwd, isSidechain,
message.id, message.model, requestId,
message.usage: input_tokens, output_tokens, cache_read_input_tokens,
               cache_creation_input_tokens,
               cache_creation.{ephemeral_5m_input_tokens, ephemeral_1h_input_tokens},
               speed ("standard" | "fast")
```

- The same `message.id` appears on several lines (one per content block) with the same usage. Count each message once. Dedupe key: `message.id`, else `requestId`, else the line's `uuid`; a line with none of them is skipped and counted.
- Resumed and forked sessions copy earlier messages into a new file, so the same id can appear in two files. Dedupe is global, not per file.
- `model == "<synthetic>"` lines carry no real usage; skip them.
- Volume on the main desktop: about 4,500 files, 6.4 GB in total, about 420 MB written in the last 7 days. Reading is incremental (section 5.2).
- Only numbers, model ids, session ids, timestamps and the basename of `cwd` are ever extracted. Message content is never read into the payload.

### 4.3 Prices (USD per million tokens)

Source: Anthropic list prices as published 2026-11 (re-check against the pricing page before the build; record the check date in `PRICES_VERSION`). Cache writes: 1.25x input for the 5-minute duration, 2x input for 1-hour.

| Model id (longest-prefix match) | Input | Output | Cache read |
|---|---|---|---|
| `claude-fable-5-2` | 8.00 | 40.00 | 0.20 |
| `claude-fable-5-1` | 10.00 | 50.00 | 0.25 |
| `claude-fable-5` | 10.00 | 50.00 | 1.00 (0.1x, not separately published) |
| `claude-opus-5-5` | 4.00 | 20.00 | 0.20 |
| `claude-opus-5`, `claude-opus-4-8`, `-4-7`, `-4-6` | 5.00 | 25.00 | 0.50 |
| `claude-sonnet-5-5` | 2.00 | 10.00 | 0.10 |
| `claude-sonnet-5` | 2.00 | 10.00 | 0.20 |
| `claude-sonnet-4-6` | 3.00 | 15.00 | 0.30 |
| `claude-haiku-5-5` | 0.10 | 0.50 | 0.01 |
| `claude-haiku-5-5`, prompt over 100K tokens | 0.50 | 2.50 | 0.05 |
| `claude-haiku-4-5` | 1.00 | 5.00 | 0.10 |

- Fast mode (`usage.speed == "fast"`): input and output prices double (Opus 5.5: 8 / 40; Fable 5.2: 16 / 80; Opus 5 and 4.8: 10 / 50). Cache prices scale the same way.
- Prompt size for the Haiku tier = input + cache read + cache creation tokens of that message.
- Matching is longest prefix on the exact id, so `claude-opus-5-5` never falls into `claude-opus-5`.
- Unknown id that contains a family name (fable, opus, sonnet, haiku): priced at that family's newest row and flagged `price_guessed`. Unknown family: tokens counted, cost 0, shown under "other".
- Every cost figure is labeled "API-price equivalent": a proxy for how fast each model drains the plan, not a bill. Same caveat the existing checker carries.

## 5. Components

### 5.1 `usage_core.py` (pure, no I/O)

- `PRICES`, `PRICES_VERSION`, `price_for(model, prompt_tokens, speed) -> Price`.
- `sanitize_model(s)`: lowercase; every character outside `[a-z0-9._:/<>\[\]-]` becomes `_`; cut to 64 chars; empty becomes `unknown`.
- `sanitize_project(cwd, home)`: basename of `cwd`; `~` for the home directory; `/` for the root or an empty value; control characters removed; cut to 60 chars.
- `parse_line(raw: bytes, path_is_subagent: bool) -> Message | Skip | None`: decodes UTF-8 with `errors="replace"`, never raises. `None` for anything that is not an assistant line with `message.usage` and a model other than `<synthetic>`. `Skip` when such a line has no dedupe key (4.2). Message fields: `key, ts, session_id, project, model, speed, in, out, cache_read, cw_5m, cw_1h, is_helper`.
  - `is_helper` = `path_is_subagent or bool(isSidechain)`. Helper usage is attributed to the parent session.
  - Cache writes: `cw_1h` = `cache_creation.ephemeral_1h_input_tokens`; `cw_5m` = `ephemeral_5m_input_tokens` plus the remainder `max(0, cache_creation_input_tokens - cw_5m - cw_1h)`, so a missing or empty breakdown never drops write tokens.
  - Session id: `sessionId`; fallback from the path (the parent session folder for subagent files, the file stem otherwise).
- `cost(message) -> float` (API-price equivalent).
- `zone(pct, thresholds=(70, 90, 93))` -> `ok | cheaper | no-helpers | stop`, or `unknown` for `None`. Labels: "OK", "SWITCH TO CHEAPER MODELS", "NO NEW HELPERS", "HARD STOP", "NO READING".
- `same_window(a, b)`: `abs(a - b) <= 3600`.
- `projection(pct, meter_ts, resets_at, now) -> Projection`:
  - `now >= resets_at`: `expired=True` and nothing else.
  - `window_start = resets_at - 7 d`; `h = (meter_ts - window_start) / 3600` (elapsed time at the moment of the reading, not now).
  - `h < 24`: `available=False`, `available_at = window_start + 24 h`.
  - Otherwise `pace = pct / h` per hour, `landing = min(pct * 168 / h, 999)`, `landing_zone = zone(landing)`.
  - Stop line: `pct >= stop` gives `stop_now=True`; `pace == 0` gives no `stop_at`; otherwise `stop_at = window_start + (stop / pace) hours`, dropped if it is at or after `resets_at`. If `stop_at < now` (possible only with an old reading), `stop_maybe_passed=True`.

### 5.2 `collector.py`

Runs every 2 minutes from a systemd user timer (`OnCalendar=*:0/2`, `Persistent=true`). The service is `Type=oneshot`, `Nice=10`, `IOSchedulingClass=idle`, `TimeoutStartSec=15min` (the first run reads about a week of transcripts once). One run:

1. Take an exclusive `flock` on `<state dir>/collector.lock`; if another run holds it, exit 0. SQLite `busy_timeout=5000`.
2. Read the meter file (missing or invalid JSON: meter `null`).
3. Window: from the meter's `resets_at`; else the last `resets_at` stored in state; else rolling `now - 7 d` with `guessed=true`. If that `resets_at` is already past, advance it by whole weeks until it is in the future.
4. List `*.jsonl` under the projects folder with mtime at or after `window_start - 1 d`.
5. Per file, state table `files(path PRIMARY KEY, inode, offset)`: inode changed or size below the offset means restart at 0. Open in binary mode, seek to the offset, take complete lines only (ending in `\n`) and add each line's byte length to the offset; an unfinished last line waits for the next run. A bytes pre-filter (`b'"assistant"'` and `b'"usage"'`) skips most lines before decoding.
6. Table `messages(key TEXT PRIMARY KEY NOT NULL, ts, session_id, project, model, speed, in, out, cache_read, cw_5m, cw_1h, is_helper)`. New keys insert. On conflict: `ts`, `session_id`, `project` and `model` never change; the five token columns are replaced together, and only when the incoming `(out, in + cache_read + cw_5m + cw_1h)` is strictly larger than the stored pair. A file's rows and its new offset commit in one transaction.
7. Delete rows with `ts < window_start - 1 d`.
8. Build the snapshot (5.9): usage by model for the window (top 49 by cost, the rest summed as model `other`), the top 10 sessions by cost over the last 60 minutes, and stats (`files_read`, `bytes_read`, `lines_bad`, `lines_skipped_no_key`, `run_ms`).
9. POST it. Network error or 5xx: log one line, exit 0 (the next run sends a fresh complete snapshot, so nothing is queued). 4xx: log the response body, exit 2 (a config or schema bug that systemd shows as failed). Local error: exit 1.

Config `~/.config/usage-dashboard/collector.json`: `server_url` (required; must start with `https://`, except `http://127.0.0.1` and `http://localhost`, which tests use), `host` (required; must be one of the server's allowed names), optional `projects_dir`, `meter_file`, `token_file`, and `hide_projects` (a list of regular expressions; matching project names are sent as `(hidden)`). Token file default `~/.config/usage-dashboard/token`; the collector refuses to run if it is readable by group or others.

Flags: `--dry-run` (runs against a temporary copy of the state DB, prints the payload, sends nothing, leaves the real state untouched), `--config PATH`, `--state-dir PATH`.

### 5.3 `server.py`

`ThreadingHTTPServer` on `127.0.0.1:<port>` (default 8790) with a 10 s socket timeout per request. Exposed to the tailnet only with `tailscale serve --bg --https=<port> http://127.0.0.1:<port>`, which serves a valid certificate for the server's `*.ts.net` name; collector and readout URLs use that name, never a 100.x address. Never bound to a LAN or public address.

| Method, path | Auth | Purpose |
|---|---|---|
| `POST /api/ingest` | `Authorization: Bearer <token>` | Store the host's latest snapshot; record a meter reading when its `ts` is new. |
| `GET /api/summary` | none (tailnet only) | Merged view for the page and the readouts (5.9). |
| `GET /healthz` | none | `{"ok": true}` for Uptime Kuma. |
| `GET /`, `GET /static/<name>` | none | `index.html`, `app.js`, `style.css` from `static/`, by exact-name allowlist; everything else 404. |

Config: JSON read from `$CREDENTIALS_DIRECTORY/config` (systemd `LoadCredential=config:/etc/usage-dashboard/config.json`; the file stays `0600 root:root`), or `--config PATH` for tests. Keys: `port`, `thresholds` (default `[70, 90, 93]`), `stale_minutes` (default 30), `hosts` (allowed host names), `token_sha256` (the shared token's hash). The presented token is hashed and compared with `hmac.compare_digest`. The payload's `host` must be in `hosts`.

Storage: SQLite at `$STATE_DIRECTORY/dashboard.db` (or `--state-dir`), WAL mode, one connection opened with `check_same_thread=False`, one `threading.Lock` around every read and write. Tables `snapshots(host PRIMARY KEY, received_at, payload_json)` and `meter_readings(ts, host, pct_7d, pct_5h, resets_at, PRIMARY KEY(ts, host))`. A reading is stored only when the same host's previous stored reading is at least 60 s older; readings older than 8 days are pruned; the table is capped at 20,000 rows, oldest deleted first.

Summary merge rules:

- Current window: the newest `resets_at` across snapshots and readings, compared with `same_window`. Snapshots from another window are left out of the model totals and named in `warnings`.
- Weekly percent: the reading with the newest `ts` in the current window. If `now >= resets_at`, `expired=true`, `pct=null`, `zone=unknown`.
- Stale: reading older than `stale_minutes`. A stale reading keeps its zone; staleness only adds a marker.
- Climb: `last_1h` = current pct minus the newest reading taken 45 to 90 minutes before the current reading; `last_24h` the same with a 20 to 28 hour band; both only inside the current window, else `null`.
- Series for the sparkline: the current window's readings, at most 300 points (first, last, evenly spaced between).
- By model: summed across hosts in the current window; `share` = cost / total cost.
- Sessions now: merged across hosts, only from snapshots received in the last 10 minutes (a sleeping laptop's old "last hour" drops out), top 10 by cost.
- Hosts: name, last seen, meter age, collector stats, prices version.

### 5.4 Page (`static/`)

- No external requests (no CDN, no web fonts). Response headers: `Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`.
- Text from the API goes in with `textContent` or `createElement`, never `innerHTML`, `insertAdjacentHTML` or `eval`. Dynamic sizes and colors go through CSSOM (`el.style.width = ...`) or SVG attributes, never `setAttribute("style", ...)` and never inline `style=` markup, so the CSP never needs `'unsafe-inline'`.
- Layout, top to bottom: the weekly panel (percent at roughly 20 vw on desktop and 35 vw on a phone; zone in words; "as of 3 min ago from <host>"; a stale marker; the projection line; "hits 93% Wed about 3 PM at this pace" or "won't reach 93% before the reset"; the expired state "reset passed, waiting for a new reading"), the 5-hour window as one compact line, the climb sparkline (SVG polyline with the three threshold lines, plus "+X% last hour, +Y% last 24 h"), this week by model (horizontal stacked bar plus a legend with share and API-price dollars), sessions using the most in the last hour (host, project, models, cost, helper share), machines (last check-in), warnings.
- Psychedelic layer: a slowly rotating conic-gradient background (about a 60 s cycle) and neon zone-colored borders and glows. Every number sits on a solid dark panel so contrast never depends on the moving background. `prefers-reduced-motion: reduce` stops all animation. In the stop zone the weekly panel border pulses slowly (off under reduced motion).
- Refreshes `/api/summary` every 30 s; shows "updated N s ago"; a failed fetch keeps the last data and shows "server unreachable".
- The builder loads the `dataviz` skill (if available) before writing chart code and checks every text and background pair for WCAG AA.

### 5.5 `readout.py`

One shot, 3 s network timeout. Reads `server_url` from the collector config. Zone and staleness are independent: the zone color always shows; stale and offline only add markers.

- `--format cinnamon`: JSON `{text, tooltip, zone, stale, offline, expired, url}`.
- `--format waybar`: JSON `{text, tooltip, class, percentage}`; `class` is a JSON array, for example `["zone-stop", "stale"]`.
- `--format text`: one line for a terminal.

Text: `WK 34% ▸71%` (now, then projected landing; no arrow part before 24 h). Stale adds `?`. Server unreachable: falls back to the local meter file, computes zone and expiry locally, and adds `*`. Expired: `WK reset`. No reading anywhere: `WK --`.

### 5.6 Cinnamon applet (`claude-usage@ryandakine`)

- A `TextApplet` that runs `readout.py --format cinnamon` every 60 s with `Util.spawnCommandLineAsyncIO` using `opts.argv` (no shell string), and parses the JSON. A failed run shows `WK ?` and keeps the last zone color.
- Look: St CSS has no keyframes or conic gradients, but it does have two-color linear gradients (`background-gradient-direction`, `-start`, `-end`). In zone `ok` a `GLib.timeout_add` timer (about 250 ms) rotates the two hues: the psychedelic part. Zones `cheaper`, `no-helpers`, `stop`: solid zone color. Text black and bold on every background. Stale: dashed border plus `?`; offline: `*`. The timer is removed in `on_applet_removed_from_panel`.
- Click: open `url` only if it starts with `https://`, with `Gio.AppInfo.launch_default_for_uri(url, null)`. Tooltip: the readout's tooltip text.
- Install: symlink into `~/.local/share/cinnamon/applets/`; add a five-part entry `panel1:right:<order>:claude-usage@ryandakine:<id>` to `org.cinnamon enabled-applets`, taking `<id>` from `org.cinnamon next-applet-id` and incrementing that key. Uninstall removes the entry by uuid and the symlink.

### 5.7 Waybar module (laptop)

Snippet files only: `dashboard/waybar/config-snippet.jsonc` (`custom/claude-usage`, `exec` = `readout.py --format waybar`, `return-type: json`, `interval: 60`, `on-click: xdg-open <url>`) and `style-snippet.css`. GTK3 CSS: no conic gradients or hue filters; zone `ok` animates with `@keyframes` over solid `background-color` stops; one class per zone plus `stale` and `offline`. Installed by hand once the laptop is online and its bar is confirmed.

### 5.8 `install.sh` and systemd units

- `install.sh server [--dry-run]`: copies `dashboard/` to `/opt/usage-dashboard` (root-owned, read-only to the service); creates `/etc/usage-dashboard/config.json` (`0600 root:root`) if absent, generating the shared token once, storing only its sha256 and printing the raw token once; installs and starts `usage-dashboard.service`; runs `tailscale serve --bg --https=<port> http://127.0.0.1:<port>`; prints the URL.
- `install.sh collector --server URL --host NAME [--dry-run]`: writes the config; reads the token from stdin into the 0600 token file; installs the user service and timer; runs `collector.py --dry-run` once and prints the payload size and model list; enables the timer.
- `install.sh cinnamon [--dry-run]`: the applet install in 5.6.
- `install.sh <part> uninstall`: reverses that part, including `tailscale serve --https=<port> off` for the server.
- `--dry-run` prints every action and changes nothing (no systemd, `/etc`, `/opt`, gsettings or tailscale calls).
- Server unit: `DynamicUser=yes`, `StateDirectory=usage-dashboard`, `LoadCredential=config:/etc/usage-dashboard/config.json`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `NoNewPrivileges=yes`, `CapabilityBoundingSet=`, `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `IPAddressDeny=any`, `IPAddressAllow=localhost`, `SystemCallFilter=@system-service`, `MemoryMax=128M`, `Restart=on-failure`.
- Collector units: as in 5.2.

### 5.9 Contracts (exact JSON shapes)

These two shapes are the only coupling between collector, server, page and readouts. Times are epoch seconds (UTC). Costs are API-price equivalent USD, rounded to cents. Unknown or unavailable values are `null`, never omitted. Other accounts extend both shapes; see [usage-accounts.md](usage-accounts.md).

Snapshot, the body of `POST /api/ingest`:

```json
{
  "schema": 1,
  "host": "rig",
  "prices_version": "2026-11-03",
  "sent_at": 1797018600,
  "window": {"start": 1797015600, "end": 1797620400, "guessed": false},
  "meter": {"ts": 1797018498, "pct_7d": 1.0, "resets_at": 1797620400, "pct_5h": null, "resets_5h": null},
  "by_model": [
    {"model": "claude-opus-5-5", "calls": 120, "fast_calls": 0,
     "in": 300, "out": 90000, "cache_read": 15000000, "cw_5m": 0, "cw_1h": 800000,
     "cost": 12.34, "price_guessed": false}
  ],
  "sessions_now": [
    {"id": "48bf345b-55fc-4618-922e-6ecc1810ef1d", "project": "claude-model-router",
     "models": ["claude-opus-5-5"], "cost": 1.20, "helper_cost": 0.0, "last": 1797018500}
  ],
  "stats": {"files_read": 3, "bytes_read": 120000, "lines_bad": 0, "lines_skipped_no_key": 0, "run_ms": 340}
}
```

`meter` is `null` when the meter file is missing or invalid. `sessions_now` costs count the last 60 minutes only.

Summary, the body of `GET /api/summary`:

```json
{
  "generated_at": 1797018700,
  "thresholds": [70, 90, 93],
  "weekly": {
    "pct": 1.0, "zone": "ok", "zone_label": "OK",
    "as_of": 1797018498, "age_s": 202, "stale": false, "expired": false, "source_host": "rig",
    "resets_at": 1797620400, "window_start": 1797015600,
    "projection": {"available": false, "available_at": 1797102000, "landing_pct": null, "landing_zone": null,
                   "pace_per_hour": null, "stop_at": null, "stop_now": false, "stop_maybe_passed": false},
    "climb": {"last_1h": null, "last_24h": null},
    "series": [[1797015700, 0.0], [1797018498, 1.0]]
  },
  "five_hour": {"pct": null, "resets_at": null},
  "by_model": [
    {"model": "claude-opus-5-5", "family": "opus", "cost": 12.34, "share": 1.0, "price_guessed": false,
     "tokens": {"in": 300, "out": 90000, "cache_read": 15000000, "cw_5m": 0, "cw_1h": 800000}}
  ],
  "total_cost": 12.34,
  "sessions_now": [
    {"host": "rig", "id": "48bf345b-55fc-4618-922e-6ecc1810ef1d", "project": "claude-model-router",
     "models": ["claude-opus-5-5"], "cost": 1.20, "helper_share": 0.0, "last": 1797018500}
  ],
  "hosts": [
    {"name": "rig", "last_seen": 1797018600, "age_s": 100, "meter_age_s": 202, "prices_version": "2026-11-03",
     "stats": {"files_read": 3, "bytes_read": 120000, "lines_bad": 0, "lines_skipped_no_key": 0, "run_ms": 340}}
  ],
  "warnings": []
}
```

When no host has reported yet: `weekly.pct` is `null`, `zone` is `"unknown"`, lists are empty, and the page shows "waiting for the first reading".

## 6. Security and privacy

- The only network writer is `POST /api/ingest`: shared bearer token, host name from the allowlist, 256 KB body limit (413), `Content-Type: application/json` only (415), strict schema (400): known keys only; percentages 0 to 100; timestamps within the last 9 days and at most 5 minutes in the future; token counts non-negative integers below 10^12; model ids match `^[a-z0-9._:/<>\[\]-]{1,64}$`; project names 1 to 60 printable characters; at most 50 models and 10 sessions. The collector sanitizes before sending (5.1, 5.2), so a valid collector is never rejected.
- Ingest is rate-limited by storage, not by refusal: at most one stored meter reading per host per minute, a 20,000-row cap, one snapshot row per host.
- The server listens on loopback only; the tailnet reaches it through `tailscale serve`. No Funnel, no tunnel, no LAN bind. The collector refuses a non-HTTPS server URL (loopback excepted), so the token never crosses the network in clear text.
- `/api/summary` and the page are readable by every device on the tailnet; project names can be hidden per collector with `hide_projects`.
- Collector payloads never contain message text, thinking, tool input, file contents or full paths (only the basename of the working directory). Tests enforce it with canaries (T11).
- The raw token lives only in each collector's 0600 token file and is printed once at server install; the server keeps its hash in a `0600 root:root` file handed to the service through `LoadCredential`.
- Repo hygiene is a test, not a habit: T25 scans tracked files for tailnet addresses (`100.x.y.z` and the Tailscale IPv6 prefix), `*.ts.net` host names, `/home/<user>` paths and anything shaped like a token.
- The collector never calls any Anthropic endpoint and never reads OAuth credentials or `~/.claude.json`.

## 7. Failure behavior

| Failure | What the user sees |
|---|---|
| No interactive Claude session anywhere for hours | Percent shown with its age; after 30 min a stale marker, zone color kept. |
| Weekly reset passed, no session since | "Reset passed, waiting for a new reading"; readout `WK reset`; no projection. |
| Laptop asleep | Machine row says "last check-in 3 h ago"; its sessions leave "right now" after 10 min; its tokens arrive when it wakes. |
| Server down | Readouts fall back to the local meter with `*`, zone color kept; the page shows "server unreachable" and the last data it had. |
| Collector crash mid-file | A file's rows and offset commit together, so the next run resumes cleanly; upsert makes re-reads harmless. |
| Transcript format change | Lines that fail to parse are counted (`lines_bad`, `lines_skipped_no_key`) and shown in the machine row. |
| Collector config or schema bug | Server answers 4xx; the collector exits 2 and its systemd unit shows failed. |
| Meter file missing | Readout `WK --`; page says "no plan reading yet". |
| Week rolls over | New `resets_at` starts a new window; old rows are pruned; the sparkline restarts. |

## 8. Out of scope (v1)

Changes to the model-router skill (`skills/model-router/`) or to `scripts/verify_models.py`: v1 improves the fork by adding the live dashboard. Phone push alerts. Estimating other people's share of the plan. History beyond the current window plus one day. A dedicated hardware display. Per-project budgets. Any public exposure. Polling Anthropic for usage with account credentials. Automatic editing of the laptop's Waybar config. Collectors on the MacBook server or the Pi (they run no Claude sessions).

## 9. Known limits

- The percent only moves when some collector host has an interactive Claude Code session open; usage by others between those times shows up late (age always shown). Headless runs never refresh it.
- All collector hosts must be logged into the same Claude account; a host on another account would make the weekly number jump between accounts. Not detected in v1.
- API-price cost is a proxy for plan drain; the plan's real weighting is not published.
- The projection is linear on the week's average pace; a heavy day early in the week reads high until the average settles.
- A message copied into a resumed or forked session counts once, under whichever file the collector read first.
- Project names are visible to every device on the tailnet unless hidden with `hide_projects`.

## 10. Test list

Each test states the intent it protects. Synthetic fixtures only, built under pytest's `tmp_path`.

| # | Test | Intent |
|---|---|---|
| T1 | Two lines with the same `message.id` count once. | Claude Code writes one line per content block; double counting inflates every number. |
| T2 | An early duplicate with no cache breakdown (all writes counted as 5-minute) and a later one with `cw_1h=1000`: the stored row has 1000 write tokens in total, all 1-hour, not 2000. | Column-wise merging double counts. |
| T3 | The same key in a second file (resumed session) counts once and keeps the first file's `session_id` and `ts`. | Resume and fork copy history. |
| T4 | Incremental read: an unfinished last line is skipped, then read once completed; a truncated or replaced file restarts at 0; a new file is picked up; a second run over unchanged files reports `bytes_read == 0`. | Live files are being written while we read. |
| T5 | Messages before the window start are excluded; a new `resets_at` prunes old rows and resets totals; a past `resets_at` advances by whole weeks. | Weekly numbers must match the plan's week. |
| T6 | Pricing: Opus 5.5 vs Opus 5 by exact id; 1-hour writes at 2x and 5-minute at 1.25x; Haiku over-100K tier; fast mode doubles; an unknown id with a family name is flagged `price_guessed`; an unknown family costs 0 under its own sanitized id. | Wrong prices skew the model split. |
| T7 | Zones at 69.9, 70, 89.9, 90, 92.9, 93, 100, and `None`, with their labels. | These are the exact lines the plan's users act on. |
| T8 | Projection: none before 24 h of the reading; elapsed time measured to `meter_ts`, not now (an old reading must not deflate the pace); linear landing; `stop_at` only before the reset; `stop_now` at or over the line; none at zero pace; `stop_maybe_passed` when an old reading's `stop_at` is already behind now. | A wrong projection would cry wolf or hide danger. |
| T9 | Meter merge: the newest `ts` wins across hosts; age and stale flag; a stale reading keeps its zone; `five_hour: null`; missing meter. | Two machines report the same account-wide number at different times. |
| T10 | Ingest: missing token 401; wrong token 401; host not in the allowlist 403; oversized 413; non-JSON content type 415; one 400 case per schema rule in section 6; valid 200. | The only network write path. |
| T11 | Canaries: distinct unique strings in assistant text, thinking, tool input, a user message, and a parent folder of `cwd`, all inside the highest-cost session; none appears in the collector payload or in `/api/summary`. | Transcripts hold private content. |
| T12 | Summary with no hosts, one host, a stale host, and two hosts in different windows. | The page must never break on partial data. |
| T13 | Readout: server up gives text, zone and class; stale keeps the zone class and adds `stale`; server down falls back to the local meter with `*` and keeps the zone; expired gives `WK reset`; no meter gives `WK --`; waybar `class` is a JSON array. | The taskbar is the always-visible signal. |
| T14 | End to end: server on an OS-assigned port with temp state and config; collector with `HOME` and every path pointed at a fixture tree; `/api/summary` shows the expected per-model totals, zone and sessions; append lines and run again: totals grow by exactly the new messages. | Proves the whole chain, not the parts. |
| T15 | Static serving over a raw socket (no client-side path normalization): `/static/../server.py`, `/static/%2e%2e/server.py`, `/static/.%2e/server.py` and an unlisted file all 404; security headers present on `/`. | No file disclosure from the server. |
| T16 | Token file modes 0640, 0604 and 0644 are refused; 0600 is accepted. | Token hygiene. |
| T17 | Expired meter (`now >= resets_at`): projection, summary and readout all show the expired state; no negative hours anywhere. | Every Friday after the reset until a session runs. |
| T18 | Climb: `null` with too little history; uses only readings inside the 45-90 min and 20-28 h bands; ignores readings from the previous window; sparkline downsampled to 300 points keeping first and last. | A 5-minute change must never be reported as the last 24 h. |
| T19 | `resets_at` values 2 s apart from two hosts merge into one window with no warning; values a week apart do not. | Jitter must not split a week. |
| T20 | Sessions now: a host's snapshot older than 10 minutes contributes no rows. | A sleeping laptop must not show stale "right now" sessions. |
| T21 | Parse edge cases: no `message.id` falls back to `requestId` then `uuid`, none at all is skipped and counted; `<synthetic>` ignored; invalid UTF-8 bytes do not crash; `cache_creation: {}` with a non-zero total counts the total as 5-minute; odd model and project characters are sanitized; more than 49 models fold into `other`; `isSidechain` marks a helper. | Real transcripts are messy. |
| T22 | `collector.py --dry-run` leaves the state DB byte-for-byte unchanged and sends nothing. | Safe to run by hand next to the timer. |
| T23 | Concurrent ingests and summaries from several threads: no exception, final state consistent. | `ThreadingHTTPServer` plus SQLite. |
| T24 | Static scan of `static/app.js` and the applet: no `innerHTML`, `insertAdjacentHTML`, `eval`, `setAttribute("style"`, or shell-string spawns. | The CSP and the applet must stay safe as the code changes. |
| T25 | Repo hygiene scan of tracked files under `dashboard/` (section 6 patterns). | Public repo. |
| T26 | Meter readings: a second reading from the same host within 60 s is not stored; the 20,000-row cap holds. | A runaway collector cannot fill the disk. |
| T27 | Collector refuses an `http://` server URL other than loopback; exit codes 0 on network error, 2 on 4xx. | Token never in clear text; config bugs visible. |

Verification beyond tests:

- V1 Run the collector with `--dry-run` against the real transcripts on the main desktop; check run time (first run under 2 minutes, incremental under 5 s) and that the payload holds no strings other than model ids, session ids, project basenames and host names.
- V2 Serve the page locally with realistic data and screenshot it at 390 px and desktop widths, in every zone, stale, expired and empty; check text sizes and contrast against section 1.
- V3 Cross-check per-family token totals against `scripts/verify_models.py --since <window start date>`; explain any gap (the checker filters by each file's first timestamp, the collector by each message's).
- V4 After install: the readout on the desktop matches `/api/summary`; stop the server and the readout shows the `*` fallback; start it again.

## 11. Build order

| Task | Scope | Gate |
|---|---|---|
| 1 | Repo housekeeping: `.gitignore` entries (`dashboard/local/`, `*.token`, `*.db`), a short note at the top of `CLAUDE.md` saying dashboard work lives in `dashboard/` and the benchmark instructions there do not apply to it, `dashboard/README.md` skeleton. | none |
| 2 | `usage_core.py` + T6, T7, T8, T17 (projection part), T19 (`same_window`), T21 (parse part). | tests green |
| 3 | `collector.py` + T1-T5, T11 (payload part), T16, T21, T22, T27. | tests green, V1 |
| 4 | `server.py` + T9, T10, T12, T14, T15, T17-T20, T23, T26, T11 (summary part). | tests green |
| 5 | Page (separate builder, separate branch, merged after task 4). | V2 |
| 6 | `readout.py` + T13; Cinnamon applet and Waybar snippet (page builder). | tests green, `node --check` on the applet |
| 7 | `install.sh`, units, README + T24, T25. | `--dry-run` output reviewed |
| 8 | Code review 1 (outside model; must run the tests and the entry points), fixes, review 2 (verification only). | bounded review policy |
| 9 | Live install on the server and the main desktop, then the laptop when it is online. Needs the owner's go. | V3, V4 |

Rollback: `install.sh <part> uninstall` on each host. Nothing else on any host changes.

## Change log

- v3 (2026-12-14): other accounts (Gemini, Codex, activity) join the same page and the same `/api/summary`. The snapshot schema becomes 2, which the server accepts alongside 1. Details, decisions and tests are in [usage-accounts.md](usage-accounts.md).
- v2 (2026-12-11): applied the confirmed findings of the outside plan review (Gemini 4 Neon, verdict APPROVE WITH CHANGES). Correctness: expired meter after the weekly reset; projection elapsed time measured to the reading, not now; `resets_at` jitter tolerance; upsert keeps identity columns and replaces token columns together; dedupe key fallback and `NOT NULL`; bounded climb bands inside the current window; stale "right now" sessions from sleeping hosts dropped; collector-side sanitizing so a valid host is never rejected; one SQLite connection behind one lock plus a socket timeout; binary-mode reading; cache-write remainder rule; exit codes, `flock` and a side-effect-free `--dry-run`; zone kept when stale or offline; `isSidechain` counts as a helper. Security: applet opens URLs without a shell and only `https://`; config through `LoadCredential`; storage-side ingest limits; HTTPS required for the collector; `hide_projects`; CSSOM rule for the CSP; automated repo-hygiene test. Facts: St and GTK3 CSS limits (timer-driven gradient in the applet, keyframes over solid colors in Waybar); five-part `enabled-applets` entries with `next-applet-id`; `OnCalendar` plus `Type=oneshot` for the timer. Scope cuts: one shared token instead of per-host tokens; no account hash, no prices-version warnings, trivial `/healthz`; no weekly sessions table; Waybar as a hand-installed snippet. Tests: T2, T3, T4, T11, T15, T16 sharpened; T17-T27 added.
- v1 (2026-12-11): first draft.
