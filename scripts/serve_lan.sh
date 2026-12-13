#!/bin/bash
# Serve the app over HTTPS on the LAN so phones can use the microphone.
# Usage: scripts/serve_lan.sh   -> https://localhost:8787/test and https://<LAN-IP>:8787/test
# DEMO=1 scripts/serve_lan.sh  -> same, but live errands run inside smolvm (ERRAND_SANDBOX=smolvm)
#        and each run gets one traceroot trace (needs Python 3.13 + traceroot, and TRACEROOT_API_KEY).
# PORT=8799 overrides the port (for smoke tests).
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
PY=.venv/bin/python
PORT=${PORT:-8787}
if [ "${DEMO:-0}" = "1" ]; then
  export ERRAND_SANDBOX=smolvm
  # traceroot does not install on Python 3.14: prefer a 3.13 venv that has it.
  for cand in .venv-trace/bin/python "${HOME}/Desktop/pah-learning/.venv/bin/python"; do
    if [ -x "${cand}" ] && "${cand}" -c "import traceroot" >/dev/null 2>&1; then PY=${cand}; break; fi
  done
  if ! "${PY}" -c "import traceroot" >/dev/null 2>&1; then PY=.venv/bin/python; fi
  # Key: TRACEROOT_API_KEY from the environment or .env; else read it from the traceroot CLI login (never printed).
  if [ -z "${TRACEROOT_API_KEY:-}" ] && [ -f "${HOME}/Desktop/pah-learning/.env" ]; then
    set -a; . "${HOME}/Desktop/pah-learning/.env"; set +a
  fi
  export TRACEROOT_ENABLED=${TRACEROOT_ENABLED:-true}
  TK=MISSING; [ -n "${TRACEROOT_API_KEY:-}" ] && TK=present
  TC=missing; [ -f .traceroot/setup.json ] && TC=present
  echo "DEMO: sandbox=${ERRAND_SANDBOX} python=${PY} traceroot_key=${TK} trace_config=${TC}"
fi
echo "Local:  https://localhost:${PORT}/test"
echo "Phone:  https://$IP:$PORT/test   (same Wi-Fi; accept the self-signed certificate warning)"
exec env PYTHONPATH=. "${PY}" -m uvicorn app.server:app --host 0.0.0.0 --port "${PORT}" \
  --ssl-keyfile certs/lan.key --ssl-certfile certs/lan.crt
