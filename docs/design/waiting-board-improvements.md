# Task board: three improvements (plan and test list)

Status: v3.1, 2026-12-18, plan reviews 1 (Ziggy), 2 (Codex) and 3 (Grok, verification) fixes applied. Ready to build. Extends `docs/design/waiting-board.md` (v3, built 2026-12-18; the "board plan"). Everything in the board plan stays in force unless this document says otherwise. Not built yet.

## 1. Goal

The owner's words, 2026-12-15: "I get lost about what's going on ... I'll forget this project's just waiting on me to merge it or push it. It just sits there forever until all of a sudden I do like an audit and find out that it's sitting there." 2026-12-17: "the dashboard that shows all my tasks that I have going on in what agents working on what and what needs. what needs worked on, what's waiting on me, and what's waiting on the next idea, or improvements, or fine tuning, or refactoring." 2026-12-18: "look at it and figure out three improvements that we can do to it to make it better."

The built board finds nearly everything (the byte trim, W11, can still hide rows). The first live read showed it now has the opposite problem: too much to read, so finding what needs him is still an audit, and he still has to remember to open the page. The groups that answer "what agents working on what" (Working, from ledger claims) and "the next idea, or improvements" (Needs work, Ideas) stay as built: the live read showed no problem there. The noise is in the git groups and the 65-row "Waiting on you" section, and the items that "sit there forever" are the oldest ones, so the three improvements put the right few rows in front, cut what has to be read, and bring the board to him instead of waiting for an audit.

## 2. Evidence (first live scan, owner's main machine, 2026-12-18; counts only)

| Measure | Value |
|---|---|
| Rows on the board | 571 |
| Rows visible with the v3 folds (git `old`, stale Later) | 212 |
| "Waiting on you" rows (ledger asks + git ready) | 18 + 47 = 65 |
| Overdue ledger asks among them | 4, shown in ledger order among 65 rows |
| Ready git rows older than `stale_days` (14) | 29 of 47 |
| Blocked PRs older than 14 days | 15 of 15 (oldest 511 days) |
| "Needs a look" rows older than 14 days | 109 of 128 (67 never-pushed branches, 22 repos without a remote) |
| Git rows from the single noisiest repo | 39 (54 repos in all) |
| Visible rows if stale git rows also fold | 147 |
| Response size | 234 KB every 30 s refresh |

## 3. Decisions

| # | Decision |
|---|---|
| I1 | **Do next.** The server ranks up to 5 rows the owner should act on first and returns their keys as `next` in `GET /api/waiting`. One slot always goes to the oldest item waiting on him (any age), so the things that "sit there forever" come to the front one at a time until he finishes, closes or ignores them. The page shows them as a strip at the top of the panel, each with one plain reason. Ranking is code, not a model (section 4.1). |
| I2 | **Less to read.** In the git groups (Ready, Blocked, Needs a look) the page folds rows marked `stale` into one expandable "N older than 14 days (oldest D days)" line (every `old` row is also `stale`, since the board config requires `stale_days` < `old_days`; this replaces the v3 `old` fold for git groups); then, separately in the shown list and in the opened fold, at most 3 rows per repo, the rest behind "N more in <repo>". Page only; counts and the server are unchanged. |
| I3 | **Daily nudge.** A small stdlib program, `dashboard/waiting_nudge.py`, run once a day by a user timer on the owner's main machine, reads `GET /api/waiting` with the read key and sends a short message to his phone through a configured command. It sends only when something new is in Do next or newly overdue, plus one summary a week; by default the message carries counts and reasons only, no names. Read-only like the board (W3). Installed but not enabled; enabling is the owner's call. |
| I4 | No new data sources, no writes to the ledger or any repo, no new dependencies. Public repo rules unchanged (board plan W15). |
| I5 | Out of scope: agents claiming work automatically (the board plan's known limit about Working), a count on the phone widget, per-host ingest tokens, ignore/snooze buttons, actions on the page. Each is a separate plan. Ignore buttons were weighed as the third improvement (plan review 1) and not chosen: they need a write path the board plan rules out (W3, W14), and the private `ignore` keys already drop an item (a branch key changes with each new commit, W9, so a branch may need ignoring again). |

## 4. Design

### 4.1 Do next (I1)

- `waiting_board.next_up(board, limit=5)`, pure, runs in `board_view` after marking and sorting on the view being built (it needs `groups`, `hosts` for source states, and `generated_at` as `now`, the same clock as each row's `age_days`).
- Eligible rows, for every tier and the oldest slot: `silent` false (the per-row flag `board_view` already sets: every host reporting the row is silent, board plan 4.4), and the row's source (`source_of(row)`) not `failed` on every host that reports it (`merge_sources` keeps a failed source's last good rows, which may be done already). Both apply to ledger rows too.
- Tiers, in order:
  1. Ledger `needs-you` rows with `overdue` true, in ledger order.
  2. Ledger `needs-you` rows, not overdue, whose `due` (`YYYY-MM-DD`) is between today and today + 3 days inclusive, comparing dates only, today being the server's local date at `now`.
  3. Ready rows of kind `pr`, not draft, checks `pass` or `none`, not `stale`, oldest first.
  4. Rows of kind `deploy` (merged, not deployed), oldest first.
  5. Ready rows of kind `branch` with state `ahead`, not `stale`, oldest first.
  6. Remaining ledger `needs-you` rows, in ledger order.
- Oldest slot: among eligible rows of kind `pr`, `branch` or `deploy` in `ready` or `blocked` with a numeric `since` above 0 (any age, `stale` and `old` included), the one with the smallest `since`, ties by key. `flagged` rows and undated rows never take it.
- Fill: the first 4 tier rows; then the oldest-slot row if it is not already listed; then more tier rows until `limit`. A row appears once. Fewer candidates give fewer keys; none gives `[]`.
- Response: `"next": [{"key": "...", "why": "overdue"}]`, at most 5; a `due-soon` entry also carries `"days"` (0 to 3, due date minus the server's local date), so the page never does date math in the browser's time zone. Codes: `overdue`, `due-soon`, `pr-ready`, `not-deployed`, `unpushed`, `waiting`, `oldest`. `next` is computed before the byte trim; `render` then drops any key whose row the trim removed and does not refill (the trim only runs above 1 MB; the live response is 234 KB). The empty-store return in `board_view` also carries `"next": []`.
- Page: a "Do next" strip above the groups. Each entry shows a name, a place and the reason in words, built only from fields of that same row in the response (and the entry's `days`). Name: `title`, else `branch`, else "PR #<number>", else the kind ("ledger item", "deploy"), since the trim and `private` can remove text. Place: `repo`, else `project`, else nothing.

| `why` | Words | Fields |
|---|---|---|
| `overdue` | "overdue since <due>" (or "overdue" with no `due`) | `due` |
| `due-soon` | "due today" or "due in N days" | `days` of the `next` entry |
| `pr-ready` | "PR #<number>, checks pass" or "PR #<number>, no checks" | `number`, `checks` |
| `not-deployed` | "<behind> commits not deployed" | `behind` |
| `unpushed` | "<ahead> commits not pushed, <age_days> days" | `ahead`, `age_days` |
| `waiting` | "waiting on you, <age_days> days" | `age_days` |
| `oldest` | "sitting <age_days> days (<state>): finish, close or ignore", state = "draft", "checks failing", "checks pending" or "checks pass" for a PR, "not pushed" for a branch, "not deployed" for a deploy; a blocked PR never reads as ready | `age_days`, `kind`, `draft`, `checks` |

- PR entries link to the PR, as in the groups. The rows also stay in their groups. Empty `next` hides the strip and leaves the groups unchanged. All text through `textContent`.

### 4.2 Less to read (I2)

- Git rows only (`ready`, `blocked`, `look`), including the git `ready` rows shown inside the "Waiting on you" section. Rows without a `repo` (`flagged`) are never capped. Ledger rows, including `needs-you` rows in that section, are never folded or capped by this; ledger groups keep the v3 behavior (Later folds by the ledger's `stale`).
- Step 1, fold: in each git group, rows with `stale` true go behind one expander: "N older than <stale_days> days (oldest D days)". Every `old` row is also `stale` (config rule `stale_days` < `old_days`), so this fold replaces the v3 `old` fold for git rows.
- Step 2, cap: applied separately to the shown list and to the list inside the opened fold. In each list, the first 3 rows of each repo (by the group's order, grouping on the row's `repo` value) show; the rest of that repo go behind "N more in <repo>", where N is exactly that repo's hidden rows in that list.
- Open/closed state is kept like the v3 folds (`tasksFold`, `localStorage`, survives the 30 s refresh): the stale fold under `fold:<group>`, each cap expander under `cap:<group>:<list>:<repo>` (list = `shown` or `fold`), so each toggles on its own.
- Group headers and the counts line are unchanged (totals). The Do next strip is above all of it.

### 4.3 Daily nudge (I3)

- Config, private: `~/.config/usage-dashboard/nudge.json`, validated strictly before anything else. Unknown keys, wrong types or bad values -> config error.
  - `server`: an origin only: `collector.validate_url` passes and the path is empty or `/`.
  - `read_key_file`: path to a file holding the read key; the key must be 64 lowercase hex (W19).
  - `notify_command`: absolute path to a program that takes the message on stdin and delivers it to the owner's phone.
  - `detail`: `counts` (default), `names` or `titles` (strings only).
  - `weekly_day`: `mon` to `sun` (default `sun`).
- File trust, every run, before any request: the config and key files, and the state file when it exists, must each be a regular file (`lstat`, so a symlink fails), owned by the running user, with no group or other permission bits. `notify_command` must be a regular executable file, not a symlink, owned by the running user or root and not group- or other-writable, and so must every directory from `/` down to it. Any failure -> config error.
- Fetch: `collector.validate_url(server)` first, then `collector.urlopen` (proxies off, redirects refused) on `<server>/api/waiting` with `Authorization: Bearer <key>`, 15 s timeout. Proxy variables, a redirect or credentials in the URL never change where the key goes. The key is never read from argv or the environment and never printed. Failures are logged as the cause only (HTTP status or exception class name): no traceback, headers or key.
- Response check: a 200 whose JSON lacks `groups` (object), `next` (list) or `generated_at` (number) is a bad response.
- Trigger pairs: `(key, why)` for every `next` entry, plus `(key, "overdue")` for every eligible (4.1) ledger `needs-you` row with `overdue` true. A due-soon item that turns overdue is a new pair. The summary line uses the "Waiting on you" count (`counts` of `needs-you` + `ready`) and the number of those overdue rows.
- Seen pairs: state keeps `seen`, the pairs already shown on the phone. Each completed run (send or quiet; not a dry run) first drops from `seen` every pair not in the current trigger set, so a pair that leaves and later comes back is new again.
- When it sends: a trigger pair not in `seen`; or the machine's local weekday is `weekly_day` and the last send was 6 or more days ago (or never). A catch-up run on another weekday never sends the weekly summary. Otherwise it sends nothing (a quiet day is a quiet phone).
- Message, plain text, at most 600 characters (Python characters, Unicode included):
  - Line 1: `Task board: 65 waiting on you, 4 overdue.`
  - Then up to 3 new pairs (in `next` order, then overdue), one line each; a weekly summary with nothing new lists the first 3 `next` entries.
  - `detail: counts`: each line is the reason words only (4.1 table, numbers included); no repo, project, title or URL.
  - `detail: names`: adds the place (repo or project, clipped to 40) and the `server` URL as the last line.
  - `detail: titles`: also adds the name (4.1), clipped to 60.
  - A ledger row with no title (a `private` row, or one the trim cut) shows reason words only at every level, never its project.
  - More new pairs than lines: `+N more new on the board.`
  - Over 600 characters: drop the URL, then the last entry lines, until it fits.
  - Only the pairs on the lines shown join `seen`; the rest stay new for the next run. First run (no state file): every pair is new.
- State, private: `~/.local/state/usage-dashboard/nudge.json` with `seen`, `last_sent`, `outage_since`, `last_error_line`. Written atomically (0600 temp file in the same directory, then rename). A malformed state file -> config error, so a broken file never floods the phone. One run at a time: exclusive `flock` on `nudge.lock` in the state directory; a run that cannot take it exits 0 and does nothing.
- Errors: 401 -> "Task board: read key rejected". 500, 503, network error, bad JSON or bad response -> "Task board unreachable since <outage_since, local time>"; `outage_since` is set by the first failure and cleared by the next good fetch. At most one error line per 24 h across all causes; `last_error_line` is set only when `notify_command` exits 0. Error lines carry no name, place or key. Config error -> exit 2, nothing fetched or sent.
- `notify_command` runs without a shell, in its own process group, environment `PATH=/usr/bin:/bin`, `HOME`, `LANG`, stdin the message, stdout and stderr discarded, 20 s timeout; on timeout the whole group is killed. Non-zero exit or timeout -> logged as the exit code only, state not updated, the next run tries again.
- `--dry-run` fetches and prints the message it would send; it runs no command and writes no state. Exit 0 when it would send, 3 when it would stay quiet.
- Units: `usage-waiting-nudge.service` (oneshot) and `usage-waiting-nudge.timer` (`OnCalendar=*-*-* 09:00`, `Persistent=true`, a clock schedule like the collector's). `install.sh` installs them with the collector part (its runtime copy list gains `waiting_nudge.py`) and does not enable them; uninstall removes the units and leaves the private config and state.
- Privacy: the message leaves through the owner's phone channel (a third-party chat service). Ledger titles and project names are personal (board plan W19), so the default sends counts and reasons only; names and titles are opt-in in the owner's private config.

## 5. Test list (written first)

Each test must fail on code that has the bug it names.

Do next (server, `test_waiting_server.py`, calling `next_up` and `render`):
1. Order: one row per tier plus a separate oldest row, `limit` 7 -> tiers 1 to 4, then the oldest row (`oldest`), then tiers 5 and 6. A tier-1 overdue row ranks above an older tier-3 PR. Same-tier ties: two ledger rows by `rank`; two PRs with the same `since` by key.
2. Exclusions: a draft PR, a PR with checks `fail`, a `stale` PR and a `stale` branch never appear in tiers 3 to 5; a `silent` row and a row whose source is `failed` on every reporting host never appear anywhere, and are skipped before the limit (6 candidates with 2 excluded -> 4 keys); a `flagged` row never takes tiers 3 to 5 (wrong kind) or the oldest slot; an undated PR or branch stays in its tier, sorted last, and never takes the oldest slot.
3. Limit 5; fewer candidates -> fewer keys; no candidates -> `[]`; an empty store renders `"next": []`.
4. Oldest slot: 6 tier rows and a 511-day blocked PR -> 4 tier rows then the PR; when the oldest row is already a tier row it is listed once and slot 5 comes from the tiers; a `look` row never takes it.
5. Trim: a budget that removes a `next` row -> `next` lists only keys left in the groups, no refill; a text-only trim of a selected row keeps it listed.
6. `due-soon`: due today -> `days` 0; due in 3 days -> 3; due in 4 days -> not listed; the server's local date at `now`, not UTC (a `now` at 23:30 local that is already tomorrow in UTC).

Page (browser check on fixtures built by the real projection; variants: all seven reasons with a `<script>` title on a strip row; empty `next`; `stale_days` 30; 5 fresh and 5 stale rows of one repo; four ledger asks sharing a project; a title-less ledger row; a deploy row; a `flagged` row):
7. Strip in `next` order; each reason's words and numbers match the 4.1 table for that row; the blocked oldest PR reads with its state, never as ready; the `<script>` title shows as text; a PR entry links to the PR; each entry's key is a row in its group; name and place fallbacks for the title-less and deploy rows; empty `next` hides the strip and the groups render as before.
8. Each git group shows "N older than <stale_days> days (oldest D days)" with the fixture's threshold and N equal to its stale rows; ledger groups and the four same-project ledger asks are never folded or capped.
9. Fold before cap: the repo with 5 fresh and 5 stale rows shows 3 fresh and "2 more in <repo>"; the opened fold shows 3 stale and "2 more in <repo>"; each "N more" equals that repo's hidden rows in that list; the `flagged` row is never capped.
10. The stale fold and two cap expanders of different repos toggle independently and each keeps its state across the 30 s refresh; header counts unchanged.

Nudge (`test_waiting_nudge.py`, fake server, fake `notify_command`, temp HOME, injected clock):
11. Pairs: a new overdue pair -> sends; same pairs next day -> quiet; a due-soon key that turns overdue -> sends; a pair absent for one run and then back -> sends; a silent overdue row and an overdue row outside `needs-you` -> never a trigger or in the count.
12. Weekly: on `weekly_day` with the last send 6 days ago -> sends; 5 days ago -> quiet; another weekday, 8 days ago -> quiet.
13. Message: default `detail` -> no repo, project, title or URL anywhere; `names` -> places clipped to 40 and the URL; `titles` -> names clipped to 60; a title-less ledger row with a project -> no project at any level; maximum-length Unicode fields at `titles` -> at most 600 characters, URL dropped first, then last lines; 5 new pairs -> 3 lines and "+2 more new on the board.", only those 3 join `seen`, the next run shows the other 2.
14. Errors: 401 -> one line; a network error 2 h later -> nothing; after 24 h -> one "unreachable since" line carrying the first failure's time; HTTP 500 and a 200 without `next` -> unreachable; a good fetch clears `outage_since`; an error line whose send fails leaves `last_error_line` unchanged.
15. Config errors -> exit 2, nothing fetched, `notify_command` never runs: unknown key; `"detail": true`; `"weekly_day": "funday"`; a 63-character or uppercase key; group-readable key file; symlinked key file; config owned by another user (stubbed owner check); group-writable `notify_command`; `notify_command` in a group-writable directory; non-executable `notify_command`; malformed state file.
16. `notify_command` exit 1 or timeout -> state unchanged, next run sends again; a notifier that starts a child and sleeps -> the child is killed too; a notifier echoing stdin to stderr -> none of it in the nudge's output or log; no shell (a message containing `$(...)` and `;` arrives byte for byte).
17. The key never appears in argv, the notifier's environment, stdout, stderr or the log, including when the fetch raises; a server URL with a path, credentials or plain HTTP to a non-loopback host -> refused before any request; a 302 -> not followed, counted as unreachable; `HTTPS_PROXY` set -> ignored.
18. `--dry-run`: no command, state file byte for byte unchanged; exit 0 or 3 as stated. A run started while another holds the lock -> exit 0, no fetch, no send.

Installer and hygiene:
19. An isolated collector install copies `waiting_nudge.py`; the installed copy runs `--dry-run` against a fake server; the timer is installed and not enabled; uninstall removes the units and leaves the private config and state; units test covers `OnCalendar`, `Persistent=true`, oneshot; hygiene test passes.
20. Existing suite unchanged.

## 6. Rollout

1. Build on a branch from the built board, tests first, I1 then I2 then I3.
2. Deploy the server change (I1) with the board's own rollout; check `next` in `GET /api/waiting` against the live board.
3. Install the page (I1, I2); browser check on the live board at 3440x1440 and phone width.
4. Only after the owner says yes to the destination (which phone channel), the `detail` level and the 09:00 schedule: on the main machine write the private `notify_command` wrapper outside this repo (mode 0700; its chat credentials come from the owner's secret store, Infisical, at run time, never from `nudge.json` or this repo), write `nudge.json` and the key file (0600), run `waiting_nudge.py --dry-run`, show him the message, then enable the timer.

## 7. Known limits

- Do next is a fixed ranking; it cannot know that a passing PR is one the owner abandoned. Abandoned items still need closing at the source (or the board plan's `ignore` keys).
- The 3-day due-soon window and the 3-per-repo cap are constants in v1.
- The nudge runs on one machine; if it is off at 09:00, `Persistent=true` sends at next boot or login.
- The nudge message passes through a third-party chat service (section 4.3); titles are off unless the owner turns them on.
- `notify_command` exit 0 is taken as delivered; a channel that accepts and drops a message is not detected.
- The per-repo cap groups on the `repo` display name, so two repos with the same last name part share one cap and one expander.
- The oldest slot shows the same item every day until it is finished, closed or added to `ignore`; that is the point, but an abandoned item needs that one action.
- A `partial` source's kept rows (not re-sent by the last scan) can still be recommended; only fully `failed` sources are excluded.
- Nudge: `notify_command` exit 0 counts as delivered; the weekly summary also goes out on an empty board ("0 waiting on you"); after the state file is lost, current pairs replay 3 a day (at most about 9 pairs); a dry run takes no lock; a malformed state file stops the nudge (exit 2, journal only) until fixed; a lock file that cannot be opened exits 1; no folder on the notifier's path may be a symlink, so `/bin/...` on a merged-usr system must be written `/usr/bin/...`; the atomic-replace test checks the result, not the rename.
- `collector.validate_url` (the collector and scanner) also accepts a percent-escaped host such as `host%3A8443`, which urllib unquotes into a port; the nudge refuses `%`, the collector does not yet. The URL comes only from the owner's private config.
- Do next trusts the ingest validator: a row in `needs-you` is always a ledger row, a PR always has a boolean `draft`, a key appears in one group only, and `stale_days` < `old_days`. The page drops a `next` entry with an unknown `why` or a missing row rather than guessing.

## Change log

- v1 2026-12-18: first draft, from the first live read of the built board.
- v2 2026-12-18: plan review 1 (Ziggy, FIX). Fixed: silent rows defined by the row's `silent` flag in every tier (HIGH); fold before cap, cap per list, "+N" defined (HIGH); oldest slot added to Do next so the oldest items reach the front (drift: "sits there forever"); full 2026-12-17 quote and why Working/Ideas stay as built; due-soon date-only with server-sent `days`; reason words per code from row fields; fold membership (`stale` covers `old`); nudge stored keys, weekly day and catch-up rule, one error line per 24 h across causes; `lstat`/owner/mode checks on config, key file and `notify_command`; no traceback or key in logs; `send_titles` default false; tests 1-18 tightened. Not taken: ignore buttons as the third improvement (needs a write path, W3/W14); expander key by canonical repo (display-name sharing is cosmetic, known limit).
- v3 2026-12-18: plan review 2 (Codex, FIX). Fixed, nudge: trigger on `(key, why)` pairs so due-soon turning overdue alerts (HIGH); only shown pairs join `seen`, "+N more new", pairs pruned when absent (HIGH); `detail` levels with counts-only default, no project for title-less rows (HIGH); `validate_url` before the key is attached, origin-only server (HIGH); notifier directory chain, executable, no symlink, fixed PATH (HIGH); strict config types and key format; atomic state, `flock`, malformed state, dry run writes nothing; `outage_since`, 500 and bad responses, error line counted only when delivered; notifier process group killed and output discarded; overdue population = tier-1 rows; 600-character drop order; enabling needs the owner's yes, credentials from Infisical. Fixed, Do next and page: rows from failed sources excluded; eligible kinds named, `flagged` and undated rows out of the oldest slot and caps; oldest words carry the PR's state; name and place fallbacks; empty store `next: []`; separate fold and cap keys. Tests rebuilt (1 to 19). LOW wording on "finds everything" and `ignore` keys qualified.
- v3.1 2026-12-18: plan review 3 (Grok, verification only, FIX). Fixed: the state-file trust check applies only when the file exists (first run and dry run have none); test 2 matches 4.1 (undated rows stay in their tier, sorted last, out of the oldest slot). Rejected: "undated rows not excluded from caps" (review 2 asked to exempt repoless rows, which v3 does). No further review round on the plan; the build gets its own code reviews.
- Build 2026-12-18 (I1, I2): `next_up` takes the board view; the cap fold reads "N more in <repo>". Code review 1 (Ziggy, FIX): 2 MED hardened (a PR without a boolean `draft` and a row without places, both blocked by the validator and the merge, now fail closed); tests added for the oldest slot's key, deploy and branch oldest rows, rows without places, and a budget that empties `next`; LOWs to known limits.
- Code review 2 (Codex, FIX) on I1/I2: MED a failed host's cached PR could win the merge over a healthy host's newer copy, now healthy observations merge first (test both host orders); MED the oldest slot's words now name each checks state; LOW the review-1 `draft` change failed open, reverted to `draft is False` (review 1's MED pointed the wrong way); strip moved above the counts line; long repo names wrap in fold buttons; tests for slot five from the tiers, ledger rank order through the real view, a title-less ask in the strip, two capped repos toggling independently. Max review rounds reached for I1/I2; browser check 26/26.
- Build 2026-12-18 (I3, nudge): an Opus builder agent built `waiting_nudge.py`, units and installer changes (72 tests, 29 injected bugs each caught); Claude read it end to end and aligned its checks-state words with the page. Code review 1 (Ziggy, FIX; sent in two parts, 60K limit): Ziggy withdrew 2 of its MEDs after reading the tests; fixed: an overdue ask with no reporting host never triggers (matches Do next); the weekly rule counts local calendar days (a 09:00 timer firing seconds early skipped a week); tests for port 0, a relative key path, duplicate `next` entries, a trimmed row. Rejected: no install test (it is in `test_round1_install.py`). Code review 2 (Codex, FIX): fixed: a percent-escaped host (`host%3A8443`) passed the origin check while urllib connected to the escaped port, now `%` is refused; the state is staged before the notifier runs, so a disk that cannot take it stops the send instead of repeating it daily; state times out of the platform range are a config error; the proxy test now starts a fresh interpreter with every proxy variable set. Each fix was mutation-checked. Max review rounds reached for I3.
