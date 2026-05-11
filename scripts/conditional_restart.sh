#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Moonshot-CEX — Conditional Bot Restart
#
#  Run periodically via systemd timer (every 30 min). Restarts
#  moonshot-bot when ANY of these conditions is met:
#
#    A. STALE STATE (0 positions required):
#       Binance balance fetch timed out ≥5 times in the last 50
#       log lines → stale equity blocks new entries via cash-floor.
#
#    B. IDLE (0 positions required):
#       No trade activity in >IDLE_THRESHOLD_HOURS AND uptime
#       >MIN_UPTIME_HOURS. Clears accumulated cooldowns.
#
#    C. STUCK (safe even with open positions):
#       Bot has positions but opened NO new position AND closed NO
#       trade in >STUCK_THRESHOLD_HOURS. Exchange-side stop-losses
#       protect open positions during the brief restart window
#       (~10s). Bot reconciles them immediately on startup.
#
#  Hard guards: bot must be running, uptime > MIN_UPTIME_HOURS.
#
#  Logs to syslog with tag 'moonshot-restart'.
#    journalctl -t moonshot-restart -n 50
# ─────────────────────────────────────────────────────────────

set -euo pipefail

API_URL="${API_URL:-http://localhost:8080}"
SERVICE="${SERVICE:-moonshot-bot.service}"

IDLE_THRESHOLD_HOURS="${IDLE_THRESHOLD_HOURS:-2}"
STUCK_THRESHOLD_HOURS="${STUCK_THRESHOLD_HOURS:-2}"
MIN_UPTIME_HOURS="${MIN_UPTIME_HOURS:-4}"
BALANCE_TIMEOUT_THRESHOLD="${BALANCE_TIMEOUT_THRESHOLD:-5}"
BOT_LOG="${BOT_LOG:-/home/ubuntu/moonshot-cex/logs/bot.log}"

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

# Hours since most recent activity across open + closed trades.
# Reads last opened_at from portfolio positions and last closed_at from trades.
last_activity_hours() {
    local portfolio_body="$1"
    local trades_body="$2"
    python3 -c "
import sys, json, time
portfolio = json.loads('''$portfolio_body''')
trades    = json.loads('''$trades_body''')
ts = []
for pos in portfolio.get('open_positions', []):
    if pos.get('opened_at'):
        ts.append(pos['opened_at'])
for t in trades.get('trades', []):
    if t.get('opened_at'):
        ts.append(t['opened_at'])
    if t.get('closed_at'):
        ts.append(t['closed_at'])
if not ts:
    print(999)
else:
    print(round((time.time() - max(ts)) / 3600, 2))
" 2>/dev/null || echo 0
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

UPTIME_HRS=$(python3 -c "print(round($UPTIME_SEC/3600.0, 1))")

# ── 3. Fetch portfolio + recent trades (used by all checks) ───
PORTFOLIO_BODY=$(api_get "/api/portfolio" || true)
if [ -z "$PORTFOLIO_BODY" ]; then
    skip "portfolio API unreachable after retries"
fi

TRADES_BODY=$(api_get "/api/trades?limit=10" || true)
if [ -z "$TRADES_BODY" ]; then
    skip "trades API unreachable after retries"
fi

OPEN=$(echo "$PORTFOLIO_BODY" | python3 -c \
    'import sys,json
try: print(json.load(sys.stdin).get("open_count", -1))
except Exception: print(-1)' 2>/dev/null || echo "-1")

if [ "$OPEN" = "-1" ]; then
    skip "could not parse open_count from portfolio response"
fi

TIMEOUT_COUNT=$(tail -50 "$BOT_LOG" 2>/dev/null \
    | grep -c "balance fetch timed out" 2>/dev/null || echo 0)

# ── 4. Route by open position count ───────────────────────────
if [ "$OPEN" = "0" ]; then

    # ── 4A. Stale-state: balance timeouts with no open positions ─
    if [ "$TIMEOUT_COUNT" -ge "$BALANCE_TIMEOUT_THRESHOLD" ]; then
        log "restart [STALE STATE]: uptime=${UPTIME_HRS}h open=0 timeouts=${TIMEOUT_COUNT}>=${BALANCE_TIMEOUT_THRESHOLD}"
        RESTART_REASON="stale_balance_timeout_x${TIMEOUT_COUNT}"

    else
        # ── 4B. Idle: no activity in >IDLE_THRESHOLD_HOURS ──────
        ACTIVITY_HRS=$(last_activity_hours "$PORTFOLIO_BODY" "$TRADES_BODY")
        SHOULD=$(python3 -c "print('yes' if float('$ACTIVITY_HRS') >= $IDLE_THRESHOLD_HOURS else 'no')")
        if [ "$SHOULD" != "yes" ]; then
            skip "active ${ACTIVITY_HRS}h ago < ${IDLE_THRESHOLD_HOURS}h threshold (timeouts=${TIMEOUT_COUNT})"
        fi
        log "restart [IDLE]: uptime=${UPTIME_HRS}h open=0 last_activity=${ACTIVITY_HRS}h>=${IDLE_THRESHOLD_HOURS}h"
        RESTART_REASON="idle_${ACTIVITY_HRS}h"
    fi

else

    # ── 4C. Stuck: has positions but zero new activity for >STUCK_THRESHOLD_HOURS
    #  Safe because exchange stop-losses protect open positions during ~10s restart.
    #  Exception: skip if any position is a "runner" (unrealized PnL > +0.5%) —
    #  a winning trade should never be interrupted mid-run.
    RUNNER=$(echo "$PORTFOLIO_BODY" | python3 -c '
import sys, json
d = json.load(sys.stdin)
runner = any(
    p.get("unrealized_pnl_pct", 0) > 0.5
    for p in d.get("open_positions", [])
)
print("yes" if runner else "no")
' 2>/dev/null || echo "no")

    if [ "$RUNNER" = "yes" ]; then
        skip "${OPEN} position(s) open with a runner in profit (>+0.5% PnL) — letting it run"
    fi

    ACTIVITY_HRS=$(last_activity_hours "$PORTFOLIO_BODY" "$TRADES_BODY")
    SHOULD=$(python3 -c "print('yes' if float('$ACTIVITY_HRS') >= $STUCK_THRESHOLD_HOURS else 'no')")
    if [ "$SHOULD" != "yes" ]; then
        skip "${OPEN} position(s) open, last activity ${ACTIVITY_HRS}h ago < ${STUCK_THRESHOLD_HOURS}h stuck threshold"
    fi
    log "restart [STUCK]: uptime=${UPTIME_HRS}h open=${OPEN} last_activity=${ACTIVITY_HRS}h>=${STUCK_THRESHOLD_HOURS}h (exchange SL protect positions)"
    RESTART_REASON="stuck_${OPEN}pos_${ACTIVITY_HRS}h"

fi

# ── 5. All gates passed — restart ─────────────────────────────
log "triggering restart: reason=${RESTART_REASON:-unknown}"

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
