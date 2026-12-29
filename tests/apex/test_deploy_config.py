"""Static lint & isolation checks for Moonshot-CEX v10 VM7 deployment artifacts."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from src.apex.config import ApexConfig

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = REPO_ROOT / "deploy" / ".env.apex.example"
SYSTEMD_UNIT = REPO_ROOT / "deploy" / "moonshot-cex-apex.service"
NGINX_CONF = REPO_ROOT / "deploy" / "nginx-moonshot-cex-apex.conf"
VM7_SCRIPT = REPO_ROOT / "scripts" / "vm7_cex.sh"

SIBLING_PORTS = ("8001", "8002", "8004", "8889", "8890", "8894")
SIBLING_DBS = ("moonshotx_pulse", "moonshotx_hedgefund", "moonshotx_forex")
SIBLING_DIRS = ("/opt/moonshotx/", "/opt/moonshotx-hedgefund")


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, val = line.partition("=")
        assert sep == "=", f"Malformed env line: {raw_line!r}"
        values[key.strip()] = val.strip()
    return values


def _parse_systemd_unit(path: Path) -> dict[str, dict[str, list[str]]]:
    sections: dict[str, dict[str, list[str]]] = {}
    current: str | None = None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, {})
            continue
        assert current is not None, f"Key outside section: {raw_line!r}"
        key, sep, val = line.partition("=")
        assert sep == "=", f"Malformed unit line: {raw_line!r}"
        sections[current].setdefault(key.strip(), []).append(val.strip())
    return sections


def test_deploy_artifacts_exist_and_script_executable() -> None:
    for path in (ENV_EXAMPLE, SYSTEMD_UNIT, NGINX_CONF, VM7_SCRIPT):
        assert path.is_file(), f"Missing deployment artifact: {path}"
    assert os.access(VM7_SCRIPT, os.X_OK), f"{VM7_SCRIPT} must be executable"


def test_vm7_cex_bash_syntax() -> None:
    result = subprocess.run(
        ["bash", "-n", str(VM7_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"bash -n failed: {result.stderr}"


def test_env_example_safe_paper_defaults_and_isolation() -> None:
    env = _parse_env_file(ENV_EXAMPLE)
    assert env["APEX_EXECUTION_MODE"] == "paper"
    assert env["APEX_LIVE_ARMED"] == "false"
    assert env["APEX_PROFILE"] == "balanced"
    assert env["APEX_STARTING_EQUITY_USD"] == "10000"
    assert env["MONGO_URL"] == "mongodb://127.0.0.1:27017"
    assert env["APEX_DB_NAME"] == "moonshot_cex_apex"
    assert env["APEX_API_PORT"] == "8003"
    assert env["APEX_ADMIN_TOKEN"] == ""

    # Must match ApexConfig loader with live locked off
    cfg = ApexConfig.from_env(env)
    assert cfg.execution_mode == "paper"
    assert cfg.live_armed is False
    assert cfg.is_live_unlocked() is False
    assert cfg.api_port == 8003
    assert cfg.mongo_db == "moonshot_cex_apex"

    raw = ENV_EXAMPLE.read_text(encoding="utf-8")
    for db in SIBLING_DBS:
        assert db not in raw, f"Sibling DB {db!r} referenced in {ENV_EXAMPLE}"
    for port in SIBLING_PORTS:
        assert not re.search(rf"\b{port}\b", raw), f"Sibling port {port} in {ENV_EXAMPLE}"


def test_systemd_unit_limits_and_isolation() -> None:
    unit = _parse_systemd_unit(SYSTEMD_UNIT)
    unit_sec = unit["Unit"]
    svc_sec = unit["Service"]
    install_sec = unit["Install"]

    after_joined = " ".join(unit_sec["After"])
    assert "network-online.target" in after_joined
    assert "docker.service" in after_joined

    assert svc_sec["WorkingDirectory"] == ["/opt/moonshot-cex"]
    assert svc_sec["ExecStart"] == [
        "/opt/moonshot-cex/.venv/bin/python -m uvicorn backend.apex_server:app "
        "--host 127.0.0.1 --port 8003 --workers 1"
    ]
    assert svc_sec["Restart"] == ["always"]
    assert svc_sec["RestartSec"] == ["5"]
    assert svc_sec["MemoryMax"] == ["512M"]
    assert svc_sec["MemoryHigh"] == ["384M"]
    assert svc_sec["CPUQuota"] == ["75%"]
    assert "APEX_EXECUTION_MODE=paper" in svc_sec["Environment"]
    assert "APEX_LIVE_ARMED=false" in svc_sec["Environment"]
    assert install_sec["WantedBy"] == ["multi-user.target"]

    raw = SYSTEMD_UNIT.read_text(encoding="utf-8")
    for port in SIBLING_PORTS:
        assert not re.search(rf"\b{port}\b", raw), f"Sibling port {port} in {SYSTEMD_UNIT}"
    for sibling_dir in SIBLING_DIRS:
        assert sibling_dir not in raw, f"Sibling dir {sibling_dir} in {SYSTEMD_UNIT}"


def test_nginx_conf_ports_proxies_and_isolation() -> None:
    raw = NGINX_CONF.read_text(encoding="utf-8")
    assert raw.count("{") == raw.count("}") > 0
    assert "listen 8893;" in raw
    assert "listen [::]:8893;" in raw
    assert "root /opt/moonshot-cex/frontend/apex;" in raw
    assert "index index.html;" in raw
    assert "proxy_pass http://127.0.0.1:8003/api/;" in raw
    assert "proxy_pass http://127.0.0.1:8003/ws;" in raw
    assert 'proxy_set_header Connection "upgrade";' in raw
    assert "try_files $uri $uri/ /index.html;" in raw

    for port in SIBLING_PORTS:
        assert not re.search(rf"\b{port}\b", raw), f"Sibling port {port} in {NGINX_CONF}"
    for sibling_dir in SIBLING_DIRS:
        assert sibling_dir not in raw, f"Sibling dir {sibling_dir} in {NGINX_CONF}"


def test_vm7_cex_script_contract_and_sibling_safety() -> None:
    raw = VM7_SCRIPT.read_text(encoding="utf-8")

    # Core targets (env fallback only for host/user/key)
    assert 'VM_HOST="${VM7_HOST:-93.93.205.184}"' in raw
    assert 'VM_USER="${VM7_USER:-root}"' in raw
    assert 'SSH_KEY="${VM7_SSH_KEY:-' in raw
    assert 'APP_DIR="/opt/moonshot-cex"' in raw
    assert 'SERVICE_NAME="moonshot-cex-apex.service"' in raw
    assert 'API_PORT="8003"' in raw
    assert 'NGINX_PORT="8893"' in raw
    assert 'MONGO_CONTAINER="moonshot-mongo"' in raw
    assert 'MONGO_DB="moonshot_cex_apex"' in raw
    assert 'BACKUP_DIR="/opt/moonshotx-backups/cex"' in raw

    # Required subcommands
    for cmd in (
        "status",
        "start",
        "stop",
        "restart",
        "logs",
        "errors",
        "deploy",
        "health",
        "smoke",
        "backup",
        "ssh",
    ):
        assert re.search(rf"^\s*{cmd}\)", raw, flags=re.MULTILINE), f"Missing command: {cmd}"

    # Required rsync excludes
    for excl in (
        ".git",
        ".env",
        ".env.*",
        ".venv*",
        "node_modules",
        "frontend/node_modules",
        "data/apex_warehouse",
        "logs",
        "__pycache__",
        "backups",
        "apex_swarm.archive",
        "*.rdb",
    ):
        assert f"--exclude '{excl}'" in raw, f"Missing rsync exclude: {excl}"

    # Lean runtime deps (no heavy dev/next/redis bloat)
    for dep in (
        "fastapi",
        "uvicorn[standard]",
        "motor",
        "aiohttp",
        "pandas",
        "numpy",
        "scipy",
        "pyarrow",
        "pydantic",
        "pydantic-settings",
        "loguru",
        "ccxt",
        "python-dotenv",
    ):
        assert f'"{dep}"' in raw, f"Missing lean dep: {dep}"
    deps_block = re.search(r"LEAN_RUNTIME_DEPS=\((.*?)\)", raw, flags=re.DOTALL)
    assert deps_block is not None
    for forbidden in ("next", "redis", "pytest", "playwright", "torch"):
        assert forbidden not in deps_block.group(1), f"Forbidden heavy dep: {forbidden}"

    # Safe .env provisioning, nginx reload, RAM pre-flight
    assert "if [ ! -f ${APP_DIR}/.env ]; then" in raw
    assert "chmod 600 ${APP_DIR}/.env" in raw
    assert 'MIN_AVAIL_RAM_MIB="600"' in raw
    assert "nginx -t" in raw
    assert "systemctl reload nginx" in raw
    assert "systemctl restart nginx" not in raw

    # Smoke checks
    assert "scripts/refresh_apex_warehouse.py --days 400 --incremental" in raw
    for ep in ("health", "state", "portfolio", "sleeves", "nav-tieout", "audit", "promotion-gate"):
        assert f"/api/apex/{ep}" in raw, f"Missing smoke endpoint: {ep}"
    assert "passed is not True or break_count != 0" in raw
    assert 'MAX_RSS_MIB="320"' in raw
    for sibling in ("moonshotx-pulse-backend", "moonshotx-hedgefund-api", "moonshotx-forex"):
        assert sibling in raw, f"Missing sibling health check: {sibling}"

    # Backup integrity
    assert "mongodump --db ${MONGO_DB} --gzip --archive" in raw
    assert 'gzip -t "${tmp_archive}"' in raw or r'gzip -t "\${tmp_archive}"' in raw

    # Never stop/restart sibling services or mongo, never touch sibling ports/dirs
    for port in SIBLING_PORTS:
        assert not re.search(rf"\b{port}\b", raw), f"Sibling port {port} referenced in {VM7_SCRIPT}"
    for sibling_dir in SIBLING_DIRS:
        assert sibling_dir not in raw, f"Sibling dir {sibling_dir} referenced in {VM7_SCRIPT}"
    for dangerous in (
        "systemctl stop moonshotx-",
        "systemctl restart moonshotx-",
        "docker stop",
        "docker restart",
        "docker rm",
    ):
        assert dangerous not in raw, f"Forbidden destructive command {dangerous!r} in {VM7_SCRIPT}"


def test_no_hardcoded_secrets_in_deploy_files() -> None:
    secret_patterns = [
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
        re.compile(r"^(?!#).*(?:API_KEY|API_SECRET|ADMIN_TOKEN|PASSWORD)\s*=\s*['\"]?[A-Za-z0-9/+_-]{12,}", re.MULTILINE),
    ]
    for path in (ENV_EXAMPLE, SYSTEMD_UNIT, NGINX_CONF, VM7_SCRIPT):
        text = path.read_text(encoding="utf-8")
        for pat in secret_patterns:
            match = pat.search(text)
            assert match is None, f"Possible hardcoded secret in {path}: {match.group(0)!r}"
