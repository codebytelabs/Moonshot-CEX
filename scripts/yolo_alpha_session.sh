#!/usr/bin/env bash
# Install / refresh Binance web session for Alpha autopilot fills.
# Usage:
#   ./scripts/yolo_alpha_session.sh
#   # paste cookie when prompted, or:
#   BINANCE_WEB_COOKIE='...' BINANCE_CSRF='...' ./scripts/yolo_alpha_session.sh --from-env

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/data/yolo/alpha_session.env"
mkdir -p "$(dirname "$OUT")"

if [[ "${1:-}" == "--from-env" ]]; then
  COOKIE="${BINANCE_WEB_COOKIE:-}"
  CSRF="${BINANCE_CSRF:-}"
else
  echo "=== MoonShotCEX YOLO — Alpha session setup ==="
  echo "1) Open https://www.binance.com and log in"
  echo "2) Open DevTools → Network → click any private request"
  echo "3) Copy Request Headers → Cookie (full string)"
  echo "4) Optional: copy csrftoken value"
  echo ""
  read -r -p "Paste Cookie: " COOKIE
  read -r -p "Paste CSRF (or empty): " CSRF
fi

if [[ -z "${COOKIE}" || ${#COOKIE} -lt 40 ]]; then
  echo "ERROR: cookie too short / empty" >&2
  exit 1
fi

umask 077
cat > "$OUT" <<EOF
# Alpha web session — chmod 600 — do not commit
BINANCE_WEB_COOKIE=${COOKIE}
BINANCE_CSRF=${CSRF}
EOF
chmod 600 "$OUT"
echo "Wrote $OUT"

# Validate if python available
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  cd "$ROOT"
  PYTHONPATH="$ROOT" "$ROOT/.venv/bin/python" - <<'PY'
from yolo.alpha_session import AlphaSessionTrader
from yolo.config import YoloConfig
t = AlphaSessionTrader(YoloConfig())
print(t.ping())
PY
fi

echo "Restart YOLO: systemctl restart moonshot-yolo"
