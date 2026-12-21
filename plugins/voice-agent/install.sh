#!/usr/bin/env bash
# Installs the Voice Agent plugin (mods + stdlib Python helpers) for Herdr Desktop.
#
#   ./install.sh                     install helpers and mods, check mods, open banner
#   ./install.sh --bifrost-url URL   save a custom Bifrost gateway URL to config.json
#   ./install.sh --wake              also install on-device wake word engine (~15 MB sherpa-onnx KWS)
#   ./install.sh --claude-hooks      add read-aloud hooks to ~/.claude/settings.json
#   ./install.sh --no-open           install and check without opening the banner
#   ./install.sh --uninstall         remove the mods and ~/.local/share/herdr-voice-agent
set -euo pipefail

PLUGIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERDR_HOME="${HERDR_APP_HOME:-${HOME}/.config/herdr-app}"
DATA="${HERDR_VOICE_HOME:-${HOME}/.local/share/herdr-voice-agent}"
BIFROST_URL=""
HOOKS=0
WAKE=0
OPEN_BANNER=1

while [ $# -gt 0 ]; do
  case "$1" in
    --bifrost-url)
      [ $# -ge 2 ] || { echo "missing value for --bifrost-url" >&2; exit 2; }
      BIFROST_URL="$2"
      shift
      ;;
    --wake) WAKE=1 ;;
    --claude-hooks) HOOKS=1 ;;
    --no-open) OPEN_BANNER=0 ;;
    --uninstall) exec "${PLUGIN_DIR}/uninstall.sh" ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }

[ -d "${HERDR_HOME}" ] || { echo "Herdr folder ${HERDR_HOME} does not exist. Start Herdr first." >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is required." >&2; exit 1; }
command -v ffmpeg >/dev/null || warn "ffmpeg is not installed; the Talk microphone button requires ffmpeg."

say "Installing Python helpers into ${DATA}/bin"
mkdir -p "${DATA}/bin" "${DATA}/spool" "${DATA}/state" "${DATA}/voices" "${DATA}/models"
chmod 700 "${DATA}" "${DATA}/spool" "${DATA}/state"
cp -f "${PLUGIN_DIR}"/bin/*.py "${DATA}/bin/"
chmod +x "${DATA}"/bin/*.py

if [ -n "${BIFROST_URL}" ]; then
  python3 - "${DATA}/config.json" "${BIFROST_URL}" <<'EOF'
import json, os, sys
cfg_path, url = sys.argv[1], sys.argv[2]
data = {}
if os.path.isfile(cfg_path):
    try:
        with open(cfg_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
data["bifrost_url"] = url.rstrip("/")
tmp = cfg_path + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
os.replace(tmp, cfg_path)
EOF
  say "Saved bifrost_url to ${DATA}/config.json"
fi

say "Installing mods into ${HERDR_HOME}/mods"
mkdir -p "${HERDR_HOME}/mods"
for mod in voice-agent voice-agent-agents voice-agent-voices; do
  src="${PLUGIN_DIR}/mods/${mod}"
  dst="${HERDR_HOME}/mods/${mod}"
  mkdir -p "${dst}"

  # Copy mod.json first so Herdr sees place="none" before main.js triggers hot-reload.
  cp -f "${src}/mod.json" "${dst}/mod.json"

  for f in "${src}"/*.svg; do
    [ -f "${f}" ] || continue
    cp -f "${f}" "${dst}/$(basename "${f}")"
  done

  for f in "${src}"/*.js; do
    [ -f "${f}" ] || continue
    base="$(basename "${f}")"
    [ "${base}" = "main.js" ] && continue
    cp -f "${f}" "${dst}/${base}"
  done

  while IFS= read -r -d '' existing; do
    rel="${existing#${dst}/}"
    [ -f "${src}/${rel}" ] || rm -f "${existing}"
  done < <(find "${dst}" -maxdepth 1 -type f -name '*.js' -print0)

  cp -f "${src}/main.js" "${dst}/main.js"
done

if [ "${HOOKS}" = 1 ]; then
  say "Adding read-aloud hooks to ~/.claude/settings.json"
  python3 - "${DATA}/bin/speak-reply.py" <<'EOF'
import json, os, shutil, sys
script = sys.argv[1]
path = os.path.expanduser("~/.claude/settings.json")
settings = {}
if os.path.exists(path):
    with open(path, encoding="utf-8") as f:
        settings = json.load(f)
    shutil.copy2(path, path + ".bak-herdr-voice-agent")
hooks = settings.setdefault("hooks", {})
def hook(flag="", wait=False):
    h = {"type": "command", "command": f"{script}{' ' + flag if flag else ''} 2>/dev/null || true"}
    return h if wait else dict(h, **{"async": True})

wanted = [
    ("Stop", None, hook()),
    ("PreToolUse", "AskUserQuestion", hook("--ask")),
    ("Notification", None, hook("--notify")),
    ("UserPromptSubmit", None, hook("--stop", wait=True)),
    ("PostToolUse", "AskUserQuestion", hook("--stop")),
]
for event, matcher, h in wanted:
    groups = hooks.setdefault(event, [])
    if any(x.get("command") == h["command"] for g in groups for x in g.get("hooks", [])):
        continue
    groups.append({"matcher": matcher, "hooks": [h]} if matcher else {"hooks": [h]})
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path + ".tmp", "w", encoding="utf-8") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")
os.replace(path + ".tmp", path)
EOF
fi

if command -v herdr-app >/dev/null 2>&1; then
  for mod in voice-agent voice-agent-agents voice-agent-voices; do
    herdr-app check "${HERDR_HOME}/mods/${mod}"
  done
  if [ "${OPEN_BANNER}" = 1 ] && status_out="$(herdr-app status 2>/dev/null)"; then
    printf '%s' "${status_out}" | grep -q '"voice-agent"' || herdr-app do mod.open --name voice-agent >/dev/null
  fi
fi

python3 "${DATA}/bin/say.py" --check
if [ "${WAKE}" = 1 ]; then
  say "Setting up on-device wake word engine (sherpa-onnx KWS)"
  python3 "${DATA}/bin/wake.py" --setup
fi
say "Voice Agent plugin installed."
