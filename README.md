# Claude usage dashboard

A small self-hosted dashboard for people on a Claude subscription who want to
see how much of the weekly limit is left, how fast it is going, and which
machines and projects are using it. It can also show Gemini and Codex
subscriptions next to Claude, and it comes with a desktop panel readout and an
Android Home screen widget.

![The phone widget in four sizes, with made-up numbers](docs/phone-widget.png)

## What is in it

| Part | Folder | What it does |
|------|--------|--------------|
| Collector | `dashboard/collector.py` | Runs on each machine with Claude Code. Reads the weekly meter that your status line writes and token counts from local transcripts, and sends a snapshot every two minutes. No transcript text leaves the machine. |
| Server and page | `dashboard/server.py`, `dashboard/static/` | Merges snapshots and serves the page on loopback, published to your tailnet with Tailscale Serve. Weekly percent, pace and projected landing, cost by model, sessions in the last hour, hosts. |
| Other accounts | `dashboard/accounts.py` | Optional cards for Gemini and Codex subscriptions, read with each vendor's own command-line tool. |
| Readout | `dashboard/readout.py`, `dashboard/cinnamon/` | One-line status for a Cinnamon panel, Waybar or a terminal. Clicking the Cinnamon applet opens a card with the same numbers as the phone widget. |
| Phone widget | `phone-widget/` | Android Home screen widget for the Claude app, plus the setup for reaching the dashboard from a phone. |

Costs are shown at API prices as a stand-in for how fast the plan drains. They
are not a bill.

## Getting started

Python 3.11 or later, standard library only. You need Tailscale on the server
and on each machine you collect from.

1. Make your status line write the weekly meter file. The fragment is in
   [dashboard/README.md](dashboard/README.md#meter-file-contract).
2. Install the server, then a collector on each machine. Every install command
   has a `--dry-run` preview; see [dashboard/README.md](dashboard/README.md).
3. Optional: the phone widget, in [phone-widget/README.md](phone-widget/README.md).

Tests:

```bash
python3 -m pytest dashboard/tests -q
```

The design contracts are in [docs/design/](docs/design/).

## Credit

The dashboard started inside a fork of
[Manuele-T/claude-model-router](https://github.com/Manuele-T/claude-model-router),
a study of routing Claude Code work across models. The dashboard and widget
were built separately and moved here with their history.

## License

MIT. See [LICENSE](LICENSE).
