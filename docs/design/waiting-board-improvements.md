# Task board: three improvements (plan and test list)

Status: v1, 2026-12-18, draft for plan review. Extends `docs/design/waiting-board.md` (v3, built 2026-12-18; the "board plan"). Everything in the board plan stays in force unless this document says otherwise. Not built yet.

## 1. Goal

The owner's words, 2026-12-15: "I get lost about what's going on ... I'll forget this project's just waiting on me to merge it or push it. It just sits there forever until all of a sudden I do like an audit and find out that it's sitting there." 2026-12-17: "what's waiting on me". 2026-12-18: "look at it and figure out three improvements that we can do to it to make it better."

The built board finds everything. The first live read showed it now has the opposite problem: too much to read, so finding what needs him is still an audit, and he still has to remember to open the page.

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
| I1 | **Do next.** The server ranks up to 5 rows the owner should act on first and returns their keys as `next` in `GET /api/waiting`. The page shows them as a strip at the top of the panel, each with one plain reason. Ranking is code, not a model (section 4.1). |
| I2 | **Less to read.** In the git groups (Ready, Blocked, Needs a look) the page folds rows marked `stale` into one expandable "N older than 14 days" line (this fold includes the `old` rows, replacing the v3 `old` fold for git groups); and among the rows still shown, at most 3 per repo, the rest behind "+N more in <repo>". Page only; counts and the server are unchanged. |
| I3 | **Daily nudge.** A small stdlib program, `dashboard/waiting_nudge.py`, run once a day by a user timer on the owner's main machine, reads `GET /api/waiting` with the read key and sends a short message to his phone through a configured command. It sends only when something new is in Do next or newly overdue, plus one summary a week. Read-only like the board (W3). |
| I4 | No new data sources, no writes to the ledger or any repo, no new dependencies. Public repo rules unchanged (board plan W15). |
| I5 | Out of scope: agents claiming work automatically (the board plan's known limit about Working), a count on the phone widget, per-host ingest tokens, ignore/snooze buttons, actions on the page. Each is a separate plan. |

## 4. Design

### 4.1 Do next (I1)

- `waiting_board.next_up(groups, now, limit=5)`, pure, runs in `board_view` after marking and sorting; `render` drops any key the trim removed, so every key in `next` is a row in the response.
- Tiers, filled in order until 5 rows:
  1. Ledger `needs-you` rows with `overdue` true, in ledger order.
  2. Ledger `needs-you` rows with a `due` date within 3 days of the server's local date, in ledger order.
  3. Ready PRs, not draft, checks `pass` or `none`, not `old`, oldest first.
  4. `deploy` rows (merged, not deployed), oldest first.
  5. Ready branches (`ahead`) not `stale`, oldest first.
  6. Remaining ledger `needs-you` rows, in ledger order.
- Rows from a silent host (board plan 4.4) are skipped.
- Response: `next` is a list of at most 5 keys, each with a fixed reason code: `overdue`, `due-soon`, `pr-ready`, `not-deployed`, `unpushed`, `waiting`. Shape: `"next": [{"key": "...", "why": "overdue"}]`.
- Page: a "Do next" strip above the groups. Each entry shows the row's title or branch, repo or project, age, and the reason in words ("overdue", "due in 2 days", "checks pass", "4 commits not deployed", "not pushed, 3 days", "waiting on you"). PR entries link to the PR, as in the groups. The rows also stay in their groups. Empty `next` hides the strip. All text through `textContent`.

### 4.2 Less to read (I2)

- Git groups only (ready, blocked, look). Ledger groups keep the v3 behavior (Later folds by the ledger's `stale`).
- Rows with `stale` true go behind one expander per group: "N older than 14 days" (the number is the owner's `stale_days`). Opening it shows them in the group's normal order, still capped per repo.
- Per repo: among the rows shown, the first 3 of each repo (by the group's order) show; the rest of that repo go behind "+N more in <repo>". Ledger needs-you rows in Waiting on you are not capped.
- Open/closed state of both new expanders is kept like the v3 folds (keyed by group and repo, `localStorage`, survives the 30 s refresh).
- Group headers and the counts line are unchanged (totals). The Do next strip is above all of it.

### 4.3 Daily nudge (I3)

- Config, private, mode 0600: `~/.config/usage-dashboard/nudge.json` with `server` (the dashboard URL), `read_key_file` (0600 file holding the read key), `notify_command` (absolute path to a program that takes the message on stdin and delivers it to the owner's phone), `send_titles` (default true), `weekly_day` (default `sun`). Unknown keys or a key file readable by others -> config error, exit 2, nothing sent.
- Fetch: `GET /api/waiting` through the collector's opener (HTTPS required except loopback, no proxies, redirects refused; board plan W1), `Authorization: Bearer <key>`, 15 s timeout. The key is never read from argv or the environment and never printed.
- Message, at most 600 characters, plain text:
  `Waiting on you: 65 (4 overdue).` then up to 3 Do next entries, one line each (reason, then title or branch clipped to 60 characters, then repo or project), then the dashboard URL. With `send_titles: false` an entry is reason, kind and repo or project only.
- When it sends: if any Do next key or overdue key is not in the last sent message's keys, or it is the configured weekly day and nothing was sent in 6 days. Otherwise it sends nothing (a quiet day is a quiet phone).
- State, mode 0600: `~/.local/state/usage-dashboard/nudge.json` with the last sent time and keys; written only after `notify_command` exits 0.
- Errors: 401 -> sends one line "Task board: read key rejected" at most once per 24 h; 503, network error or bad JSON -> one line "Task board unreachable since <time>" at most once per 24 h; config error -> exit 2, nothing sent. `notify_command` runs without a shell, with a minimal environment (`PATH`, `HOME`, `LANG`), stdin the message, 20 s timeout; non-zero exit -> logged, state not updated.
- `--dry-run` prints the message it would send and sends nothing; exit 0 when it would send, 3 when it would stay quiet.
- Units: `usage-waiting-nudge.service` (oneshot) and `usage-waiting-nudge.timer` (`OnCalendar=*-*-* 09:00`, `Persistent=true`, a clock schedule like the collector's). Installed by `install.sh` with the collector part, not enabled; the owner enables it after reading `--dry-run`.
- Privacy: the message leaves through the owner's phone channel (a third-party chat service). Ledger titles are personal (board plan W19); the scanner already withholds titles of `private`-tagged items, and `send_titles: false` withholds all titles. The owner already receives ledger text over the same channel from another tool on the main machine.

## 5. Test list (written first)

Do next (server, `test_waiting_server.py`):
1. Tier order: one row per tier in shuffled input -> `next` in tier order 1 to 6; within tiers, ledger order or oldest first as stated.
2. Exclusions: a draft PR, a PR with checks `fail`, an `old` PR, a `stale` branch and a row from a silent host never appear.
3. Limit 5; fewer candidates -> fewer keys; no candidates -> empty list.
4. Trim: a response over budget never lists a key the trim removed.
5. `due-soon` uses the server's local date; a due date 4 days out is not due-soon.

Do next (page, browser check on the fixture, which is built by the real projection):
6. Strip shows up to 5 entries in `next` order with the reason in words; a `<script>` title shows as text; PR entry links to the PR; empty `next` hides the strip.

Less to read (page, browser check; fixture gains 5 rows of one repo and stale rows in each git group):
7. Each git group shows "N older than 14 days"; expanding shows them; ledger groups unchanged.
8. A repo with 5 fresh rows shows 3 and "+2 more in <repo>"; expanding shows all 5.
9. Both expanders keep their state across the 30 s refresh; header counts unchanged.

Nudge (`test_waiting_nudge.py`, fake server and fake `notify_command`, temp HOME):
10. New overdue key -> sends; the same keys next day -> sends nothing; weekly day with nothing sent in 6 days -> sends the summary.
11. Message under 600 characters with 3 entries and the URL; titles clipped to 60; `send_titles: false` -> no titles anywhere in the message.
12. 401 -> "read key rejected" once in 24 h; 503 and network error -> "unreachable" once in 24 h; bad config or a group-readable key file -> exit 2, `notify_command` never runs.
13. `notify_command` exit 1 -> state unchanged, next run sends again; no shell (a message containing `$(...)` and `;` arrives byte for byte on stdin).
14. The key never appears in argv, the environment of `notify_command`, stdout or stderr; a non-HTTPS non-loopback server URL is refused before any request.
15. `--dry-run` sends nothing and exits 0 or 3 as stated.

Installer and hygiene:
16. Units test covers the nudge units (`OnCalendar`, `Persistent=true`, oneshot); installer dry run lists them; uninstall removes them; hygiene test passes.
17. Existing suite unchanged.

## 6. Rollout

1. Build on a branch from the built board, tests first, I1 then I2 then I3.
2. Deploy the server change (I1) with the board's own rollout; check `next` in `GET /api/waiting` against the live board.
3. Install the page (I1, I2); browser check on the live board at 3440x1440 and phone width.
4. On the main machine: write the private `notify_command` wrapper (outside this repo; it reads the chat credentials from the existing private file), write `nudge.json` and the key file (0600), run `waiting_nudge.py --dry-run`, read the message, then enable the timer.

## 7. Known limits

- Do next is a fixed ranking; it cannot know that a passing PR is one the owner abandoned. Abandoned items still need closing at the source (or the board plan's `ignore` keys).
- The 3-day due-soon window and the 3-per-repo cap are constants in v1.
- The nudge runs on one machine; if it is off at 09:00, `Persistent=true` sends at next boot or login.
- The nudge message passes through a third-party chat service (section 4.3).

## Change log

- v1 2026-12-18: first draft, from the first live read of the built board.
