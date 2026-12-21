#!/usr/bin/env bash
# Runs ON the hub host (or locally in fault-injection tests). Delegates directly
# to the single canonical pure-stdlib systemd probe and transactional swap engine
# in src/herdr_team/_upgrade_server_scripts.py (deploy.lock, stop-before-backup,
# verified SQLite restore, packaged-venv rollback, fail-closed /healthz).
# Usage: bash scripts/deploy_hub_swap.sh <hub_url> [expected_git_sha] [ignored_pre_stop_backup] [staged_dir]
set -euo pipefail

URL="${1:-}"
EXPECTED_SHA="${2:-}"
_IGNORED_BACKUP="${3:-}"
STAGED_DIR="${4:-$HOME/.local/share/herdr-team-src.new}"
UNIT="${HERDR_HUB_UNIT:-herdr-team-hub.service}"
TOKEN_OVERRIDE="${HUB_TOKEN_FILE:-}"
HZ_TIMEOUT="${HERDR_DEPLOY_HEALTHZ_TIMEOUT_SEC:-30}"

SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

SCRIPTS_PY=""
if [[ -n "$SCRIPT_DIR" && -f "${SCRIPT_DIR}/../src/herdr_team/_upgrade_server_scripts.py" ]]; then
  SCRIPTS_PY="${SCRIPT_DIR}/../src/herdr_team/_upgrade_server_scripts.py"
elif [[ -f "${STAGED_DIR}/src/herdr_team/_upgrade_server_scripts.py" ]]; then
  SCRIPTS_PY="${STAGED_DIR}/src/herdr_team/_upgrade_server_scripts.py"
else
  echo "ERROR: could not locate _upgrade_server_scripts.py" >&2
  exit 9
fi

python3 - "$SCRIPTS_PY" "$UNIT" "$URL" "$EXPECTED_SHA" "$STAGED_DIR" "$TOKEN_OVERRIDE" "$HZ_TIMEOUT" <<'PYEOF'
import importlib.util
import pathlib
import sys

scripts_py, unit, url, expected_sha, staged_dir, tok_override, hz_timeout = sys.argv[1:8]
spec = importlib.util.spec_from_file_location("_herdr_swap_scripts", scripts_py)
if spec is None or spec.loader is None:
    print(f"ERROR: failed to load {scripts_py}", file=sys.stderr)
    sys.exit(9)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

detect_ns = mod.load_detect_namespace()
swap_ns = mod.load_swap_namespace()
home = pathlib.Path.home()

probe = detect_ns["detect_systemd_unit"](unit, home=home, os_name="Linux")
if probe.get("layout") not in ("systemd_uv", "systemd_src"):
    print(f"ERROR: unsupported hub layout: {probe.get('reason') or probe.get('layout')}", file=sys.stderr)
    sys.exit(9)

cfg = {
    "mode": probe["layout"],
    "unit": probe.get("unit") or unit,
    "src_dir": probe.get("src_dir") or str(home / ".local/share/herdr-team-src"),
    "venv_dir": probe.get("venv_dir") or "",
    "db_path": probe.get("db_path") or str(home / ".local/state/herdr-team/hub.db"),
    "staged_dir": staged_dir,
    "hub_url": url or "http://127.0.0.1:8421",
    "exec_host": "" if url else probe.get("exec_host", ""),
    "exec_port": "" if url else probe.get("exec_port", ""),
    "token_file": tok_override or probe.get("token_file", ""),
    "git_sha": expected_sha,
    "require_app_marker": True,
    "healthz_timeout_sec": float(hz_timeout or "30"),
}

res = swap_ns["run_swap_transaction"](cfg, home=home)
if res.get("ok"):
    hz = res.get("healthz") if isinstance(res.get("healthz"), dict) else {}
    ver = hz.get("version") or ""
    sha = str(hz.get("git_sha") or "")[:12]
    print(f"healthz verified: version={ver} git_sha={sha}")
    if res.get("prev_dir"):
        print(f"previous source kept at {res['prev_dir']}")
    if res.get("backup_db"):
        print(f"backup {res['backup_db']}")
    sys.exit(0)

err = str(res.get("error") or "server_upgrade_failed")
detail = str(res.get("detail") or "")
journal = str(res.get("journal") or "")
if journal:
    print(journal, file=sys.stderr)
if err == "deploy_in_progress":
    print("ERROR: another hub deploy is already in progress", file=sys.stderr)
    sys.exit(8)
if res.get("fresh_install_failed"):
    print(f"FRESH INSTALL FAILED ({err}): {detail}", file=sys.stderr)
    sys.exit(9)
if res.get("rolled_back"):
    print(f"ROLLBACK COMPLETE ({err}): restored {cfg['src_dir']} and verified /healthz", file=sys.stderr)
    sys.exit(9)
print(f"ROLLBACK FAILED ({err}): {detail}", file=sys.stderr)
sys.exit(9)
PYEOF
