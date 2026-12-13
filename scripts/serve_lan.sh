#!/bin/bash
# Serve the app over HTTPS on the LAN so phones can use the microphone.
# Usage: scripts/serve_lan.sh   -> https://localhost:8787/test and https://<LAN-IP>:8787/test
cd "$(dirname "$0")/.."
mkdir -p certs
IP=$(ipconfig getifaddr en0 2>/dev/null); [ -z "$IP" ] && IP=$(ipconfig getifaddr en1 2>/dev/null)
if [ ! -f certs/lan.crt ] || ! openssl x509 -in certs/lan.crt -noout -ext subjectAltName 2>/dev/null | grep -q "$IP"; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -keyout certs/lan.key -out certs/lan.crt \
    -subj "/CN=errand-agent-lan" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1${IP:+,IP:$IP}" >/dev/null 2>&1
  chmod 600 certs/lan.key
fi
[ -f .env ] && set -a && . ./.env && set +a
[ -f "$HOME/.config/notte/env.sh" ] && source "$HOME/.config/notte/env.sh"
echo "Local:  https://localhost:8787/test"
echo "Phone:  https://$IP:8787/test   (same Wi-Fi; accept the self-signed certificate warning)"
exec env PYTHONPATH=. .venv/bin/python -m uvicorn app.server:app --host 0.0.0.0 --port 8787 \
  --ssl-keyfile certs/lan.key --ssl-certfile certs/lan.crt
