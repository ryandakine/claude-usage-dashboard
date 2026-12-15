# Phone widget

An Android Home screen widget for the usage dashboard. It shows your Claude
weekly usage as the big number, a pace line ("On pace" or "Hits 93% Thu, 2 PM"),
and one bar per outside account from the dashboard's Other accounts panel.
Tapping the numbers opens the full dashboard. It refreshes about every 15
minutes, and when it cannot reach the dashboard it keeps the last numbers,
greyed out, with their age.

![The widget in four sizes, with made-up numbers](../docs/phone-widget.png)

The widget runs inside the Claude Android app (Android 12 or later), which
can host Home screen widgets that Claude builds for you. `widget.js` and
`widget.json` are that widget's source. It reads one thing: the dashboard's
`GET /api/summary`.

## What the phone needs

The widget fetches over HTTPS from the phone itself, so the phone must be able
to reach the dashboard by a name with a certificate it trusts. Pick one route.

**Route A: Tailscale DNS on.** If your phone runs Tailscale with "Use Tailscale
DNS" turned on, the dashboard's existing Tailscale Serve address
(`https://<server>.<tailnet>.ts.net:8790`) already works. Set `SITE` to it and
skip the rest of this section.

**Route B: a name of your own.** If Tailscale DNS is off on the phone (some
phones lose their internet with it on), give the dashboard a normal DNS name
that points at the server's Tailscale address. The name resolves publicly, but
the address is only reachable on your tailnet. The `server/` folder holds what
this takes:

| File | Goes on | What it does |
|------|---------|--------------|
| `Caddyfile` | dashboard server, `/etc/caddy/Caddyfile` | Caddy bound only to the Tailscale address on 443, HTTP/1.1 and 2, proxying to the dashboard on loopback |
| `caddy-wait-tailscale.conf` | server, `/etc/systemd/system/caddy.service.d/` | Waits for the Tailscale address before Caddy binds to it |
| `usage-guard.nft`, `usage-guard.service` | server, `/etc/usage-guard.nft` and `/etc/systemd/system/` | Drops port 443 traffic to that address unless it arrives on `tailscale0` |
| `usage-cert-install` | server, `/usr/local/sbin/` | Installs a certificate pair from a tar on stdin: checks it, switches a `live` symlink, restarts Caddy, rolls back on failure |
| `usage-cert` | the machine holding your DNS token, `~/bin/` | certbot wrapper with private config, work and log folders |
| `usage-cert-reconcile`, `usage-cert.service`, `usage-cert.timer` | same machine, `~/bin/` and `~/.config/systemd/user/` | Twice a day: renew when due, compare the certificate the server serves with the local one, install on mismatch, optional phone alert under 14 days |

The certificate is issued with a DNS challenge, so the DNS provider's API token
stays on one machine and never touches the dashboard server. The steps below
assume Cloudflare DNS and a Debian server; replace `usage.example.com`,
`100.64.0.10` and `dashboard-server` with your own values.

1. DNS: add an `A` record `usage.example.com` pointing at the server's Tailscale
   address, DNS only (not proxied).
2. Certificate, on the machine with the DNS token:
   ```bash
   sudo apt-get install -y python3-venv openssl   # Debian/Ubuntu
   mkdir -p ~/bin ~/.local/share/usage-cert
   python3 -m venv ~/.local/share/usage-cert/venv
   ~/.local/share/usage-cert/venv/bin/pip install certbot certbot-dns-cloudflare
   install -m 0755 server/usage-cert server/usage-cert-reconcile ~/bin/
   read -rsp "Cloudflare zone DNS edit token: " T; echo
   (umask 077; printf 'dns_cloudflare_api_token = %s\n' "$T" > ~/.local/share/usage-cert/cloudflare.ini); unset T
   ~/bin/usage-cert certonly --non-interactive --agree-tos --register-unsafely-without-email \
     --dns-cloudflare --dns-cloudflare-credentials ~/.local/share/usage-cert/cloudflare.ini \
     --key-type ecdsa -d usage.example.com
   ```
3. Server: install Caddy without letting it start on its default config first,
   then put the files in place (edit the address and name in each first).
   Caddy is enabled but not started: it has no certificate yet, and step 4
   starts it.
   ```bash
   sudo systemctl mask caddy && sudo apt-get install -y caddy nftables
   sudo install -m 0644 server/Caddyfile /etc/caddy/Caddyfile
   sudo install -D -m 0644 server/caddy-wait-tailscale.conf /etc/systemd/system/caddy.service.d/wait-tailscale.conf
   sudo install -m 0755 server/usage-cert-install /usr/local/sbin/
   sudo install -m 0644 server/usage-guard.nft /etc/usage-guard.nft
   sudo install -m 0644 server/usage-guard.service /etc/systemd/system/
   sudo systemctl unmask caddy && sudo systemctl daemon-reload
   sudo systemctl enable --now usage-guard
   sudo systemctl enable caddy
   ```
   The token machine installs certificates over SSH without a password, so
   give its SSH user passwordless sudo for this one script only, with
   `sudo visudo -f /etc/sudoers.d/usage-cert`:
   ```
   youruser ALL=(root) NOPASSWD: /usr/local/sbin/usage-cert-install
   ```
4. First install of the certificate, from the token machine:
   ```bash
   tar -C ~/.local/share/usage-cert/config/live/usage.example.com -chf - fullchain.pem privkey.pem \
     | ssh dashboard-server sudo -n /usr/local/sbin/usage-cert-install usage.example.com
   curl https://usage.example.com/api/summary
   ```
5. Renewal: write `~/.config/usage-cert.env` with `CERT_NAME`, `SERVER_ADDR`,
   `SSH_HOST` and, optionally, `PHONE_ADB` (an adb address for alerts), copy the
   two units into `~/.config/systemd/user/`, then
   `systemctl --user enable --now usage-cert.timer`. Enable lingering
   (`loginctl enable-linger`) so the timer runs while you are logged out.

## Adding the widget

1. Set `SITE` at the top of `widget.js` to your dashboard's address, and put
   the same host name in `hosts` in `widget.json`.
2. In the Claude app on your Android phone, attach both files and ask Claude to
   make them into a Home screen widget. Claude checks and publishes it as a
   private widget in your account.
3. Long-press your Home screen, open Widgets, pick Claude, choose a size and
   then this widget. Tap Allow when it asks to reach your dashboard's address.

Home screen widgets in the Claude app are a beta feature; what the app offers
can change.

## Known limits

- The pace line uses the dashboard's linear projection, which can run high
  after a busy early day.
- Android decides when a refresh really happens; Battery Saver can hold it
  until you tap the widget.
- It shows up to six outside accounts. The shortest wide size shows only the
  Claude number and pace line.
- Numbers turn grey once they are more than 30 minutes old.
- The pace line says "No pace yet" for the first day of each week, until the
  dashboard has enough data to project.
- The firewall guard has not been tested from a LAN device without Tailscale.
- Debian's stock `/etc/nftables.conf` starts with `flush ruleset`. Starting or
  reloading `nftables.service` with it wipes every table, including Docker's,
  Tailscale's and this guard. The guard comes back on an nftables reload or
  restart, but not when the service is started from stopped. After any such
  flush, run `sudo systemctl restart docker tailscaled usage-guard`.
