#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Moonshot-CEX — Conditional Bot Restart
#
#  Run periodically via systemd timer (every 30 min). Restarts
#  moonshot-bot ONLY when:
#    1. Zero open positions
#    2. No trades closed in the last IDLE_THRESHOLD_HOURS hours
#    3. Bot uptime > MIN_UPTIME_HOURS (avoid restart loops)
#
#  Why: clears stale rolling-WR cooldowns, per-setup pauses, and
#  drawdown halt counters that accumulate during a quiet session.
#  See @/src/risk_manager.py:166-169 — session resets are intentional
#  per v7.7 design. This timer makes that reset automatic, but only
#  when it's safe (no open positions to orphan their stop-losses).
#
#  Logs to syslog with tag 'moonshot-restart'.
#    journalctl -t moonshot-restart -n 50
# ─────────────────────────────────────────────────────────────

set -euo pipefail

API_URL="${API_URL:-http://localhost:8080}"
SERVICE="${SERVICE:-moonshot-bot.service}"
MONGO_CONTAINER="${MONGO_CONTAINER:-moonshot-mongo}"
MONGO_DB="${MONGO_DB:-apex_swarm}"

IDLE_THRESHOLD_HOURS="${IDLE_THRESHOLD_HOURS:-2}"
MIN_UPTIME_HOURS="${MIN_UPTIME_HOURS:-4}"

log() {
    echo "$*"
    logger -t moonshot-restart "$*" 2>/dev/null || true
}

skip() {
    log "skip: $*"
    exit 0
}

# Curl an endpoint with up to 3 retries (transient bot busy → empty body).
# Echos the response body on success, empty on failure.
api_get() {
    local path="$1"
    local body=""
    for attempt in 1 2 3; do
        body=$(curl -s --max-time 8 "${API_URL}${path}" 2>/dev/null || true)
        if [ -n "$body" ] && [ "${body:0:1}" = "{" ]; then
            echo "$body"
            return 0
        fi
        sleep 2
    done
    echo ""
    return 1
}

# ── 1. Bot must be running ────────────────────────────────────
if ! systemctl is-active --quiet "$SERVICE"; then
    skip "$SERVICE is not active"
fi

# ── 2. Min-uptime guard (don't restart-loop) ──────────────────
HEALTH_BODY=$(api_get "/health" || true)
if [ -z "$HEALTH_BODY" ]; then
    skip "health API unreachable after retries"
fi

UPTIME_SEC=$(echo "$HEALTH_BODY" | python3 -c \
    'import sys,json
try: print(int(json.load(sys.stdin).get("uptime",0)))
except Exception: print(0)' 2>/dev/null || echo 0)

if [ "$UPTIME_SEC" -lt $((MIN_UPTIME_HOURS * 3600)) ]; then
    UPTIME_HRS=$(python3 -c "print(round($UPTIME_SEC/3600.0, 1))")
    skip "uptime ${UPTIME_HRS}h < ${MIN_UPTIME_HOURS}h min"
fi

# ── 3. Zero open positions ────────────────────────────────────
PORTFOLIO_BODY=$(api_get "/api/portfolio" || true)
if [ -z "$PORTFOLIO_BODY" ]; then
    skip "portfolio API unreachable after retries"
fi

OPEN=$(echo "$PORTFOLIO_BODY" | python3 -c \
    'import sys,json
try: print(json.load(sys.stdin).get("open_count", -1))
except Exception: print(-1)' 2>/dev/null || echo "-1")

if [ "$OPEN" = "-1" ]; then
    skip "could not parse open_count from portfolio response"
fi

if [ "$OPEN" != "0" ]; then
    skip "$OPEN open position(s) — restart unsafe"
fi

# ── 4. Idle for >= IDLE_THRESHOLD_HOURS ───────────────────────
LAST_TRADE_HRS=$(docker exec "$MONGO_CONTAINER" mongosh --quiet "$MONGO_DB" --eval '
var last = db.trades.find({pnl_usd:{$exists:true}}).sort({saved_at:-1}).limit(1).toArray()[0];
if(last) print(((Math.floor(Date.now()/1000) - last.saved_at)/3600).toFixed(2));
else print(999);
' 2>/dev/null | tr -d '[:space:]')

if [ -z "$LAST_TRADE_HRS" ]; then
    skip "could not read last trade time from mongo"
fi

SHOULD_RESTART=$(python3 -c "print('yes' if $LAST_TRADE_HRS >= $IDLE_THRESHOLD_HOURS else 'no')")

if [ "$SHOULD_RESTART" != "yes" ]; then
    skip "last trade ${LAST_TRADE_HRS}h ago < ${IDLE_THRESHOLD_HOURS}h threshold"
fi

# ── 5. All gates passed — restart ─────────────────────────────
UPTIME_HRS=$(python3 -c "print(round($UPTIME_SEC/3600.0, 1))")
log "restart conditions met: uptime=${UPTIME_HRS}h, open=0, idle=${LAST_TRADE_HRS}h — restarting $SERVICE"

if [ "$EUID" -eq 0 ]; then
    systemctl restart "$SERVICE"
else
    sudo -n systemctl restart "$SERVICE"
fi

sleep 8

if systemctl is-active --quiet "$SERVICE"; then
    log "restart ok: $SERVICE active"
else
    log "restart FAILED: $SERVICE not active after 8s"
    exit 1
fi
