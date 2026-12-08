# auto_apply_service

A self-hosted rental-listing watcher for a Raspberry Pi. It scrapes a handful of Maastricht
housing sites, scores every new listing against your criteria, applies automatically where a
site allows it, and asks you on Telegram when it needs a decision. A small web dashboard
shows what is going on, including the Pi's own health.

Everything runs in **one app container** (plus a tiny proxy for zero-downtime updates) and only
makes **outgoing** connections, so it works behind a router you can't configure (no port
forwarding, no public IP). Every push to `master` is tested, built by GitHub Actions and
rolled out to the Pi automatically.

---

## Contents

- [How it works](#how-it-works)
- [Architecture](#architecture)
- [Requirements](#requirements)
- [Installation on the Pi](#installation-on-the-pi)
- [Configuration](#configuration)
- [Remote access with Tailscale](#remote-access-with-tailscale)
- [Using it](#using-it)
- [Going live](#going-live)
- [Continuous deployment](#continuous-deployment)
- [Operations](#operations)
- [Security and privacy](#security-and-privacy)
- [Development](#development)
- [Troubleshooting](#troubleshooting)

---

## How it works

```
every ~5 min, per source
  scrape list → new listing? → fetch details → geocode (PDOK → CBS neighbourhood)
  → hard filters → score 0..100 → decide:
      auto_apply    high score, preferred area, nothing unclear, automatic source, daily cap not reached
      ask_approval  automatic source, but something needs you (price ≥ approval limit, unclear rent allowance, other area…)
      manual_apply  good match on a notify-only source → Telegram message with link + ready-made message
      low_score / rejected / closed / duplicate → only shown in the daily report
daily (default 20:00) → Telegram summary + optional HTML e-mail report
every 12 h            → refresh logged-in sessions (re-login if expired)
every minute          → sample Pi health (temperature, CPU, memory, throttling)
```

### Sources

| Source | How listings are found | How applying works |
|---|---|---|
| Woonmanagement Maastricht | HTTP | **Automatic**: public reaction form, no account |
| Maasland Relocation | HTTP | **Automatic**: your account, in headless Chromium |
| M&G Housing | HTTP | Manual: the form has an anti-bot check, so you get a link |
| Pararius (also covers Green Housing) | Your Pararius **e-mail alerts**, read over IMAP | Manual: the site is behind Cloudflare, so you get a link |

The service does **not** try to get around CAPTCHAs, Cloudflare or other anti-bot measures.
Sites that use them are notify-only.

### Scoring

All of these can be changed on the **Settings** page. The defaults are in
[`app/settings_store.py`](app/settings_store.py).

| Part | Weight | Default |
|---|---|---|
| Price | 40% | 100 at or below the ideal rent, falling to 0 at the approval limit |
| Location | 35% | Per-neighbourhood scores (CBS neighbourhood from PDOK), with a lower score for anywhere else |
| Size | 25% | 0 at the minimum size, 100 at the target size |
| Unfurnished | bonus | Small bonus when a listing is unfurnished |

**Hard filters** (a listing that fails one is rejected): city, property type (studio or small
independent flat, no rooms), maximum bedrooms, a price ceiling, registration not refused, and
rent allowance (huurtoeslag) possible. That means either stated on the listing, or a basic rent
under the yearly limit.

A listing priced at or above the approval limit is never applied to automatically. It always
asks first.

---

## Architecture

The app is one Python process in one container (`auto-apply-blue` or `auto-apply-green`, see
[Continuous deployment](#continuous-deployment)), behind a small Caddy proxy (`auto-apply-proxy`):

| Part | Technology |
|---|---|
| Web dashboard | FastAPI + Jinja2 templates, HTTP Basic auth |
| Scheduling | APScheduler (in-process) |
| Database | SQLite (WAL mode), a single file in `data/` |
| Browser for logged-in sites | Playwright + headless Chromium, started only when needed, one at a time |
| Notifications | Telegram Bot API (long polling, outgoing only), optional SMTP e-mail |
| Pararius alerts | IMAP |
| Geocoding | [PDOK Locatieserver](https://api.pdok.nl/) (public Dutch government API) |
| System metrics | `/proc` and `/sys`, read directly, no extra packages |
| Reverse proxy | Caddy: holds port 8000 and routes to whichever app container is healthy |
| CI/CD | GitHub Actions → GHCR image (arm64) → systemd timer on the Pi pulls it and swaps blue/green |

There's no separate database server, Redis, or message queue. On a 1 GB Pi 3B+, those would
use memory without adding anything at this scale.

**State on the host** (mounted into the container):

```
data/                     ← back this up; it's the only thing you can't rebuild
  app.db                  SQLite database (listings, applications, settings, events)
  leader.lock             which container currently runs the scheduler / Telegram bot
  secret.key              encryption key for stored site passwords (auto-generated, mode 600)
  sessions/<source>.json  saved browser sessions for sites that need a login
config/
  profile.local.json      your applicant profile (git-ignored)
.env                      secrets and settings (git-ignored)
```

### Project layout

```
app/
  main.py            FastAPI app; once it holds the leader lock, starts the scheduler and Telegram poller
  leader.py          single-leader lock for blue/green handover
  inflight.py        tracks running jobs so a deploy never cuts off an application
  config.py          settings from environment / .env
  db.py              SQLAlchemy models
  pipeline.py        scrape → enrich → score → decide → act
  criteria.py        hard filters and scoring
  geo.py             PDOK address → neighbourhood lookup
  scheduler.py       recurring jobs
  sysmon.py          Pi health sampling
  report.py          daily report
  accounts.py        encrypted site credentials
  browser.py         shared headless Chromium with persisted sessions
  sources/           one module per site (search, enrich, apply)
  notify/            Telegram and e-mail
  web/               dashboard routes, templates, CSS
deploy/
  update.sh          pull-based blue/green deploy (run by a systemd timer)
  install.sh         installs that timer
  Caddyfile          proxy config
.github/workflows/ci.yml   tests → arm64 image → GHCR
config/profile.example.json
tests/               parser tests against saved (anonymised) pages, scoring tests
```

---

## Requirements

- Raspberry Pi 3B+ or newer, running **Raspberry Pi OS 64-bit** (arm64)
- About 2 GB of free disk space for the image (Chromium included)
- A Telegram account
- Optional: a separate mailbox for Pararius alerts and the e-mail report (for example a new Gmail account with an App Password)

---

## Installation on the Pi

### 1. Swap (Pi 3B+ only)

The image is built by GitHub, so the Pi doesn't need to compile anything, but some swap
still helps a 1 GB Pi during the brief moment two app containers overlap in an update:

```bash
sudo sed -i 's/^CONF_SWAPSIZE=.*/CONF_SWAPSIZE=1024/' /etc/dphys-swapfile
sudo systemctl restart dphys-swapfile
```

### 2. Docker

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER && newgrp docker
```

### 3. The app

```bash
git clone https://github.com/ChrisX21/auto_apply_service.git
cd auto_apply_service
cp .env.example .env && nano .env              # see Configuration below
mkdir -p data config
cp config/profile.example.json config/profile.local.json && nano config/profile.local.json
deploy/update.sh                               # pulls the image, starts the proxy + app
sudo deploy/install.sh                         # automatic updates from now on
```

Check that it's running:

```bash
docker ps                                        # auto-apply-proxy and auto-apply-blue "Up (healthy)"
docker logs -f --tail 50 auto-apply-blue         # Ctrl+C to stop following
```

### 4. Optional: enable memory limits

If `docker compose up` warns that the kernel doesn't support memory limits, add
`cgroup_enable=memory cgroup_memory=1` to the end of the single line in
`/boot/firmware/cmdline.txt`, then reboot. Without this, the memory limits in
`docker-compose.yml` are ignored. The app still works either way.

---

## Configuration

### `.env`

| Variable | Purpose |
|---|---|
| `DRY_RUN` | `true` (default): does everything except actually submit. Keep it on until you trust it. |
| `TIMEZONE` | For the schedule and the report time, e.g. `Europe/Amsterdam` |
| `DASHBOARD_USER`, `DASHBOARD_PASSWORD` | Dashboard login. **Set a password.** |
| `SECRET_KEY` | Optional Fernet key for stored credentials. If empty, `data/secret.key` is generated. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | See below |
| `SMTP_*`, `REPORT_EMAIL_TO` | Optional e-mail copy of the daily report |
| `IMAP_*` | Mailbox that receives Pararius alerts |

After changing `.env`, run `deploy/update.sh --force` to apply it without downtime.

### Applicant profile

`config/profile.local.json` holds the details used in application messages: name, e-mail,
phone, and a short introduction. It is read once on first start and seeded into the
database. After that, edit it on the **Settings** page. The message template is there too.

### Telegram

1. Message **@BotFather**, send `/newbot`, and put the token in `TELEGRAM_BOT_TOKEN`.
2. Send your new bot any message, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `"chat":{"id": …}` into `TELEGRAM_CHAT_ID`.
3. Run `deploy/update.sh --force`, then press **Test Telegram** on the dashboard.

The bot only responds in the configured chat. Commands:

| Command | |
|---|---|
| `/status` | What's happening |
| `/top` | Best open listings |
| `/run` | Scrape all sources now |
| `/report` | Send today's report now |
| `/help` | List commands |

Approval requests come with **Apply** / **Skip** buttons. Manual-apply messages come with a
link, the prepared message text, and a **Done** button.

### Pararius alerts

1. Use a dedicated mailbox. For Gmail: turn on 2FA, create an **App Password**, and fill in `IMAP_*` (`imap.gmail.com`, port 993).
2. On Pararius, save a search matching your criteria with **instant e-mail alerts** to that address.
3. The service reads unread alert e-mails, extracts the listings, and marks the e-mails as read.

After the first alert arrives, check that the listing looks right on the dashboard. Each
listing has a "Raw data" section.

### Site accounts

For sites that need a login (currently Maasland Relocation), enter your login on the
**Accounts** page and press **Test login**. The password is encrypted with the key in
`data/` and never leaves the Pi except to log in to that site. The session is refreshed
every 12 hours. If it can't log in, you get a Telegram message.

---

## Remote access with Tailscale

The dashboard is only bound to `127.0.0.1:8000` on the Pi. [Tailscale](https://tailscale.com)
makes it reachable from your own devices over an encrypted private network, without port
forwarding.

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up                 # log in in the browser
sudo tailscale serve --bg 8000    # HTTPS on your tailnet only
tailscale serve status            # shows the https://<pi-name>.<tailnet>.ts.net URL
```

- Install Tailscale on your phone and laptop and log in with the same account.
- In the Tailscale admin console: enable **MagicDNS** and **HTTPS certificates**, and turn off **key expiry** for the Pi so it doesn't drop off after 180 days.
- Don't use `tailscale funnel`. That would put the dashboard on the public internet.

---

## Using it

| Page | |
|---|---|
| **Dashboard** | 24h counters, Pi health strip, things waiting for you, sources (with "Run now"), recent activity |
| **Listings** | Everything seen, filterable by decision and source. The detail page shows the score breakdown, the message preview, and an apply button. |
| **Applications** | Every application and its status (`pending_approval`, `applied`, `dry_run`, `failed`, …) |
| **Accounts** | Site logins: save, test, delete |
| **Settings** | Profile, message template, criteria and scores (JSON), automation (thresholds, daily cap, interval, report time, enabled sources) |
| **System** | Pi temperature, CPU, RAM and swap, app memory, SD card usage, uptime, under-voltage/throttling flags, and 1h/6h/24h charts |

You get a Telegram warning if the Pi reaches 80 °C or reports under-voltage (at most once
every 6 hours per problem). Chart history is kept in memory, so it starts fresh after each restart.

---

## Going live

1. Leave `DRY_RUN=true` for a few days. Automatic applications show up as "🧪 would apply" on Telegram and as `dry_run` on the Applications page.
2. Check that the decisions make sense. Adjust the scores and thresholds on the Settings page.
3. Set `DRY_RUN=false` in `.env` and run `deploy/update.sh --force`.
4. Watch the first real application from each automatic source. Look at the Applications page, and check your account on the site.

> The Maasland respond step after login is matched by button label. Watch the first live
> Maasland application. If its status shows an error or "no explicit confirmation", check the site.

---

## Continuous deployment

```
git push (master)
  └─ GitHub Actions: pytest ──▶ build arm64 image on a native ARM runner ──▶ ghcr.io/chrisx21/auto_apply_service:latest
                                                                                   │
Pi (systemd timer, every 2 min): deploy/update.sh  ◀── pulls (outgoing only) ──────┘
  1. git fast-forward (compose file, Caddyfile, scripts)
  2. new image? start it as the idle colour (blue ↔ green) next to the running one
  3. wait for its health check (/healthz)  ── fails? ──▶ remove it, keep the old one, Telegram alert
  4. stop the old colour gracefully: no new jobs, running scrapes/applications finish (≤ 90 s)
  5. the new container takes over the leader lock → scheduler + Telegram bot; "🚀 Updated" message
```

- **No downtime.** The dashboard stays up throughout: Caddy sends requests to whichever container is healthy. (Tested: 0 failed requests over several swaps.)
- **One active worker.** Both containers serve the dashboard during the overlap, but only the one holding `data/leader.lock` scrapes, applies and talks to Telegram. The lock is released by the kernel when the old process exits, even if it crashes.
- **Failed releases don't go live.** A build that fails its tests isn't published. An image that doesn't become healthy is removed, and that image is skipped on later runs until a new one is pushed.
- **No inbound access.** The Pi polls GitHub; nothing needs to reach the Pi.
- The dashboard footer shows the running version (git commit).

### One-time setup

1. Push to `master` once and wait for the **CI/CD** workflow under the repository's **Actions** tab to go green.
2. Make the image public so the Pi can pull it without credentials: on GitHub, go to your profile → **Packages** → `auto_apply_service` → **Package settings** → **Change visibility** → Public. The image contains no secrets (`.env`, `data/` and `config/` are excluded from the build).
3. On the Pi: `sudo deploy/install.sh`.

### Day to day

```bash
journalctl -u auto-apply-update -f          # watch deployments
systemctl list-timers auto-apply-update     # next check
deploy/update.sh --force                    # redeploy now (e.g. after editing .env)
```

**Rollback:** the previous container is kept (stopped) after each update:

```bash
docker ps -a --filter name=auto-apply        # see which colour is stopped
docker compose start app-blue && docker compose stop app-green   # (or the other way round)
```

The timer would roll forward again on the next run, so pause it while you investigate
(`sudo systemctl stop auto-apply-update.timer`) and push a fix (or `git revert`) to `master`.

### Migrating from the single-container setup

Earlier versions ran one container called `auto-apply` built on the Pi. To switch (about a
minute of downtime, once):

```bash
cd ~/auto_apply_service
docker compose down              # stops the old auto-apply container (data/ is kept)
git pull
deploy/update.sh                 # pulls the image, starts proxy + app-blue
sudo deploy/install.sh
```

---

## Operations

### Auto-start after reboot or power loss

Nothing extra is needed:
- The Pi boots on its own when power comes back.
- Docker is enabled at boot by the install script.
- The proxy and the active app container have `restart: unless-stopped`. The inactive colour stays stopped.
- The update timer runs 1 minute after boot.
- Tailscale and the `serve` config persist too.

To check:

```bash
systemctl is-enabled docker containerd tailscaled auto-apply-update.timer   # enabled ×4
docker ps --filter name=auto-apply                                         # proxy + one app colour
```

Note: a container you stop by hand stays stopped across reboots. The update timer starts
`app-blue` again if no app container is running at all.

### Update

Automatic: push to `master` (see [Continuous deployment](#continuous-deployment)). Data in
`data/` is kept, and missing database tables are created on start.

### Backup

`data/` is the only state you can't rebuild. Copy it now and then. It contains the
encryption key, so keep the backup private.

```bash
# from another machine on your tailnet
rsync -a <pi-user>@<pi-name>:auto_apply_service/data/ ./auto-apply-backup/
```

Pulling the plug can occasionally damage an SD card. A good power supply (check the System
page for under-voltage) and regular backups are the best protection.

### Useful commands

```bash
docker compose logs -f --tail 100 app-blue app-green   # live logs (whichever is running)
deploy/update.sh --force              # restart the app without downtime
docker stats                          # live CPU / memory of the containers
sqlite3 data/app.db '.tables'         # look at the database (apt install sqlite3)
```

---

## Security and privacy

- **No inbound access.** The dashboard listens on `127.0.0.1` only. Remote access goes through Tailscale, and only your own devices can reach it.
- **Secrets stay on the Pi.** `.env`, `data/` and `config/*.local.json` are git-ignored, and also excluded from the Docker build context.
- **Site passwords** are encrypted at rest (Fernet). The key is in `data/secret.key` or `SECRET_KEY`.
- **The Telegram bot** ignores every chat except `TELEGRAM_CHAT_ID`.
- **The container** runs as an unprivileged user (uid 1000).
- **CI** only publishes images from `master`, never from pull requests. The workflow token can only write packages. `/healthz` is the only page without a login, and it only returns ok/leader/version.
- **Never commit** your bot token, chat ID, e-mail credentials, profile, or anything from `data/`. If a token leaks, revoke it with `/revoke` in @BotFather and update `.env`.
- The service respects anti-bot protections and applies at a human pace (a few checks per site per interval, with a daily cap on automatic applications).

---

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/playwright install chromium            # only needed for login/apply flows
.venv/bin/pytest
DATA_DIR=./data .venv/bin/python -m app.main     # http://localhost:8000
```

To test an image locally, build it under the same tag the compose file uses:
`docker build -t ghcr.io/chrisx21/auto_apply_service:latest .`. Note: on macOS keep the
data on a named volume when running two app containers at once. SQLite's shared memory
doesn't work across Docker Desktop's file sharing. (On the Pi, the bind mount is a normal
Linux filesystem and works fine.)

The System page shows "?" on machines without the Pi's `/proc` and `/sys` files (e.g. macOS).
That is expected.

### Adding a source

Create `app/sources/<name>.py` with a `Source` subclass that implements `search()` (list
page → `ScrapedListing`s) and `enrich()` (detail page). Implement `apply()` too if the site
allows automatic applications. Then register it in `app/sources/__init__.py`. Add a saved
copy of a real page under `tests/fixtures/` (with personal data removed) and a parser test.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `update.sh`: could not pull the image | Make the GHCR package public (see [One-time setup](#one-time-setup)), and check the Actions run succeeded. |
| A push didn't deploy | Check the Actions tab (tests must pass), then `journalctl -u auto-apply-update -n 50` on the Pi. |
| "Update failed its health check" | The old version is still running. Check the logs in the journal, then fix and push. `--force` retries the same image. |
| `update.sh`: local changes prevent fast-forward | Someone edited tracked files on the Pi: `git status`, then `git stash` or `git checkout .` |
| Dashboard asks for a login | That's `DASHBOARD_USER` / `DASHBOARD_PASSWORD` from `.env`. |
| Dashboard not reachable | Check `tailscale status`, `tailscale serve status`, and `docker ps` on the Pi (proxy + one app container). |
| No Telegram messages | Press **Test Telegram**. Check the token and chat ID, and that you've messaged the bot at least once. |
| Login to a site fails | Press **Test login** on Accounts. A screenshot of the failed attempt is saved in `data/sessions/`. |
| Pi throttling / under-voltage | See the System page. Use a proper 5.1 V / 2.5 A supply and some airflow. |
