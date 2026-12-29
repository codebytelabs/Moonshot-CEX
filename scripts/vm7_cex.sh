#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  Moonshot-CEX v10 (Apex Crypto)  —  VM7 Paper Deploy & Operations Control
#  Dedicated slot: /opt/moonshot-cex | API :8003 | Cockpit :8893
#  MongoDB DB: moonshot_cex_apex (shared moonshot-mongo)
#
#  Usage:  ./scripts/vm7_cex.sh <command>
#
#  Commands:
#    status    Show service, MongoDB, ports, memory, sibling health & API check
#    start     Start moonshot-cex-apex.service only
#    stop      Stop moonshot-cex-apex.service only
#    restart   Restart moonshot-cex-apex.service only
#    logs      Tail live moonshot-cex-apex.service logs
#    errors    Show last 80 moonshot-cex-apex.service log lines
#    deploy    Pre-flight, rsync, lean venv, .env guard, systemd/nginx, restart
#    health    Quick check on API :8003 health and Nginx :8893 cockpit
#    smoke     Warehouse refresh, 7 API endpoints, nav-tieout, RSS, siblings
#    backup    Atomic mongodump of moonshot_cex_apex to /opt/moonshotx-backups/cex
#    ssh       Open interactive SSH session to VM7
# ─────────────────────────────────────────────────────────────────────────────

set -euo pipefail

VM_HOST="${VM7_HOST:-93.93.205.184}"
VM_USER="${VM7_USER:-root}"
SSH_KEY="${VM7_SSH_KEY:-$HOME/ssh-key-2026-01-31.key}"

APP_DIR="/opt/moonshot-cex"
SERVICE_NAME="moonshot-cex-apex.service"
NGINX_SITE_NAME="moonshot-cex-apex"
API_PORT="8003"
NGINX_PORT="8893"
MONGO_CONTAINER="moonshot-mongo"
MONGO_DB="moonshot_cex_apex"
BACKUP_DIR="/opt/moonshotx-backups/cex"
BACKUP_KEEP="14"
MIN_AVAIL_RAM_MIB="600"
MAX_RSS_MIB="320"

SIBLING_SERVICES=("moonshotx-pulse-backend" "moonshotx-hedgefund-api" "moonshotx-forex")

LEAN_RUNTIME_DEPS=(
  "fastapi"
  "uvicorn[standard]"
  "motor"
  "aiohttp"
  "pandas"
  "numpy"
  "scipy"
  "pyarrow"
  "pydantic"
  "pydantic-settings"
  "loguru"
  "ccxt"
  "python-dotenv"
)

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"

SSH_OPTS="-i ${SSH_KEY} -o StrictHostKeyChecking=no -o ConnectTimeout=12"
SSH_CMD="ssh ${SSH_OPTS} ${VM_USER}@${VM_HOST}"

red()    { printf "\033[0;31m%s\033[0m\n" "$*"; }
green()  { printf "\033[0;32m%s\033[0m\n" "$*"; }
cyan()   { printf "\033[0;36m%s\033[0m\n" "$*"; }
bold()   { printf "\033[1m%s\033[0m\n" "$*"; }

remote() {
  ${SSH_CMD} "$@"
}

cmd_status() {
  bold "═══ Moonshot-CEX v10 (Apex Crypto) VM7 (${VM_HOST}) Status ═══"
  ${SSH_CMD} 'bash -s' <<REMOTE_EOF
set -euo pipefail
echo "── Services ──"
printf "  Apex CEX: "; systemctl is-active ${SERVICE_NAME} 2>/dev/null || echo "not found"
printf "  Nginx:    "; systemctl is-active nginx 2>/dev/null || echo "not found"
printf "  MongoDB:  "; docker ps --filter name='^/${MONGO_CONTAINER}\$' --format '{{.Status}}' 2>/dev/null || echo "down"

echo ""
echo "── Sibling Services (read-only check) ──"
for svc in ${SIBLING_SERVICES[*]}; do
  printf "  %-26s " "\${svc}:"
  systemctl is-active "\${svc}" 2>/dev/null || echo "inactive"
done

echo ""
echo "── Memory ──"
awk '/MemAvailable:/ {printf "  Host MemAvailable: %d MiB\n", int(\$2/1024)}' /proc/meminfo
pid="\$(systemctl show -p MainPID --value ${SERVICE_NAME} 2>/dev/null || echo 0)"
if [ "\${pid:-0}" -gt 0 ] && ps -p "\${pid}" >/dev/null 2>&1; then
  rss_kb="\$(ps -o rss= -p "\${pid}" | tr -d ' ')"
  awk -v kb="\${rss_kb}" -v pid="\${pid}" 'BEGIN {printf "  Apex PID %s RSS:   %.1f MiB\n", pid, kb/1024}'
else
  echo "  Apex RSS:          not running"
fi

echo ""
echo "── Ports ──"
ss -tlnp 2>/dev/null | grep -E ':(${API_PORT}|${NGINX_PORT}) ' | awk '{print "  " \$4 " " \$6}' || echo "  (none listening)"

echo ""
echo "── API Quick Check ──"
curl -s --max-time 5 http://127.0.0.1:${API_PORT}/api/apex/health | python3 -m json.tool 2>/dev/null || echo "  API not responding"
REMOTE_EOF
}

cmd_start() {
  bold "Starting ${SERVICE_NAME} on VM7 (siblings untouched)..."
  remote "
    set -euo pipefail
    systemctl start ${SERVICE_NAME}
    sleep 3
    printf 'Apex CEX: '; systemctl is-active ${SERVICE_NAME}
  "
  green "✅ Started ${SERVICE_NAME}"
}

cmd_stop() {
  bold "Stopping ${SERVICE_NAME} on VM7 (siblings untouched)..."
  remote "
    systemctl stop ${SERVICE_NAME}
    systemctl is-active ${SERVICE_NAME} || true
  "
  green "✅ Stopped ${SERVICE_NAME}"
}

cmd_restart() {
  bold "Restarting ${SERVICE_NAME} on VM7 (siblings untouched)..."
  remote "
    set -euo pipefail
    systemctl restart ${SERVICE_NAME}
    sleep 4
    printf 'Apex CEX: '; systemctl is-active ${SERVICE_NAME}
  "
  green "✅ Restarted ${SERVICE_NAME}"
}

cmd_logs() {
  bold "Tailing ${SERVICE_NAME} logs (Ctrl+C to exit)..."
  ${SSH_CMD} "journalctl -u ${SERVICE_NAME} -f -n 100"
}

cmd_errors() {
  bold "Last 80 ${SERVICE_NAME} log lines on VM7:"
  remote "journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
}

cmd_preflight() {
  cyan "1/5  Pre-flight checks on VM7 (RAM >= ${MIN_AVAIL_RAM_MIB} MiB, free ports :${API_PORT}/:${NGINX_PORT})..."
  ${SSH_CMD} 'bash -s' <<REMOTE_EOF
set -euo pipefail

avail_mib="\$(awk '/MemAvailable:/ {print int(\$2/1024)}' /proc/meminfo)"
echo "  MemAvailable: \${avail_mib} MiB (required >= ${MIN_AVAIL_RAM_MIB} MiB)"
if [ "\${avail_mib}" -lt ${MIN_AVAIL_RAM_MIB} ]; then
  echo "ERROR: Insufficient available RAM (\${avail_mib} MiB < ${MIN_AVAIL_RAM_MIB} MiB)" >&2
  exit 1
fi

# Verify port ${API_PORT} is free or already owned by moonshot-cex-apex
api_line="\$(ss -tlnp 2>/dev/null | grep -E ':${API_PORT}[[:space:]]' || true)"
if [ -n "\${api_line}" ]; then
  apex_pid="\$(systemctl show -p MainPID --value ${SERVICE_NAME} 2>/dev/null || echo 0)"
  if [ "\${apex_pid:-0}" -le 0 ] || ! echo "\${api_line}" | grep -q "pid=\${apex_pid},"; then
    echo "ERROR: Port ${API_PORT} is already bound by another process: \${api_line}" >&2
    exit 1
  fi
  echo "  Port ${API_PORT}: owned by ${SERVICE_NAME} (PID \${apex_pid}) — OK"
else
  echo "  Port ${API_PORT}: unbound — OK"
fi

# Verify port ${NGINX_PORT} is free or already owned by nginx with our site
nginx_line="\$(ss -tlnp 2>/dev/null | grep -E ':${NGINX_PORT}[[:space:]]' || true)"
if [ -n "\${nginx_line}" ]; then
  if ! echo "\${nginx_line}" | grep -q 'nginx' || [ ! -f /etc/nginx/sites-available/${NGINX_SITE_NAME} ]; then
    echo "ERROR: Port ${NGINX_PORT} is already bound by a non-Apex process: \${nginx_line}" >&2
    exit 1
  fi
  echo "  Port ${NGINX_PORT}: owned by nginx (${NGINX_SITE_NAME}) — OK"
else
  echo "  Port ${NGINX_PORT}: unbound — OK"
fi

# Confirm shared MongoDB container is running (never restart it)
if ! docker ps --filter name='^/${MONGO_CONTAINER}\$' --format '{{.Names}}' | grep -qx '${MONGO_CONTAINER}'; then
  echo "ERROR: ${MONGO_CONTAINER} container is not running" >&2
  exit 1
fi
echo "  MongoDB container ${MONGO_CONTAINER}: running — OK"

mkdir -p ${APP_DIR} ${APP_DIR}/data/apex_warehouse ${APP_DIR}/logs
REMOTE_EOF
}

cmd_deploy() {
  bold "Deploying Moonshot-CEX v10 (Apex Crypto) to VM7 (${VM_HOST}:${APP_DIR})..."

  cmd_preflight

  cyan "2/5  Syncing repository via rsync..."
  rsync -avz --delete \
    --include 'deploy/.env.apex.example' \
    --exclude '.git' \
    --exclude '.env' \
    --exclude '.env.*' \
    --exclude '.venv*' \
    --exclude 'node_modules' \
    --exclude 'frontend/node_modules' \
    --exclude 'frontend/.next' \
    --exclude 'tinyclaw' \
    --exclude 'dex' \
    --exclude 'graphify-out' \
    --exclude 'data/historical' \
    --exclude 'data/apex_warehouse' \
    --exclude 'logs' \
    --exclude '*.log.gz' \
    --exclude '__pycache__' \
    --exclude '.pytest_cache' \
    --exclude 'backups' \
    --exclude 'apex_swarm.archive' \
    --exclude '*.rdb' \
    -e "ssh ${SSH_OPTS}" \
    "${REPO_ROOT}/" "${VM_USER}@${VM_HOST}:${APP_DIR}/"

  cyan "3/5  Updating isolated lean virtualenv (${APP_DIR}/.venv)..."
  local deps_joined="${LEAN_RUNTIME_DEPS[*]}"
  remote "
    set -euo pipefail
    cd ${APP_DIR}
    if [ ! -d .venv ]; then
      python3 -m venv .venv
    fi
    ./.venv/bin/pip install --upgrade pip -q
    ./.venv/bin/pip install -q ${deps_joined}
  "

  cyan "4/5  Provisioning .env (only if missing), systemd unit & Nginx site (:${NGINX_PORT} -> :${API_PORT})..."
  remote "
    set -euo pipefail
    if [ ! -f ${APP_DIR}/.env ]; then
      cp ${APP_DIR}/deploy/.env.apex.example ${APP_DIR}/.env
      token=\"\$(python3 -c 'import secrets; print(secrets.token_hex(24))')\"
      sed -i \"s|^APEX_ADMIN_TOKEN=.*|APEX_ADMIN_TOKEN=\${token}|\" ${APP_DIR}/.env
      chmod 600 ${APP_DIR}/.env
      echo '  Created initial ${APP_DIR}/.env (paper mode, chmod 600)'
    else
      chmod 600 ${APP_DIR}/.env
      echo '  Preserved existing ${APP_DIR}/.env'
    fi

    chmod 755 ${APP_DIR} ${APP_DIR}/frontend ${APP_DIR}/frontend/apex
    chmod 644 ${APP_DIR}/frontend/apex/index.html

    install -m 644 ${APP_DIR}/deploy/${SERVICE_NAME} /etc/systemd/system/${SERVICE_NAME}
    install -m 644 ${APP_DIR}/deploy/nginx-${NGINX_SITE_NAME}.conf /etc/nginx/sites-available/${NGINX_SITE_NAME}
    ln -sf /etc/nginx/sites-available/${NGINX_SITE_NAME} /etc/nginx/sites-enabled/${NGINX_SITE_NAME}
    nginx -t
    systemctl reload nginx
  "

  cyan "5/5  Enabling & restarting ${SERVICE_NAME}..."
  remote "
    set -euo pipefail
    systemctl daemon-reload
    systemctl enable ${SERVICE_NAME}
    systemctl restart ${SERVICE_NAME}
    sleep 4
    printf 'Apex CEX: '; systemctl is-active ${SERVICE_NAME}
    printf 'Nginx:    '; systemctl is-active nginx
  "

  green "✅ Deployed Moonshot-CEX v10 to VM7"
  cmd_health
}

cmd_health() {
  bold "Checking VM7 Apex API (:${API_PORT}) & Cockpit (:${NGINX_PORT}) health..."
  ${SSH_CMD} 'bash -s' <<REMOTE_EOF
set -euo pipefail
python3 - << 'PY'
import sys, urllib.request
checks = [
    ("http://127.0.0.1:${API_PORT}/api/apex/health", "Apex API Health (:${API_PORT})"),
    ("http://127.0.0.1:${NGINX_PORT}/", "Nginx Cockpit (:${NGINX_PORT})"),
]
failed = False
for url, label in checks:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            body = r.read().decode("utf-8", errors="ignore")
            preview = body[:140].replace("\n", " ")
            print(f"  OK   [{r.status}] {label}: {preview}")
            if r.status != 200:
                failed = True
    except Exception as e:
        print(f"  FAIL {label}: {e}")
        failed = True
if failed:
    sys.exit(1)
PY
REMOTE_EOF
  echo "Cockpit URL: http://${VM_HOST}:${NGINX_PORT}/"
}

cmd_smoke() {
  bold "Running Moonshot-CEX v10 smoke verification on VM7..."
  ${SSH_CMD} 'bash -s' <<REMOTE_EOF
set -euo pipefail

echo "1/4  Refreshing Apex warehouse (--days 400 --incremental)..."
cd ${APP_DIR}
${APP_DIR}/.venv/bin/python scripts/refresh_apex_warehouse.py --days 400 --incremental

echo "2/4  Verifying HTTP 200 on all Apex API routes + nav-tieout invariants..."
python3 - << 'PY'
import json, sys, urllib.request

base = "http://127.0.0.1:${API_PORT}"
endpoints = [
    "/api/apex/health",
    "/api/apex/state",
    "/api/apex/portfolio",
    "/api/apex/sleeves",
    "/api/apex/nav-tieout",
    "/api/apex/audit",
    "/api/apex/promotion-gate",
]

payloads = {}
for ep in endpoints:
    url = f"{base}{ep}"
    with urllib.request.urlopen(url, timeout=20) as r:
        status = r.status
        body = r.read().decode("utf-8")
        if status != 200:
            raise SystemExit(f"FAIL {ep}: expected HTTP 200, got {status}")
        payloads[ep] = json.loads(body)
        print(f"  OK [200] {ep}")

tieout = payloads["/api/apex/nav-tieout"]
passed = tieout.get("passed")
break_count = tieout.get("break_count")
if passed is not True or break_count != 0:
    raise SystemExit(
        f"FAIL /api/apex/nav-tieout: expected passed=True & break_count=0, "
        f"got passed={passed!r}, break_count={break_count!r}"
    )
print(f"  OK nav-tieout: passed={passed}, break_count={break_count}")

with urllib.request.urlopen("http://127.0.0.1:${NGINX_PORT}/", timeout=10) as r:
    if r.status != 200:
        raise SystemExit(f"FAIL Nginx :${NGINX_PORT}/: expected HTTP 200, got {r.status}")
    print(f"  OK [200] Nginx cockpit (:${NGINX_PORT}/)")
PY

echo "3/4  Checking ${SERVICE_NAME} RSS < ${MAX_RSS_MIB} MB..."
pid="\$(systemctl show -p MainPID --value ${SERVICE_NAME})"
if [ -z "\${pid}" ] || [ "\${pid}" -le 0 ]; then
  echo "FAIL: ${SERVICE_NAME} has no active MainPID" >&2
  exit 1
fi
rss_kb="\$(ps -o rss= -p "\${pid}" | tr -d ' ')"
rss_mib="\$(awk -v kb="\${rss_kb}" 'BEGIN {printf "%.1f", kb/1024}')"
echo "  RSS: \${rss_mib} MiB (limit < ${MAX_RSS_MIB} MiB)"
if [ "\$(awk -v kb="\${rss_kb}" -v lim="${MAX_RSS_MIB}" 'BEGIN {print (kb/1024 < lim) ? 1 : 0}')" -ne 1 ]; then
  echo "FAIL: RSS \${rss_mib} MiB exceeds ${MAX_RSS_MIB} MiB threshold" >&2
  exit 1
fi

echo "4/4  Checking Apex + all 3 sibling services remain active..."
for svc in ${SERVICE_NAME} ${SIBLING_SERVICES[*]}; do
  state="\$(systemctl is-active "\${svc}" || true)"
  echo "  \${svc}: \${state}"
  if [ "\${state}" != "active" ]; then
    echo "FAIL: service \${svc} is not active (\${state})" >&2
    exit 1
  fi
done
REMOTE_EOF
  green "✅ Smoke verification passed"
}

cmd_backup() {
  bold "Backing up MongoDB (${MONGO_DB}) on VM7 -> ${BACKUP_DIR}/..."
  ${SSH_CMD} 'bash -s' <<REMOTE_EOF
set -euo pipefail
mkdir -p ${BACKUP_DIR}
ts="\$(date -u +%Y%m%d_%H%M%SZ)"
archive="${BACKUP_DIR}/${MONGO_DB}_\${ts}.archive.gz"
tmp_archive="\${archive}.tmp"
trap 'rm -f "\${tmp_archive}"' EXIT

docker exec ${MONGO_CONTAINER} mongodump --db ${MONGO_DB} --gzip --archive > "\${tmp_archive}"
if [ ! -s "\${tmp_archive}" ]; then
  echo "ERROR: mongodump produced an empty archive" >&2
  exit 1
fi
gzip -t "\${tmp_archive}"
mv "\${tmp_archive}" "\${archive}"
ln -sfn "\${archive}" "${BACKUP_DIR}/latest.archive.gz"
trap - EXIT

# Prune only superseded dumps inside ${BACKUP_DIR} (never touch sibling folders)
ls -1t ${BACKUP_DIR}/${MONGO_DB}_*.archive.gz 2>/dev/null | tail -n +$(( ${BACKUP_KEEP} + 1 )) | xargs -r rm -f --

ls -lh "\${archive}"
REMOTE_EOF
  green "✅ Verified backup complete in ${BACKUP_DIR}/"
}

cmd_ssh() {
  ${SSH_CMD}
}

case "${1:-}" in
  status)  cmd_status ;;
  start)   cmd_start ;;
  stop)    cmd_stop ;;
  restart) cmd_restart ;;
  logs)    cmd_logs ;;
  errors)  cmd_errors ;;
  deploy)  cmd_deploy ;;
  health)  cmd_health ;;
  smoke)   cmd_smoke ;;
  backup)  cmd_backup ;;
  ssh)     cmd_ssh ;;
  *)
    bold "Moonshot-CEX v10 (Apex Crypto) VM7 Control"
    echo "Usage: $0 {status|start|stop|restart|logs|errors|deploy|health|smoke|backup|ssh}"
    exit 1
    ;;
esac
