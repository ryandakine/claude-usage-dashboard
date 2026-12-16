# Prepaid balance account (DeepSeek)

Show a prepaid API balance (DeepSeek first) next to the metered accounts: page, phone widget,
Cinnamon card. A balance has no percent and no reset, so it is a third account kind, `balance`,
beside `meter` and `activity`.

## Rules

- Config entry (collector): `{"id": "deepseek", "label": "DeepSeek", "kind": "deepseek", "key_file": "~/.config/deepseek/api_key"}`. Only these keys.
- The collector reads `GET https://api.deepseek.com/user/balance` with the key as a bearer token, on the same schedule and time budget as the other metered accounts (`accounts_interval_s`).
- The key file is checked on the opened descriptor (`fstat`, like the collector's token file): group- or other-readable, empty, or more than one line -> `signed-out`, and no request is made. The key never appears in output, errors, the cache, the snapshot or the summary.
- Config checks: `ACCOUNT_KEYS` and `KIND_KEYS` both gain the kind; `key_file` must be a non-empty string; `prepare_accounts` expands it; `read_account` dispatches `deepseek` explicitly before the activity fallback.
- No redirects are followed (the bearer token must not reach another host), no ambient proxy, 20 s timeout, 1 MiB response cap.
- Reply parsing: `is_available` bool; `balance_infos` list; take the `USD` entry, else the first; `total_balance` is a decimal string, must parse to a finite number `0 <= amount <= 1e9`. Anything else is `bad-output`. HTTP 401/403 is `signed-out`; other HTTP errors `failed`; network errors `unreachable`; timeout `timeout`.
- Payload entry for kind `balance`: the usual keys plus `balance: {amount, currency} | null`; `limits` is `[]`, `activity` is `null`, `blocked` is `not is_available` (or `null` with no reading).
- Server validation: `meter` and `activity` entries keep their exact key set (old collectors keep working); `balance` entries must have the extra `balance` key. `currency` is 3 uppercase letters.
- Status (server card): error or no reading -> `unknown`; `blocked` true or amount <= 0 -> `out`; amount < $1.00 -> `high`; else `ok`. Labels reuse the existing ones (`OK`, `NEARLY OUT`, `OUT`, `NO READING`).
- Collector: the normal and fallback entries map config kind `deepseek` to payload kind `balance` with `balance: null` by default; the cache stores `balance` on a good read; `_carried` keeps `balance` (with `read_at` and `blocked`) through a failed read; `_prepare_account` clears `balance` with `read_at` when the reading is too old.
- The low-balance `high` status applies to USD only; other currencies are `ok` above zero.
- Only `balance` cards carry the `balance` field; `meter` and `activity` cards are unchanged (no fixture churn).
- Display: the amount as `$3.83` (two decimals, currency symbol only for USD, else `3.83 EUR`), no bar. Page line "Prepaid balance". Widget: accounts are `meter` plus `balance`; balances always keep a slot (meters fill the rest of the six), cell value `$3.83`, no bar, spoken text "DeepSeek balance 3 dollars 83". Cinnamon card: balance rows handled before the activity branch, value `$3.83`, note "prepaid balance" plus "(old reading)" when stale; heading "Other accounts" (no longer "week used").

## Rollout order

1. Dell server (`server.py`, `usage_core.py`, `static/`) first: it accepts old and new payloads.
2. Rig collector (`accounts.py`, `collector.py`, `usage_core.py`, `readout.py`) and the config entry.
3. Phone widget republished.

The collector posts before it refreshes, so the first post after step 2 shows NO READING; check two timer runs (empty, then populated). Rolling out the collector before the server would get every snapshot refused (Claude numbers included), so step 1 is verified live before step 2.

## Tests

1. `read_deepseek` on a real-shaped reply -> amount, currency, blocked; 401 -> `signed-out`; mode 0644 key file -> `signed-out` and no request made; a 302 reply is not followed; NaN, negative or missing `total_balance` -> `bad-output`.
2. Config check accepts the deepseek entry; rejects a missing `key_file` or an extra key.
3. `validate_account` accepts a balance entry; still accepts meter/activity entries without `balance`; rejects `balance` on a meter entry, a negative or NaN amount, a bad currency.
4. Card status: $3.83 ok, $0.50 high, $0 out, blocked out, error unknown; a failed read keeps the last amount.
5. Collector end to end: config with a deepseek entry and a stubbed HTTP reply -> snapshot passes `validate_snapshot` and the summary card shows the balance.
6. Cinnamon card row shows `$3.83` with no bar.
7. Key canary: a fake key never appears in stdout, stderr, the cache table, the snapshot or the summary, on success and on every failure path.
8. HTTP mapping: 403, 429, 5xx, malformed JSON, oversized reply, empty/multiline key file.
9. Collector carry-over: a failed read after a good one keeps the amount; a reading older than eight days is dropped.

## Known limits

- The widget shows no per-account staleness (same as meters today).
- The page and widget JavaScript have no automated tests; they are checked by eye on live data.
- The server accepts a balance entry whose `balance` and `blocked` disagree (for example a reading with `blocked: null`); the collector never sends one.
- The Cinnamon card adds "(last read failed)" to a balance row after a failed read; the contract did not ask for it.
- On the phone widget's smallest wide size, "DeepSeek" shows as "Deep" (as "Gemini" shows as "Gem").
- The 20 s read timeout is per socket operation, not a wall-clock deadline: a reply that trickles in can hold one collector pass longer (code review 2).
- Amounts with more than 10 decimal places are refused as `bad-output`; DeepSeek sends 2.
- Half-cent amounts can round differently in the Cinnamon card (Python) and the page/widget (JavaScript).

## Change log

- 2026-12-16: first plan; amended the same day after the Codex plan review (key fd check, collector kind mapping and cache carry-over, widget slot, applet heading, more tests).
