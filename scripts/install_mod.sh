#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
HERDR_HOME="${HERDR_APP_HOME:-${HOME}/.config/herdr-app}"
HERDR_HOME="${HERDR_HOME%/}"
SRC_MODS="${REPO_ROOT}/herdr/mods"
SRC_LAYOUTS="${REPO_ROOT}/herdr/layouts"
DEST_MODS="${HERDR_HOME}/mods"
DEST_LAYOUTS="${HERDR_HOME}/layouts"

if [[ ! -d "${SRC_MODS}" ]]; then
  echo "error: missing ${SRC_MODS}" >&2
  exit 1
fi

MOD_DIRS=()
while IFS= read -r -d '' dir; do
  MOD_DIRS+=("${dir}")
done < <(find "${SRC_MODS}" -mindepth 1 -maxdepth 1 -type d -print0 | LC_ALL=C sort -z)

if [[ ${#MOD_DIRS[@]} -eq 0 ]]; then
  echo "error: no mods found under ${SRC_MODS}" >&2
  exit 1
fi

# Validate every mod before writing anything so failures leave DEST_MODS untouched.
for src_mod in "${MOD_DIRS[@]}"; do
  if [[ ! -f "${src_mod}/mod.json" ]]; then
    echo "error: missing ${src_mod}/mod.json" >&2
    exit 1
  fi
  if [[ ! -f "${src_mod}/main.js" && ! -f "${src_mod}/link.js" ]]; then
    echo "error: missing ${src_mod}/main.js or ${src_mod}/link.js" >&2
    exit 1
  fi
done

atomic_copy() {
  local src="$1"
  local dst="$2"
  local dst_dir tmp_file
  dst_dir="$(dirname "${dst}")"
  mkdir -p "${dst_dir}"
  tmp_file="$(mktemp "${dst_dir}/.tmp.XXXXXX")"
  if ! cp -f -- "${src}" "${tmp_file}" || ! mv -f -- "${tmp_file}" "${dst}"; then
    rm -f -- "${tmp_file}"
    return 1
  fi
}

install_one_mod() {
  local src_mod="$1"
  local mod_name dest_mod src_file base rel dest_file
  mod_name="$(basename "${src_mod}")"
  dest_mod="${DEST_MODS}/${mod_name}"

  mkdir -p "${dest_mod}"

  # Copy mod.json FIRST so Herdr sees place/link rules before main.js triggers hot-reload.
  atomic_copy "${src_mod}/mod.json" "${dest_mod}/mod.json"

  # Sync all top-level *.js (except main.js), *.py, and *.ps1 helper scripts.
  for src_file in "${src_mod}"/*.js "${src_mod}"/*.py "${src_mod}"/*.ps1; do
    [[ -f "${src_file}" ]] || continue
    base="$(basename "${src_file}")"
    if [[ "${base}" == "main.js" ]]; then
      continue
    fi
    atomic_copy "${src_file}" "${dest_mod}/${base}"
  done

  # Recursively sync icons/** and views/** preserving nested directories.
  if [[ -d "${src_mod}/icons" ]]; then
    mkdir -p "${dest_mod}/icons"
    while IFS= read -r -d '' src_file; do
      rel="${src_file#"${src_mod}/icons/"}"
      atomic_copy "${src_file}" "${dest_mod}/icons/${rel}"
    done < <(find "${src_mod}/icons" -type f -print0)
  fi

  if [[ -d "${src_mod}/views" ]]; then
    mkdir -p "${dest_mod}/views"
    while IFS= read -r -d '' src_file; do
      rel="${src_file#"${src_mod}/views/"}"
      atomic_copy "${src_file}" "${dest_mod}/views/${rel}"
    done < <(find "${src_mod}/views" -type f -print0)
  fi

  # Prune stale .js, .py, and .ps1 files from dest_mod (gpui-kit.d.ts and jsconfig.json are untouched).
  while IFS= read -r -d '' dest_file; do
    rel="${dest_file#"${dest_mod}/"}"
    if [[ ! -f "${src_mod}/${rel}" ]]; then
      rm -f -- "${dest_file}"
    fi
  done < <(find "${dest_mod}" -type f \( -name '*.js' -o -name '*.py' -o -name '*.ps1' \) -print0)

  # Prune stale empty subdirectories under views/.
  if [[ -d "${dest_mod}/views" ]]; then
    find "${dest_mod}/views" -mindepth 1 -type d -empty -delete
  fi

  # Prune stale icon files and empty subdirectories under icons/.
  if [[ -d "${dest_mod}/icons" ]]; then
    while IFS= read -r -d '' dest_file; do
      rel="${dest_file#"${dest_mod}/icons/"}"
      if [[ ! -f "${src_mod}/icons/${rel}" ]]; then
        rm -f -- "${dest_file}"
      fi
    done < <(find "${dest_mod}/icons" -type f -print0)
    find "${dest_mod}/icons" -mindepth 1 -type d -empty -delete
  fi

  # Remove stale install-meta.json from prior tarball/upgrade installs.
  rm -f -- "${dest_mod}/install-meta.json"

  # Copy main.js LAST so hot-reload loads a complete mod tree.
  if [[ -f "${src_mod}/main.js" ]]; then
    atomic_copy "${src_mod}/main.js" "${dest_mod}/main.js"
  fi
}

mkdir -p "${DEST_MODS}" "${DEST_LAYOUTS}"

INSTALLED_MODS=()
for src_mod in "${MOD_DIRS[@]}"; do
  install_one_mod "${src_mod}"
  INSTALLED_MODS+=("$(basename "${src_mod}")")
done

INSTALLED_LAYOUTS=()
for layout in team.json team.svg; do
  if [[ -f "${SRC_LAYOUTS}/${layout}" ]]; then
    atomic_copy "${SRC_LAYOUTS}/${layout}" "${DEST_LAYOUTS}/${layout}"
    INSTALLED_LAYOUTS+=("${layout}")
  fi
done

UPDATED_LAYOUTS=()
if command -v python3 >/dev/null 2>&1; then
  while IFS= read -r updated_layout; do
    [[ -n "${updated_layout}" ]] && UPDATED_LAYOUTS+=("${updated_layout}")
  done < <(python3 - "${SRC_MODS}" "${DEST_LAYOUTS}" <<'PYEOF'
import json
import os
import sys
import tempfile
from pathlib import Path

src_mods = Path(sys.argv[1])
dest_layouts = Path(sys.argv[2])

# Built line by line: bash 3.2 (/bin/bash on macOS) mangles a one-line dict literal inside a
# heredoc nested in a process substitution, which silently skips the layout update.
priority = {}
priority["port-forward"] = 0
priority["remote-files"] = 1
handlers: list[str] = []
for mod_dir in sorted(src_mods.iterdir()):
    if not mod_dir.is_dir():
        continue
    mod_json = mod_dir / "mod.json"
    if not mod_json.is_file():
        continue
    try:
        meta = json.loads(mod_json.read_text(encoding="utf-8"))
    except Exception:
        continue
    lh = meta.get("link_handlers") if isinstance(meta, dict) else None
    if isinstance(lh, list) and len(lh) > 0:
        handlers.append(mod_dir.name)

handlers.sort(key=lambda name: (priority.get(name, 2), name))
if not handlers or not dest_layouts.is_dir():
    sys.exit(0)

for layout_path in sorted(dest_layouts.glob("*.json")):
    if not layout_path.is_file():
        continue
    try:
        raw = layout_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception:
        continue
    if not isinstance(data, dict):
        continue
    existing = data.get("link_handlers")
    if not isinstance(existing, list):
        continue
    updated = list(existing)
    for mod_name in handlers:
        if mod_name not in updated:
            if mod_name == "port-forward" and "remote-files" in updated:
                updated.insert(updated.index("remote-files"), mod_name)
            else:
                updated.append(mod_name)
    if updated == existing:
        continue
    data["link_handlers"] = updated
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp.", dir=str(dest_layouts))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.chmod(tmp_name, layout_path.stat().st_mode & 0o777)
        os.replace(tmp_name, layout_path)
        print(layout_path.name)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
PYEOF
  )
fi

echo "Installed herdr mods (${INSTALLED_MODS[*]}) to ${DEST_MODS}"
echo "  mod.json copied first, main.js copied last (when present)"
if [[ ${#INSTALLED_LAYOUTS[@]} -gt 0 ]]; then
  echo "  layouts installed: ${INSTALLED_LAYOUTS[*]}"
else
  echo "  layouts installed: none (team.json not present yet)"
fi
if [[ ${#UPDATED_LAYOUTS[@]} -gt 0 ]]; then
  echo "  layouts updated with link_handlers: ${UPDATED_LAYOUTS[*]}"
fi
