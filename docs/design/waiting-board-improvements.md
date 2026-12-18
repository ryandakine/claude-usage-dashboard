# Task board: three improvements (plan and test list)

Status: v2, 2026-12-18, plan review 1 (Ziggy) fixes applied; plan review 2 next. Extends `docs/design/waiting-board.md` (v3, built 2026-12-18; the "board plan"). Everything in the board plan stays in force unless this document says otherwise. Not built yet.

## 1. Goal

The owner's words, 2026-12-15: "I get lost about what's going on ... I'll forget this project's just waiting on me to merge it or push it. It just sits there forever until all of a sudden I do like an audit and find out that it's sitting there." 2026-12-17: "the dashboard that shows all my tasks that I have going on in what agents working on what and what needs. what needs worked on, what's waiting on me, and what's waiting on the next idea, or improvements, or fine tuning, or refactoring." 2026-12-18: "look at it and figure out three improvements that we can do to it to make it better."

The built board finds everything. The first live read showed it now has the opposite problem: too much to read, so finding what needs him is still an audit, and he still has to remember to open the page. The groups that answer "what agents working on what" (Working, from ledger claims) and "the next idea, or improvements" (Needs work, Ideas) stay as built: the live read showed no problem there. The noise is in the git groups and the 65-row "Waiting on you" section, and the items that "sit there forever" are the oldest ones, so the three improvements put the right few rows in front, cut what has to be read, and bring the board to him instead of waiting for an audit.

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
| I2 | **Less to read.** In the git groups (Ready, Blocked, Needs a look) the page folds rows marked `stale` into one expandable "N older than 14 days (oldest D days)" line (every `old` row is also `stale`, since the board config requires `stale_days` < `old_days`; this replaces the v3 `old` fold for git groups); then, separately in the shown list and in the opened fold, at most 3 rows per repo, the rest behind "+N more in <repo>". Page only; counts and the server are unchanged. |
| I3 | **Daily nudge.** A small stdlib program, `dashboard/waiting_nudge.py`, run once a day by a user timer on the owner's main machine, reads `GET /api/waiting` with the read key and sends a short message to his phone through a configured command. It sends only when something new is in Do next or newly overdue, plus one summary a week. Read-only like the board (W3). |
| I4 | No new data sources, no writes to the ledger or any repo, no new dependencies. Public repo rules unchanged (board plan W15). |
| I5 | Out of scope: agents claiming work automatically (the board plan's known limit about Working), a count on the phone widget, per-host ingest tokens, ignore/snooze buttons, actions on the page. Each is a separate plan. Ignore buttons were weighed as the third improvement (plan review 1) and not chosen: they need a write path the board plan rules out (W3, W14), and the private `ignore` keys already drop an item for good. |

## 4. Design

### 4.1 Do next (I1)

- `waiting_board.next_up(groups, now, stale_days, limit=5)`, pure, runs in `board_view` after marking and sorting, with `now` = the board's `generated_at` (the same clock as each row's `age_days`).
- Every tier skips rows whose `silent` flag is true (the per-row flag `board_view` already sets: every host reporting the row is silent, board plan 4.4). This applies to ledger rows too.
- Tiers, in order:
  1. Ledger `needs-you` rows with `overdue` true, in ledger order.
  2. Ledger `needs-you` rows, not overdue, whose `due` (`YYYY-MM-DD`) is between today and today + 3 days inclusive, comparing dates only, today being the server's local date at `now`.
  3. Ready PRs, not draft, checks `pass` or `none`, not `stale`, oldest first.
  4. `deploy` rows (merged, not deployed), oldest first.
  5. Ready branches (`ahead`) not `stale`, oldest first.
  6. Remaining ledger `needs-you` rows, in ledger order.
- Oldest slot: among git rows in `ready` or `blocked` (any age, `stale` and `old` included, not silent), the one with the smallest `since`, ties by key.
- Fill: the first 4 tier rows; then the oldest-slot row if it is not already listed; then more tier rows until `limit`. A row appears once. Fewer candidates give fewer keys; none gives `[]`.
- Response: `"next": [{"key": "...", "why": "overdue"}]`, at most 5; a `due-soon` entry also carries `"days"` (0 to 3, due date minus the server's local date), so the page never does date math in the browser's time zone. Codes: `overdue`, `due-soon`, `pr-ready`, `not-deployed`, `unpushed`, `waiting`, `oldest`. `next` is computed before the byte trim; `render` then drops any key whose row the trim removed and does not refill (the trim only runs above 1 MB; the live response is 234 KB).
- Page: a "Do next" strip above the groups. Each entry shows the row's title (or branch, or PR title), repo or project, and the reason in words, built only from fields of that same row in the response (and the entry's `days`):

| `why` | Words | Fields |
|---|---|---|
| `overdue` | "overdue since <due>" (or "overdue" with no `due`) | `due` |
| `due-soon` | "due today" or "due in N days" | `days` of the `next` entry |
| `pr-ready` | "PR #<number>, checks pass" or "PR #<number>, no checks" | `number`, `checks` |
| `not-deployed` | "<behind> commits not deployed" | `behind` |
| `unpushed` | "<ahead> commits not pushed, <age_days> days" | `ahead`, `age_days` |
| `waiting` | "waiting on you, <age_days> days" | `age_days` |
| `oldest` | "sitting <age_days> days: finish, close or ignore" | `age_days` |

- PR entries link to the PR, as in the groups. The rows also stay in their groups. Empty `next` hides the strip and leaves the groups unchanged. All text through `textContent`.

### 4.2 Less to read (I2)

- Git rows only (`ready`, `blocked`, `look`), including the git `ready` rows shown inside the "Waiting on you" section. Ledger rows, including `needs-you` rows in that section, are never folded or capped by this; ledger groups keep the v3 behavior (Later folds by the ledger's `stale`).
- Step 1, fold: in each git group, rows with `stale` true go behind one expander: "N older than <stale_days> days (oldest D days)". Every `old` row is also `stale` (config rule `stale_days` < `old_days`), so this fold replaces the v3 `old` fold for git rows.
- Step 2, cap: applied separately to the shown list and to the list inside the opened fold. In each list, the first 3 rows of each repo (by the group's order, grouping on the row's `repo` value) show; the rest of that repo go behind "+N more in <repo>", where N is exactly that repo's hidden rows in that list.
- Open/closed state of both new expanders is kept like the v3 folds (`localStorage`, survives the 30 s refresh), keyed by group, list (`shown` or `fold`) and `repo`.
- Group headers and the counts line are unchanged (totals). The Do next strip is above all of it.

### 4.3 Daily nudge (I3)

- Config, private: `~/.config/usage-dashboard/nudge.json` with `server` (the dashboard URL), `read_key_file` (file holding the read key), `notify_command` (absolute path to a program that takes the message on stdin and delivers it to the owner's phone), `send_titles` (default **false**), `weekly_day` (default `sun`). Unknown keys -> config error.
- File checks, every run, before any request: the config file and the key file must each be a regular file (checked with `lstat`, so a symlink fails), owned by the running user, with no group or other permission bits. `notify_command` must be a regular file owned by the running user or root, not group- or other-writable. Any failure -> config error: exit 2, nothing fetched, nothing sent.
- Fetch: `GET /api/waiting` through the collector's opener (HTTPS required except loopback, no proxies, redirects refused; board plan W1), `Authorization: Bearer <key>`, 15 s timeout. The key is never read from argv or the environment and never printed. Fetch failures are logged as the cause only (HTTP status or exception class name), never a traceback, request headers or the key.
- Message, at most 600 characters, plain text:
  `Waiting on you: 65 (4 overdue).` then up to 3 Do next entries, one line each (reason words as in 4.1, then title or branch clipped to 60 characters, then repo or project), then the configured `server` URL. With `send_titles` false (the default) an entry is reason, kind and repo or project only. Rows whose title the scanner withheld (`private`-tagged, board plan W19) arrive with no title and are shown as with `send_titles` false.
- Keys: the current key set is the Do next keys plus every overdue ledger key. State stores exactly the key set of the last sent message. It sends when the current set has a key not in that stored set (so a key that left and returns re-sends only if a message without it went out in between), or when the local weekday of the machine running the nudge is `weekly_day` and the last send was 6 or more days ago (or never). A catch-up run on another weekday never sends the weekly summary. Otherwise it sends nothing (a quiet day is a quiet phone).
- State, private (same file checks): `~/.local/state/usage-dashboard/nudge.json` with the last sent time, the last sent key set and the last error-line time; the sent fields are written only after `notify_command` exits 0.
- Errors: 401 -> one line "Task board: read key rejected"; 503, network error or bad JSON -> one line "Task board unreachable since <time>". At most one error line per 24 h across all causes. Error lines carry no titles and no key. Config error -> exit 2, nothing sent.
- `notify_command` runs without a shell, with a minimal environment (`PATH`, `HOME`, `LANG`), stdin the message, 20 s timeout; non-zero exit or timeout -> logged, sent state not updated, so the next run tries again.
- `--dry-run` prints the message it would send and sends nothing; exit 0 when it would send, 3 when it would stay quiet.
- Units: `usage-waiting-nudge.service` (oneshot) and `usage-waiting-nudge.timer` (`OnCalendar=*-*-* 09:00`, `Persistent=true`, a clock schedule like the collector's). Installed by `install.sh` with the collector part, not enabled; the owner enables it after reading `--dry-run`.
- Privacy: the message leaves through the owner's phone channel (a third-party chat service). Ledger titles are personal (board plan W19), so titles are off by default; the owner turns them on in his private config only if he wants them on the phone.

## 5. Test list (written first)

Each test must fail on code that has the bug it names.

Do next (server, `test_waiting_server.py`):
1. Tier order: one row per tier in shuffled input -> `next` in tier order 1 to 6; a tier-1 overdue row ranks above an older tier-3 PR; within tiers, ledger order or oldest first as stated, ties by key.
2. Exclusions: a draft PR, a PR with checks `fail`, a `stale` PR and a `stale` branch never appear in tiers 3 to 5; a row with `silent` true never appears in any tier or the oldest slot, and silent rows are skipped before the limit (6 candidates with 2 silent -> 4 keys, not 3).
3. Limit 5; fewer candidates -> fewer keys; no candidates -> `[]`.
4. Oldest slot: with 6 tier rows and a 511-day blocked PR, `next` = 4 tier rows then the PR with why `oldest`; when the oldest row is already a tier row it is not listed twice and slot 5 comes from the tiers; a `look` row is never the oldest slot.
5. Trim: with a budget that removes a `next` row, `next` lists only keys present in the trimmed groups and is not refilled.
6. `due-soon`: due today -> `days` 0; due in 3 days -> `days` 3; due in 4 days -> not due-soon; uses the server's local date at `now`, not UTC (a `now` at 23:30 local that is already tomorrow in UTC).

Do next (page, browser check on the fixture, which is built by the real projection):
7. Strip shows up to 5 entries in `next` order; each reason's words and numbers match the table in 4.1 for that row's fields; a `<script>` title shows as text; a PR entry links to the PR; each strip entry's key is a row also present in its group; empty `next` hides the strip and the groups render as before.

Less to read (page, browser check; fixture gains 5 fresh rows and 5 stale rows of one repo, stale rows in each git group, and a ledger `needs-you` row):
8. Each git group shows "N older than 14 days (oldest D days)" with N equal to its stale rows; expanding shows them; ledger groups and ledger `needs-you` rows unchanged.
9. Fold before cap: the repo with 5 fresh and 5 stale rows shows 3 fresh rows and "+2 more in <repo>"; opening the fold shows 3 stale rows and "+2 more in <repo>"; each "+N" equals that repo's hidden rows in that list.
10. Both expanders keep their state across the 30 s refresh; header counts unchanged.

Nudge (`test_waiting_nudge.py`, fake server and fake `notify_command`, temp HOME, injected clock):
11. New overdue key -> sends; same keys next day -> quiet; a key that leaves and returns with no send in between -> quiet; a key that returns after a send without it -> sends.
12. Weekly: on `weekly_day` with the last send 6 days ago -> sends the summary; 5 days ago -> quiet; on another weekday with the last send 8 days ago -> quiet.
13. Message under 600 characters with 3 entries and the configured `server` URL; titles clipped to 60; default config (no `send_titles`) -> no titles anywhere in the message; a row with no title (as a `private` row arrives) -> line has reason, kind and project only.
14. 401 -> "read key rejected" once; a network error 2 hours later -> no second line; after 24 h -> one line; error lines contain no title and no key.
15. Config errors -> exit 2 and `notify_command` never runs: unknown key; group-readable key file; key file that is a symlink; config file owned by another user (simulated by a stubbed owner check); group-writable `notify_command`.
16. `notify_command` exit 1 or timeout -> sent state unchanged, next run sends again; no shell (a message containing `$(...)` and `;` arrives byte for byte on stdin).
17. The key never appears in argv, the environment of `notify_command`, stdout, stderr or the log, including when the fetch raises; a non-HTTPS non-loopback server URL is refused before any request.
18. `--dry-run` sends nothing and exits 0 or 3 as stated.

Installer and hygiene:
19. Units test covers the nudge units (`OnCalendar`, `Persistent=true`, oneshot); installer dry run lists them; uninstall removes them; hygiene test passes.
20. Existing suite unchanged.

## 6. Rollout

1. Build on a branch from the built board, tests first, I1 then I2 then I3.
2. Deploy the server change (I1) with the board's own rollout; check `next` in `GET /api/waiting` against the live board.
3. Install the page (I1, I2); browser check on the live board at 3440x1440 and phone width.
4. On the main machine: write the private `notify_command` wrapper outside this repo (mode 0700; its chat credentials stay in its own 0600 file, never in `nudge.json`), write `nudge.json` and the key file (0600), run `waiting_nudge.py --dry-run`, read the message, then enable the timer.

## 7. Known limits

- Do next is a fixed ranking; it cannot know that a passing PR is one the owner abandoned. Abandoned items still need closing at the source (or the board plan's `ignore` keys).
- The 3-day due-soon window and the 3-per-repo cap are constants in v1.
- The nudge runs on one machine; if it is off at 09:00, `Persistent=true` sends at next boot or login.
- The nudge message passes through a third-party chat service (section 4.3); titles are off unless the owner turns them on.
- `notify_command` exit 0 is taken as delivered; a channel that accepts and drops a message is not detected.
- The per-repo cap groups on the `repo` display name, so two repos with the same last name part share one cap and one expander.
- The oldest slot shows the same item every day until it is finished, closed or added to `ignore`; that is the point, but an abandoned item needs that one action.

## Change log

- v1 2026-12-18: first draft, from the first live read of the built board.
- v2 2026-12-18: plan review 1 (Ziggy, FIX). Fixed: silent rows defined by the row's `silent` flag in every tier (HIGH); fold before cap, cap per list, "+N" defined (HIGH); oldest slot added to Do next so the oldest items reach the front (drift: "sits there forever"); full 2026-12-17 quote and why Working/Ideas stay as built; due-soon date-only with server-sent `days`; reason words per code from row fields; fold membership (`stale` covers `old`); nudge stored keys, weekly day and catch-up rule, one error line per 24 h across causes; `lstat`/owner/mode checks on config, key file and `notify_command`; no traceback or key in logs; `send_titles` default false; tests 1-18 tightened. Not taken: ignore buttons as the third improvement (needs a write path, W3/W14); expander key by canonical repo (display-name sharing is cosmetic, known limit).
