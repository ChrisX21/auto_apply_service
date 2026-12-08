#!/usr/bin/env bash
# Pull-based continuous deployment with a blue/green swap.
#
#   1. fast-forward the git checkout (compose file, Caddyfile, this script)
#   2. pull the latest image built by GitHub Actions
#   3. if it differs from the running one: start the idle colour, wait until healthy,
#      stop the old colour gracefully (it finishes running jobs, then the new one takes
#      over the leader lock), and keep the old container around for rollback
#
# Run by the auto-apply-update.timer systemd unit every few minutes; safe to run by hand.
# Usage: deploy/update.sh [--force]     (--force redeploys even if the image is unchanged)
#
# The whole script is wrapped in main() so bash parses it completely before running:
# `git merge` below may replace this very file.

main() {
  set -euo pipefail
  cd "$(dirname "$(readlink -f "$0")")/.."

  exec 9>"${TMPDIR:-/tmp}/auto-apply-update.lock"
  if command -v flock >/dev/null; then  # util-linux; always present on Raspberry Pi OS
    flock -n 9 || { echo "another update is running"; exit 0; }
  fi

  local force=0
  [[ "${1:-}" == "--force" ]] && force=1

  log() { echo "$(date '+%F %T') $*"; }
  notify() {  # Telegram message using the bot configured in .env (no-op if not configured)
    local token chat
    token=$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' .env 2>/dev/null | tr -d '"'"'" | tail -n1)
    chat=$(sed -n 's/^TELEGRAM_CHAT_ID=//p' .env 2>/dev/null | tr -d '"'"'" | tail -n1)
    [[ -n "$token" && -n "$chat" ]] || return 0
    curl -s -m 15 -o /dev/null "https://api.telegram.org/bot$token/sendMessage" \
      --data-urlencode "chat_id=$chat" --data-urlencode "text=$1" || true
  }
  local failed_marker=.deploy-failed-image

  # 1. Repository files (compose / Caddyfile / scripts).
  if git fetch -q origin 2>/dev/null; then
    local branch
    branch=$(git rev-parse --abbrev-ref HEAD)
    if [[ $(git rev-parse HEAD) != $(git rev-parse "origin/$branch") ]]; then
      if git merge -q --ff-only "origin/$branch"; then
        log "repo updated to $(git rev-parse --short HEAD)"
        # Config files may have changed: re-run the new version of this script.
        exec "$0" "$@"
      else
        log "WARNING: local changes prevent fast-forward; fix with 'git status'"
      fi
    fi
  else
    log "WARNING: git fetch failed (offline?)"
  fi

  local image
  image=$(docker compose config --images | grep -v caddy | head -n1)

  # 2. Image.
  if ! docker pull -q "$image" >/dev/null; then
    log "WARNING: could not pull $image"
    exit 1
  fi
  local latest
  latest=$(docker image inspect -f '{{.Id}}' "$image")

  docker compose up -d proxy >/dev/null 2>&1

  # Which colour is running, and with which image?
  local active="" active_image=""
  for colour in blue green; do
    if [[ $(docker inspect -f '{{.State.Running}}' "auto-apply-$colour" 2>/dev/null) == "true" ]]; then
      if [[ -n "$active" ]]; then
        # Both running (interrupted update): keep only one; the check below redeploys if needed.
        log "both colours running; stopping $active"
        docker compose stop "app-$active" >/dev/null
      fi
      active=$colour
      active_image=$(docker inspect -f '{{.Image}}' "auto-apply-$colour")
    fi
  done

  if [[ -z "$active" ]]; then
    log "nothing running: starting app-blue"
    docker compose up -d app-blue
    exit 0
  fi
  if [[ "$active_image" == "$latest" && $force -eq 0 ]]; then
    exit 0  # up to date
  fi
  if [[ "$(cat "$failed_marker" 2>/dev/null)" == "$latest" && $force -eq 0 ]]; then
    exit 0  # this image already failed once; wait for a fixed one (or run with --force)
  fi

  local target
  target=$([[ "$active" == "blue" ]] && echo green || echo blue)
  local version
  version=$(docker image inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$image" | sed -n 's/^APP_VERSION=//p')
  log "deploying ${version:0:7} on $target (replacing $active)"

  # 3. Start the new colour next to the old one.
  docker compose up -d --no-deps --force-recreate "app-$target"

  local status="starting" waited=0
  while [[ "$status" != "healthy" && $waited -lt 240 ]]; do
    sleep 3; waited=$((waited + 3))
    status=$(docker inspect -f '{{.State.Health.Status}}' "auto-apply-$target" 2>/dev/null || echo missing)
    [[ "$status" == "unhealthy" || "$status" == "missing" ]] && break
    # Crashing on start: Docker keeps restarting it, so it never reaches "unhealthy".
    if [[ $(docker inspect -f '{{.RestartCount}}' "auto-apply-$target" 2>/dev/null || echo 0) -ge 2 ]]; then
      status="crash-looping"; break
    fi
  done
  if [[ "$status" != "healthy" ]]; then
    log "ERROR: app-$target is $status after ${waited}s; keeping app-$active. Last logs:"
    docker logs --tail 40 "auto-apply-$target" 2>&1 || true
    docker compose stop "app-$target" >/dev/null || true
    docker compose rm -f "app-$target" >/dev/null || true
    echo "$latest" > "$failed_marker"
    notify "⚠️ Auto-apply update ${version:0:7} failed its health check ($status). Still running the previous version. Logs: journalctl -u auto-apply-update"
    exit 1
  fi
  log "app-$target is healthy; stopping app-$active"

  # Graceful stop: the old container finishes running jobs (up to 90 s) and releases the
  # leader lock; the new one takes over scheduling and Telegram within a second.
  docker compose stop "app-$active" >/dev/null

  local leader=""
  for _ in $(seq 1 20); do
    leader=$(docker exec "auto-apply-$target" python -c \
      "import json,urllib.request;print(json.load(urllib.request.urlopen('http://127.0.0.1:8000/healthz'))['leader'])" \
      2>/dev/null || true)
    [[ "$leader" == "True" ]] && break
    sleep 1
  done
  if [[ "$leader" != "True" ]]; then
    log "WARNING: app-$target has not become leader yet"
  fi

  # The stopped container stays for an instant rollback:
  #   docker compose start app-$active && docker compose stop app-$target
  rm -f "$failed_marker"
  docker image prune -f >/dev/null || true
  log "done: app-$target is live"
}

main "$@"
exit
