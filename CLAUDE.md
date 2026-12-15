# CLAUDE.md

Dashboard code lives in `dashboard/`; the phone widget and its server setup in `phone-widget/`.

Tests: `python3 -m pytest dashboard/tests -q`. Runtime is Python 3.11+ standard library only.
Never commit hostnames, tailnet addresses, tokens or account labels: use `example.com`, `100.64.0.10` and generic names.
