#!/usr/bin/env bash
# Uninstalls the Voice Agent plugin mods and helper scripts.
set -euo pipefail

HERDR_HOME="${HERDR_APP_HOME:-${HOME}/.config/herdr-app}"
DATA="${HERDR_VOICE_HOME:-${HOME}/.local/share/herdr-voice-agent}"

resolve_safe_voice_home() {
  local target="$1"
  if [ -z "$target" ]; then
    echo "Refusing to uninstall: HERDR_VOICE_HOME is empty." >&2
    return 1
  fi
  if [ -L "$target" ]; then
    echo "Refusing to remove symlink: ${target}" >&2
    return 1
  fi
  if [ ! -e "$target" ]; then
    return 2
  fi
  if [ ! -d "$target" ]; then
    echo "Refusing to remove non-directory path: ${target}" >&2
    return 1
  fi
  local resolved home_resolved
  resolved="$(cd -P -- "$target" 2>/dev/null && pwd -P)" || {
    echo "Refusing to remove unresolved path: ${target}" >&2
    return 1
  }
  if [ "$resolved" = "/" ]; then
    echo "Refusing to remove filesystem root: ${resolved}" >&2
    return 1
  fi
  if [ -n "${HOME:-}" ] && [ -d "${HOME}" ]; then
    home_resolved="$(cd -P -- "$HOME" 2>/dev/null && pwd -P)" || home_resolved=""
    if [ -n "$home_resolved" ]; then
      if [ "$resolved" = "$home_resolved" ]; then
        echo "Refusing to remove home directory: ${resolved}" >&2
        return 1
      fi
      case "$home_resolved" in
        "${resolved}/"*)
          echo "Refusing to remove ancestor of home directory: ${resolved}" >&2
          return 1
          ;;
      esac
    fi
  fi
  if [ -L "${resolved}/bin" ] || [ ! -d "${resolved}/bin" ]; then
    echo "Refusing to remove '${resolved}': missing bin/say.py installation marker." >&2
    return 1
  fi
  if [ -L "${resolved}/bin/say.py" ] || [ ! -f "${resolved}/bin/say.py" ]; then
    echo "Refusing to remove '${resolved}': missing bin/say.py installation marker." >&2
    return 1
  fi
  printf '%s\n' "$resolved"
  return 0
}

safe_data=""
rc=0
safe_data="$(resolve_safe_voice_home "$DATA")" || rc=$?
if [ "$rc" -eq 1 ]; then
  exit 1
fi

if command -v herdr-app >/dev/null 2>&1; then
  herdr-app do overlay.close --id voice-agent >/dev/null 2>&1 || true
fi

rm -rf -- \
  "${HERDR_HOME}/mods/voice-agent" \
  "${HERDR_HOME}/mods/voice-agent-agents" \
  "${HERDR_HOME}/mods/voice-agent-voices"

if [ "$rc" -eq 0 ] && [ -n "$safe_data" ]; then
  rm -rf -- "$safe_data"
  echo "Uninstalled Voice Agent mods from ${HERDR_HOME}/mods and removed ${safe_data}"
else
  echo "Uninstalled Voice Agent mods from ${HERDR_HOME}/mods"
fi
