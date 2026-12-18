# Usage dashboard: task board, "Your tasks" (plan and test list)

Status: v3, 2026-12-17. v3 adds the owner's ledger (his to-do log) as a source, at his request (section 4.6, decisions W16 to W20); v3 had one plan review (Grok, FIX: 2 HIGH, 5 MED, 3 LOW; all confirmed ones applied, see the change log). v2.1, 2026-12-15: v1 got REWORK from the outside plan review (Codex); v2 applied its findings; the round-2 verification review (Codex) found two new HIGH issues and three partly fixed HIGH items, fixed in v2.1 (see the change log). Review cap reached: no further plan review round. Extends `docs/design/usage-dashboard.md` (the "base plan") and `docs/design/usage-accounts.md` (the "accounts plan"). Everything in those stays in force unless this document says otherwise.

## 1. Goal

The owner's request, in his words: "all of my different tasks that I have from all the different projects that I'm working on are all being tracked, because I get lost about what's going on ... I'll forget this project's just waiting on me to merge it or push it. It just sits there forever until all of a sudden I do like an audit and find out that it's sitting there."

Scope chosen with the owner (option A): finished work that waits on one action from the owner, found automatically, never typed in by hand: open pull requests, unpushed branches, merged-but-not-deployed work, and anything an agent marked as waiting on him. (v2.1 scope; v3 below widens it to his whole to-do list.)

Scope widened 2026-12-17 (option A plus B), the owner's words: "the dashboard that shows all my tasks that I have going on in what agents working on what and what needs. what needs worked on, what's waiting on me, and what's waiting on the next idea, or improvements, or fine tuning, or refactoring." So the board also shows every open item in the owner's ledger, grouped by the ledger's own `board` command, including which agent conversation is working on which item (the ledger's `claim` mark). Items are still never typed into the board: they come from the ledger.

Done looks like:

- The dashboard page has a new panel, "Your tasks", placed after the existing panels. Ledger groups (v3, section 4.6): Working on it, Waiting on you (also holds Ready for you below), Needs work, Ideas and improvements, Later, Probably done. Git/PR rows are grouped:
  - **Ready for you**: open PRs that are not drafts and whose checks pass or have none; branches ahead of their upstream with nothing behind; projects with merged work not yet deployed; agent-flagged items.
  - **Blocked**: PRs with failing checks, draft PRs.
  - **Needs a look**: diverged branches, branches whose upstream was deleted, branches with commits and no upstream, repos with no remote.
- Each row shows what, where, age in days, and why it is there. Rows older than `stale_days` (default 14) are marked STALE. Rows older than `old_days` (default 120) fold into one "N old items" row per group; the group count always includes them.
- The panel shows, per source, when it last scanned successfully, and says plainly when a source failed or is partial.
- Nothing about the Claude numbers, the other-accounts panel, `/api/summary`, the taskbar readouts or the phone widget changes.

## 2. Decisions

| # | Decision |
|---|---|
| W1 | One page, one server process, but a **separate data path**. The board has its own scanner program, its own ingest endpoint (`POST /api/waiting/ingest`), its own read endpoint (`GET /api/waiting`) and its own SQLite table. The Claude snapshot schema (2), `/api/summary`, the collector and the readout are untouched. This keeps every base-plan and accounts-plan guarantee (D7 ordering, body caps, readout size) intact by construction. The scanner sends with the collector's existing opener (`collector.urlopen`: HTTPS required except loopback, no proxies, redirects refused) and refuses to send at all when the server URL fails the collector's URL check, so the shared bearer token is never sent anywhere else. |
| W2 | Every item is derived from a source on every scan. Nothing is entered by hand. An item disappears only after a **successful** scan of its source no longer reports it; a failed, partial or timed-out source keeps its last good items and is shown as failed with the time of its last good scan. |
| W3 | Read-only. The board never pushes, merges, closes, fetches or edits anything, and shows no copy-paste commands in v1. PR rows link to the PR. |
| W4 | Scanner: `dashboard/waiting.py`, run by its own systemd user timer every `interval_s` (default 300 s, so data is at most ~5 min plus page refresh old), with a hard total deadline (`deadline_s`, default 90 s), never overlapping itself (lock file). It does not share a lock or a timer with the collector. |
| W5 | GitHub is read with the `gh` CLI only, on hosts whose config sets `github: true` (one host is enough). Three searches, each with `--limit 200 --sort created --order asc` plus truncation detection: `--author @me`, `--review-requested @me`, `--assignee @me`, state open. PRs merge by repo+number and keep the list of reasons. Checks: `gh pr checks <url> --json bucket` for PRs updated in the last 30 days (bucket precedence fail > cancel > pending > pass > skipping; no checks = `none`; not read = `unread`; error = `unavailable`). Draft from search. Groups: draft, `fail` or `cancel` -> blocked; every other value -> ready (the row shows the checks value, so `pending` or `unread` is visible). |
| W6 | Merged-but-not-deployed, cheap and opt-in: config `deploys` lists projects whose deployed copy is a local git checkout or worktree (example: a production worktree that is updated with `git pull --ff-only`). For each: if the deployed checkout's HEAD is behind its upstream branch's last-known tip, the row "N commits merged, not deployed" appears. Uses local refs only (as of the last fetch in the source repo). Projects without a deploy entry are not guessed at. GitHub Deployments and environment approvals are out of scope for v1 (W14). |
| W7 | Local repos: walk configured `roots` (each with `depth`, default 3) without following symlinks, skipping `node_modules`, `.cache`, `.local`, `skip` paths, and submodule checkouts (a `.git` file whose gitdir is under another repo's `.git/modules`). A `.git` file or directory counts. Repos are grouped by `git rev-parse --git-common-dir`, so linked worktrees are scanned once. Repos are grouped by `git rev-parse --path-format=absolute --git-common-dir` (absolute, so grouping does not depend on the folder the command ran in). Per repo: one `for-each-ref` call reading branch, upstream, upstream track, push ref (`%(push)`), push track (`%(push:track)`), full object id, committer date, subject; `git remote -v` once; `git worktree list --porcelain -z` once, to find every worktree's HEAD. **The destination is the push ref** (where `git push` would send the branch); the upstream is used only when no push ref is set. Branch state is read from the destination's track: `ahead` (only ahead), `diverged` (ahead and behind), `gone` (`[gone]`, or a push ref that is set but missing locally), `no-upstream` (no upstream and `git rev-list --count <full-sha> --not --remotes --` > 0, only when the repo has at least one remote-tracking ref; otherwise the repo is `no-remote`). Detached HEAD in any worktree of the repo is reported only if its commit is in no local branch and no remote ref. Shallow, bare and unborn repos are skipped and counted. |
| W8 | Git and gh run through one helper: absolute paths found once at start, `stdin=DEVNULL`, no shell, a minimal fresh environment (`PATH`, `HOME`, `LANG=C.UTF-8`, `GIT_OPTIONAL_LOCKS=0`, `GIT_TERMINAL_PROMPT=0`, `GIT_PROTOCOL_FROM_USER=0`, `GIT_ALLOW_PROTOCOL=` (empty, so no transport runs), `GH_PROMPT_DISABLED=1`, `GH_HOST=github.com`), per-call timeout = min(10 s, time left), stdout/stderr capped at 1 MiB, process-group kill on timeout. Raw stderr never leaves the host; errors become a fixed reason code. |
| W9 | Dedupe: repo identity = canonical remote (scheme, user and password stripped; `git@host:a/b` and `https://host/a/b` normalized to `host/a/b`; `.git` suffix dropped; lowercase host) of the upstream's remote, else of `origin`, else host-local `local:<host>:<sha256 of common dir path>`. Item key = sha256 of identity + full branch name + full object id, first 16 hex. Same key from two folders or two hosts = one row with a list of (host, location) pairs. If two observations of one key disagree on ahead/behind, the row shows the larger and "counts differ by folder". |
| W10 | Privacy (base plan §6 still applies to the collector; the board's own contract): the payload carries repo display name (last path part of the canonical remote, or folder name), branch, PR title, PR URL, commit subject, agent headline, host, and location as a `~`-relative path. Never absolute paths, raw remote URLs, file contents or raw errors. PR titles, subjects and agent headlines are free text and are sent only when config `send_text: true` (default true on the owner's install, documented as private data visible to every tailnet device that can open the dashboard). With `send_text: false` rows show only kind, repo and age. |
| W11 | Size: the scanner builds the payload and measures its serialized UTF-8 bytes; budget 192 KiB per host. Over budget: per group, keep newest-first-within-stale reservation (each group keeps at least 20 rows if it has them), then drop text fields from the oldest rows, then drop rows and report per-group "N not shown". Field caps in characters and bytes: title/subject/headline 120 chars and 480 bytes, branch 100/400, repo 80/320, location 160/640. Server ingest cap 256 KiB, same as the existing ingest. `GET /api/waiting` merges at most 8 hosts and is never read by the readout; the server measures the response with the same serializer it sends with and trims it to 1 MiB the same way (per-group reservation, then text, then rows, with `not_shown` counts). |
| W12 | One validator for the board payload in `usage_core.py`, used by both the scanner (before sending; a failing item becomes one `error` entry, never a failed send) and the server. Item `since` dates are historical and only need to be after 2005-01-01 and not in the future; `scanned_at` uses the existing observation bound. PR URLs are built by the scanner from validated owner, repo and number (`https://github.com/<owner>/<repo>/pull/<n>`) and the server re-builds and compares; anything else is rejected. |
| W13 | Agent flags: config `flagged` is a list of `{file, heading}`. Items are top-level `- ` lines under `## <heading>` until the next `## `. Missing file = `file` error; heading not found = `heading` error (distinct from an empty section, which is zero items). Key = sha256 of file id + the line's first 40 characters after any leading date, so small later edits keep the key. Date from a leading `**YYYY-MM-DD` (local date of the scanning host); undated items sort last. |
| W14 | Out of scope for v1: GitHub Deployments and environment approvals, uncommitted changes, phone widget count, notifications, ignore buttons on the page, any write to the ledger from the board. Noise is handled in private config: `skip` paths and `ignore` item keys. |
| W15 | Runtime stays stdlib-only Python 3.11+, tests pytest. Public repo: examples use `~` paths and generic names; the hygiene test is extended to `docs/design/`. |
| W16 | Ledger source: the scanner runs the owner's ledger CLI as `<command> board --json --clip 160` through the W8 helper (absolute path resolved once, no shell, minimal env, per-call timeout, 1 MiB output cap). Enabled by config `ledger` on ONE host only. `board` only reads (checked 2026-12-17: it loads its cache and writes nothing; 0.18 s on about 18,000 events). It runs in the first half of the deadline with GitHub, deploys and flagged. |
| W17 | Board groups: the ledger's six buckets map to board groups `working`, `needs-you`, `needs-work` (the ledger's `unsorted`), `ideas`, `later`, `done-ish`. Git/PR groups `ready`, `blocked`, `look` stay as they are. Page order: Working on it, Waiting on you (ledger `needs-you` rows, then git `ready` rows), Blocked, Needs a look, Needs work, Ideas and improvements, Later, Probably done. |
| W18 | Size: every ledger row is sent, text clipped by `--clip`. `later` rows marked stale are sent too and fold on the page into one expandable "N old items" line (like the `old_days` fold); when the payload is over budget they are the first ledger rows to lose text, then to be dropped (counted in `not_shown.later`). The ledger source carries the ledger's own per-bucket counts and `stale_later` (later rows with `stale` true), so group headers are right even when rows are trimmed. W11's per-group reservation covers the ledger groups too. |
| W19 | Privacy: ledger text is the most personal data on the board (family, money and health-adjacent notes). The ledger redacts secrets but not personal details. Today every page and GET endpoint answers without a login (`server.py` `do_GET`), and the owner's tailnet includes a test box built to be attacked and a third-party agent's box. So `GET /api/waiting` requires a read key: 32 random bytes as hex (`secrets.token_hex(32)`), generated on the owner's main machine; server config `read_key_sha256` holds its SHA-256 (64 lowercase hex, separate from the ingest token), compared with `hmac.compare_digest` like the ingest token; a missing or malformed value makes only this endpoint answer 503 (fails closed, the rest of the server runs); request header `Authorization: Bearer <key>`; wrong or missing -> 401; no key configured -> the endpoint answers 503 and the panel says the board is not set up. The page asks for the key once, keeps it in `localStorage`, and asks again on 401. `/api/summary`, the readouts and the phone widget are unchanged. Ledger titles and claim notes also follow `send_text`, and items carrying the ledger tag `private` are sent without title or note even when `send_text` is true. |
| W20 | One ledger host wins: if two hosts send ledger rows, the server shows only the rows of the host whose ledger source has the newest `last_ok`. Ledger rows are never merged across hosts (two machines' copies can differ by one sync). |

## 3. Data sources (checked 2026-12-15 on the owner's main machine; gh 2.103.3, git 2.43.0)

- `gh search prs` supports `--author`, `--review-requested`, `--assignee`, `--state`, `--limit` (default 30, so it must be set), `--sort`, `--order`, and JSON fields `repository, number, title, url, createdAt, updatedAt, isDraft`. About 30 open authored PRs today.
- `gh pr checks --json bucket` buckets each check as pass, fail, pending, skipping or cancel.
- `git for-each-ref --format=...%00...` with `%(refname)`, `%(upstream)`, `%(upstream:track)`, `%(push:remotename)`, `%(objectname)`, `%(committerdate:unix)`, `%(subject)` works on 2.43; `[gone]` appears in `upstream:track` when the upstream ref is missing.
- About 84 repos under the home folder at depth 3, about 25 with a branch ahead; one branch appears in 9 folders.
- Agent file: one markdown file with a `## Waiting on <name>` heading, 13 items today, each starting `**YYYY-MM-DD`.

## 4. Design

### 4.1 Scanner config (`~/.config/usage-dashboard/waiting.json`, mode 0600)

```json
{
  "server": "https://dashboard.example.com",
  "token_file": "~/.config/usage-dashboard/token",
  "host": "laptop",
  "roots": [{"path": "~", "depth": 3}],
  "skip": ["~/tmp"],
  "github": true,
  "deploys": [{"name": "site", "checkout": "~/site-prod"}],
  "flagged": [{"file": "~/notes/STATUS.md", "heading": "Waiting on Owner"}],
  "ignore": ["3f9a0c1d2e4b5a67"],
  "send_text": true,
  "stale_days": 14,
  "old_days": 120,
  "interval_s": 300,
  "deadline_s": 90
}
```

Rules: unknown keys rejected; `depth` 1 to 6; `stale_days` 1 to 365 and less than `old_days` (at most 3650); `interval_s` 120 to 3600; `deadline_s` 10 to `interval_s - 10`; at most 20 roots, 50 deploys, 10 flagged files, 500 ignore keys. A bad config sends one `error` item with reason `config` and `--dry-run` exits 1. The ingest token is the same bearer token the collector uses (same host allow-list).

### 4.2 Scan order and fairness

1. Read config, take lock, start the deadline clock.
2. GitHub (if enabled), then deploys, then flagged files, then the ledger (v3), together limited to half of `deadline_s`; whatever of them is not done by then is marked `partial` and keeps its last good items.
3. Repos, with at least the remaining half of the deadline, starting from a cursor saved in the state file, wrapping around, until the deadline. Repos not reached this run keep their last good result and are counted as "not rescanned this run". The cursor guarantees every repo is scanned at least every `ceil(repos / repos_per_run)` runs.
4. Build, validate, size-trim, POST. On POST failure, keep state and exit 0 (the next run retries); `--dry-run` prints and exits 1 on any error.

### 4.3 Payload (`POST /api/waiting/ingest`, `version: 1`)

```json
{"version": 1, "host": "laptop", "scanned_at": 1765850000, "interval_s": 300, "stale_days": 14, "old_days": 120,
 "sources": {"github":  {"state": "ok|partial|failed|off", "last_ok": 1765850000, "reason": null, "truncated": false},
             "repos":   {"state": "partial", "last_ok": 1765849700, "reason": "deadline", "scanned": 61, "total": 84, "skipped": 3},
             "deploys": {"state": "ok", "last_ok": 1765850000, "reason": null},
             "flagged": {"state": "ok", "last_ok": 1765850000, "reason": null}},
 "items": [
   {"kind": "pr", "key": "3f9a0c1d2e4b5a67", "group": "ready|blocked|look",
    "repo": "dashboard", "owner": "example", "number": 12, "url": "https://github.com/example/dashboard/pull/12",
    "title": "fix: ...", "since": 1765000000, "draft": false, "checks": "pass|fail|pending|cancel|skipping|none|unread|unavailable",
    "reasons": ["author", "review-requested"]},
   {"kind": "branch", "key": "...", "group": "...", "repo": "dashboard", "branch": "feat/x",
    "state": "ahead|diverged|gone|no-upstream|detached", "sha": "<40 hex>", "ahead": 3, "behind": 0,
    "subject": "...", "since": 1765000000, "location": "~/dashboard"},
   {"kind": "repo", "key": "...", "group": "look", "repo": "scratch", "state": "no-remote", "location": "~/scratch", "since": 1765000000},
   {"kind": "deploy", "key": "...", "group": "ready", "repo": "site", "behind": 4, "since": 1765000000, "location": "~/site-prod"},
   {"kind": "flagged", "key": "...", "group": "ready", "title": "...", "since": 1765000000},
   {"kind": "ledger", "...": "see section 4.6"},
   {"kind": "error", "key": "...", "source": "github|repos|deploys|flagged|ledger|config", "reason": "config|timeout|gh|git|file|heading|invalid"}],
 "not_shown": {"ready": 0, "blocked": 0, "look": 0, "working": 0, "needs-you": 0, "needs-work": 0, "ideas": 0, "later": 0, "done-ish": 0}}
```

`since`: PR created, newest commit date, deploy checkout's oldest missing commit date, flag date (or null), repo newest commit. `title`/`subject` are omitted when `send_text` is false.

### 4.4 Server

- New table `waiting(host PRIMARY KEY, received_at, payload)`. A new payload replaces the previous one per source: for any source whose new state is `failed` (including a config error, which marks every source failed), the server keeps that source's items from the previous payload and shows the failure. So a bad config edit cannot empty the board.
- `GET /api/waiting` (v3: needs the read key, W19): merges git/PR hosts by key (W9; ledger rows are never merged, W20), groups, sorts (group order per W17; git/PR groups oldest first, undated last; ledger groups by the ledger's own order, the item's `rank`), marks `stale`/`old` with the owner's thresholds from the newest payload that carried them, and lists per-host source states. A host whose `scanned_at` is older than 3x its `interval_s` is shown as "not reporting since ...", and its items stay but are marked as from a silent host.
- Isolation: the new endpoints share nothing with `/api/summary` except the HTTP handler and the token check; an exception in `/api/waiting` returns 500 for that endpoint only.
- Same headers (CSP, nosniff, no-store) as the existing endpoints.

### 4.5 Page

- `app.js` fetches `/api/waiting` separately from `/api/summary`, on the same 30 s refresh, inside its own try/catch: a failure shows "Waiting board unavailable" in its own panel, never the page-wide "server unreachable" message.
- Header: "Waiting on you: 6 ready, 2 blocked, 9 to look at" and per-source scan times; failed or partial sources in a warning line.
- Rows: group, kind tag, title or branch (PR title links to the PR URL), repo, where (host and `~` location; "also in N places" expands), age, STALE, reasons. All text through `textContent`.
- Old-items rows and "also in" lists keep their open/closed state across the 30 s refresh (keyed by item key).
- Layout: on the wide-screen grid the panel spans all columns in a new row after the existing panels, so the Claude panel and the accounts panel stay where they are and above the fold on 3440x1440. Phone width: single column, last. Body text 18 px or more, AA contrast (owner rule).
- Ledger groups (v3): header line "Working 1 · Waiting on you 18 + 6 · Needs work 68 · Ideas 4 · Later 285 (273 old) · Probably done 2". A Working row shows host, the conversation's first 8 session characters, how long it has been claimed, and the claim note. Waiting-on-you ledger rows keep the ledger's order (overdue first). Later shows recent rows plus one expandable "N old items" line (W18). A ledger row shows its project tag and due date when present.
- Read key (v3, W19): the page sends `Authorization: Bearer <key>` on `/api/waiting` only. The key is typed into a password-type input inside the panel, never into a URL or a GET form, and stored in `localStorage` under one name; a "Forget key" button clears it. On 401 the panel clears the stored key, stops its 30 s fetches of `/api/waiting` and asks again; on 503 it shows "Board not set up" and keeps the normal refresh. Neither touches the rest of the page.

### 4.6 Ledger source (v3)

**Prerequisite, in the owner's ledger tool (a separate private repo, not this one).** The scanner depends on this contract:

- L1 Working from claims: a live `claim` mark on an item puts it in `working`. Precedence: done-ish (skipped when the item has a live claim: the claim is direct evidence, done-ish only a guess), then an explicit `board:` tag, then a live claim, then the existing rules. A released or expired claim (the claim's own 6-hour limit) stops counting at once; an explicit `board:working` tag still counts on its own, with its existing 12-hour limit.
- L2 New bucket `ideas`, two ways in. (1) The tag `board:ideas` is a new explicit board tag (added to the board-tag pattern and rank), so like every explicit tag it wins over the ask and due-date rules. (2) The item text starts (case-insensitive) with `IDEA`, `IMPROVEMENT`, `IMPROVE`, `REFACTOR`, `FINE-TUNE`, `FINE TUNE` or `TUNE` (longest first) followed by `:`, `-` or a space. The leading-word rule is checked after the needs-you rules on purpose (an ask or a due item waits on the owner) and before the later rules. An idea keeps its per-row `stale` flag but never moves to `later`.
- L3 `board --json` adds, per row, `claim`: null or `{"host", "session" (first 8 characters), "since" (ISO time), "note"}`; counts include `ideas`; top-level `stale_later` counts later rows with `stale` true; new flag `--clip N` cuts every row's text and claim note to N characters (today the uncut output is about 355 KB and grows with the log). The session-start count line adds `IDEAS n`.
- L4 Tests for `board` in the ledger repo (none exist today): see tests 27 to 30.

**Scanner config:** `"ledger": {"command": "~/bin/ledger"}`; absent means off. Unknown keys rejected.

**Item:**

```json
{"kind": "ledger", "key": "<16 hex, see Key>", "rank": 0, "group": "working|needs-you|needs-work|ideas|later|done-ish",
 "id": "<26-char ULID>", "lkind": "ask|commitment", "title": "...", "project": "example-app", "since": 1765000000,
 "due": "2026-12-20", "overdue": false, "stale": false,
 "claim": {"host": "laptop", "session": "a1b2c3d4", "since": 1765850000, "note": "..."}}
```

Key: first 16 hex characters of sha256 of the string `ledger:` followed by the item's ULID; nothing else goes into it, so the key is stable while the item is open. `rank`: the row's position in its ledger bucket (0 first). Validation: `id` must match the ULID alphabet and length; `project` is the first `project:` tag value, `[a-z0-9-]{1,80}`, else null; `due` is `YYYY-MM-DD` or null; `claim.session` is `[A-Za-z0-9-]{0,8}` (empty is shown as "no session"); `claim.host` follows the host-label rule; title and note follow W11's caps and W19. A claim that fails validation is replaced by null and counted in the source's `bad_claims`; the row stays. Any other failing row becomes one `error` item with source `ledger`; the send still happens.

**Source entry:** `"ledger": {"state": "ok|partial|failed|off", "last_ok": ..., "reason": "missing|exit|timeout|invalid|too-big|deadline|null", "counts": {"working": 1, "needs-you": 18, "needs-work": 68, "ideas": 4, "later": 285, "done-ish": 2}, "stale_later": 273, "bad_claims": 0}`. A failed or partial (not reached before the half deadline, reason `deadline`) ledger source keeps its last good items (W2) and never stops the git/PR sources from sending.

## 5. Test list (written first, synthetic fixtures, temp repos)

Scanner:
1. Temp repo with bare upstream: branch ahead -> `ahead` item with full sha, subject, date; ahead and behind -> `diverged`, group look.
2. Upstream ref deleted -> `gone`, group look, never counted as ready.
3. No upstream, commits not on any remote ref -> `no-upstream`; same commits on a remote ref -> nothing; repo with no remotes at all -> one `no-remote` repo item, not a list of every commit.
4. Linked worktree of the same repo -> scanned once; branch checked out in the worktree appears once.
5. Two clones (ssh and https remotes of the same canonical URL) with the same branch tip -> same key; credentials in a remote URL never appear in the payload (privacy canary).
6. Submodule checkout, symlink to a repo outside the roots, `node_modules`, `skip` path -> not scanned. Shallow and bare repos -> skipped and counted.
7. Detached HEAD on a commit only reachable from HEAD -> `detached` item; detached on a branch tip -> nothing.
8. Fake `git` that hangs -> killed at the per-call timeout, run ends by the deadline, repos not reached keep their last good items, cursor advances; after enough runs every repo has been scanned.
9. Fake `gh`: three searches with an overlapping PR -> one item with two reasons; 201 results -> `truncated` source flag; `gh` missing or exit 1 -> github source `failed`, last good PRs kept; checks buckets map with the stated precedence; PRs older than 30 days -> `unread`.
10. Deploy: checkout behind its upstream by 4 -> `deploy` item with behind 4; in sync -> nothing; checkout path missing -> deploys source error.
11. Flagged: items under heading only, stops at next `## `; heading missing -> `heading` error; empty section -> zero items, source ok; edit after the 40th character keeps the key; undated item sorts last.
12. Env: caller's `GIT_DIR`, `GH_TOKEN`, `GH_HOST=evil.example` -> not seen by the child (fake binaries print their env).
13. Size: 1,000 items with multibyte text -> payload under 192 KiB, every group keeps at least 20 rows, `not_shown` counts correct.
14. Validator: NaN, oversized key, bad URL, unknown kind, future `since` -> that item becomes one `error` item; the send still happens.
15. Bad config (unknown key, `stale_days >= old_days`) -> one config error; `--dry-run` exits 1.
16. `send_text: false` -> no title or subject fields anywhere in the payload.
17. Lock: a second run while one is running exits 0 without scanning.

Server:
18. Ingest: valid payload 200; wrong token 401; host not allowed 403; body over 256 KiB 413; PR URL not matching owner/repo/number 400; non-PR GitHub URL 400.
19. Two hosts with the same key -> one row with both locations; disagreeing ahead counts -> larger shown with the "differ" flag.
20. Host silent for 3x interval -> "not reporting"; its items kept and marked.
21. `GET /api/waiting` raising -> 500 on that endpoint; `/api/summary` unchanged in the same test (isolation).
22. Existing suite still passes untouched, including the schema 1/2 tests and the readout.

Page (browser check, as in the accounts plan):
23. Renders groups, counts, STALE, old-items fold; a title containing `<script>` shows as text.
24. `/api/waiting` returning 500 -> board shows "unavailable", the rest of the page works and does not say the server is unreachable.
25. Claude and accounts panels unchanged and above the fold at 3440x1440; board readable at phone width; open fold survives a refresh.

Hygiene:
26. Hygiene test covers `docs/design/` (no home paths, hostnames, tailnet addresses).

Ledger tool (v3, in the ledger repo, run against a throwaway HOME, never the real log):
27. Live claim -> `working`; after release, and after the claim's time limit, the item returns to its rule bucket.
28. An explicit `board:later` tag beats a live claim.
29. "IDEA: ...", "IMPROVEMENT: ...", "Refactor the ...", "fine tune ..." and a `board:ideas` tag -> `ideas`; a `board:ideas` tag on an ask -> `ideas`; an ask starting "IDEA:" without the tag -> `needs-you`; an idea untouched for 30 days stays in `ideas`; "Ideally we ..." is NOT an idea (word boundary).
30. `--json`: `claim` object on claimed rows, null otherwise; counts include `ideas` and sum to the open-item count; `--clip 160` cuts text and note, never the id.

Scanner (v3):
31. Fake ledger printing all six buckets -> items with mapped groups (`unsorted` -> `needs-work`) and `rank` in ledger order; stale `later` rows sent; `stale_later` and counts copied from the ledger; over budget, stale later rows lose text first, then are dropped and counted.
32. Fake ledger missing, exit 1, hanging, invalid JSON, or over 1 MiB -> ledger source `failed` with the matching reason, last good ledger items kept, git/PR items still sent.
33. Bad ULID or unknown bucket -> that row becomes one `error` item; 5,000-character text -> clipped to the W11 cap; claim with session `no-session` or a bad host -> row kept, claim null, `bad_claims` 1; the send still happens.
34. `send_text: false` -> no ledger title or claim note anywhere; tag `private` -> no title or note even with `send_text: true`.
35. Fake ledger prints its environment -> only the W8 variables are present.

Server and page (v3):
36. Two hosts both send ledger rows -> only the rows of the host with the newest ledger `last_ok`, no duplicates. `GET /api/waiting` with no key or a wrong key -> 401; no key configured -> 503; `/api/summary` still answers without a key.
37. Page shows the eight groups in the W17 order; a Working row shows host, conversation, age and note; a `<script>` ledger title renders as text; the old-Later line shows the count and expands to the rows; on 401 the panel asks for the key and the rest of the page keeps working.
38. Ledger source failed -> ledger groups show last good rows and a warning; git/PR groups unchanged.

## 6. Rollout

0. Ledger tool first (L1 to L4, tests 27 to 30), in its own repo; copy it to every machine that runs it and confirm the copies match.
1. Build on branch `feat/waiting-board`, tests first.
2. Add `waiting.py` and its timer/service units to `install.sh`'s file list.
3. Deploy the server first, check `/api/summary` is unchanged and `/api/waiting` answers 503 (no read key yet). Generate the read key on the main machine (W19), put its SHA-256 in the server config, restart, check `/api/waiting` answers 401 without the key and an empty list with it, then enter the key in the page once per browser.
4. Tag the running server release before deploying (`git tag pre-waiting-board`). Install the scanner on the main machine (`github: true`), run `--dry-run`, read the output, then enable the timer. Then the laptop (`github: false`).
5. Check the page, then show the owner. Rollback: stop and disable the scanner timers, reinstall the tagged previous server release with `install.sh`, restart the server, and check `/api/summary` and the phone widget still answer. The server is never left stopped: it also serves the Claude numbers, accounts, readouts and widget.

## 7. Known limits

- Ahead/behind and deploy counts are as of the last `git fetch` in each repo; the scanner never fetches (W3, W8). A branch pushed from another machine shows as unpushed until fetched there.
- Squash-merged branches whose upstream still exists show as `ahead` or `diverged` until the branch is deleted; when the upstream was deleted they show as `gone` under "Needs a look", not as ready.
- Deploy detection covers only projects listed in `deploys` whose deployed copy is a local git checkout.
- Freshness: a source is rescanned every `interval_s` (5 min), but with many repos the cursor may need several runs to cover all of them, so one repo's row can be up to a few intervals old. The panel shows each source's last good scan and repo coverage ("61 of 84 rescanned this run") instead of promising a fixed age.
- More than 200 open PRs per search: the oldest 200 are shown and the source is flagged `truncated`.
- With `send_text: false`, branch names, `~` locations and PR URLs are still sent; the dashboard is reachable only on the owner's tailnet.
- An agent-flag edit inside its first 40 characters creates a new key (the old row disappears, the new one appears).
- Working shows only items an agent claimed. A conversation that works without claiming shows nothing; making agents claim first is a separate plan.
- The conversation is shown as its first 8 session characters, not a friendly name.
- Ledger rows are as fresh as the last scan (5 minutes) and, on a machine other than the main one, as its last ledger sync.
- Ledger tool (L1 to L4 built 2026-12-17, ledger repo commit 9bd9d16): one event carrying both an expired `board:working` tag and another board tag counts as untagged (the existing no-walk-back rule); a claim note whose `source` is not an object would crash `board --json` (none exist; claims are written only by `ledger claim`); test coverage lacks exact 6 h / 12 h boundaries, done-ish over claim, claim over an inferred idea, and recall showing claims.
- The 273 old Later items stay old until a separate cleanup pass. The Ideas group depends on a leading word or a tag; ideas worded otherwise land in Needs work or Later.

- Server (part 2 build reviews, 2026-12-18): a delayed older report can replace a newer one from the same host (the existing usage ingest behaves the same); rows of different kinds merge only on a 64-bit key collision; any holder of the shared ingest token can report as another allowed host (inherited from the base plan); a branch listed in over 1,000 folders can push rows past the 20-row floor; the trim's byte count leaves out the comma between rows (it trims slightly more than needed); the Bearer scheme is case-sensitive, as in the existing ingest; a config-error item is trusted to come only with every source failed (the scanner sends it only that way); a merge exception during ingest drops the connection instead of answering 500 (validated payloads cannot reach it).
- Page (part 3 build reviews, 2026-12-18): install copies the scanner and its timer but does not enable the timer (rollout step 4 says enable it after reading `--dry-run`); install's dry run checks the collector, not `waiting.py`; pressing Forget key while a board fetch is in flight can redraw the rows once; a JSON array from `/api/waiting` renders as an empty board instead of "unavailable"; the key input lets a browser offer to save the key as a password; reopening a fold shows its rows as of the last render (up to 30 s old). Also from review 2: with no stored key the page never asks the server, so an unconfigured board shows the key prompt until a key is typed (then "Board not set up"); Forget key is hidden until a successful load; the page's GitHub-link check is looser than the server's PR-URL check (the server's is the one enforced); the scanner service allows 180 s, above the 90 s scan deadline plus the 10 s send, as a safety net; `waiting.py` is also copied on server-only installs (harmless).

## Change log

- Build, part 3 (page, installer, timer), 2026-12-18: Grok built it; Claude added `waiting.py` to the installer (rollout step 2) and ran browser checks 23-25, 37, 38. Review 1 Ziggy (FIX): 2 confirmed and fixed (the panel's span rule lost to a more specific column-1 rule; the Later fold and header used `old`, which the server sends false for ledger rows, so they now use the ledger's `stale` and `stale_later`); rejected: full session shown (the validator caps it at 8 characters), timer not enabled (rollout step 4 enables it by hand after the dry run); LOWs in section 7. Review 2 Codex (FIX): both fixes LANDED; 1 HIGH and 2 MED confirmed and fixed: the timer used `OnUnitActiveSec=` alone, which never fires before the service first runs (checked on systemd 255: no next run), now `OnCalendar=*:0/5` like the collector; the browser fixture was hand-made and differed from what the server sends (it hid the Later bug), now built by the real validator and projection from two synthetic machine reports; its test no longer rewrites the committed fixture. Rejected: `send_text: false` still shows branches and locations (already a known limit). Also found on live data and fixed: claims from capitalised hostnames were dropped as bad, so Working never showed which agent. No third review: the round-2 fixes are a one-line timer change verified live and test fixtures verified in the browser.
- Build, part 2 (server), 2026-12-18: Grok built it; review 1 Ziggy (FIX: 2 MED confirmed and fixed: cross-host merge regroups diverged rows; trim drops oldest rows first across groups, stale Later first), review 2 Codex (FIX: 2 HIGH and 3 MED confirmed and fixed: installer copies `waiting_board.py`; failed and partial sources keep rows they did not bring again; every folder in `locations` kept; ledger rows keep the ledger's own `stale`; a host with its ledger `off` never wins W20 and only the winner's ledger `not_shown` counts). Review 3 Gemini Neon (verification, FIX): all five round-2 fixes LANDED, no regressions; 2 confirmed and fixed (a failed or partial source keeps its stored last good time when the scanner reports none; a config error keeps an `off` source off); rejected: mixed ledger/git sort keys (the validator keeps ledger and git groups disjoint). Rejected findings and accepted limits are in section 7.
- v3.1 2026-12-17: found in live use, a live claim now overrides the done-ish guess (a progress note had made the sweep propose an in-progress job as done, hiding it from Working). Ledger commit 8568cfb, test 27b. Installed with the owner's OK after the two-review cap, no third review.
- v3 verification 2026-12-17 (round 2 of 2; Grok timed out, Gemini Neon ran it, FIX): all round-1 items landed except two partial ones, now finished (old-Later wording in 4.5; read key in 4.5 and rollout). New MEDs fixed: page handling of the read key (password input, Bearer header, 401 vs 503, no URL), rollout step 3, key generation and constant-time compare failing closed, ledger `partial` state. No further review round.
- v3 review 2026-12-17 (Grok, FIX): stale Later rows now sent and folded, not dropped (HIGH); a bad claim no longer turns a row into an error (HIGH); ledger added to the scan order; payload, sort and group lists cover the ledger groups; `board:ideas` is an explicit tag that beats the ask rule; read key on `GET /api/waiting` because ledger text is personal and the page has no login (MED, upgraded to a fix after checking who is on the tailnet); `IMPROVEMENT` matched before `IMPROVE`; test 33 requires clipping; `stale_later` defined; board:working tag vs claim expiry spelled out. Rejected: "ledger key never defined" (it was; the review tool's secret filter blanked that line). Panel renamed "Your tasks".
- v3 2026-12-17: owner widened the scope to his whole to-do list (option A plus B). Added the ledger source (W16 to W20, section 4.6): ledger `board` prerequisite (claims drive Working, new Ideas bucket, `claim` in JSON, `--clip`), six ledger groups and page order, stale-Later rows counted not sent, `private` tag, one ledger host wins, tests 27 to 38, rollout step 0, limits.

- v2.1 2026-12-15: after round-2 verification review (Codex, REWORK on two new HIGH issues). Scanner must send through the collector's opener (no proxy, no redirect, HTTPS) so the shared token cannot leak; rollback restores the previous server instead of stopping it; destination = push ref, not upstream; absolute common dir; worktree HEADs; server-side 1 MiB response trim; GitHub/deploys/flagged limited to half the deadline; checks-to-group mapping and `skipping`; thresholds and full sha in the payload; failed sources keep last good items on the server; freshness, 200-PR, privacy and flag-key limits recorded.
- v2 2026-12-15: after outside plan review (Codex, REWORK). Separate scanner, endpoints and table instead of schema 3 in the collector snapshot (fixes the schema, accounts-loss, D7 timing, readout-size and collector-validation findings). Added review-requested and assignee PR searches, explicit limits and truncation detection, checks mapping, groups (ready/blocked/look), opt-in deploy check, gone/diverged/no-remote/detached states, worktree and submodule rules, canonical dedupe identity, last-good per source, cursor fairness, byte budgets with per-group reservation, minimal child env with transports denied, built-and-checked PR URLs, `send_text` privacy switch, heading-missing error, page isolation and layout, server-first rollout. Removed the copy-push command.
- v1 2026-12-15: first draft.
