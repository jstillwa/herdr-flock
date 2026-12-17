#!/usr/bin/env bash
# One-command fleet deploy of the current `main`: hub host (code + checkout), this
# Desktop's mod, other Desktops over SSH, then health checks.
#
# Hosts, paths and URLs come from a git-ignored env file (default: deploy/fleet.env,
# see deploy/fleet.env.example), so nothing site-specific is committed.
#
# Usage: scripts/deploy.sh [--dry-run] [--skip-hub] [--skip-desktops] [--skip-push]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${HERDR_DEPLOY_ENV:-${REPO_ROOT}/deploy/fleet.env}"

DRY=0; SKIP_HUB=0; SKIP_DESKTOPS=0; SKIP_PUSH=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --skip-hub) SKIP_HUB=1 ;;
    --skip-desktops) SKIP_DESKTOPS=1 ;;
    --skip-push) SKIP_PUSH=1 ;;
    -h|--help) sed -n 2,8p "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

[[ -f "$ENV_FILE" ]] || { echo "error: missing $ENV_FILE (copy deploy/fleet.env.example)" >&2; exit 2; }
# shellcheck disable=SC1090
source "$ENV_FILE"
: "${HUB_MACHINE:?HUB_MACHINE (hc machine name of the hub host) is required}"
: "${HUB_URL:?HUB_URL is required}"
HUB_CHECKOUT="${HUB_CHECKOUT:-}"                       # git checkout on the hub host to fast-forward
HUB_TOKEN_FILE="${HUB_TOKEN_FILE:-$HOME/.config/herdr-team/hub-token}"
GIT_PUSH_USER="${GIT_PUSH_USER:-}"                     # gh account used for push/fetch (one-shot)
DESKTOPS="${DESKTOPS:-}"                               # space-separated "ssh_alias:windows_repo_path"

say() { printf '\n=== %s\n' "$*"; }
run() { if [[ $DRY == 1 ]]; then echo "[dry-run] $*"; else "$@"; fi; }
git_auth() {
  # One-shot credential helper: the token is never written to git config or disk.
  if [[ -n "$GIT_PUSH_USER" ]]; then
    local tok; tok=$(gh auth token --user "$GIT_PUSH_USER")
    GIT_TERMINAL_PROMPT=0 git -c credential.helper= \
      -c "credential.helper=!f() { echo username=$GIT_PUSH_USER; echo password=$tok; }; f" "$@"
  else
    git "$@"
  fi
}

cd "$REPO_ROOT"
[[ "$(git branch --show-current)" == "main" ]] || { echo "error: deploy from main" >&2; exit 2; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "error: tracked changes are uncommitted" >&2; exit 2; }
git cat-file -e HEAD:LICENSE 2>/dev/null || { echo "error: LICENSE missing from HEAD" >&2; exit 2; }
FULL_SHA=$(git rev-parse HEAD)
SHA="${FULL_SHA:0:7}"
say "deploying main $SHA"

if [[ $SKIP_PUSH == 0 ]]; then
  say "push origin main"
  run git_auth push -q origin main
fi

if [[ $SKIP_HUB == 0 ]]; then
  say "hub host $HUB_MACHINE: stage source, cold-import, back up DB, swap + restart (auto rollback)"
  if [[ $DRY == 0 ]]; then
    git archive "$FULL_SHA" src pyproject.toml uv.lock README.md LICENSE | base64 \
      | hc exec --on "$HUB_MACHINE" -i -- bash -c '
          set -euo pipefail
          STAGE_SHA="$1"
          N="$HOME/.local/share/herdr-team-src.new"
          rm -rf "$N"; mkdir -p "$N"
          base64 -d | tar -x -C "$N"
          UV_PY="$HOME/.local/share/uv/tools/herdr-team/bin/python"
          if [[ -x "$UV_PY" ]]; then
            PKG_VER=$(cd "$N" && PYTHONPATH=src "$UV_PY" -c "import herdr_team, herdr_team.hub_server, herdr_team.cli; print(herdr_team.__version__)")
            echo "cold import ok (version $PKG_VER)"
          else
            PKG_VER=$(cd "$N" && PYTHONPATH=src python3 -c "import herdr_team; print(herdr_team.__version__)")
            echo "cold import skipped (uv tool venv missing; version $PKG_VER)"
          fi
          python3 - "$N" "$PKG_VER" "$STAGE_SHA" <<"PYMETA"
import json, pathlib, sys
from datetime import UTC, datetime
dest, ver, sha = pathlib.Path(sys.argv[1]), sys.argv[2].strip(), sys.argv[3].strip()
meta = {
    "version": ver,
    "git_sha": sha,
    "channel": "main",
    "tag": "",
    "source": "deploy.sh",
    "installed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
}
tmp = dest / ".install-meta.json.tmp"
tmp.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
tmp.replace(dest / "install-meta.json")
PYMETA
        ' _ "$FULL_SHA"
    BACKUP_FILE=$(hc exec --on "$HUB_MACHINE" -- bash -c '
      set -euo pipefail
      D="$HOME/.local/state/herdr-team"
      F="$D/backups/hub.db.pre-deploy.$(date -u +%Y%m%dT%H%M%SZ)"
      mkdir -p "$D/backups"
      sqlite3 "$D/hub.db" ".backup $F"
      chmod 600 "$F"
      printf "%s\n" "$F"' | tail -n 1 | tr -d '\r')
    echo "backup $BACKUP_FILE"
    hc exec --on "$HUB_MACHINE" -i --timeout 180 -- bash -s "$HUB_URL" "$FULL_SHA" "$BACKUP_FILE" < "$SCRIPT_DIR/deploy_hub_swap.sh"
  fi
  if [[ -n "$HUB_CHECKOUT" ]]; then
    say "hub host checkout $HUB_CHECKOUT: fast-forward (skips when dirty)"
    if [[ $DRY == 0 ]]; then
      tok=""; [[ -n "$GIT_PUSH_USER" ]] && tok=$(gh auth token --user "$GIT_PUSH_USER")
      printf '%s' "$tok" | hc exec --on "$HUB_MACHINE" -i -- bash -c '
        set -e; T=$(cat); cd "'"$HUB_CHECKOUT"'"
        if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
          echo "SKIP: checkout has uncommitted changes; commit them first"; exit 0; fi
        if [ -n "$T" ]; then
          GIT_TERMINAL_PROMPT=0 git -c credential.helper= -c "credential.helper=!f() { echo username='"$GIT_PUSH_USER"'; echo password=$T; }; f" fetch -q origin main
        else git fetch -q origin main; fi
        git merge --ff-only -q origin/main && echo "checkout at $(git log -1 --oneline)"'
    fi
  fi
fi

say "this Desktop: install mods"
run "$SCRIPT_DIR/install_mod.sh"
# herdr-app check writes these into the source tree; keep it clean.
find herdr \( -name gpui-kit.d.ts -o -name jsconfig.json \) -type f -delete

if [[ $SKIP_DESKTOPS == 0 && -n "$DESKTOPS" ]]; then
  for entry in $DESKTOPS; do
    host="${entry%%:*}"; wrepo="${entry#*:}"
    say "Desktop $host: bundle -> fast-forward, CLI + mod + drain"
    [[ $DRY == 1 ]] && { echo "[dry-run] update $host ($wrepo)"; continue; }
    base=$(perl -e 'alarm 60; exec @ARGV' ssh -o BatchMode=yes -o ConnectTimeout=15 "$host" "git -C \"$wrepo\" rev-parse HEAD" | tr -d '\r')
    bundle=$(mktemp -t herdr-main.XXXXXX).bundle
    if [[ "$base" == "$(git rev-parse HEAD)" ]]; then echo "already at $SHA"; else
      git bundle create "$bundle" "${base}..main" >/dev/null 2>&1
      scp -q -o BatchMode=yes "$bundle" "$host:herdr-main.bundle"; rm -f "$bundle"
    fi
    psfile=$(mktemp -t herdr-deploy.XXXXXX).ps1
    sed "s#__REPO__#${wrepo//\//\\\\}#g" "$SCRIPT_DIR/deploy_desktop.ps1" > "$psfile"
    scp -q -o BatchMode=yes "$psfile" "$host:herdr-deploy.ps1"; rm -f "$psfile"
    set +e
    perl -e 'alarm 600; exec @ARGV' ssh -o BatchMode=yes -o ConnectTimeout=15 "$host" "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File herdr-deploy.ps1" 2>&1 \
      | tr -d '\r' | grep -vE '^#< CLIXML|^<Objs'
    rc=${PIPESTATUS[0]}
    set -e
    ssh -o BatchMode=yes -o ConnectTimeout=15 "$host" "powershell -NoProfile -NonInteractive -Command Remove-Item -Force -ErrorAction SilentlyContinue herdr-deploy.ps1" >/dev/null 2>&1 || true
    [[ $rc -eq 0 ]] || { echo "error: desktop deploy on $host failed (exit $rc)" >&2; exit $rc; }
  done
fi

say "health"
if [[ $DRY == 0 ]]; then
  curl -fsS -m 5 -H "Authorization: Bearer $(cat "$HUB_TOKEN_FILE")" "$HUB_URL/healthz" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print("hub", d.get("status"), d.get("version"), "features", len(d.get("features") or []))'
  team doctor | tail -n 2
  sleep 20
  hc exec --on "$HUB_MACHINE" -- bash -c 'L=$(journalctl --user -u herdr-team-hub.service --since "-3 min" --no-pager)
    echo "hub 3min: 5xx $(echo "$L" | grep -cE "HTTP/1.1\" 5[0-9][0-9]"), tracebacks $(echo "$L" | grep -c Traceback)"'
fi
say "done: $SHA"
