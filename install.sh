#!/usr/bin/env bash
# Sets up AeroEye on a Raspberry Pi. Safe to run again after a git pull.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$ROOT/.env"
cd "$ROOT"

fail() { echo "[-] $*" >&2; exit 1; }

[ "$EUID" -eq 0 ] || fail "Run it with sudo: sudo ./install.sh"
[ "$(dpkg --print-architecture)" = arm64 ] || fail "A 64-bit Raspberry Pi OS is required."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || fail "Python 3.11 or newer is required."
[ -s model/model.tflite ] || fail "model/model.tflite is missing."

echo "[+] Installing system packages..."
apt-get update
apt-get install -y python3-venv ffmpeg libzbar0 network-manager bluez rfkill

echo "[+] Installing Python packages..."
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

if ! grep -qsE '^(export )?(AEROEYE_WS_KEY|REVERB_APP_KEY|PUSHER_APP_KEY|WS_KEY)=.' "$ENV_FILE"; then
    key="${REVERB_APP_KEY:-}"
    [ -n "$key" ] || read -rp "Reverb app key (REVERB_APP_KEY in the backend's .env): " key
    [[ "$key" =~ ^[A-Za-z0-9_-]+$ ]] || fail "Invalid Reverb app key."
    touch "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    # The leading newline protects against a last line without one.
    printf "\nREVERB_APP_KEY='%s'\n" "$key" >> "$ENV_FILE"
fi

echo "[+] Installing the service..."
sed "s|@ROOT@|$ROOT|g" deploy/aeroeye.service > /etc/systemd/system/aeroeye.service
systemctl daemon-reload
systemctl enable aeroeye
systemctl restart aeroeye

if ! grep -qsE '^(export )?AEROEYE_RTSP_URL=.' "$ENV_FILE"; then
    echo "[!] AEROEYE_RTSP_URL is not in .env: video goes to rtsp://127.0.0.1:8554 (this Pi)."
    echo "    Set it to the backend's mediamtx, e.g. AEROEYE_RTSP_URL='rtsp://192.168.1.10:8554'"
fi
echo "[+] Done. Logs: journalctl -u aeroeye -f"
