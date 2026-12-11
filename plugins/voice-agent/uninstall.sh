#!/usr/bin/env bash
# Uninstalls the Voice Agent plugin mods and helper scripts.
set -euo pipefail

HERDR_HOME="${HERDR_APP_HOME:-${HOME}/.config/herdr-app}"
DATA="${HERDR_VOICE_HOME:-${HOME}/.local/share/herdr-voice-agent}"

if command -v herdr-app >/dev/null 2>&1; then
  herdr-app do overlay.close --id voice-agent >/dev/null 2>&1 || true
fi

rm -rf \
  "${HERDR_HOME}/mods/voice-agent" \
  "${HERDR_HOME}/mods/voice-agent-agents" \
  "${HERDR_HOME}/mods/voice-agent-voices"

if [ -f "${DATA}/bin/say.py" ]; then
  rm -rf "${DATA}"
fi

echo "Uninstalled Voice Agent mods from ${HERDR_HOME}/mods and removed ${DATA}"
