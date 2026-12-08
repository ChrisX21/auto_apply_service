#!/usr/bin/env bash
# Installs a systemd timer that runs deploy/update.sh every 2 minutes (and 1 minute after boot).
# Run once on the Pi from the repository folder:  sudo deploy/install.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }

repo=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
user=${SUDO_USER:-$(stat -c %U "$repo")}
id -nG "$user" | grep -qw docker || { echo "$user must be in the docker group"; exit 1; }

cat > /etc/systemd/system/auto-apply-update.service <<UNIT
[Unit]
Description=Auto-apply: pull and deploy the latest version
Wants=network-online.target
After=network-online.target docker.service

[Service]
Type=oneshot
User=$user
WorkingDirectory=$repo
ExecStart=$repo/deploy/update.sh
TimeoutStartSec=15min
UNIT

cat > /etc/systemd/system/auto-apply-update.timer <<UNIT
[Unit]
Description=Auto-apply: check for updates every 2 minutes

[Timer]
OnBootSec=1min
OnUnitInactiveSec=2min
RandomizedDelaySec=15s

[Install]
WantedBy=timers.target
UNIT

chmod +x "$repo/deploy/update.sh"
systemctl daemon-reload
systemctl enable --now auto-apply-update.timer
echo "Installed. Follow deployments with:  journalctl -u auto-apply-update -f"
