#!/usr/bin/env bash
# Install or uninstall the per-machine Herdr Team local message drain user service.
#
#   ./scripts/install_drain_service.sh [--interval SEC]
#   ./scripts/install_drain_service.sh --uninstall
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
INTERVAL="5"
UNINSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --interval)
      [[ $# -ge 2 ]] || { echo "error: missing value for --interval" >&2; exit 2; }
      INTERVAL="$2"
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      ;;
    -h|--help)
      sed -n '2,5p' "$0"
      exit 0
      ;;
    *)
      echo "error: unknown option: $1" >&2
      exit 2
      ;;
  esac
  shift
done

OS_NAME="${HERDR_DRAIN_OS:-$(uname -s)}"
NO_LOAD="${HERDR_DRAIN_NO_LOAD:-0}"

validate_interval() {
  local val="$1"
  if ! [[ "${val}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
    return 1
  fi
  LC_ALL=C awk -v v="${val}" -v min="0.5" 'BEGIN { n = v + 0; exit !(n >= min && n < 1e308 && n == n) }'
}

if ! validate_interval "${INTERVAL}"; then
  echo "error: invalid --interval '${INTERVAL}' (expected finite number >= 0.5)" >&2
  exit 2
fi

resolve_team_bin() {
  if [[ -n "${HERDR_TEAM_BIN:-}" ]]; then
    printf '%s\n' "${HERDR_TEAM_BIN}"
    return 0
  fi
  if command -v team >/dev/null 2>&1; then
    command -v team
    return 0
  fi
  if [[ -x "${HOME}/.local/bin/team" ]]; then
    printf '%s\n' "${HOME}/.local/bin/team"
    return 0
  fi
  echo "error: 'team' CLI not found on PATH or at ${HOME}/.local/bin/team (install with 'uv tool install -e .')" >&2
  exit 1
}

xml_escape() {
  local s="$1"
  s="${s//&/&amp;}"
  s="${s//</&lt;}"
  s="${s//>/&gt;}"
  s="${s//\"/&quot;}"
  s="${s//\'/&apos;}"
  printf '%s' "${s}"
}

if [[ "${OS_NAME}" == "Darwin" ]]; then
  LABEL="io.herdr.team-drain"
  AGENTS_DIR="${HOME}/Library/LaunchAgents"
  PLIST_PATH="${AGENTS_DIR}/${LABEL}.plist"
  STATE_DIR="${HOME}/.local/state/herdr-team"
  LOG_PATH="${STATE_DIR}/drain.log"
  UID_NUM="$(id -u)"

  if [[ "${UNINSTALL}" == "1" ]]; then
    if [[ "${NO_LOAD}" != "1" ]] && command -v launchctl >/dev/null 2>&1; then
      launchctl bootout "gui/${UID_NUM}/${LABEL}" >/dev/null 2>&1 || true
    fi
    rm -f -- "${PLIST_PATH}"
    echo "Uninstalled ${LABEL} LaunchAgent (${PLIST_PATH})"
    exit 0
  fi

  TEAM_BIN="$(resolve_team_bin)"
  mkdir -p "${AGENTS_DIR}" "${STATE_DIR}"
  chmod 700 "${STATE_DIR}"

  ESC_TEAM_BIN="$(xml_escape "${TEAM_BIN}")"
  ESC_INTERVAL="$(xml_escape "${INTERVAL}")"
  ESC_HOME="$(xml_escape "${HOME}")"
  ESC_LOG="$(xml_escape "${LOG_PATH}")"
  ESC_PATH="$(xml_escape "${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")"

  TMP_PLIST="$(mktemp "${AGENTS_DIR}/.tmp.XXXXXX")"
  cat <<EOF > "${TMP_PLIST}"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${ESC_TEAM_BIN}</string>
    <string>messages</string>
    <string>drain</string>
    <string>--watch</string>
    <string>--interval</string>
    <string>${ESC_INTERVAL}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${ESC_HOME}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${ESC_PATH}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>${ESC_LOG}</string>
  <key>StandardErrorPath</key>
  <string>${ESC_LOG}</string>
</dict>
</plist>
EOF
  chmod 600 "${TMP_PLIST}"
  mv -f -- "${TMP_PLIST}" "${PLIST_PATH}"

  if [[ "${NO_LOAD}" != "1" ]] && command -v launchctl >/dev/null 2>&1; then
    launchctl bootout "gui/${UID_NUM}/${LABEL}" >/dev/null 2>&1 || true
    launchctl bootstrap "gui/${UID_NUM}" "${PLIST_PATH}"
  fi
  echo "Installed ${LABEL} LaunchAgent at ${PLIST_PATH}"
  exit 0
fi

if [[ "${OS_NAME}" == "Linux" ]]; then
  UNIT_NAME="herdr-team-drain.service"
  SRC_UNIT="${REPO_ROOT}/deploy/${UNIT_NAME}"
  SYSTEMD_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
  DEST_UNIT="${SYSTEMD_DIR}/${UNIT_NAME}"

  if [[ "${UNINSTALL}" == "1" ]]; then
    if [[ "${NO_LOAD}" != "1" ]] && command -v systemctl >/dev/null 2>&1; then
      systemctl --user disable --now "${UNIT_NAME}" >/dev/null 2>&1 || true
    fi
    rm -f -- "${DEST_UNIT}"
    if [[ "${NO_LOAD}" != "1" ]] && command -v systemctl >/dev/null 2>&1; then
      systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi
    echo "Uninstalled ${UNIT_NAME} (${DEST_UNIT})"
    exit 0
  fi

  if [[ ! -f "${SRC_UNIT}" ]]; then
    echo "error: missing ${SRC_UNIT}" >&2
    exit 1
  fi
  TEAM_BIN="$(resolve_team_bin)"
  mkdir -p "${SYSTEMD_DIR}"
  TMP_UNIT="$(mktemp "${SYSTEMD_DIR}/.tmp.XXXXXX")"
  NEW_EXEC="ExecStart=${TEAM_BIN} messages drain --watch --interval ${INTERVAL}"
  NEW_EXEC="${NEW_EXEC}" awk '{
    if ($0 ~ /^ExecStart=/) print ENVIRON["NEW_EXEC"];
    else print $0;
  }' "${SRC_UNIT}" > "${TMP_UNIT}"
  chmod 644 "${TMP_UNIT}"
  mv -f -- "${TMP_UNIT}" "${DEST_UNIT}"

  if [[ "${NO_LOAD}" != "1" ]] && command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload
    systemctl --user enable --now "${UNIT_NAME}"
  fi
  echo "Installed ${UNIT_NAME} at ${DEST_UNIT}"
  exit 0
fi

if [[ "${OS_NAME}" == MINGW* || "${OS_NAME}" == MSYS* || "${OS_NAME}" == CYGWIN* || "${OS_NAME}" == "Windows_NT" ]]; then
  PS1_SCRIPT="${SCRIPT_DIR}/install_drain_service.ps1"
  if [[ ! -f "${PS1_SCRIPT}" ]]; then
    echo "error: missing ${PS1_SCRIPT}" >&2
    exit 1
  fi
  PS_EXE="${HERDR_PWSH_BIN:-}"
  if [[ -z "${PS_EXE}" ]]; then
    if command -v pwsh.exe >/dev/null 2>&1; then
      PS_EXE="$(command -v pwsh.exe)"
    elif command -v pwsh >/dev/null 2>&1; then
      PS_EXE="$(command -v pwsh)"
    elif command -v powershell.exe >/dev/null 2>&1; then
      PS_EXE="$(command -v powershell.exe)"
    else
      echo "error: PowerShell (pwsh.exe or powershell.exe) not found" >&2
      exit 1
    fi
  fi
  if command -v cygpath >/dev/null 2>&1; then
    PS1_ARG="$(cygpath -w "${PS1_SCRIPT}")"
  else
    PS1_ARG="${PS1_SCRIPT}"
  fi
  PS_ARGS=(-NoProfile -ExecutionPolicy Bypass -File "${PS1_ARG}" -Interval "${INTERVAL}")
  if [[ "${UNINSTALL}" == "1" ]]; then
    PS_ARGS+=(-Uninstall)
  fi
  if [[ "${NO_LOAD}" == "1" ]]; then
    PS_ARGS+=(-NoRegister)
  fi
  if [[ -n "${HERDR_TEAM_BIN:-}" ]]; then
    PS_ARGS+=(-TeamBin "${HERDR_TEAM_BIN}")
  fi
  exec "${PS_EXE}" "${PS_ARGS[@]}"
fi

echo "error: unsupported OS '${OS_NAME}'" >&2
exit 1
