#!/usr/bin/env bash
# Runs ON the hub host (piped by scripts/deploy.sh). Stops team-hub, swaps the staged
# source tree in, verifies editable uv installation + version metadata + /healthz, and
# rolls back source, editable install, and migrated SQLite schema automatically on failure.
# Usage: bash -s <hub_url> [expected_git_sha] [backup_db_path] < deploy_hub_swap.sh
set -euo pipefail

URL="$1"
EXPECTED_SHA="${2:-}"
BACKUP_DB="${3:-}"
LIVE="$HOME/.local/share/herdr-team-src"
NEW="$HOME/.local/share/herdr-team-src.new"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$$"
PREV="$HOME/.local/share/herdr-team-src.prev-${STAMP}"
FAILED="$HOME/.local/share/herdr-team-src.failed-${STAMP}"
STATE_DIR="$HOME/.local/state/herdr-team"
DB="${STATE_DIR}/hub.db"
TOKEN="${STATE_DIR}/hub-token"
UV_PY="$HOME/.local/share/uv/tools/herdr-team/bin/python"
UNIT="herdr-team-hub.service"
LOCK_FILE="${STATE_DIR}/deploy.lock"
LOCK_DIR="${STATE_DIR}/deploy.lock.d"

mkdir -p "$STATE_DIR" "$(dirname "$LIVE")"

# Serialize concurrent deploys.
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCK_FILE"
  flock -n 9 || { echo "ERROR: another hub deploy is already in progress" >&2; exit 8; }
else
  mkdir "$LOCK_DIR" 2>/dev/null || { echo "ERROR: another hub deploy is already in progress" >&2; exit 8; }
fi

release_lock() {
  if [ -d "$LOCK_DIR" ]; then rmdir "$LOCK_DIR" 2>/dev/null || true; fi
}

read_schema_version() {
  if [ -f "$DB" ] && command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "$DB" 'select max(version) from schema_version' 2>/dev/null || echo ""
  else
    echo ""
  fi
}

verify_editable_provenance() {
  local target_dir="$1"
  [ -x "$UV_PY" ] || return 1
  "$UV_PY" - "$target_dir" <<'PYCHK'
import importlib.metadata as meta, pathlib, sys
import herdr_team
expected_pkg = (pathlib.Path(sys.argv[1]).resolve() / "src" / "herdr_team").resolve()
actual_pkg = pathlib.Path(herdr_team.__file__).resolve().parent
dist_ver = meta.version("herdr-team")
if actual_pkg != expected_pkg:
    print(f"provenance mismatch: actual={actual_pkg} expected={expected_pkg}", file=sys.stderr)
    sys.exit(1)
if dist_ver != herdr_team.__version__:
    print(f"dist version skew: dist={dist_ver} pkg={herdr_team.__version__}", file=sys.stderr)
    sys.exit(1)
PYCHK
}

poll_healthz() {
  local max_sec="${1:-30}"
  local deadline=$(( $(date +%s) + max_sec ))
  local tok
  tok="$(cat "$TOKEN")"
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if curl -fsS -m 3 -H "Authorization: Bearer ${tok}" "${URL}/healthz" > "${STATE_DIR}/.healthz.last.json" 2>/dev/null; then
      return 0
    fi
    sleep 1
  done
  return 1
}

SERVICE_WAS_ACTIVE=0
MOVED_LIVE=0
NEW_INSTALLED=0
UV_MODIFIED=0
SCHEMA_BEFORE=""
COMMITTED=0

rollback() {
  set +e
  trap - EXIT
  echo "DEPLOY FAILED: starting rollback" >&2
  journalctl --user -u "$UNIT" -n 30 --no-pager >&2 || true
  systemctl --user stop "$UNIT" || true

  if [ "$NEW_INSTALLED" = 1 ] && [ -d "$LIVE" ]; then
    mv "$LIVE" "$FAILED" || true
  fi

  if [ "$MOVED_LIVE" != 1 ] || [ ! -d "$PREV" ]; then
    echo "FRESH INSTALL FAILED (no previous tree to restore); service left stopped" >&2
    release_lock
    exit 9
  fi

  if ! mv "$PREV" "$LIVE"; then
    echo "ROLLBACK FAILED: could not restore $PREV to $LIVE; manual recovery required" >&2
    release_lock
    exit 9
  fi

  local schema_after
  schema_after="$(read_schema_version)"
  if [ -n "$SCHEMA_BEFORE" ] && [ -n "$schema_after" ] && [ "$schema_after" != "$SCHEMA_BEFORE" ]; then
    if [ -n "$BACKUP_DB" ] && [ -f "$BACKUP_DB" ]; then
      echo "Restoring SQLite backup $BACKUP_DB (schema advanced $SCHEMA_BEFORE -> $schema_after)" >&2
      rm -f "${DB}-wal" "${DB}-shm"
      cp -f "$BACKUP_DB" "${DB}.rollback.tmp" && mv -f "${DB}.rollback.tmp" "$DB" && chmod 600 "$DB"
    else
      echo "WARNING: schema changed ($SCHEMA_BEFORE -> $schema_after) but backup $BACKUP_DB missing" >&2
    fi
  fi

  if [ "$UV_MODIFIED" = 1 ]; then
    if ! (uv tool install --editable --force --reinstall-package herdr-team --offline "$LIVE" \
      || uv tool install --editable --force --reinstall-package herdr-team "$LIVE"); then
      echo "ROLLBACK FAILED: editable uv reinstall failed for $LIVE; manual recovery required (service left stopped)" >&2
      release_lock
      exit 9
    fi
  fi

  if [ "$SERVICE_WAS_ACTIVE" = 1 ]; then
    systemctl --user restart "$UNIT"
    if poll_healthz 30 && verify_editable_provenance "$LIVE"; then
      echo "ROLLBACK COMPLETE: restored $LIVE and verified /healthz + provenance" >&2
    else
      echo "ROLLBACK FAILED: restored $LIVE did not pass /healthz + provenance verification" >&2
    fi
  fi
  release_lock
  exit 9
}

# Pre-flight before stopping the running service.
test -f "$NEW/src/herdr_team/hub/app.py"
test -f "$NEW/LICENSE"
test -f "$TOKEN"
SCHEMA_BEFORE="$(read_schema_version)"
echo "schema before: ${SCHEMA_BEFORE:-unknown}"
if systemctl --user is-active --quiet "$UNIT" 2>/dev/null; then
  SERVICE_WAS_ACTIVE=1
fi

trap 'if [ "$COMMITTED" != 1 ]; then rollback; else release_lock; fi' EXIT

# Stop service BEFORE moving $LIVE so running Python never lazy-imports from a renamed tree.
if [ "$SERVICE_WAS_ACTIVE" = 1 ]; then
  systemctl --user stop "$UNIT"
fi

if [ -d "$LIVE" ]; then
  mv "$LIVE" "$PREV"
  MOVED_LIVE=1
fi
mv "$NEW" "$LIVE"
NEW_INSTALLED=1

NEEDS_UV=0
if [ "$MOVED_LIVE" != 1 ] || [ ! -f "$PREV/pyproject.toml" ] || ! cmp -s "$PREV/pyproject.toml" "$LIVE/pyproject.toml"; then
  NEEDS_UV=1
elif ! verify_editable_provenance "$LIVE" 2>/dev/null; then
  NEEDS_UV=1
fi

if [ "$NEEDS_UV" = 1 ]; then
  UV_MODIFIED=1
  uv tool install --editable --force --reinstall-package herdr-team "$LIVE"
  "$UV_PY" -c "import herdr_team.hub_server, herdr_team.cli"
  verify_editable_provenance "$LIVE"
fi

systemctl --user restart "$UNIT"
poll_healthz 30
verify_editable_provenance "$LIVE"

if [ -n "$EXPECTED_SHA" ] && [ -f "${STATE_DIR}/.healthz.last.json" ]; then
  python3 - "${STATE_DIR}/.healthz.last.json" "$EXPECTED_SHA" <<'PYSHA'
import json, pathlib, sys
try:
    data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
except Exception as exc:
    print(f"WARNING: could not parse /healthz JSON: {exc}", file=sys.stderr)
    sys.exit(0)
reported = str(data.get("git_sha") or "").strip()
expected = str(sys.argv[2] or "").strip()
if not reported:
    print("WARNING: /healthz reported empty git_sha", file=sys.stderr)
else:
    n = min(len(reported), len(expected))
    if n < 7 or reported[:n].lower() != expected[:n].lower():
        print(f"WARNING: /healthz git_sha={reported} does not match expected={expected}", file=sys.stderr)
    else:
        print(f"healthz verified: version={data.get('version')} git_sha={reported[:12]}")
PYSHA
fi

SCHEMA_AFTER="$(read_schema_version)"
echo "schema after: ${SCHEMA_AFTER:-unknown}"
if [ "$MOVED_LIVE" = 1 ]; then
  echo "previous source kept at $PREV"
fi

COMMITTED=1

# Prune old .prev-* and .failed-* trees safely (only after healthy commit; tolerates 0 matches).
python3 - "$(dirname "$LIVE")" "$(basename "$LIVE")" <<'PYPRUNE'
import pathlib, shutil, sys
parent, base = pathlib.Path(sys.argv[1]), sys.argv[2]
for prefix in (f"{base}.prev-", f"{base}.failed-"):
    dirs = sorted((p for p in parent.iterdir() if p.is_dir() and p.name.startswith(prefix)), key=lambda p: p.name, reverse=True)
    for stale in dirs[3:]:
        shutil.rmtree(stale, ignore_errors=True)
PYPRUNE
