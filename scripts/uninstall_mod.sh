#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
HERDR_HOME="${HERDR_APP_HOME:-${HOME}/.config/herdr-app}"
HERDR_HOME="${HERDR_HOME%/}"
DEST_MODS="${HERDR_HOME}/mods"
LAYOUT_JSON="${HERDR_HOME}/layouts/team.json"
LAYOUT_SVG="${HERDR_HOME}/layouts/team.svg"
LAYOUT_STATE="${HERDR_HOME}/layouts/.state/team.json"

if command -v herdr-app >/dev/null 2>&1; then
  STATUS_JSON="$(herdr-app status 2>/dev/null || true)"
  if [[ -n "${STATUS_JSON}" ]]; then
    CURRENT_LAYOUT="$(printf '%s' "${STATUS_JSON}" | python3 -c 'import json, sys
try:
    data = json.load(sys.stdin)
    print(data.get("layout", ""))
except Exception:
    pass
' 2>/dev/null || true)"
    if [[ "${CURRENT_LAYOUT}" == "team" ]]; then
      echo "Switching active layout from team back to main..."
      if ! herdr-app do layout.switch --name main >/dev/null 2>&1; then
        echo "warning: failed to switch active layout from team back to main; continuing uninstall" >&2
      fi
    fi
  fi
fi

REMOVED_MODS=()
if [[ -d "${REPO_ROOT}/herdr/mods" ]]; then
  while IFS= read -r -d '' src_mod; do
    mod_name="$(basename "${src_mod}")"
    rm -rf -- "${DEST_MODS}/${mod_name}"
    REMOVED_MODS+=("${mod_name}")
  done < <(find "${REPO_ROOT}/herdr/mods" -mindepth 1 -maxdepth 1 -type d -print0)
else
  rm -rf -- "${DEST_MODS}/team" "${DEST_MODS}/port-forward"
  REMOVED_MODS=("team" "port-forward")
fi

rm -f -- "${LAYOUT_JSON}" "${LAYOUT_SVG}" "${LAYOUT_STATE}"

echo "Uninstalled herdr mods (${REMOVED_MODS[*]}) from ${DEST_MODS}"
echo "Removed ${LAYOUT_JSON}, ${LAYOUT_SVG}, and ${LAYOUT_STATE} if present"
