# Usage dashboard: other accounts (plan and test list)

Status: v2.4, 2026-12-14. Outside plan review (Gemini 4 Neon) returned APPROVE WITH CHANGES; the confirmed findings are applied, v2.1 adds what the first real runs showed, v2.2 what the page check showed, v2.3 what code review 1 found and v2.4 what code review 2 found (see the change log at the end). Extends `docs/design/usage-dashboard.md` (the "base plan"). Everything in the base plan stays in force unless this document says otherwise.

## 1. Goal

The owner's request, in his words: "a dashboard that I could see where all my models usage are at in one unified dashboard."

The existing page shows one Claude subscription. This change adds every other AI subscription the owner runs through a command-line tool, on the same page, so one glance answers "which accounts can I still use, and when do the spent ones come back".

Done looks like:

- The page has a new panel, "Other accounts", with one card per account: Gemini account A, Gemini account B, Codex account A, Codex account B (exact percent used for the 5-hour and weekly windows, and when each resets) and Grok (activity only, see D4).
- The Claude weekly panel stays the largest thing on the page. On a 3440x1440 desktop monitor the Claude panel and the whole "Other accounts" panel are visible together without scrolling.
- A spent account says OUT and when it comes back. An account that cannot be read is greyed out and says "no reading since ..." with the reason.
- Nothing about the Claude numbers, the taskbar readouts or the Claude part of the page changes.

## 2. Decisions

| # | Decision |
|---|---|
| D1 | One page. The new panel is part of the existing page and the existing `/api/summary`. No second dashboard, no new service. |
| D2 | Claude stays on top and largest. The other accounts are one compact panel. |
| D3 | Accounts with a usage meter: read by running the vendor's own command-line tool, never by reading login files or tokens and never by calling a vendor HTTP API directly. Gemini: `agy -p /quota --output-format json --log-file /dev/null`. Codex: `codex app-server --stdio`, JSON-RPC request `account/rateLimits/read`. Both verified 2026-12-14 to cost no model usage. |
| D4 | Grok has no meter the collector can read (its CLI prints plan usage only on installs that run its background service; this one does not). Its card shows activity from a local run log: calls today, failures today, last success, cooling-off time. |
| D5 | On the timer, each metered account is read at most once per `accounts_interval_s` (default 600 s), failed reads included. The collector still runs every 2 minutes and re-sends the cached reading in between. A hand run (`--dry-run`) reads every account each time, with no budget for the pass. |
| D6 | Percent is always "used" (0 = fresh, 100 = spent), like the Claude number. Three colors and one spent state: under 70 OK (green), 70 and up GETTING FULL (yellow), 90 and up NEARLY OUT (orange), 100 or blocked OUT (red). Yellow and orange are the colors the Claude panels already use at 70 and at 90; red is kept for OUT alone, so on this panel red always means "cannot be used now". The Claude-only lines and wording (70/90/93, "switch to cheaper models", ...) do not apply to other accounts. |
| D7 | Other accounts can never break or delay the Claude numbers. The collector sends the Claude snapshot before it starts any other program; every entry is checked against the server's own rules before it is sent; a wrong accounts config does not stop the collector; the server builds the accounts list in isolation. |
| D8 | The taskbar readouts (`readout.py`, Cinnamon applet, Waybar snippet) are unchanged. |
| D9 | No history, sparkline or projection for other accounts in v1: the latest reading only. |
| D10 | The repo is public. Account labels, command paths, ssh host names and log paths live only in the collector's private config. Fixtures are synthetic. |
| D11 | Snapshot schema goes from 1 to 2. The server accepts both, so a collector that has not been upgraded keeps working. |
| D12 | Runtime code stays stdlib-only Python 3.11+. Tests use pytest. |
| D13 | A Gemini account shows its own-models limits only (buckets whose id starts with `gemini-`). The small third-party-models allowance on the same account is out of scope. |

## 3. Data sources (verified 2026-12-14)

### 3.1 Gemini CLI

`agy -p /quota --output-format json` prints one JSON object and exits 0 in about 2.5 s. Its `usage` block is all zeros: no model call. It works from a systemd user service. Relevant part:

```json
{"status": "SUCCESS",
 "command": {"name": "usage", "data": {"groups": [
   {"name": "Gemini Models", "buckets": [
     {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.61, "reset_time": "2026-12-21T04:51:54Z"},
     {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.49, "reset_time": "2026-12-15T03:39:06Z"}]},
   {"name": "Claude and GPT models", "buckets": [
     {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.98, "reset_time": "2026-12-21T23:42:28Z"},
     {"id": "3p-5h", "window": "5h", "remaining_fraction": 0.95, "reset_time": "2026-12-15T04:42:28Z"}]}]}}}
```

A spent weekly bucket has `"remaining_fraction": 0` and a `reset_time`. While the weekly bucket is spent the 5-hour bucket comes back as `{"id": "gemini-5h", "window": "5h", "disabled": true, "remaining_fraction": 1}` with no `reset_time`.

Run inside an ssh session, `agy` looks in a different login store and answers `Error: authentication required` unless `SSH_CONNECTION`, `SSH_CLIENT` and `SSH_TTY` are removed from its environment. Which output stream carries that text is not known; the reader checks both.

Every run adds a log file of 20 to 50 KB to the CLI's own log folder, and nothing was seen to remove them, unless `--log-file` names another path (checked 2026-12-14 on both hosts: with `--log-file /dev/null` the reply is the same and no file is added). A `/quota` run adds no conversation to the CLI's history.

### 3.2 Codex CLI

`codex app-server --stdio` speaks line-delimited JSON-RPC on stdin and stdout. The exchange, under 1 s:

```
-> {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "usage-dashboard", "title": null, "version": "1"}}}
<- {"id": 1, "result": {...}}
-> {"method": "initialized"}
-> {"id": 2, "method": "account/rateLimits/read", "params": {"excludeResetCreditDetails": true}}
<- {"id": 2, "result": {"ordinaryUsageAllowed": false,
     "rateLimits": {"primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": 1797307374},
                    "secondary": {"usedPercent": 63, "windowDurationMins": 10080, "resetsAt": 1797664110},
                    "planType": "plus", ...},
     "accountId": "...", "rateLimitUpsell": {...}, ...}}
```

The protocol's own schema describes `excludeResetCreditDetails` as the flag "for background usage polls". Other lines (notifications) can arrive between replies and are ignored. The account is chosen by the `CODEX_HOME` environment variable. `codex` is a Node script (`#!/usr/bin/env node`), so `node` must be on `PATH` for the child; a systemd user service's `PATH` does not include a version manager's folder. The launcher starts a native child process.

Two behaviors decide how the reader is built (checked 2026-12-14 with codex-cli 0.177.4): when its input ends, the server exits at once and answers nothing, even to requests it has already received; and after it has answered it keeps running until it is stopped.

### 3.3 Activity run log (Grok)

A JSON Lines file written by the owner's own task runner, one object per run. Contract used here: `ts` (local time with offset, `2026-12-14T16:37:20-0700`), `provider` (string), `ok` (boolean). Other keys are ignored. Optional cooling-off file: a JSON object with a numeric `until` (epoch seconds); the file is absent when the service is not cooling off.

## 4. Design

Data flow (new parts marked `*`):

```mermaid
flowchart LR
  subgraph desk[collector host]
    G[Gemini CLI] --> A[accounts.py *]
    X[Codex CLI] --> A
    R[(ssh: second host's Gemini CLI)] --> A
    A -- after the POST --> K[(account cache *)]
    K --> C[collector.py]
    L[run log] --> C
    M[meter file + transcripts] --> C
  end
  C -- POST /api/ingest, schema 2 * --> S[(server)]
  S -- GET /api/summary, accounts * --> P[page: Other accounts panel *]
```

### 4.1 Collector config

Two new optional keys in the collector's JSON config:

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

Rules:

- `accounts`: list of at most 20 objects, known keys only. Missing or empty means "no other accounts".
- `id`: `^[a-z0-9][a-z0-9-]{0,31}$`, unique; `config-error` is reserved. `label`: 1 to 40 printable characters.
- `kind`: `gemini`, `codex` or `activity`.
- `command` (gemini, codex): non-empty string, `~` expanded for local use. With `ssh_host` it must match `^[A-Za-z0-9._/~-]{1,200}$` and not start with `-`, because ssh hands it to a remote shell.
- `ssh_host` (gemini only): `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`.
- `home` (codex): path of the Codex home folder, `~` expanded.
- `log`, `provider` (`^[a-z0-9_-]{1,32}$`), optional `cooldown_file` (activity); `~` is expanded in `log` and `cooldown_file`.
- `accounts_interval_s`: number from 120 to 86400, default 600.

A wrong accounts config must not stop the Claude numbers (D7). If either new key breaks a rule, the collector treats the config as having no accounts, sends exactly one entry with id `config-error`, label "Accounts config error" and error `config`, and writes the reason to stderr. `collector.py --dry-run` then exits 1 after printing the payload and the reason, so a hand edit can be checked. Errors in the base plan's own keys behave as before.

### 4.2 `accounts.py` (new; the only code that runs other programs)

One reader per metered kind. A reader returns either a reading or an error code; it never raises to its caller.

The bounded runner, used for every program:

- Always an argument list, never a shell string. Working directory: a fresh `tempfile.TemporaryDirectory`.
- Environment: the collector's, minus `OPENAI_BASE_URL`, `OPENAI_API_BASE`, `SSH_CONNECTION`, `SSH_CLIENT`, `SSH_TTY`. When `command` is an absolute path, its folder and the folder of its resolved real path are put first on `PATH` (so a Node launcher, or a symlink to one, finds the `node` beside it).
- `Popen(..., start_new_session=True)`; `stdin` is closed (Gemini, ssh) or a pipe that stays open until the read ends (Codex); `stderr` is discarded for Codex and captured up to 64 KiB for Gemini and ssh (searched for `authentication required`, never forwarded). A program that cannot be started for any reason is `cli-missing`.
- Output is read without blocking (`selectors`), against one deadline taken from `time.monotonic()` (`READ_TIMEOUT_S = 20`, a module constant) and a hard cap of 1 MiB on stdout; reaching the cap ends the read at once as `bad-output`. A partial line with no newline cannot outlive the deadline.
- A reader can pass a condition on the output read so far; the read ends as soon as it holds.
- When the read ends, for any reason (an exception included), the whole process group is killed (`os.killpg`, ignoring "no such process") and only then reaped (`wait`), so no helper process and no zombie is left behind. The exit code is the reaped one.

Gemini (`kind: gemini`): local argv `[command, "-p", "/quota", "--output-format", "json", "--log-file", "/dev/null"]`. With `ssh_host`: `["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ClearAllForwardings=yes", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2", ssh_host, "env", "-u", "SSH_CONNECTION", "-u", "SSH_CLIENT", "-u", "SSH_TTY", command, "-p", "/quota", "--output-format", "json", "--log-file", "/dev/null"]`. Parsing: `status` must be `SUCCESS`; every bucket under `command.data.groups[].buckets[]` whose `id` starts with `gemini-` is considered; it is skipped when `disabled` is true, when `window` is not `5h` (300 minutes) or `weekly` (10080 minutes), or when `remaining_fraction` is not a finite number (`type(v) in (int, float)`, so booleans do not count); with `r = clamp(remaining_fraction, 0, 1)`, `used_pct` is `100.0` when `r == 0`, else `min(round(100 * (1 - r), 1), 99.9)` (a sliver of allowance must never round up to "spent"); `reset_time` parses to epoch seconds or `null`. If two buckets map to the same window the first is kept. Order of the checks on a finished run: `signed-out`, the 1 MiB cap, the deadline, then the exit code (over ssh 255 is `unreachable` and 126 or 127, the remote shell's "cannot run it", is `cli-missing`; any other non-zero exit is `failed`), and only then the JSON.

Codex (`kind: codex`): argv `[command, "app-server", "--stdio"]` with `CODEX_HOME` set to `home`. The three requests of 3.2 are written at once and the input stays open; the read ends when a complete line is the reply with `id` 2, or at the deadline. With no reply the result is `timeout` at the deadline, `failed` when the program ended with a non-zero exit and `bad-output` when it ended with exit 0. `primary` and `secondary` each become a limit when `usedPercent` is a finite number and `windowDurationMins` is an integer from 1 to 527040; `used_pct` is `usedPercent` clamped to 0..100 and rounded to one decimal; `resetsAt` is kept when it is a finite number, else `null`; `blocked` is `true` when `ordinaryUsageAllowed` is `false`, `false` when it is `true`, else `null`. `planType`, `accountId` and every other field are discarded.

Both: limits are ordered by `window_minutes`, shortest first, at most 4. A reply with no usable limit is `bad-output`.

Activity (`kind: activity`, read by the collector itself on every run; it is a local file and starts no program): reads at most the last 2 MiB of `log`; counts lines whose `provider` matches and whose `ts` is at or after local midnight (`day_start`, taken with the offset in force at midnight, so the day is right on a daylight-saving day too); `last_ok` and `last_failed` come from those same lines only; lines that do not parse are skipped. `cooldown_until` is the cooling-off file's `until` when it is a finite number in the future and at most 366 days ahead, else `null`; a missing, unreadable or malformed cooling-off file is `null`, not an error. A log that cannot be read gives `activity: null` and error `log-missing`. Activity is never cached.

Error codes (the only strings that describe a failure; program output is never forwarded):

| Code | When |
|---|---|
| `cli-missing` | the program cannot be started (not found, not executable; over ssh, exit 126 or 127) |
| `timeout` | no usable reply before the deadline |
| `unreachable` | ssh exits 255 |
| `signed-out` | Gemini stdout or stderr contains `authentication required` |
| `bad-output` | reply is not the expected JSON, holds no usable limit, or exceeds 1 MiB |
| `failed` | any other non-zero exit, a JSON-RPC error reply, an unexpected exception in a reader, or an entry that fails the collector's own pre-send check |
| `log-missing` | the activity log cannot be read |
| `config` | the accounts config is invalid (4.1) |

### 4.3 Collector integration

Order of one real run (D7): take the lock, run the transcript pass, build the snapshot from the meter file, the transcripts and the account cache, POST it, and only then refresh the account cache. A reading therefore reaches the server with the next run's snapshot, at most one timer period later; its `read_at` says when it was really taken. `--dry-run` refreshes first (on its temporary copy of the state database), reading every metered account whatever its age, and then builds and prints the snapshot. A hand run is how an edited config is checked, so it shows what the programs answer now and leaves the real cache untouched.

Cache: table `account_cache(id TEXT PRIMARY KEY, entry_json TEXT NOT NULL)` in the collector's state database, one row per metered account. Rows whose id is no longer a metered account in the config are deleted.

Refresh pass (`refresh_accounts`):

- A metered account is due when it has never been checked, its cached `checked_at` is in the future or not a finite number (or its cache row is not an object), or `now - checked_at >= accounts_interval_s`. A failed read is not retried sooner (D5).
- Due accounts are read never-checked first, then oldest `checked_at` first. No new read starts once `ACCOUNTS_BUDGET_S = 60` seconds of the pass have gone by; the rest stay due for the next run. A hand run has no such budget (D5).
- Success: the new entry (`read_at = checked_at =` the time that read ended, `error: null`) replaces the cached one. Failure: the cached limits, `blocked` and `read_at` are kept and only `error` and `checked_at` change, so the page still has the last good numbers and their age; a cached reading that cannot be stored again as valid JSON is dropped instead.
- The call that reads one account is wrapped so that no exception from it can end the pass; an exception from the pass itself goes to stderr as its type only, never its text, and does not change the run's exit code.

Building the `accounts` list (in `collect()`, after the transcript pass):

- One entry per configured account, in config order. `label` and `kind` (`meter` for gemini and codex, `activity` for activity) always come from the current config, never from the cache.
- Metered account: the cached entry, or, when there is none yet, an empty one (`checked_at: null`, `read_at: null`, `error: null`, `blocked: null`, `limits: []`).
- Prepared before sending: a `read_at` more than 8 days old or more than 5 minutes in the future turns the entry into "no reading" (`read_at: null`, `limits: []`, `blocked: null`); a `checked_at` outside the same bounds becomes `null`; a limit's `resets_at` more than 8 days in the past becomes `null`.
- Then every entry is passed through `usage_core.validate_account` (the same function the server uses, 4.4). An entry that fails, or whose building raises anything at all, is replaced by `{id, label, kind, checked_at: null, read_at: null, error: "failed", blocked: null, limits: [], activity: null}`, which is valid by construction; the account's id and the fault's type go to stderr. Whatever the cache or a CLI contained, the snapshot that leaves the collector passes `validate_snapshot`. If building the list itself fails, the snapshot carries an empty list and the reason's type goes to stderr.
- Activity account: read now (4.2), then checked the same way. `checked_at` is now; `read_at` is now when the read succeeded and `null` when it failed, because a failed read has no reading.

### 4.4 Contracts

Snapshot (`POST /api/ingest`): `schema` is `2` and one key is added, `accounts`. A schema 1 snapshot (no `accounts` key) stays valid. One metered entry:

```json
{"id": "codex-a", "label": "Codex A", "kind": "meter",
 "checked_at": 1797300600, "read_at": 1797300600, "error": null, "blocked": false,
 "limits": [{"window_minutes": 300, "used_pct": 58.0, "resets_at": 1797305340},
            {"window_minutes": 10080, "used_pct": 20.0, "resets_at": 1797690780}],
 "activity": null}
```

One activity entry:

```json
{"id": "grok", "label": "Grok", "kind": "activity",
 "checked_at": 1797300600, "read_at": 1797300600, "error": null, "blocked": null, "limits": [],
 "activity": {"day_start": 1797231600, "calls": 5, "failed": 1,
              "last_ok": 1797290000, "last_failed": 1797280000, "cooldown_until": null}}
```

`usage_core.validate_account(entry, now)` raises `ValueError` on any violation; `validate_snapshot` calls it for every entry and every violation is a 400, a number too large for a float included:

- `schema` is 1 or 2; schema 2 requires `accounts`, schema 1 forbids it; at most 20 entries; ids unique within the snapshot.
- Exact key set `id label kind checked_at read_at error blocked limits activity`.
- `id` `^[a-z0-9][a-z0-9-]{0,31}$`; `label` 1 to 40 printable characters; `kind` `meter` or `activity`.
- `checked_at` and `read_at`: `null` or within the base plan's observation bounds (9 days back, 5 minutes ahead).
- `error`: `null` or one of the eight codes. `blocked`: `null` or boolean.
- `limits`: at most 4, exact keys `window_minutes used_pct resets_at`; `window_minutes` an integer (not a boolean) from 1 to 527040, unique within the entry; `used_pct` a finite number from 0 to 100; `resets_at` `null` or from 9 days back to 366 days ahead.
- `kind: meter` requires `activity: null`. `kind: activity` requires `limits: []` and `blocked: null`, and `activity` is `null` or the exact object above: `calls` and `failed` integers from 0 to 999999 with `failed <= calls`; `day_start` from 2 days back to 5 minutes ahead; `last_ok` and `last_failed` `null` or within observation bounds; `cooldown_until` `null` or from 5 minutes back to 366 days ahead.

Summary (`GET /api/summary`): one key is added, `accounts`, always present (an empty list when no host reports any):

```json
{"id": "codex-a", "label": "Codex A", "kind": "meter", "host": "rig",
 "status": "ok", "status_label": "OK", "until": null,
 "read_at": 1797300600, "age_s": 100, "stale": false, "checked_at": 1797300600, "error": null, "blocked": false,
 "limits": [{"window_minutes": 300, "used_pct": 58.0, "resets_at": 1797305340, "reset_passed": false, "level": "ok"},
            {"window_minutes": 10080, "used_pct": 20.0, "resets_at": 1797690780, "reset_passed": false, "level": "ok"}],
 "activity": null}
```

### 4.5 Server

`usage_core.accounts_summary(entries, now)` is pure; `entries` are `(host, entry)` pairs from every host's latest snapshot that has `accounts`, whatever its Claude window (the base plan's "snapshot is from another window" rule does not apply to accounts).

- Same `id` from two hosts: the pair with the largest key `(read_at is not None, read_at or 0, checked_at or 0, host)` wins. Order of the list: hosts by name, each host's entries in payload order; the first appearance of an id fixes its place.
- `age_s` is `max(0, now - read_at)`, or `null` when `read_at` is `null`. `stale` is true when `age_s` is not `null` and greater than `ACCOUNT_STALE_S = 2700` (45 minutes, a constant in `usage_core`).
- Per limit: `reset_passed` is true when `resets_at` is not `null` and `now >= resets_at`, or when `resets_at` is `null` and a full window has passed since the reading (`now >= read_at + window_minutes * 60`). A limit with `reset_passed` has `used_pct: null` and `level: "unknown"` (its stored percent belongs to a finished window). Otherwise `level` is `out` at 100, `high` from 90, `warn` from 70, else `ok`.
- Status of a metered account, first match wins. "Active" limits are those without `reset_passed`.
  1. `read_at` is `null`, or there are no limits: `unknown`.
  2. Any active limit is `out`: `out`; `until` is the latest `resets_at` among active limits at `out` (`null` when none has one).
  3. `blocked` is true and no limit has `reset_passed`: `out`, `until: null`.
  4. There is at least one active limit: the worst level among the active limits. (A window that restarted since the reading is fresh, so it must not hide a still-running window's level, and must not make the badge flap at every 5-hour reset.)
  5. Otherwise (every window restarted since the reading): `unknown`.
- Status of an activity account: `unknown` when `error` is set or `activity` is `null`; else `cooling` with `until = cooldown_until` when `cooldown_until` is in the future; else `activity`.
- Labels (in `usage_core`): `ok` "OK", `warn` "GETTING FULL", `high` "NEARLY OUT", `out` "OUT", `unknown` "NO READING", `cooling` "COOLING OFF", `activity` "NO METER".
- Isolation (D7): `Store.summary()` builds the accounts list inside a guard; if it raises, the summary still carries all Claude data, `accounts: []` and a warning "other accounts unavailable".

No new table and no new server config key: the per-host snapshot row already holds the latest entries.

### 4.6 Page

- New section "Other accounts", directly after the weekly panel in the document.
- One card per account: label and a status badge in words: "OK", "GETTING FULL", "NEARLY OUT", "OUT until Wed 8:08 AM" (plain "OUT" when `until` is `null`, with "usage blocked by the service" under it when `blocked` is true and no limit is at 100), "NO READING", "COOLING OFF until 6:20 PM", "NO METER".
- Metered card: one bar per limit with its name ("5-hour", "Week", or "N-day" / "N-hour" for other windows, "N-minute" when a window is not a whole number of hours), "58% used" and "resets Mon 8:29 PM". A limit with `reset_passed` shows no percent: "reset Wed 8:08 AM, waiting for a new reading" (or "window restarted, waiting for a new reading" when it has no reset time). Footer: "as of 4 min ago from rig".
- Unreadable (`error` is set) or stale: the whole card is greyed out (still WCAG AA) and its first line reads "No reading since Mon 5:40 PM: <reason in words>" ("No reading yet: <reason>" when `read_at` is `null`); the last known bars and badge stay visible in grey. A stale card with no error has the same line without a reason ("No reading since Mon 5:40 PM"). Reasons: `cli-missing` "program not found", `timeout` "no answer", `unreachable` "host unreachable", `signed-out` "signed out", `bad-output` "unexpected answer", `failed` "could not read", `log-missing` "run log not found", `config` "accounts config is invalid; run the collector with --dry-run".
- Activity card: "Today: 5 calls, 1 failed. Last success 4:02 PM." and the line "No usage meter for this service".
- A missing or empty `accounts` list hides the section, and the page is then the old one-column page at every width.
- A fault while the page draws the panel hides the section; the Claude panels are drawn all the same (D7 on the page).
- Layout: at viewport widths of 2000 px and up, while the section is shown, the page becomes two columns: the existing panels keep their current width of 1376 px (the shell grows from 1440 px to 1940 px) and the "Other accounts" panel takes the remaining 480 px to their right, sticky, scrolling inside itself only if it is taller than the window. The title bar and the "server unreachable" banner span both columns. Below 2000 px the page is one column as today, with the new panel between the weekly panel and the 5-hour panel.
- Inside the panel the cards form a grid, as many columns as fit at 280 px or more each: one column in the side column of the wide layout and on a phone, four at 1920 px.
- Base-plan page rules apply unchanged: no external requests, the CSP, `textContent` only, sizes and colors through CSSOM, 18 px minimum text, WCAG AA contrast on every text and background pair, `prefers-reduced-motion`. Bars are `role="progressbar"` with `aria-valuenow` to one decimal, as the card shows it.
- Colors by level (D6): `ok` green, `warn` yellow, `high` orange, `out` red, `unknown` / `activity` neutral, all taken from the existing zone palette (the Claude 70 % color, the 90 % color and the stop red).

### 4.7 Installer and documents

- `install.sh collector` also copies `accounts.py`. Nothing else in the installer changes. Accounts are added to the collector config by hand afterwards.
- `dashboard/README.md`: a section on other accounts: the config keys, "run `collector.py --dry-run` after every edit of the config", the run-log contract, the error codes, the upgrade order (server first), and that `command` should point at the real launcher.
- Base plan: a one-line pointer to this document in its contracts section and a change-log entry.

## 5. Security and privacy

- The collector gains the ability to start programs. Only the programs named in its own private config, always with fixed arguments, never through a local shell. The one remote shell involved (ssh) only ever sees a command string built from the validated `command` and fixed words.
- No login file, token or credential is read. No vendor HTTP endpoint is called by this code.
- New data leaving the collector: labels from the config, percentages, window lengths, timestamps, counts, the `blocked` flag and error codes. Never: account identifiers, email addresses, plan names, anything a CLI printed as text, paths, ssh host names. A canary test enforces it (A7).
- Ingest stays the only network write path; the new keys are validated as strictly as the old ones (A5).
- The page renders labels with `textContent`; the static scan (base T24) covers the changed `app.js`.
- Repo hygiene (base T25) keeps scanning `dashboard/`; every example path in code, fixtures and docs uses `~` or a neutral system path.

## 6. Failure behavior

| Failure | What the owner sees |
|---|---|
| A CLI is missing, signed out, hangs or changes its output | That card greyed: "No reading since ...: <reason>", last known numbers in grey. Everything else unchanged. The read is tried again one interval later. |
| The second host is asleep (ssh fails) | Its card greyed: "No reading since ...: host unreachable"; once the spent limit's reset time passes, that bar reads "reset ..., waiting for a new reading". |
| A spent account's window resets | Within one interval plus two timer periods the card returns to its real state; the badge never passes through "NO READING" on a normal 5-hour reset. |
| Several CLIs hang at once | The Claude snapshot was already sent. At most 60 s of reads start per run; the rest wait for the next run. |
| Collector upgraded before the server | Server answers 400, the collector's unit shows failed (base plan behavior). The README states the order. |
| A collector not yet upgraded | Its Claude data is accepted as before; it reports no accounts. |
| A typo in the accounts config | One card "Accounts config error"; the Claude numbers keep flowing; `--dry-run` prints the reason and exits 1. |
| Reader or summary bug, or a fault while the page draws the panel | That card shows "could not read", or the panel is hidden (with a warning when the server left it out); the Claude view is unaffected. |

## 7. Out of scope (v1)

History, charts or projections for other accounts. Any change to the taskbar readouts. Alerts beyond on-screen colors. Reading tokens or calling vendor APIs. A percent for Grok. The third-party-models allowance on Gemini accounts. Plan names. Rows for pay-per-use API balances or other tools. Automatic discovery of accounts. Detecting which person or email an account belongs to.

## 8. Known limits

- A card shows whatever account its CLI is signed into at that moment. Signing a machine's CLI into a different account silently changes whose numbers the card shows.
- An account read over ssh is only fresh while that host is awake.
- Numbers can lag by up to `accounts_interval_s` plus two timer periods: a read that is not quite due when a run starts waits for the next run, and its reading travels with the run after that.
- A Codex account with no primary or secondary limit (some plan types) shows "unexpected answer".
- Grok shows activity recorded by the run log only, not use from other tools.
- A wrapper script as `command` whose interpreter is not beside it or its real path will not start under a systemd user service ("program not found"); point `command` at the real launcher.
- When a read over ssh is cut off at the deadline, the program on the remote host can live on until it next writes to the closed connection.
- The ages on the cards ("as of 4 min ago") move only when new data arrives, every 30 s; while the server cannot be reached they stand still under the "server unreachable" banner.
- On a narrow card the config-error reason can wrap in the middle of `--dry-run`.
- In the wide layout the side panel's soft shadow falls on the outer 13 px of the Claude panels' right edge (1 to 10 levels out of 255, not visible to the eye).
- Pointing an existing `id` at another account (a new `home`, `command` or `ssh_host`) shows the old account's last reading until the next read, up to one interval, and for as long as the new source cannot be read. Give the account a new `id` instead.
- A JSON syntax error anywhere in the collector's config file stops the collector, Claude numbers included, as it did before this change; the rules of 4.1 cover a config that parses. Run `--dry-run` after every edit.
- Not guarded, because each needs a config, a cache or a program behaving in a way none of them does today: a `log` or `cooldown_file` that is not a regular file (a FIFO would hold the run until the service's 15-minute timeout); a program that closes its output before it has exited (it is stopped at once and can be read as "could not read"; GNU tools close their output on the way out and lose about 2 reads in 100 this way, while the Gemini CLI and ssh keep theirs open until they exit and the Codex read ends at the reply, checked with a system-call trace on 2026-12-14); a helper that leaves its process group (removed when the service unit stops); a process that survives SIGKILL (the unit's timeout ends the run); a Codex reply with two limits of the same length (the first is kept), with `usedPercent` between 99.95 and 100 (shown as OUT) or with a request of its own that carries id 2 (that read fails); a spent limit with no reset time next to one that has a time (the badge shows the known time); the first line of a 2 MiB log tail (dropped even when it is whole); clocks more than five minutes apart, or a collector clock that was set back while it runs ahead of the server's (the server refuses the snapshot until the times are inside its bounds, as before); a Claude payload within a few KiB of the server's 256 KiB limit; a reset time more than 366 days ahead in a program's reply, epoch milliseconds for example (the read counts as good, the entry then fails the check before sending, and the card says "could not read" with no numbers until the reply is in range again); a reply that is valid JSON of the wrong shape, such as a Gemini reply or a Codex `result` that is not an object ("could not read" instead of "unexpected answer"); a cache row whose `checked_at` is a negative integer too large for a float (the refresh pass stops on every run until the row is removed); a run-log line dated more than five minutes in the future, which needs a clock that was set back (the activity card says "could not read" until that time has come).
- `validate_account` raises `OverflowError`, `KeyError` or `TypeError` instead of `ValueError` for an integer too large for a float, an entry with no `id` and an `id` that cannot be hashed. Both callers treat them like a `ValueError`: the server answers 400 and the collector sends the fallback entry.

## 9. Pre-mortem (how this fails, and the guard)

| Risk | Guard |
|---|---|
| Schema bump breaks a collector that was not upgraded | Server accepts 1 and 2 (A5, A9). |
| Anything in the cache or a CLI's reply gets the whole snapshot refused, taking the Claude numbers down with it | Every entry passes the server's own `validate_account` before it is sent, with a valid fallback (A3). |
| A hung or slow CLI delays the Claude numbers | POST first, refresh after; 20 s per read; 60 s per pass (A3, A12). |
| Failed reads hammer a vendor or a sleeping host every 2 minutes | Failed reads wait a full interval (A3). |
| Helper processes or zombies pile up, one per read | Own session, group kill, then reap (A2). |
| A reader bug, or a typo in the accounts config, stops Claude collection | Per-account isolation, non-fatal accounts config (A3, A10). |
| The service's `PATH` has no `node` | `PATH` rule for absolute commands and their real paths (A2), plus a real run under `systemd-run --user` (V2). |
| A chatty or stuck program blocks or exhausts memory | Non-blocking reads, 1 MiB cap, stderr discarded or capped (A1, A2). |
| Vendor output drifts | `bad-output` on the card, old reading kept, no crash (A1, A2). |
| The badge misleads: flaps to "NO READING" at each 5-hour reset, hides a spent weekly window, or keeps "OUT" forever | Status rules on active limits; reset rule also for limits with no reset time (A6). |
| A sliver of allowance rounds up to "OUT" | 99.9 cap (A1). |
| A bug in the accounts merge takes `/api/summary`, and with it the page and the taskbar, down | Guarded merge (A6); readout unchanged (A11). |
| Private names reach the public repo or the payload | Config outside the repo, canary test (A7), hygiene scan (base T25). |
| Polling annoys a vendor | Official CLIs only, one read per 10 minutes per account, no model calls. |
| The new panel pushes Claude off screen or is unreadable on a phone | V3 screenshots at 390 px, 1920x1080 and 3440x1440. |

## 10. Test list

Each test states the intent it protects. Stub programs (small executable Python scripts written under `tmp_path`) stand in for the CLIs; no test starts a real vendor CLI or leaves loopback. Timeouts and budgets are lowered in tests through the module constants, so the suite stays fast. The base plan's 119 tests stay green.

| # | Test | Intent |
|---|---|---|
| A1 | Gemini reader. The 3.1 reply gives exactly two limits (only `gemini-` buckets, with the other-models group listed first and a reply holding only that group giving `bad-output`), 5-hour first although the reply lists weekly first, `used = 100 * (1 - remaining)` to one decimal, the right reset times. `remaining_fraction` 0.0004 gives 99.9, 0 gives 100.0, 1.4 and -0.2 are clamped; NaN, a string or `true` skips the bucket. The spent reply gives one limit: week 100 with its reset. `status` other than `SUCCESS` is `failed`; not JSON, or no usable limit, is `bad-output`; more than 1 MiB of output is `bad-output` and ends before the deadline; `authentication required` on stdout or on stderr is `signed-out`. The ssh argument list is exactly the one in 4.2, a stub `ssh` that exits 255 gives `unreachable` and one that exits 126 or 127 gives `cli-missing`; any other non-zero exit is `failed`. The local argument list is exactly the one in 4.2, the stub runs in a fresh empty folder and sees none of the five removed environment variables. | The Gemini numbers on the page must be the CLI's numbers, read safely. |
| A2 | Codex reader against a stub app-server. The 3.2 reply gives two limits and `blocked: true`; `ordinaryUsageAllowed: true` gives `false`, absent gives `null`; `usedPercent` 140 and -3 are clamped; a missing `secondary` gives one limit; no usable limit is `bad-output`; unrelated lines before each reply are ignored; a stub that never answers, and one that sends half a line and stops, both give `timeout` within the limit; a stub that writes 200 KiB to stderr does not block the read; a stub that starts a child of its own leaves no process behind, on success and on timeout (the child's own pid is followed); the stub serves only `app-server --stdio`, answers nothing once its input has ended and keeps running after its answer, like the real program; a program that ends without the reply is `failed` (non-zero) or `bad-output` (zero); `CODEX_HOME` reaches the stub; a stub launcher that needs a program sitting beside it works when `command` is its absolute path and when `command` is a symlink to it; a JSON-RPC error reply is `failed`; a missing or non-executable program is `cli-missing`. | The read must be exact, bounded and leave nothing running. |
| A3 | Collector. Order: on a first real run against a stub server the snapshot that arrives has `read_at: null` for every metered account and the stub CLIs start only after the POST; the second run's snapshot carries the readings. A run inside the interval starts no program and re-sends the same `read_at`; after the interval it reads again. A failed read keeps the last limits and `read_at`, sets `error` and a newer `checked_at`, and is not tried again before the interval is over. With the budget lowered, hanging stubs stop new reads from starting and the skipped accounts are read first on the next run. A reader that raises does not end the pass. Poisoned cache rows (not JSON, not an object, NaN, wrong types, extra keys, a `read_at` 10 days old, a `resets_at` centuries ahead, a `checked_at` in the future or too large for a float, nesting too deep to decode) always produce a snapshot that passes `validate_snapshot` with the Claude part intact, and the next due read repairs the row. `label` comes from the config, not the cache. An id removed from the config disappears. `--dry-run` prints what the program answers now, inside the interval too and whatever the budget, and leaves the real cache table byte-for-byte unchanged. An activity account whose log cannot be read is sent with `read_at: null`. A fault in the refresh pass reaches stderr as its type only. A fault while building the list still sends the Claude data. An invalid accounts config gives exactly one `config-error` entry, the Claude data is still sent, and `--dry-run` exits 1. | Polite polling, and other accounts can never damage the Claude numbers. |
| A4 | Activity. Lines before local midnight are not counted (with `TZ` set so local midnight differs from UTC, and on both daylight-saving days of a zone that has them); other providers are not counted; `ok: false` counts as a call and a failure; `last_ok` and `last_failed` come only from today's lines; broken lines (raw bytes that are not JSON) are skipped; a missing log is `log-missing` with `activity: null`; a missing or malformed cooling-off file, a time in the past, and a time more than 366 days ahead are all `null` without an error; a time in the future is sent; only the last 2 MiB of a large log is read. | "Calls today" must mean today, for this service. |
| A5 | Ingest validation. A schema 1 snapshot without `accounts` is accepted; schema 1 with `accounts`, schema 2 without, and schema 3 are refused; one refusal per rule in 4.4, each case breaking only its own rule (21 accounts with 21 ids, five limits with five windows, the two `kind` rules on an otherwise valid entry), a boolean `window_minutes`, a duplicate window, duplicate ids, and a number too large for a float (400, not a handler fault). | The only network write path stays strict. |
| A6 | Summary. Bands at 69.9, 70, 89.9, 90, 99.9, 100. Week at 100 with the 5-hour reset passed stays `out` with the week's `until`; two spent windows give the later reset. Week at 92 with the 5-hour reset passed is `high`, not `unknown`. 5-hour at 100 with its reset passed and week at 40 is `ok`. Every reset passed is `unknown`. `blocked` true, nothing at 100, no reset passed is `out` with `until: null` and `blocked: true` in the summary; `blocked` true with a reset passed follows the active limits. A limit at 100 with `resets_at: null` is `out` until a full window after `read_at`, then `reset_passed`. `read_at: null` gives `unknown`, `age_s: null`, `stale: false`, alone and when deduplicated against a host that has a reading. Dedupe tie-breakers and list order. `stale` after 45 minutes. Activity accounts: `activity`, `cooling` with `until`, `unknown` on error. A merge function that raises leaves the Claude part of the summary intact, `accounts: []` and the warning. | The badge is what the owner acts on, and the panel must not be able to take the page down. |
| A7 | End to end with canaries: server on an OS-assigned port, collector with stub CLIs; a succeeding stub's reply carries an account id, an email-shaped string, a plan name and upsell text, and a failing stub prints canaries on stdout and stderr; `/api/summary` shows the expected accounts; none of the canaries, the ssh host name or any config path appears in the payload, the cache-derived entries or the summary. | Proves the chain and the privacy rule together. |
| A8 | Fixture truth: `tests/fixtures/summary-accounts.json` (the data the page is developed and screenshotted against) has, for every kind of entry, exactly the key sets that `Store.summary()` produces (a real store fed the same snapshot returns the fixture's cards). The static scan (base T24) passes on the changed `app.js`. | The page must be built against the real shape, and the CSP must stay intact. Page behavior itself is checked in V3. |
| A9 | Mixed fleet: one host sends schema 1, one sends schema 2, and their Claude windows differ; the summary has the schema 2 host's accounts although its snapshot is the one "from another window", and the Claude data follows the base plan's rules. | Collectors upgrade one at a time, and accounts do not depend on the Claude week. |
| A10 | Config: one case per rule in 4.1, including a `command` with a space, `;` or `$(`, and a leading `-`, when `ssh_host` is set, and the reserved id; each gives the `config-error` entry instead of raising. A static scan of `accounts.py` and `collector.py` finds no `shell=True` and no `os.system`. | Nothing in a config file can become a shell command or stop the collector. |
| A11 | Readout: a summary that carries `accounts` gives byte-identical readout output to the same summary without it, in all three formats. | The taskbar is out of scope and must stay so. |
| A12 | Time bound: with the read limit lowered to 0.5 s, three accounts whose stubs all hang finish the refresh pass in under 3 s and leave three `timeout` entries; the shipped constants are `READ_TIMEOUT_S == 20` and `ACCOUNTS_BUDGET_S == 60`. | A bad afternoon at a vendor must not stall the collector, and the limits must not drift. |

Two rules have no test that fails without them (code review 2 broke each in a copy and the suite stayed green): the order of the Gemini checks in 4.2 (`signed-out` before the cap and the deadline) and the 8-day rule for a limit's `resets_at` in 4.3.

Verification beyond tests:

- V1 `collector.py --dry-run` with the real private config: every configured account appears; numbers match what each CLI prints when run by hand.
- V2 The same dry run under `systemd-run --user --wait --pipe`: proves the service environment can start the CLIs, ssh included.
- V3 Page screenshots with fixture data at 390 px, 1920x1080 and 3440x1440, covering OK, GETTING FULL, NEARLY OUT, OUT (with and without a time), unreadable, stale, reset-passed, config-error and activity cards, plus `accounts` missing and empty; text sizes and contrast checked; at 3440x1440 the Claude weekly panel and the whole "Other accounts" panel are visible without scrolling; the Claude panels look as before (old and new page captured in the same run: identical pictures with no accounts, identical boxes, fonts, colors and text of every element with accounts shown); a copy of the page whose card drawing throws still shows every Claude panel and no "server unreachable" banner.
- V4 After install: the page's numbers match the CLIs; the taskbar readout is unchanged.

## 11. Build order

| Task | Scope | Gate |
|---|---|---|
| 1 | `accounts.py`: bounded runner, Gemini and Codex readers, activity reader, config rules; A1, A2, A4, A10, A12. | tests green |
| 2 | `usage_core`: `validate_account`, `validate_snapshot` for schema 1 and 2, `accounts_summary`, labels and constants; A5, A6 (pure part). | tests green |
| 3 | Collector integration: cache table, refresh pass, order, prepare and check, non-fatal accounts config, schema 2 payload; A3. | tests green |
| 4 | Server: summary `accounts` with the guard; A6 (server part), A9, A11. | tests green |
| 5 | Page: panel, cards, wide layout, fixture; A8. | V3 |
| 6 | `install.sh` file list, README section, base-plan pointer and change-log entry; A7. | full suite green, V1, V2 |
| 7 | Code review 1 (outside model, runs the tests), fixes, code review 2 (a different outside model, on the fixed code). | bounded review policy |
| 8 | Live install: server first, then each collector with its private config. Needs the owner's go. | V4 |

Rollback: reinstall the previous commit, collectors first, then the server. A collector can also be returned to "no other accounts" by removing `accounts` from its config (it then sends an empty list).

## Change log

- v2.4 (2026-12-14): code review 2 (Gemini 4 Neon, on the fixed code: two reading parts because of the 120 KB prompt limit, then a run part with a shell in a throwaway clone, inside a sandbox that hid the live install and every login; verdict APPROVE WITH CHANGES each time). The run part ran the suite (346 passed), the real server and collector end to end on stub programs (the POST arrives before any program starts, a hanging program costs 20 s, nothing is left running, a wrong accounts config gives one `config-error` card and the Claude numbers still arrive, no marker text from a program or a config path reaches the payload, the summary or stderr), six mutations, and its own probes of the runner, the polling rules and the status rules. No runtime code changed. Fixed, tests only: the "`kind: meter` has no activity" case now carries a complete activity object, and the later-of-two-spent-resets test also checks the other order (a copy of the code with either rule broken passed all 346 tests before and fails now); two comments named the wrong hour. Checked and not reproduced: "ssh closes its output before it exits, so the read can kill it" (24 of 24 real reads through the runner returned the true exit code; system-call traces show that ssh and the Gemini CLI keep their output open until they exit). Recorded under known limits: a reset time more than 366 days ahead, a reply of the wrong JSON shape, a negative `checked_at` too large for a float, a run-log line dated in the future, the exception types of `validate_account`, a program that closes its output before it has exited; in section 10, the two rules without a test. Wording: `~` in `log` and `cooldown_file` (4.1), the stderr line of the entry fallback (4.3), the clock limit (8). V2 passed: the dry run under `systemd-run --user` read all five configured accounts, the one over ssh included.
- v2.3 (2026-12-14): code review 1 (Codex gpt-6.3-astra, reading only; the Gemini lane refused the 351 KB prompt). Fixed: an activity account whose log cannot be read is sent with `read_at: null` (it was sent with the current time, so the page said "No reading since" the present minute); local midnight is taken with the offset in force at midnight (on the two daylight-saving days of the year the day started an hour off); a hand run has no pass budget (three hanging accounts made it skip the rest and still exit 0); a refresh fault goes to stderr as its type only; a cache row holding an integer too large for a float, or nested too deep to decode, is repaired like any other bad row instead of stalling every account; the server answers 400 to a number too large for a float; `aria-valuenow` keeps one decimal; every text line of a card wraps. Tests: the end-to-end test and the collector tests no longer carry a fixed reset date (the end-to-end test would have failed from 2026-12-15 03:39 UTC on); eight rules that a deliberately broken copy of the code showed to be untested now have a test that fails without them (the `gemini-` rule, the activity `kind` rule, the caps of 20 accounts and 4 limits, accounts independent of the Claude week, broken log lines, the summary's key set, the later of two spent resets). Wording: the age bound is one interval plus two timer periods; the title bar spans both columns. The rest of the review's list is recorded under known limits.
- v2.2 (2026-12-14): what the page check (V3) showed. Colors: yellow, orange and red, the colors the Claude panels use at 70, at 90 and for their stop line, instead of amber, red and "the strongest"; two reds next to each other could not be told apart at a glance, and red now means OUT only. A stale card with no error gets the "No reading since ..." line without a reason. The two-column layout applies only while the section is shown, the existing panels keep exactly 1376 px in it, and the cards form a grid inside the panel (as one full-width list the panel was over 1000 px tall at 1920 px with five accounts and pushed the Claude 5-hour panel a screen down). A fault while the page draws the panel hides it instead of stopping the Claude panels (the first build's wiring let such a fault blank them and raise the "server unreachable" banner). Window names gain "N-minute". Three known limits added.
- v2.1 (2026-12-14): what the build and the first runs against the real programs showed. Codex: the argv is now written out (`app-server --stdio`), the input stays open and the read ends at the reply, because the real server answers nothing once its input has ended and never exits by itself. A hand `--dry-run` reads every account whatever its age. Exit codes: over ssh 126 and 127 are `cli-missing`; a program that cannot be started for any reason is `cli-missing`; a Codex program that ends without the reply is `failed` or `bad-output` by its exit code. Collector: a cache row that is not an object or has an unusable `checked_at` makes the account due instead of stalling it; any fault while building an entry gives the fallback entry, and a fault while building the list gives an empty list. Tests A1, A2 and A3 say so. Gemini: the argv gains `--log-file /dev/null`, because each read otherwise adds a log file to the CLI's own folder (about 144 a day per polled machine at the default interval).
- v2 (2026-12-14): applied the confirmed findings of the outside plan review (Gemini 4 Neon, verdict APPROVE WITH CHANGES). Safety of the Claude numbers: the snapshot is sent before any program starts; every entry passes the server's own `validate_account` before sending, with a valid fallback; activity is never cached and its last-call times come from today's lines only; a wrong accounts config gives a `config-error` card instead of stopping the collector; the summary builds accounts inside a guard with None-safe age, stale and dedupe rules. Polling: failed reads wait a full interval; a 60 s budget per pass. Runner: non-blocking reads against a monotonic deadline, 1 MiB cap, stderr discarded or capped, kill the group before reaping, real-path folder on `PATH`, hardened ssh options. Status: computed from active limits so the badge does not flap at each 5-hour reset and a spent weekly window is never hidden; limits with no reset time expire after one window; `blocked` is exposed; activity accounts get their own states (`activity`, `cooling`). Numbers: 99.9 cap, finite-number checks. Scope cuts: plan names, the third-party-models group on Gemini accounts (limits are now a flat list), the stale-minutes config key (a constant). Page: unreadable cards are greyed with "No reading since ...". Tests: A1 to A7, A9, A10 and A12 extended; A8 redefined as fixture truth plus the static scan, page behavior moved to V3; A12 uses lowered constants. Not applied: an `extra_path` config key (the real-path rule and an absolute `command` cover the verified setups) and a remote `timeout` wrapper for ssh (recorded as a known limit).
- v1 (2026-12-14): first version.
