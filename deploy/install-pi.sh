#!/usr/bin/env bash
# Install the Instant Pot panel on a Raspberry Pi and start it at boot.
# The page listens on the home network so a phone can open it.
#
# Run from the cloned repo, as the normal user, not with sudo:
#
#     bash deploy/install-pi.sh
#     PORT=8080 bash deploy/install-pi.sh
#
# Safe to run again after git pull.

set -euo pipefail

SERVICE_NAME="instantpot-panel"
PORT="${PORT:-8765}"

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

if [ "$(id -u)" -eq 0 ]; then
    fail "Run this as your normal user, without sudo: bash deploy/install-pi.sh"
fi

command -v systemctl >/dev/null || fail "systemd (systemctl) is required."
command -v apt-get >/dev/null || fail "This script expects Raspberry Pi OS or another Debian-based system."

case "$PORT" in
    ''|*[!0-9]*) fail "PORT must be a number, got '$PORT'." ;;
esac

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="$(id -un)"
RUN_HOME="$HOME"
CONFIG_DIR="$RUN_HOME/.config/instantpot-local"
TEMPLATE="$APP_DIR/deploy/$SERVICE_NAME.service"

[ -f "$APP_DIR/pyproject.toml" ] || fail "Can't find pyproject.toml in $APP_DIR."
[ -f "$TEMPLATE" ] || fail "Can't find $TEMPLATE."

case "$APP_DIR$RUN_HOME" in
    *[[:space:]\|]*) fail "The repo path or home folder contains a space or '|'. Clone the repo into a folder without one." ;;
esac

echo "Installing for user '$RUN_USER' from $APP_DIR (port $PORT)"

say "System packages"
missing=()
for pkg in git python3-venv python3-pip; do
    dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if [ "${#missing[@]}" -gt 0 ]; then
    sudo apt-get update
    sudo apt-get install -y "${missing[@]}"
else
    echo "Already installed."
fi

say "Python environment"
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
    python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --disable-pip-version-check -e "$APP_DIR"

say "Cooker config"
mkdir -p "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"
if [ -f "$CONFIG_DIR/credentials.json" ]; then
    chmod 600 "$CONFIG_DIR/credentials.json"
    echo "Found $CONFIG_DIR/credentials.json"
else
    cat <<MSG
No saved key at $CONFIG_DIR/credentials.json.
Open the page and pair the cooker from there, or copy credentials.json and
panel.json from the computer that already paired. Do not run provision again
if a working key already exists: a new pairing replaces that key.
MSG
fi

say "systemd service"
tmp_unit="$(mktemp)"
trap 'rm -f "$tmp_unit"' EXIT
sed -e "s|@USER@|$RUN_USER|g" \
    -e "s|@HOME@|$RUN_HOME|g" \
    -e "s|@APP_DIR@|$APP_DIR|g" \
    -e "s|@PORT@|$PORT|g" \
    "$TEMPLATE" > "$tmp_unit"
sudo install -m 644 "$tmp_unit" "/etc/systemd/system/$SERVICE_NAME.service"
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME" >/dev/null
sudo systemctl restart "$SERVICE_NAME"

sleep 2
if ! systemctl is-active --quiet "$SERVICE_NAME"; then
    echo "The service didn't stay running. See the log with:"
    echo "    journalctl -u $SERVICE_NAME -n 50 --no-pager"
    exit 1
fi

address="$(hostname -I 2>/dev/null | awk '{print $1}')"
cat <<MSG

The panel is running on the home network.
    http://$(hostname).local:$PORT
MSG
if [ -n "${address:-}" ]; then
    echo "    http://$address:$PORT"
fi
cat <<MSG

Anyone on this Wi-Fi who can open that address can start the cooker.
Do not forward port $PORT on the router.

Follow the log:      journalctl -u $SERVICE_NAME -f
Restart the service: sudo systemctl restart $SERVICE_NAME
MSG
