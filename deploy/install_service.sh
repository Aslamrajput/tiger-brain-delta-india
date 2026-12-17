#!/usr/bin/env bash
# Install or update the paper-trading systemd service on this host.
# Works on Ubuntu/Debian and Amazon Linux/RHEL (dnf). Run from anywhere.
#
#   bash deploy/install_service.sh              # deps + systemd service, then restart
#   bash deploy/install_service.sh --deps-only  # only create .venv and install requirements
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="${SERVICE_NAME:-tiger-brain-paper}"
RUN_USER="${RUN_USER:-${SUDO_USER:-$(id -un)}}"
POLL_INTERVAL_SECONDS="${POLL_INTERVAL_SECONDS:-60}"
DEPS_ONLY=0
[ "${1:-}" = "--deps-only" ] && DEPS_ONLY=1

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ -f "$APP_DIR/delta_algo/paper_runner.py" ] || die "$APP_DIR is not the app directory"

python_bin="${PYTHON:-}"
if [ -z "$python_bin" ]; then
  for candidate in python3.12 python3.11 python3; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    if "$candidate" -c 'import venv, ensurepip' >/dev/null 2>&1; then
      python_bin="$candidate"
      break
    fi
  done
fi
[ -n "$python_bin" ] || die "no python3 with venv support. Install python3.12 (dnf/apt) and retry."

if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  "$python_bin" -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
"$APP_DIR/.venv/bin/python" -m pip install --quiet -r "$APP_DIR/requirements.txt"
"$APP_DIR/.venv/bin/python" -c 'import pandas, requests, numpy' \
  || die "runtime dependencies failed to import"

[ "$DEPS_ONLY" -eq 1 ] && exit 0

sudo tee "/etc/systemd/system/${SERVICE_NAME}.service" >/dev/null <<UNIT
[Unit]
Description=Tiger Brain Delta India BTC paper trader
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${APP_DIR}
Environment=PYTHONUNBUFFERED=1
Environment=TZ=Asia/Kolkata
Environment=POLL_INTERVAL_SECONDS=${POLL_INTERVAL_SECONDS}
ExecStart=${APP_DIR}/.venv/bin/python -m delta_algo.paper_runner
Restart=always
RestartSec=30
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME" >/dev/null 2>&1
sudo systemctl restart "$SERVICE_NAME"
sleep 6
sudo systemctl is-active "$SERVICE_NAME"
sudo journalctl -u "$SERVICE_NAME" -n 15 --no-pager
