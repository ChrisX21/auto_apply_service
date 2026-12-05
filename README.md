# auto_apply_service

Self-hosted service for a Raspberry Pi that watches Maastricht rental sites, ranks studios
against your criteria, applies automatically where a site allows it, and asks you on
Telegram when it needs a decision. Everything runs in one container and only makes
**outgoing** connections, so no port forwarding is needed.

## How it works

```
every ~5 min, per source
  scrape list → new listing? → fetch details → geocode (PDOK → CBS neighbourhood)
  → hard filters → score 0..100 → decide:
      auto_apply    score ≥ 70, preferred area, no open questions, automatic source, ≤ 3/day
      ask_approval  automatic source but something needs you (≥ €1000, huurtoeslag unclear, other area…)
      manual_apply  good match on a notify-only source → Telegram msg with link + ready message
      low_score / rejected / closed / duplicate → only in the daily report
daily 20:00 → Telegram summary + HTML e-mail report
every 12 h  → refresh logged-in sessions (re-login if expired)
```

| Source | Listings | Applying |
|---|---|---|
| Woonmanagement Maastricht (wmm.nl) | HTTP | **automatic** (reaction form, no account) |
| Maasland Relocation | HTTP | **automatic** (account, headless Chromium) |
| M&G Housing | HTTP | manual: form has an anti-bot check |
| Pararius (+ Green Housing) | your Pararius **e-mail alerts** via IMAP | manual: site is behind Cloudflare |

Scoring (all editable on the Settings page):
- **Price** (40%): 100 at ≤ €800, falling to 0 at €1000. Listings ≥ €1000 always need approval, and anything above €1250 is ignored.
- **Location** (35%): Jekerkwartier 100, Kommelkwartier 90, Binnenstad 80, Wyck 75, Mariaberg/Randwyck 70, rest of the centre 70, elsewhere 25.
- **Size** (25%): 0 at ≤ 18 m², 100 at ≥ 40 m².
- **Unfurnished**: +3.
- **Hard requirements**: Maastricht; a studio or a ≤1-bedroom independent flat (no rooms); registration not refused; huurtoeslag possible (explicit on the listing, or basic rent ≤ €932.93).

## Setup on the Pi (Raspberry Pi OS 64-bit)

```bash
# 1. Docker
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER && newgrp docker

# 2. Tailscale (remote access to the dashboard without port forwarding)
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up            # log in; install Tailscale on your phone/laptop too

# 3. The app
git clone https://github.com/ChrisX21/auto_apply_service.git auto_apply_service && cd auto_apply_service
cp .env.example .env && nano .env
mkdir -p data config         # put profile.local.json in config/ (see config/profile.example.json)
docker compose up -d --build # first build on a Pi 3B+ takes ~15-20 min
```

Dashboard: `http://<pi-name>:8000` from any device on your tailnet.

A Pi 3B+ has 1 GB of RAM. Add swap before the first build: set `CONF_SWAPSIZE=1024` in `/etc/dphys-swapfile`, then run `sudo systemctl restart dphys-swapfile`.

### Telegram
1. Message **@BotFather** → `/newbot` → copy the token to `TELEGRAM_BOT_TOKEN`.
2. Send your bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id` to `TELEGRAM_CHAT_ID`.
3. Restart, then use the "Test Telegram" button on the dashboard. Bot commands: `/status`, `/top`, `/run`, `/report`.

### Pararius alerts
1. Create a mailbox for the bot (for example a new Gmail account), turn on 2FA, and create an **App Password**.
2. Fill in `IMAP_*` (Gmail: `imap.gmail.com`), and `SMTP_*` if you want the daily report by e-mail.
3. On Pararius, save a search (Maastricht · studio · max €1000) with **instant e-mail alerts** to that address.

The parser handles the usual link formats. After the first alert arrives, check the listing on the dashboard and its "Raw data" section.

### Maasland account
Register on maaslandrelocation.nl, then enter the login on the **Accounts** page. It's stored encrypted in `data/`. Press **Test login**.

## Going live
The service starts with `DRY_RUN=true`: it does everything except submit. Instead you get "🧪 would apply" messages. Once those look right, set `DRY_RUN=false` in `.env` and run `docker compose up -d`.

⚠️ Maasland's respond step after login couldn't be inspected without an account. Watch the first live Maasland application, and check `Applications` for errors.

## Development
```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
DATA_DIR=./data .venv/bin/python -m app.main   # http://localhost:8000
```
