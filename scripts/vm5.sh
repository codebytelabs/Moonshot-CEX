#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  Moonshot-CEX  —  VM5 Remote Control (UpCloud)
#  Usage:  ./scripts/vm5.sh <command>
# ─────────────────────────────────────────────────────────────

set -euo pipefail

VM_IP="${VM5_HOST:-212.147.232.52}"
VM_USER="${VM5_USER:-root}"
SSH_KEY="${VM5_SSH_KEY:-$HOME/ssh-key-2026-01-31.key}"
BOT_DIR="/root/moonshot-cex"
SERVICE_BOT="moonshot-bot.service"
SERVICE_FRONT="moonshot-frontend.service"
API_PORT="8080"
NGINX_PORT="8888"

SSH_CMD="ssh -i $SSH_KEY -o StrictHostKeyChecking=no $VM_USER@$VM_IP"
RSYNC_SSH="ssh -i $SSH_KEY -o StrictHostKeyChecking=no"

red()    { printf "\033[0;31m%s\033[0m\n" "$*"; }
green()  { printf "\033[0;32m%s\033[0m\n" "$*"; }
cyan()   { printf "\033[0;36m%s\033[0m\n" "$*"; }
bold()   { printf "\033[1m%s\033[0m\n" "$*"; }

remote() {
  $SSH_CMD "$@"
}

cmd_status() {
  bold "═══ Moonshot-CEX VM5 Status ═══"
  $SSH_CMD 'bash -s' <<REMOTE_EOF
echo "── Services ──"
printf "  Bot:      "; systemctl is-active moonshot-bot.service 2>/dev/null || echo "not found"
printf "  Frontend: "; systemctl is-active moonshot-frontend.service 2>/dev/null || echo "not found"
printf "  Nginx:    "; systemctl is-active nginx 2>/dev/null || echo "not found"
printf "  MongoDB:  "
if docker ps --filter name=moonshot-mongo --format '{{.Status}}' 2>/dev/null | grep -q '^Up'; then
  echo "active (docker)"
elif systemctl is-active mongod >/dev/null 2>&1; then
  echo "active (systemd)"
else
  echo "down"
fi
printf "  Redis:    "
if docker ps --filter name=moonshot-redis --format '{{.Status}}' 2>/dev/null | grep -q '^Up'; then
  echo "active (docker)"
elif systemctl is-active redis-server >/dev/null 2>&1; then
  echo "active (systemd)"
else
  echo "down"
fi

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
except Exception as ex:
    print("  Intelligence API error: " + str(ex))
'

echo ""
echo "── Last 5 log lines ──"
tail -5 ${BOT_DIR}/logs/bot.log 2>/dev/null || echo "  No logs"
REMOTE_EOF
}

cmd_start() {
  bold "Starting Moonshot-CEX on VM5..."
  remote "
    docker start moonshot-mongo moonshot-redis 2>/dev/null || true
    systemctl start $SERVICE_BOT
    systemctl start $SERVICE_FRONT
    systemctl start nginx
    sleep 3
    printf 'Bot:      '; systemctl is-active $SERVICE_BOT
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Started"
}

cmd_stop() {
  bold "Stopping Moonshot-CEX on VM5..."
  remote "
    systemctl stop $SERVICE_BOT
    systemctl stop $SERVICE_FRONT
    printf 'Bot:      '; systemctl is-active $SERVICE_BOT || true
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT || true
  "
  green "✅ Stopped"
}

cmd_restart() {
  bold "Restarting Moonshot-CEX on VM5..."
  remote "
    systemctl restart $SERVICE_BOT
    systemctl restart $SERVICE_FRONT
    systemctl restart nginx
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
  bold "Deploying latest code to VM5..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"

  cyan "1/5  Rsync code from local workspace..."
  rsync -avz --delete \
    -e "$RSYNC_SSH" \
    --exclude '.env' \
    --exclude 'node_modules' \
    --exclude '.venv' \
    --exclude 'data/' \
    --exclude '.git' \
    --exclude 'graphify-out' \
    "$REPO_ROOT/" "$VM_USER@$VM_IP:$BOT_DIR/"

  cyan "2/5  Install Python deps..."
  remote "cd $BOT_DIR && python3 -m venv .venv 2>/dev/null || true && source .venv/bin/activate && pip install -r requirements.txt -q 2>&1 | tail -5"

  cyan "3/5  Create runtime directories..."
  remote "cd $BOT_DIR && mkdir -p data/agent_runs data/sessions logs src/skills && chmod 755 data logs"

  cyan "4/5  Build frontend..."
  remote "cd $BOT_DIR/frontend && npm install 2>&1 | tail -3 && npm run build 2>&1 | tail -10"

  cyan "5/5  Restart services..."
  remote "
    find $BOT_DIR -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
    mkdir -p $BOT_DIR/data/yolo
    cp $BOT_DIR/deploy/moonshot-yolo.service /etc/systemd/system/moonshot-yolo.service
    systemctl daemon-reload
    systemctl enable moonshot-yolo.service
    systemctl restart moonshot-yolo.service
    # Pivot: stop intraday futures bot — YOLO paper is the active book
    systemctl stop $SERVICE_BOT || true
    systemctl restart $SERVICE_FRONT
    systemctl restart nginx
    # API still needed for /api/yolo — start bot API without trading if service wraps both.
    # If moonshot-bot hosts FastAPI, restart it paused via env; else keep API up.
    systemctl start $SERVICE_BOT || true
    sleep 8
    # Sunset futures entries — keep API up for YOLO UI
    curl -s -X POST http://127.0.0.1:8080/api/swarm/stop >/dev/null 2>&1 || true
    # Kick first YOLO paper cycle in background (maintain also runs on its own)
    cd $BOT_DIR && PYTHONPATH=$BOT_DIR nohup .venv/bin/python -m yolo run >> logs/yolo-bootstrap.log 2>&1 &
    printf 'Bot/API: '; systemctl is-active $SERVICE_BOT
    printf 'YOLO:    '; systemctl is-active moonshot-yolo.service
    printf 'Frontend: '; systemctl is-active $SERVICE_FRONT
    printf 'Nginx:    '; systemctl is-active nginx
  "
  green "✅ Deployed and restarted (YOLO paper + API)"
  cmd_health
}

cmd_ssh() {
  bold "Opening SSH to VM5..."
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
    ("/api/yolo/status",        "YOLO"),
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
  bold "Syncing local .env to VM5..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"
  scp -i "$SSH_KEY" "$REPO_ROOT/.env" "$VM_USER@$VM_IP:$BOT_DIR/.env"
  remote "chmod 600 $BOT_DIR/.env"
  green "✅ .env synced"
  cyan "Restarting bot..."
  remote "systemctl restart $SERVICE_BOT && sleep 5 && printf 'Bot: '; systemctl is-active $SERVICE_BOT"
  green "✅ Bot restarted"
}

cmd_bootstrap() {
  bold "Bootstrapping fresh VM5..."
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  REPO_ROOT="$(dirname "$SCRIPT_DIR")"

  cyan "1/8  System packages + docker + node..."
  remote 'bash -s' <<'BOOT'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq \
  python3 python3-venv python3-pip python3-dev \
  build-essential git curl ca-certificates gnupg \
  nginx redis-server \
  pkg-config libffi-dev

# Docker
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo ${VERSION_CODENAME:-jammy}) stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
  systemctl enable --now docker
fi

# Node 20 LTS
if ! command -v node >/dev/null 2>&1 || [[ $(node -v | cut -d. -f1 | tr -d v) -lt 18 ]]; then
  curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
  apt-get install -y -qq nodejs
fi

systemctl enable redis-server nginx
systemctl start redis-server nginx

mkdir -p /root/moonshot-cex/logs /var/lib/moonshot-mongo-data

# Mongo via docker (matches VM4 pattern)
if ! docker ps -a --format '{{.Names}}' | grep -qx moonshot-mongo; then
  docker run -d --name moonshot-mongo --restart unless-stopped \
    -p 127.0.0.1:27017:27017 \
    -v /var/lib/moonshot-mongo-data:/data/db \
    mongo:7
else
  docker start moonshot-mongo 2>/dev/null || true
fi

echo "Bootstrap packages done."
node -v
python3 --version
docker --version
BOOT

  cyan "2/8  Rsync codebase..."
  rsync -avz \
    -e "$RSYNC_SSH" \
    --exclude '.env' \
    --exclude 'node_modules' \
    --exclude '.venv' \
    --exclude 'data/' \
    --exclude '.git' \
    --exclude 'graphify-out' \
    "$REPO_ROOT/" "$VM_USER@$VM_IP:$BOT_DIR/"

  cyan "3/8  Python venv + deps..."
  remote "cd $BOT_DIR && python3 -m venv .venv && source .venv/bin/activate && pip install -U pip -q && pip install -r requirements.txt -q && echo pip_ok"

  cyan "4/8  Sync .env..."
  scp -i "$SSH_KEY" "$REPO_ROOT/.env" "$VM_USER@$VM_IP:$BOT_DIR/.env"
  remote "chmod 600 $BOT_DIR/.env"

  cyan "5/8  Systemd services..."
  cmd_setup_services

  cyan "6/8  Nginx..."
  cmd_setup_nginx

  cyan "7/8  Frontend build..."
  remote "cd $BOT_DIR/frontend && npm install && npm run build 2>&1 | tail -15"

  cyan "8/8  Start services..."
  remote "
    mkdir -p $BOT_DIR/data/agent_runs $BOT_DIR/data/sessions $BOT_DIR/logs
    systemctl enable $SERVICE_BOT $SERVICE_FRONT
    systemctl start $SERVICE_BOT $SERVICE_FRONT
    sleep 10
    systemctl is-active $SERVICE_BOT $SERVICE_FRONT nginx
  "
  green "✅ VM5 bootstrap complete"
  cmd_status
  cmd_health
}

cmd_setup_services() {
  bold "Writing systemd service files on VM5..."
  $SSH_CMD 'bash -s' <<REMOTE_EOF
cat > /etc/systemd/system/moonshot-bot.service << 'EOF'
[Unit]
Description=Moonshot-CEX Backend Bot
After=network.target docker.service redis-server.service
Wants=docker.service

[Service]
Type=simple
User=root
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

cat > /etc/systemd/system/moonshot-frontend.service << 'EOF'
[Unit]
Description=Moonshot-CEX Frontend
After=network.target

[Service]
Type=simple
User=root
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

systemctl daemon-reload
echo "Service files written."
REMOTE_EOF
  green "✅ Systemd services configured"
}

cmd_setup_nginx() {
  bold "Configuring nginx on VM5..."
  $SSH_CMD 'bash -s' <<REMOTE_EOF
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
nginx -t && systemctl restart nginx
echo "Nginx configured."
REMOTE_EOF
  green "✅ Nginx configured"
}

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
  bootstrap)       cmd_bootstrap ;;
  "sync-env")      cmd_sync_env ;;
  setup-services)  cmd_setup_services ;;
  setup-nginx)     cmd_setup_nginx ;;
  *)
    bold "Moonshot-CEX VM5 Remote Control"
    echo ""
    echo "VM5: ${VM_IP} | User: ${VM_USER} | Dir: ${BOT_DIR}"
    echo ""
    echo "Usage: $0 <command>"
    echo ""
    echo "  bootstrap       Fresh VM: install deps + deploy + start (run once)"
    echo "  status          Service status + equity + positions"
    echo "  deploy          Rsync code + rebuild + restart"
    echo "  health          API health check"
    echo "  sync-env        Copy local .env to VM5"
    echo "  logs / errors   Bot logs"
    echo "  start/stop/restart"
    echo "  ssh             Interactive SSH"
    ;;
esac
