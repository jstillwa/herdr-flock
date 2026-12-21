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
REMOTE_HUB_TOKEN_FILE="${REMOTE_HUB_TOKEN_FILE:-}"   # optional remote hub-host token path override
HUB_TOKEN_FILE="${HUB_TOKEN_FILE:-$HOME/.config/herdr-team/hub-token}"
GIT_PUSH_USER="${GIT_PUSH_USER:-}"                     # gh account used for push/fetch (one-shot)
DESKTOPS="${DESKTOPS:-}"                               # space-separated "ssh_alias:windows_repo_path"

say() { printf '\n=== %s\n' "$*"; }
run() { if [[ $DRY == 1 ]]; then echo "[dry-run] $*"; else "$@"; fi; }
git_auth() {
  # One-shot credential helper: token is passed via process env, never argv or disk.
  if [[ -n "$GIT_PUSH_USER" ]]; then
    local tok; tok=$(gh auth token --user "$GIT_PUSH_USER")
    GIT_TERMINAL_PROMPT=0 GIT_CRED_USER="$GIT_PUSH_USER" GIT_CRED_PASS="$tok" \
      git -c credential.helper= \
      -c 'credential.helper=!f() { printf "username=%s\npassword=%s\n" "$GIT_CRED_USER" "$GIT_CRED_PASS"; }; f' "$@"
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
  say "hub host $HUB_MACHINE: lock, stage unique dir, stop, backup DB, swap + restart (auto rollback)"
  if [[ $DRY == 0 ]]; then
    read -r -d '' STAGE_AND_SWAP_PY <<'PYEOF' || true
import base64, fcntl, importlib.util, json, os, pathlib, shutil, sys, tarfile
from datetime import datetime, timezone

full_sha, hub_url, tok_override = sys.argv[1], sys.argv[2], sys.argv[3]
unit = os.environ.get("HERDR_HUB_UNIT") or "herdr-team-hub.service"
home = pathlib.Path.home()
state_dir = home / ".local/state/herdr-team"
state_dir.mkdir(parents=True, exist_ok=True)
os.chmod(state_dir, 0o700)
lock_path = state_dir / "deploy.lock"
lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    print("ERROR: another hub deploy is already in progress", file=sys.stderr)
    os.close(lock_fd)
    sys.exit(8)

ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
stamp = f"{ts}-{os.getpid()}"
share_dir = home / ".local/share"
share_dir.mkdir(parents=True, exist_ok=True)
staged = share_dir / f"herdr-team-src.new-{stamp}"
tmp_tar = share_dir / f".herdr-team-stage-{stamp}.tar"
try:
    staged.mkdir(parents=True, exist_ok=False)
    with tmp_tar.open("wb") as out_fh:
        base64.decode(sys.stdin.buffer, out_fh)
    dest_res = staged.resolve()
    with tarfile.open(tmp_tar, "r:") as tf:
        for m in tf.getmembers():
            if m.issym() or m.islnk() or not (m.isreg() or m.isdir()):
                raise ValueError(f"Disallowed archive entry: {m.name}")
            parts = [s for s in m.name.split("/") if s]
            if not parts or any(s in (".", "..") for s in parts) or "\\" in m.name or m.name.startswith("/"):
                raise ValueError(f"Unsafe archive path: {m.name}")
            out_p = staged.joinpath(*parts)
            out_res = out_p.resolve()
            if out_res != dest_res and dest_res not in out_res.parents:
                raise ValueError(f"Archive entry escapes staging dir: {m.name}")
            if m.isdir():
                out_p.mkdir(parents=True, exist_ok=True)
            else:
                out_p.parent.mkdir(parents=True, exist_ok=True)
                fh = tf.extractfile(m)
                if fh is None:
                    raise ValueError(f"Unreadable member: {m.name}")
                with fh, out_p.open("wb") as dst:
                    shutil.copyfileobj(fh, dst)
                os.chmod(out_p, 0o755 if (m.mode & 0o111) else 0o644)
    tmp_tar.unlink(missing_ok=True)
    scripts_py = staged / "src/herdr_team/_upgrade_server_scripts.py"
    spec = importlib.util.spec_from_file_location("_herdr_swap_scripts", str(scripts_py))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    detect_ns = mod.load_detect_namespace()
    swap_ns = mod.load_swap_namespace()
    pkg_ver = swap_ns["read_pkg_version"](staged, "")
    meta = {
        "version": pkg_ver,
        "git_sha": full_sha,
        "channel": "main",
        "tag": "",
        "source": "deploy.sh",
        "installed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    meta_tmp = staged / ".install-meta.json.tmp"
    meta_tmp.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    meta_tmp.replace(staged / "install-meta.json")
    probe = detect_ns["detect_systemd_unit"](unit, home=home, os_name="Linux")
    if probe.get("layout") not in ("systemd_uv", "systemd_src"):
        reason = probe.get("reason") or probe.get("layout")
        print(f"ERROR: unsupported hub layout: {reason}", file=sys.stderr)
        sys.exit(9)
    cfg = {
        "mode": probe["layout"],
        "unit": probe.get("unit") or unit,
        "src_dir": probe.get("src_dir") or str(share_dir / "herdr-team-src"),
        "venv_dir": probe.get("venv_dir") or "",
        "db_path": probe.get("db_path") or str(state_dir / "hub.db"),
        "staged_dir": str(staged),
        "hub_url": hub_url,
        "exec_host": probe.get("exec_host", ""),
        "exec_port": probe.get("exec_port", ""),
        "token_file": tok_override or probe.get("token_file", ""),
        "git_sha": full_sha,
        "require_app_marker": True,
    }
    res = swap_ns["run_swap_transaction"](cfg, home=home, lock_held=True)
    if res.get("ok"):
        hz = res.get("healthz") if isinstance(res.get("healthz"), dict) else {}
        ver = hz.get("version") or pkg_ver
        sha = str(hz.get("git_sha") or "")[:12]
        print(f"healthz verified: version={ver} git_sha={sha}")
        if res.get("backup_db"):
            print(f"backup {res['backup_db']}")
        sys.exit(0)
    if res.get("journal"):
        print(res["journal"], file=sys.stderr)
    err = str(res.get("error") or "server_upgrade_failed")
    detail = str(res.get("detail") or "")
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
finally:
    tmp_tar.unlink(missing_ok=True)
    if staged.exists():
        shutil.rmtree(staged, ignore_errors=True)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    except OSError:
        pass
    os.close(lock_fd)
PYEOF
    git archive "$FULL_SHA" src pyproject.toml uv.lock README.md LICENSE | base64 \
      | hc exec --on "$HUB_MACHINE" -i --timeout 240 -- python3 -c "$STAGE_AND_SWAP_PY" "$FULL_SHA" "$HUB_URL" "$REMOTE_HUB_TOKEN_FILE"
  fi
  if [[ -n "$HUB_CHECKOUT" ]]; then
    say "hub host checkout $HUB_CHECKOUT: fast-forward (skips when dirty)"
    if [[ $DRY == 0 ]]; then
      tok=""; [[ -n "$GIT_PUSH_USER" ]] && tok=$(gh auth token --user "$GIT_PUSH_USER")
      printf '%s' "$tok" | hc exec --on "$HUB_MACHINE" -i -- bash -c '
        set -euo pipefail
        checkout="$1"
        cred_user="$2"
        cred_pass="$(cat)"
        cd "$checkout"
        if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
          echo "SKIP: checkout has uncommitted changes; commit them first"; exit 0; fi
        if [ -n "$cred_pass" ]; then
          GIT_TERMINAL_PROMPT=0 GIT_CRED_USER="$cred_user" GIT_CRED_PASS="$cred_pass" \
            git -c credential.helper= \
            -c '\''credential.helper=!f() { printf "username=%s\npassword=%s\n" "$GIT_CRED_USER" "$GIT_CRED_PASS"; }; f'\'' \
            fetch -q origin main
        else
          git fetch -q origin main
        fi
        git merge --ff-only -q origin/main && echo "checkout at $(git log -1 --oneline)"' _ "$HUB_CHECKOUT" "$GIT_PUSH_USER"
    fi
  fi
fi

say "this Desktop: install mods"
run "$SCRIPT_DIR/install_mod.sh"
# herdr-app check writes these into the source tree; keep it clean.
run find herdr \( -name gpui-kit.d.ts -o -name jsconfig.json \) -type f -delete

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
  hub_tok="$(tr -d '\r\n' < "$HUB_TOKEN_FILE")"
  [[ -n "$hub_tok" ]] || { echo "error: empty hub token in $HUB_TOKEN_FILE" >&2; exit 2; }
  printf 'Authorization: Bearer %s\n' "$hub_tok" \
    | curl -fsS -m 5 -H @- "$HUB_URL/healthz" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print("hub", d.get("status"), d.get("version"), "features", len(d.get("features") or []))'
  team doctor | tail -n 2
  sleep 20
  hc exec --on "$HUB_MACHINE" -- bash -c 'L=$(journalctl --user -u herdr-team-hub.service --since "-3 min" --no-pager)
    echo "hub 3min: 5xx $(echo "$L" | grep -cE "HTTP/1.1\" 5[0-9][0-9]"), tracebacks $(echo "$L" | grep -c Traceback)"'
fi
say "done: $SHA"
