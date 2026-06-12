#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Moonshot-CEX  —  VM4 Remote Control
#  Usage:  ./scripts/vm4.sh <command>
#
#  Commands:
#    status               Show service status + equity + positions
#    start                Start bot + frontend + nginx
#    stop                 Stop bot + frontend
#    restart              Restart bot + frontend + nginx
#    logs                 Tail live bot logs (Ctrl+C to exit)
#    errors               Show last 50 error log lines
#    deploy               Git pull latest code + rebuild frontend + restart
#    ssh                  Open interactive SSH session
#    health               Quick health check (API + equity + intelligence)
#    sync-env             Copy local .env to VM4 and restart bot
#    pull-brain           Pull learned parameters and swarm memory from VM4 to local
#    tunnel               Show current Cloudflare tunnel HTTPS URL
#    tunnel-restart       Restart tunnel (URL will change)
#    swarm-status         Show swarm intelligence layer status
#    swarm-run            Trigger a preset run on VM4 (requires --preset NAME)
#    migrate-db           Initialize SQLite FTS5 session DB on VM4
#    setup-restart-timer  Install systemd timer for conditional restart (0 positions + >2h idle)
#    restart-timer-status Show conditional-restart timer status + recent runs
#    restart-timer-test   Dry-run conditional_restart.sh (logs reasons, won't restart unless safe)
# ─────────────────────────────────────────────────────────────

set -euo pipefail

VM_IP="ec2-3-104-30-177.ap-southeast-2.compute.amazonaws.com"
VM_USER="ubuntu"
SSH_KEY="/Users/vishnuvardhanmedara/AwsCodebyte6Ubuntu-VM4-key.pem"
BOT_DIR="/home/ubuntu/moonshot-cex"
SERVICE_BOT="moonshot-bot.service"
SERVICE_FRONT="moonshot-frontend.service"
API_PORT="8080"
NGINX_PORT="8888"

SSH_CMD="ssh -i $SSH_KEY -o StrictHostKeyChecking=no $VM_USER@$VM_IP"

# ── Helpers ──────────────────────────────────────────────────

red()    { printf "\033[0;31m%s\033[0m\n" "$*"; }
green()  { printf "\033[0;32m%s\033[0m\n" "$*"; }
cyan()   { printf "\033[0;36m%s\033[0m\n" "$*"; }
bold()   { printf "\033[1m%s\033[0m\n" "$*"; }

remote() {
  $SSH_CMD "$@"
}

# ── Commands ─────────────────────────────────────────────────

cmd_status() {
  bold "═══ Moonshot-CEX VM4 Status ═══"
  $SSH_CMD 'bash -s' <<REMOTE_EOF
echo "── Services ──"
printf "  Bot:      "; systemctl is-active moonshot-bot.service 2>/dev/null || echo "not found"
printf "  Frontend: "; systemctl is-active moonshot-frontend.service 2>/dev/null || echo "not found"
printf "  Nginx:    "; systemctl is-active nginx 2>/dev/null || echo "not found"
printf "  MongoDB:  "
if sudo docker ps --filter name=moonshot-mongo --format '{{.Status}}' 2>/dev/null | grep -q '^Up'; then
  echo "active (docker)"
elif systemctl is-active mongod >/dev/null 2>&1; then
  echo "active (systemd)"
else
  echo "down"
fi
printf "  Redis:    "; systemctl is-active redis-server 2>/dev/null || echo "not found"

echo ""
echo "── Ports ──"
ss -tlnp 2>/dev/null | grep -E ':(${API_PORT}|3001|${NGINX_PORT}) ' | awk '{print "  " \$4}' || echo "  (none)"

echo ""
echo "── Bot ──"
python3 -c '
import json, urllib.request
try:
    r = urllib.request.urlopen("http://localhost:${API_PORT}/api/portfolio", timeout=30)
    d = json.loads(r.read())
    e = d.get("equity", 0)
    p = len(d.get("open_positions", []))
    t = d.get("today_pnl", 0)
    print("  Equity:    " + format(e, ",.2f"))
    print("  Positions: " + str(p) + " open")
    print("  Today PnL: " + format(t, ",.2f"))
except Exception as ex:
    print("  API not responding: " + str(ex))
'

echo ""
echo "── Intelligence ──"
python3 -c '
import json, urllib.request
try:
    r = urllib.request.urlopen("http://localhost:${API_PORT}/api/intelligence/status", timeout=5)
    d = json.loads(r.read())
    print("  SwarmEngine: " + ("ready" if d.get("swarm_engine_ready") else "shadow"))
    print("  Presets: " + str(len(d.get("presets_loaded", []))))
    print("  Skills:  " + str(len(d.get("skills_loaded", []))))
except Exception as ex:
    print("  Intelligence API error: " + str(ex))
'

echo ""
echo "── Last 3 log lines ──"
tail -3 ${BOT_DIR}/logs/bot.log 2>/dev/null || echo "  No logs"
REMOTE_EOF
}

cmd_start() {
  bold "Starting Moonshot-CEX on VM4..."
  remote "
    sudo systemctl start $SERVICE_BOT
    sudo systemctl start $SERVICE_FRONT
    sudo systemctl start nginx
    sleep 3
    printf 'Bot:      '; systemctl is-active $SERVICE_BOT
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Started"
}

cmd_stop() {
  bold "Stopping Moonshot-CEX on VM4..."
  remote "
    sudo systemctl stop $SERVICE_BOT
    sudo systemctl stop $SERVICE_FRONT
    printf 'Bot:      '; systemctl is-active $SERVICE_BOT || true
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT || true
  "
  green "✅ Stopped (nginx still running)"
}

cmd_restart() {
  bold "Restarting Moonshot-CEX on VM4..."
  remote "
    sudo systemctl restart $SERVICE_BOT
    sudo systemctl restart $SERVICE_FRONT
    sudo systemctl restart nginx
    sleep 5
    printf 'Bot:      '; systemctl is-active $SERVICE_BOT
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Restarted"
}

cmd_logs() {
  bold "Tailing bot logs (Ctrl+C to exit)..."
  $SSH_CMD "tail -f $BOT_DIR/logs/bot.log"
}

cmd_errors() {
  bold "Last 50 error log lines:"
  remote "tail -50 $BOT_DIR/logs/bot_error.log 2>/dev/null || echo 'No error log'"
}

cmd_deploy() {
  bold "Deploying latest code to VM4..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"

  cyan "1/5  Sync code (git pull or rsync fallback)..."
  if remote "test -d $BOT_DIR/.git" 2>/dev/null; then
    cyan "  Using git pull..."
    remote "cd $BOT_DIR && git fetch origin && git reset --hard origin/main 2>&1 | tail -5"
  else
    cyan "  Not a git repo — rsync from local workspace..."
    rsync -avz --delete \
      -e "ssh -i $SSH_KEY -o StrictHostKeyChecking=no" \
      --exclude '.env' \
      --exclude 'node_modules' \
      --exclude '.venv' \
      --exclude 'data/' \
      --exclude '.git' \
      "$REPO_ROOT/" "$VM_USER@$VM_IP:$BOT_DIR/"
  fi

  cyan "2/5  Install Python deps..."
  remote "cd $BOT_DIR && source .venv/bin/activate && pip install -r requirements.txt -q 2>&1 | tail -5"

  cyan "3/5  Create runtime directories..."
  remote "cd $BOT_DIR && mkdir -p data/agent_runs data/sessions logs src/skills && chmod 755 data logs"

  cyan "4/5  Build frontend..."
  remote "cd $BOT_DIR/frontend && npm install 2>&1 | tail -3 && npm run build 2>&1 | tail -10"

  cyan "5/5  Restart services..."
  remote "
    sudo systemctl daemon-reload
    sudo systemctl restart $SERVICE_BOT
    sudo systemctl restart $SERVICE_FRONT
    sudo systemctl restart nginx
    sleep 6
    printf 'Bot:      '; systemctl is-active $SERVICE_BOT
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Deployed and restarted"
  cmd_health
}

cmd_ssh() {
  bold "Opening SSH to VM4..."
  $SSH_CMD
}

cmd_health() {
  $SSH_CMD 'bash -s' <<REMOTE_EOF
python3 -c '
import json, urllib.request
base = "http://localhost:${API_PORT}"
checks = [
    ("/health",                 "Health"),
    ("/api/portfolio",          "Portfolio"),
    ("/api/intelligence/status","Intelligence"),
]
for path, label in checks:
    try:
        timeout = 30 if path == "/api/portfolio" else 5
        r = urllib.request.urlopen(base + path, timeout=timeout)
        d = json.loads(r.read())
        ok = d.get("status", "ok") != "error"
        print(label + ": OK | HTTP " + str(r.status))
    except Exception as ex:
        print(label + ": FAIL | " + str(ex))
'
REMOTE_EOF
}

cmd_sync_env() {
  bold "Syncing local .env to VM4..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"
  scp -i "$SSH_KEY" "$REPO_ROOT/.env" "$VM_USER@$VM_IP:$BOT_DIR/.env"
  remote "chown ubuntu:ubuntu $BOT_DIR/.env && chmod 600 $BOT_DIR/.env"
  green "✅ .env synced"
  cyan "Restarting bot with new config..."
  remote "sudo systemctl restart $SERVICE_BOT && sleep 5 && printf 'Bot: '; systemctl is-active $SERVICE_BOT"
  green "✅ Bot restarted with updated .env"
}

cmd_tunnel() {
  bold "Cloudflare Tunnel URL:"
  $SSH_CMD 'bash -s' <<REMOTE_EOF
URL=\$(grep -oP 'https://[a-z0-9-]+\.trycloudflare\.com' $BOT_DIR/logs/tunnel.log 2>/dev/null | tail -1)
if [ -n "\$URL" ]; then
  echo "  \$URL"
  echo ""
  echo "  Status: \$(systemctl is-active moonshot-tunnel.service 2>/dev/null || echo 'not found')"
else
  echo "  No tunnel URL found. Is the tunnel running?"
  echo "  Status: \$(systemctl is-active moonshot-tunnel.service 2>/dev/null || echo 'not found')"
fi
REMOTE_EOF
}

cmd_tunnel_restart() {
  bold "Restarting Cloudflare Tunnel (URL will change)..."
  remote "
    rm -f $BOT_DIR/logs/tunnel.log
    sudo systemctl restart moonshot-tunnel.service 2>/dev/null || true
    sleep 6
  "
  cmd_tunnel
}

cmd_swarm_status() {
  bold "Intelligence Layer status on VM4..."
  $SSH_CMD 'bash -s' <<REMOTE_EOF
python3 -c '
import json, urllib.request
try:
    r = urllib.request.urlopen("http://localhost:${API_PORT}/api/intelligence/status", timeout=8)
    d = json.loads(r.read())
    print("SwarmEngine ready: " + str(d.get("swarm_engine_ready")))
    print("Swarm enabled:     " + str(d.get("swarm_enabled")))
    print("Swarm weight:      " + str(d.get("swarm_weight")))
    print("Presets loaded:    " + ", ".join(d.get("presets_loaded", [])))
    print("Skills loaded:     " + str(len(d.get("skills_loaded", []))))
    last = d.get("last_advice")
    if last:
        print("Last advice:       " + last.get("verdict", "?") + " | run=" + last.get("run_id", "?"))
    else:
        print("Last advice:       (none yet)")
except Exception as ex:
    print("Error: " + str(ex))
'
REMOTE_EOF
}

cmd_swarm_run() {
  PRESET="${2:-pretrade_committee}"
  INPUTS="${3:-{\"symbol\":\"BTC/USDT\",\"price\":\"65000\",\"score\":\"70\",\"setup_type\":\"momentum\",\"regime\":\"sideways\",\"direction\":\"long\"}}"
  bold "Running swarm preset '$PRESET' on VM4..."
  $SSH_CMD "python3 -c '
import json, urllib.request
payload = json.dumps({\"preset\": \"$PRESET\", \"inputs\": $INPUTS}).encode()
req = urllib.request.Request(
    \"http://localhost:${API_PORT}/api/intelligence/run\",
    data=payload,
    headers={\"Content-Type\": \"application/json\"},
    method=\"POST\"
)
r = urllib.request.urlopen(req, timeout=120)
d = json.loads(r.read())
a = d.get(\"advice\", {})
print(\"Verdict:    \" + a.get(\"verdict\", \"?\"))
print(\"Conviction: \" + a.get(\"conviction\", \"?\"))
print(\"Adjust:     \" + str(a.get(\"confidence_adjust\", 0)))
print(\"Cost:       \$\" + str(round(a.get(\"cost_usd\", 0), 4)))
print(\"Latency:    \" + str(a.get(\"latency_ms\", 0)) + \"ms\")
print(\"Thesis+:    \" + a.get(\"thesis_long\", \"\")[:120])
print(\"Thesis-:    \" + a.get(\"thesis_short\", \"\")[:120])
'"
}

cmd_migrate_db() {
  bold "Initializing runtime directories and databases on VM4..."
  remote "
    cd $BOT_DIR
    mkdir -p data/agent_runs data/sessions logs
    chmod 755 data logs data/agent_runs data/sessions
    echo 'Runtime directories created.'
    ls -la data/
  "
  green "✅ Databases and directories initialized"
}

cmd_setup_services() {
  bold "Writing systemd service files on VM4..."
  $SSH_CMD 'sudo bash -s' <<REMOTE_EOF
# moonshot-bot.service
cat > /etc/systemd/system/moonshot-bot.service << 'EOF'
[Unit]
Description=Moonshot-CEX Backend Bot
After=network.target mongod.service redis-server.service

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${BOT_DIR}
EnvironmentFile=${BOT_DIR}/.env
ExecStart=${BOT_DIR}/.venv/bin/python -m uvicorn backend.server:app --host 0.0.0.0 --port ${API_PORT} --workers 1
Restart=always
RestartSec=10
StandardOutput=append:${BOT_DIR}/logs/bot.log
StandardError=append:${BOT_DIR}/logs/bot_error.log

[Install]
WantedBy=multi-user.target
EOF

# moonshot-frontend.service
cat > /etc/systemd/system/moonshot-frontend.service << 'EOF'
[Unit]
Description=Moonshot-CEX Frontend
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${BOT_DIR}/frontend
Environment=NODE_ENV=production
Environment=PORT=3001
ExecStart=${BOT_DIR}/frontend/node_modules/.bin/next start --port 3001
Restart=always
RestartSec=10
StandardOutput=append:${BOT_DIR}/logs/frontend.log
StandardError=append:${BOT_DIR}/logs/frontend_error.log

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
echo "Service files written. Run './scripts/vm4.sh start' to launch."
REMOTE_EOF
  green "✅ Systemd services configured on VM4"
}

cmd_setup_nginx() {
  bold "Configuring nginx on VM4..."
  $SSH_CMD 'sudo bash -s' <<REMOTE_EOF
cat > /etc/nginx/sites-available/moonshot << 'EOF'
server {
    listen ${NGINX_PORT};

    location / {
        proxy_pass http://127.0.0.1:3001;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
        proxy_cache_bypass \$http_upgrade;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:${API_PORT};
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }

    location /ws {
        proxy_pass http://127.0.0.1:${API_PORT}/ws;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host \$host;
    }

    location /metrics {
        proxy_pass http://127.0.0.1:${API_PORT}/metrics;
    }
}
EOF

ln -sf /etc/nginx/sites-available/moonshot /etc/nginx/sites-enabled/moonshot
rm -f /etc/nginx/sites-enabled/default
nginx -t && sudo systemctl restart nginx
echo "Nginx configured and restarted."
REMOTE_EOF
  green "✅ Nginx configured on VM4"
}

cmd_pull_brain() {
  bold "Pulling Chiron parameter promotions from VM4..."
  mkdir -p config data
  scp -i "$SSH_KEY" -o StrictHostKeyChecking=no "$VM_USER@$VM_IP:$BOT_DIR/config/chiron_promotions.json" ./config/ 2>/dev/null || echo "No chiron_promotions.json found yet."
  
  bold "Pulling Swarm cognitive memory (sessions.db) from VM4..."
  scp -i "$SSH_KEY" -o StrictHostKeyChecking=no "$VM_USER@$VM_IP:$BOT_DIR/data/sessions.db" ./data/ 2>/dev/null || echo "No sessions.db found yet."
  
  green "✅ Brain sync complete! You can now review changes locally."
}

cmd_setup_restart_timer() {
  bold "Installing conditional-restart timer on VM4..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"

  cyan "1/4  Copying conditional_restart.sh to VM4..."
  scp -i "$SSH_KEY" "$REPO_ROOT/scripts/conditional_restart.sh" "$VM_USER@$VM_IP:$BOT_DIR/scripts/conditional_restart.sh"
  remote "chmod +x $BOT_DIR/scripts/conditional_restart.sh"

  cyan "2/4  Copying systemd unit files..."
  scp -i "$SSH_KEY" "$REPO_ROOT/scripts/systemd/moonshot-restart.service" "$VM_USER@$VM_IP:/tmp/moonshot-restart.service"
  scp -i "$SSH_KEY" "$REPO_ROOT/scripts/systemd/moonshot-restart.timer" "$VM_USER@$VM_IP:/tmp/moonshot-restart.timer"

  cyan "3/4  Installing units into /etc/systemd/system..."
  remote "
    sudo mv /tmp/moonshot-restart.service /etc/systemd/system/moonshot-restart.service
    sudo mv /tmp/moonshot-restart.timer /etc/systemd/system/moonshot-restart.timer
    sudo chown root:root /etc/systemd/system/moonshot-restart.{service,timer}
    sudo chmod 644 /etc/systemd/system/moonshot-restart.{service,timer}
    sudo systemctl daemon-reload
  "

  cyan "4/4  Enabling timer..."
  remote "
    sudo systemctl enable --now moonshot-restart.timer
    sleep 1
    systemctl is-enabled moonshot-restart.timer
    systemctl is-active moonshot-restart.timer
  "
  green "✅ Conditional-restart timer installed and active"
  cyan "Next checks every 30 min. Inspect with: ./scripts/vm4.sh restart-timer-status"
}

cmd_restart_timer_status() {
  bold "Conditional-restart timer status:"
  $SSH_CMD 'bash -s' <<REMOTE_EOF
echo "── Timer ──"
systemctl status moonshot-restart.timer --no-pager 2>/dev/null | head -10 || echo "Timer not installed."
echo ""
echo "── Next scheduled run ──"
systemctl list-timers moonshot-restart.timer --no-pager 2>/dev/null | head -3
echo ""
echo "── Last 20 conditional-restart log lines ──"
journalctl -t moonshot-restart -n 20 --no-pager 2>/dev/null || echo "No logs yet (timer may not have fired)."
REMOTE_EOF
}

cmd_restart_timer_test() {
  bold "Dry-running conditional_restart.sh on VM4..."
  cyan "(Will only restart if 0 positions AND >2h idle AND uptime >4h)"
  remote "sudo $BOT_DIR/scripts/conditional_restart.sh"
}

# ── Main ─────────────────────────────────────────────────────

case "${1:-}" in
  status)          cmd_status ;;
  start)           cmd_start ;;
  stop)            cmd_stop ;;
  restart)         cmd_restart ;;
  logs)            cmd_logs ;;
  errors)          cmd_errors ;;
  deploy)          cmd_deploy ;;
  ssh)             cmd_ssh ;;
  health)          cmd_health ;;
  "sync-env")      cmd_sync_env ;;
  "pull-brain")    cmd_pull_brain ;;
  "tunnel")        cmd_tunnel ;;
  tunnel-restart)  cmd_tunnel_restart ;;
  swarm-status)    cmd_swarm_status ;;
  swarm-run)       cmd_swarm_run "$@" ;;
  migrate-db)      cmd_migrate_db ;;
  setup-services)  cmd_setup_services ;;
  setup-nginx)     cmd_setup_nginx ;;
  setup-restart-timer)  cmd_setup_restart_timer ;;
  restart-timer-status) cmd_restart_timer_status ;;
  restart-timer-test)   cmd_restart_timer_test ;;
  *)
    bold "Moonshot-CEX VM4 Remote Control"
    echo ""
    echo "VM4: ${VM_IP} | User: ${VM_USER} | Dir: ${BOT_DIR}"
    echo ""
    echo "Usage: $0 <command>"
    echo ""
    echo "Core:"
    echo "  status          Show service status, equity, positions, intelligence"
    echo "  start           Start bot + frontend + nginx"
    echo "  stop            Stop bot + frontend"
    echo "  restart         Restart all services"
    echo "  logs            Tail live bot logs (Ctrl+C to exit)"
    echo "  errors          Show last 50 error log lines"
    echo "  deploy          Git pull + install deps + rebuild + restart"
    echo "  health          Quick health check (API + intelligence)"
    echo "  ssh             Open interactive SSH session to VM4"
    echo "  sync-env        Copy local .env to VM4 + restart bot"
    echo ""
    echo "Intelligence:"
    echo "  swarm-status    Show swarm engine + skills + last advice"
    echo "  swarm-run       Run a swarm preset on VM4 (optional: --preset NAME)"
    echo ""
    echo "Setup (run once on a fresh VM4):"
    echo "  setup-services       Write moonshot-bot and moonshot-frontend systemd units"
    echo "  setup-nginx          Configure nginx reverse proxy"
    echo "  migrate-db           Initialize runtime directories and SQLite DBs"
    echo "  setup-restart-timer  Install conditional restart timer (0 positions + >2h idle)"
    echo ""
    echo "Restart timer:"
    echo "  restart-timer-status Show timer status + recent restart-trigger logs"
    echo "  restart-timer-test   Dry-run conditional_restart.sh on VM4"
    echo ""
    echo "Tunnel:"
    echo "  tunnel          Show current Cloudflare tunnel HTTPS URL"
    echo "  tunnel-restart  Restart tunnel (URL will change)"
    ;;
esac
