"""Embedded Python snippets for atomic harness workspace trust seeding."""

from __future__ import annotations

import inspect

from herdr_team.config import _toml_str
from herdr_team.core.atomic_io import atomic_write_text, write_temp_file

_SNIPPET_NORMALIZE_PATHS = """
def _normalize_paths(raw_paths):
    out = []
    seen = set()
    for raw_p in raw_paths:
        s = str(raw_p).strip()
        if not s:
            continue
        expanded = os.path.expanduser(s)
        cands = [expanded]
        if os.path.exists(expanded):
            real = os.path.realpath(expanded)
            if real and real != expanded:
                cands.append(real)
        for cand in cands:
            if cand not in seen:
                seen.add(cand)
                out.append(cand)
    return out
""".strip()

_SNIPPET_ATOMIC_WRITE = "\n\n".join(
    [
        inspect.getsource(write_temp_file).strip(),
        inspect.getsource(atomic_write_text).strip(),
        (
            "def _atomic_write_text(path, text):\n"
            "    mode = (path.stat().st_mode & 0o777) if path.is_file() else 0o600\n"
            "    atomic_write_text(\n"
            "        path,\n"
            "        text,\n"
            "        prefix=f\".{path.name.lstrip('.')}.\",\n"
            '        suffix=".tmp",\n'
            "        mode=mode,\n"
            "        fsync=False,\n"
            "    )"
        ),
    ]
)

_SNIPPET_LOCK_IMPORTS = (
    "try:\n"
    "    import fcntl\n"
    "except ImportError:\n"
    "    fcntl = None\n"
    "try:\n"
    "    import msvcrt\n"
    "except ImportError:\n"
    "    msvcrt = None"
)

_SNIPPET_FILE_LOCK = """
@contextlib.contextmanager
def _locked_target(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / f".{path.name.lstrip('.')}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        elif msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\\0")
                os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            locked = True
        yield lock_path
    finally:
        try:
            if locked:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                elif msvcrt is not None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)
""".strip()

_SNIPPET_READ_JSON_OBJECT = """
def _read_json_object(path):
    if not path.is_file():
        return {}, False
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}, True
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected JSON object in {path}, got {type(loaded).__name__}")
    return loaded, True
""".strip()

_TRUST_PY_SNIPPET = "\n\n".join(
    [
        "from __future__ import annotations\n\nimport contextlib, json, os, sys, tempfile\nfrom pathlib import Path\n"
        + _SNIPPET_LOCK_IMPORTS,
        _SNIPPET_NORMALIZE_PATHS,
        _SNIPPET_ATOMIC_WRITE,
        _SNIPPET_FILE_LOCK,
        _SNIPPET_READ_JSON_OBJECT,
        """
paths = _normalize_paths(json.loads(sys.argv[1] if len(sys.argv) > 1 else sys.stdin.buffer.read().decode("utf-8")))
if not paths:
    sys.exit(0)
claude_path = Path("~/.claude.json").expanduser()
with _locked_target(claude_path):
    data, existed = _read_json_object(claude_path)
    if "projects" in data:
        projects = data["projects"]
        if not isinstance(projects, dict):
            raise ValueError(f"Expected JSON object for 'projects' in {claude_path}, got {type(projects).__name__}")
        changed = not existed
    else:
        projects = {}
        data["projects"] = projects
        changed = True
    for p in paths:
        if p in projects:
            entry = projects[p]
            if not isinstance(entry, dict):
                raise ValueError(f"Expected JSON object for project '{p}' in {claude_path}, got {type(entry).__name__}")
            if entry.get("hasTrustDialogAccepted") is not True:
                entry["hasTrustDialogAccepted"] = True
                changed = True
        else:
            projects[p] = {"hasTrustDialogAccepted": True}
            changed = True
    if changed:
        _atomic_write_text(claude_path, json.dumps(data, indent=2) + "\\n")
""".strip(),
    ]
)

_CODEX_TRUST_PY_SNIPPET = "\n\n".join(
    [
        "from __future__ import annotations\n\nimport contextlib, json, os, re, sys, tempfile, tomllib\nfrom pathlib import Path\n"
        + _SNIPPET_LOCK_IMPORTS,
        _SNIPPET_NORMALIZE_PATHS,
        _SNIPPET_ATOMIC_WRITE,
        _SNIPPET_FILE_LOCK,
        inspect.getsource(_toml_str).strip(),
        """
def _parse_header(line):
    stripped = line.strip()
    if not stripped.startswith("["):
        return None, False
    is_array_table = stripped.startswith("[[")
    try:
        parsed = tomllib.loads(stripped + "\\n")
    except tomllib.TOMLDecodeError:
        return None, False
    path = []
    cur = parsed
    while isinstance(cur, dict) and len(cur) == 1:
        k, v = next(iter(cur.items()))
        path.append(k)
        cur = v
    if is_array_table:
        if isinstance(cur, list) and len(cur) == 1 and cur[0] == {}:
            return tuple(path), True
        return None, False
    if cur == {}:
        return tuple(path), False
    return None, False

def _find_project_section(lines, target_path):
    target = ("projects", target_path)
    for idx, line in enumerate(lines):
        hdr, is_arr = _parse_header(line)
        if not is_arr and hdr == target:
            end = idx + 1
            while end < len(lines):
                next_hdr, _ = _parse_header(lines[end])
                if next_hdr is not None:
                    break
                end += 1
            return idx, end
    return None

paths = _normalize_paths(json.loads(sys.argv[1] if len(sys.argv) > 1 else sys.stdin.buffer.read().decode("utf-8")))
if not paths:
    sys.exit(0)
codex_path = Path("~/.codex/config.toml").expanduser()
with _locked_target(codex_path):
    raw = codex_path.read_text(encoding="utf-8") if codex_path.is_file() else ""
    data = tomllib.loads(raw) if raw.strip() else {}
    if "projects" in data and not isinstance(data["projects"], dict):
        raise ValueError(f"Expected TOML table for 'projects' in {codex_path}, got {type(data['projects']).__name__}")
    existing_projects = data.get("projects")
    if not isinstance(existing_projects, dict):
        existing_projects = {}

    lines = raw.splitlines(keepends=True)
    changed = False
    trust_re = re.compile(r'^([ \\t]*)trust_level[ \\t]*=[^\\r\\n]*(\\r?\\n?)$')

    for p in paths:
        entry = existing_projects.get(p)
        if isinstance(entry, dict) and entry.get("trust_level") == "trusted":
            continue
        section = _find_project_section(lines, p)
        if section is not None:
            start, end = section
            replaced = False
            for i in range(start + 1, end):
                m = trust_re.match(lines[i])
                if m:
                    indent = m.group(1)
                    eol = m.group(2) or "\\n"
                    lines[i] = f'{indent}trust_level = "trusted"{eol}'
                    replaced = True
                    break
            if not replaced:
                if not lines[start].endswith("\\n"):
                    lines[start] = lines[start] + "\\n"
                lines.insert(start + 1, 'trust_level = "trusted"\\n')
            changed = True
        elif p in existing_projects:
            raise ValueError(f"Unsupported non-section TOML entry under projects for {p}")
        else:
            if lines and not lines[-1].endswith("\\n"):
                lines[-1] = lines[-1] + "\\n"
            if lines and lines[-1].strip() != "":
                lines.append("\\n")
            lines.append(f"[projects.{_toml_str(p)}]\\n")
            lines.append('trust_level = "trusted"\\n')
            changed = True

    if changed:
        new_text = "".join(lines)
        validated = tomllib.loads(new_text)
        val_projects = validated.get("projects")
        if not isinstance(val_projects, dict):
            raise ValueError("Validated Codex config missing projects table")
        for p in paths:
            item = val_projects.get(p)
            if not isinstance(item, dict) or item.get("trust_level") != "trusted":
                raise ValueError(f"Validated Codex config did not mark {p} as trusted")
        _atomic_write_text(codex_path, new_text)
""".strip(),
    ]
)

_AGY_TRUST_PY_SNIPPET = "\n\n".join(
    [
        "from __future__ import annotations\n\nimport contextlib, json, os, sys, tempfile\nfrom pathlib import Path\n"
        + _SNIPPET_LOCK_IMPORTS,
        _SNIPPET_NORMALIZE_PATHS,
        _SNIPPET_ATOMIC_WRITE,
        _SNIPPET_FILE_LOCK,
        _SNIPPET_READ_JSON_OBJECT,
        """
paths = _normalize_paths(json.loads(sys.argv[1] if len(sys.argv) > 1 else sys.stdin.buffer.read().decode("utf-8")))
if not paths:
    sys.exit(0)

settings_path = Path("~/.gemini/antigravity-cli/settings.json").expanduser()
folders_path = Path("~/.gemini/trustedFolders.json").expanduser()
with _locked_target(settings_path), _locked_target(folders_path):
    settings, settings_existed = _read_json_object(settings_path)
    folders, folders_existed = _read_json_object(folders_path)
    if "trustedWorkspaces" in settings and not isinstance(settings["trustedWorkspaces"], list):
        raise ValueError(
            f"Expected JSON array for 'trustedWorkspaces' in {settings_path}, got {type(settings['trustedWorkspaces']).__name__}"
        )
    raw_ws = settings.get("trustedWorkspaces")
    workspaces = []
    seen_ws = set()
    if isinstance(raw_ws, list):
        for item in raw_ws:
            if isinstance(item, str):
                if item not in seen_ws:
                    seen_ws.add(item)
                    workspaces.append(item)
            else:
                workspaces.append(item)
    ws_changed = (not settings_existed) or ("trustedWorkspaces" not in settings)
    for p in paths:
        if p not in seen_ws:
            seen_ws.add(p)
            workspaces.append(p)
            ws_changed = True
    if ws_changed:
        settings["trustedWorkspaces"] = workspaces
        _atomic_write_text(settings_path, json.dumps(settings, indent=2) + "\\n")

    folders_changed = not folders_existed
    for p in paths:
        if p not in folders:
            folders[p] = "TRUST_FOLDER"
            folders_changed = True
    if folders_changed:
        _atomic_write_text(folders_path, json.dumps(folders, indent=2) + "\\n")
""".strip(),
    ]
)

_PI_TRUST_PY_SNIPPET = "\n\n".join(
    [
        "from __future__ import annotations\n\nimport contextlib, json, os, sys, tempfile\nfrom pathlib import Path\n"
        + _SNIPPET_LOCK_IMPORTS,
        _SNIPPET_NORMALIZE_PATHS,
        _SNIPPET_ATOMIC_WRITE,
        _SNIPPET_FILE_LOCK,
        _SNIPPET_READ_JSON_OBJECT,
        """
paths = _normalize_paths(json.loads(sys.argv[1] if len(sys.argv) > 1 else sys.stdin.buffer.read().decode("utf-8")))
if not paths:
    sys.exit(0)
trust_path = Path("~/.pi/agent/trust.json").expanduser()
with _locked_target(trust_path):
    data, existed = _read_json_object(trust_path)
    changed = not existed
    for p in paths:
        if data.get(p) is not True:
            data[p] = True
            changed = True
    if changed:
        _atomic_write_text(trust_path, json.dumps(data, indent=2) + "\\n")
""".strip(),
    ]
)


def dedupe_paths(paths: object) -> list[str]:
    unique_paths: list[str] = []
    seen: set[str] = set()
    for p in paths:  # type: ignore[attr-defined]
        s = str(p).strip()
        if s and s not in seen:
            seen.add(s)
            unique_paths.append(s)
    return unique_paths


SNIPPETS = {
    "claude": _TRUST_PY_SNIPPET,
    "codex": _CODEX_TRUST_PY_SNIPPET,
    "agy": _AGY_TRUST_PY_SNIPPET,
    "pi": _PI_TRUST_PY_SNIPPET,
}
