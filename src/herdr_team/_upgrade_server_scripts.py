"""Embedded pure-stdlib Linux systemd hub probe and atomic-swap engine."""

from __future__ import annotations

import functools
from typing import Any

# Pure-stdlib Linux systemd unit probe executed remotely or loaded locally.
REMOTE_DETECT_SCRIPT = r"""
import json, os, pathlib, platform, re, shlex, subprocess, sys, tomllib

UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]{0,127}\.service$")
ENV_VAR_RE = re.compile(r"\$\$|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
UNRESOLVED_RE = re.compile(r"\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*")

def _expand_home(raw, home):
    s = str(raw or "").strip()
    return str(home) if s == "~" else (str(home / s[2:]) if s.startswith("~/") else s)

def _expand_specifiers(raw, home, unit_env):
    s = str(raw or "").replace("%h", str(home))
    return ENV_VAR_RE.sub(lambda m: "$" if m.group(0) == "$$" else unit_env.get(m.group(1) or m.group(2), m.group(0)), s)

def _parse_env_file(path):
    out = {}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line[0] in ("#", ";"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            q, v = v[0], v[1:-1]
            if q == '"':
                v = v.replace('\\"', '"').replace("\\\\", "\\")
        if k:
            out[k] = v
    return out

def _split_words(raw):
    try:
        return shlex.split(raw)
    except ValueError:
        return raw.split()

def _parse_env_entries(raw_env, raw_env_files, home):
    unit_env = {}
    for item in (_split_words(raw_env) if raw_env else []):
        if "=" in item:
            k, v = item.split("=", 1)
            unit_env[k.strip()] = v.replace("%h", str(home))
    cleaned = re.sub(r"\s*\(ignore_errors=(?:yes|no)\)", "", raw_env_files) if raw_env_files else ""
    for entry in (_split_words(cleaned) if cleaned else []):
        p_str = _expand_home(entry.lstrip("-").replace("%h", str(home)), home)
        p = pathlib.Path(p_str) if p_str else None
        if p and p.is_file():
            try:
                unit_env.update(_parse_env_file(p))
            except OSError:
                continue
    return unit_env

def _parse_argv_flags(argv_tokens):
    flags = {"host": "", "port": "", "token_file": "", "db_path": "", "config_path": ""}
    mapping = {"--host": "host", "--port": "port", "--token-file": "token_file", "--db": "db_path", "--config": "config_path"}
    idx = 1
    while idx < len(argv_tokens):
        tok = argv_tokens[idx]
        if tok == "--":
            break
        if tok in mapping and idx + 1 < len(argv_tokens):
            flags[mapping[tok]], idx = argv_tokens[idx + 1], idx + 2
            continue
        for opt, key in mapping.items():
            if tok.startswith(opt + "="):
                flags[key] = tok.split("=", 1)[1]
                break
        idx += 1
    return flags

def _read_config_toml(cfg_path):
    try:
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8")) if (cfg_path and cfg_path.is_file()) else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _resolve_path_val(raw, base_dir, home):
    s = _expand_home(raw, home)
    p = pathlib.Path(s) if s else None
    return str(p if p.is_absolute() else (base_dir / p)) if p else ""

def _classify_layout(exe_path, work_dir, home):
    default_src, uv_tool_venv = home / ".local/share/herdr-team-src", home / ".local/share/uv/tools/herdr-team"
    exe_norm = exe_path.replace("\\", "/")
    try:
        res_norm = str(pathlib.Path(exe_path).resolve()).replace("\\", "/") if exe_path else ""
    except OSError:
        res_norm = exe_norm
    if "/uv/tools/herdr-team/" in exe_norm or "/uv/tools/herdr-team/" in res_norm or exe_norm == str(home / ".local/bin/team-hub").replace("\\", "/"):
        return "systemd_uv", str(default_src), (str(uv_tool_venv) if uv_tool_venv.is_dir() else ""), ""
    if exe_path and "/.venv/bin/" in exe_norm and exe_norm.endswith("/team-hub"):
        cand = pathlib.Path(exe_path).parent.parent.parent
        if (cand / "pyproject.toml").is_file():
            return "systemd_src", str(cand), (str(cand / ".venv") if (cand / ".venv").is_dir() else ""), ""
    if work_dir and (work_dir / "pyproject.toml").is_file() and exe_path and exe_norm.startswith(str(work_dir).replace("\\", "/").rstrip("/") + "/"):
        return "systemd_src", str(work_dir), (str(work_dir / ".venv") if (work_dir / ".venv").is_dir() else ""), ""
    return "unsupported", "", "", f"Unrecognized systemd ExecStart binary: {exe_path or '<empty>'}"

def detect_systemd_unit(unit, *, run_cmd=None, home=None, os_name=None, env=None):
    unit, cur_os = str(unit or "herdr-team-hub.service").strip(), (os_name if os_name is not None else platform.system())
    if not UNIT_RE.fullmatch(unit):
        return {"os": cur_os, "layout": "unsupported", "reason": f"Invalid systemd unit name: {unit}"}
    if cur_os != "Linux":
        return {"os": cur_os, "layout": "unsupported", "reason": f"Non-Linux hub OS: {cur_os}"}
    u_home, proc_env = (pathlib.Path(home) if home is not None else pathlib.Path.home()), dict(os.environ if env is None else env)
    if run_cmd is None:
        proc_env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        proc_env["PATH"] = f"{u_home / '.local/bin'}:{u_home / '.cargo/bin'}:{proc_env.get('PATH', '')}"
    cmd = ["systemctl", "--user", "show", "-p", "LoadState", "-p", "WorkingDirectory", "-p", "ExecStart", "-p", "Environment", "-p", "EnvironmentFile", "--", unit]
    proc = (run_cmd or subprocess.run)(cmd, env=proc_env, capture_output=True, text=True, check=False, timeout=15)
    if proc.returncode != 0:
        return {"os": cur_os, "layout": "unsupported", "reason": "systemctl --user unavailable"}
    props, env_lines, env_file_lines = {}, [], []
    for line in (proc.stdout or "").splitlines():
        if "=" not in line:
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        (env_file_lines if k == "EnvironmentFile" else env_lines).append(v) if k in ("Environment", "EnvironmentFile") else props.__setitem__(k, v)
    if props.get("LoadState") != "loaded":
        return {"os": cur_os, "layout": "unsupported", "reason": f"Unit {unit} is not loaded"}
    unit_env = _parse_env_entries(" ".join(env_lines), " ".join(env_file_lines), u_home)
    work_raw = _expand_home(props.get("WorkingDirectory", "").replace("%h", str(u_home)), u_home)
    work_dir, exec_raw = (pathlib.Path(work_raw) if work_raw else None), props.get("ExecStart", "")
    m_argv = re.search(r"argv\[\]=([^;]+)", exec_raw)
    argv_tokens = [_expand_specifiers(t, u_home, unit_env) for t in _split_words(m_argv.group(1).strip() if m_argv else exec_raw)]
    exe_path, flags, base_dir = (argv_tokens[0] if argv_tokens else ""), _parse_argv_flags(argv_tokens), (work_dir or u_home)
    cfg_raw = flags["config_path"] or unit_env.get("HERDR_TEAM_CONFIG", "")
    cfg_data = _read_config_toml(pathlib.Path(_resolve_path_val(cfg_raw, base_dir, u_home)) if cfg_raw else (u_home / ".config/herdr-team/config.toml"))
    db_raw = flags["db_path"] or unit_env.get("HERDR_TEAM_DB_PATH", "") or str(cfg_data.get("db_path") or "")
    tok_raw = flags["token_file"] or unit_env.get("HERDR_TEAM_HUB_TOKEN_FILE", "") or str(cfg_data.get("hub_token_file") or "")
    db_path = _resolve_path_val(db_raw, base_dir, u_home) if db_raw else str(u_home / ".local/state/herdr-team/hub.db")
    tok_path = _resolve_path_val(tok_raw, base_dir, u_home) if tok_raw else ""
    for label, val in (("ExecStart", exe_path), ("--host", flags["host"]), ("--port", flags["port"]), ("--db", db_path), ("--token-file", tok_path), ("--config", cfg_raw)):
        if val and UNRESOLVED_RE.search(val):
            return {"os": cur_os, "layout": "unsupported", "reason": f"Unresolved systemd environment variable in {label}: {val}"}
    layout, src_dir, venv_dir, err = _classify_layout(exe_path, work_dir, u_home)
    if layout == "unsupported":
        return {"os": cur_os, "layout": "unsupported", "reason": err}
    return {"os": cur_os, "layout": layout, "unit": unit, "src_dir": src_dir, "venv_dir": venv_dir, "db_path": db_path, "exec_host": flags["host"], "exec_port": flags["port"], "token_file": tok_path}

if __name__ == "__main__":
    print(json.dumps(detect_systemd_unit(sys.argv[1] if len(sys.argv) > 1 else "herdr-team-hub.service")))
""".strip()

# Pure-stdlib transactional hub swap, SQLite backup/restore, lock, and rollback engine.
REMOTE_SWAP_SCRIPT = r"""
import contextlib, fcntl, hashlib, hmac, json, os, pathlib, re, shutil, sqlite3, subprocess, sys, tarfile, tempfile, time, tomllib, urllib.request
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]{0,127}\.service$")
SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DRIVE_RE = re.compile(r"^[A-Za-z]:")
ALLOWED_ARCHIVE_HOSTS = frozenset({"github.com", "codeload.github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"})
MAX_ARCHIVE_BYTES, MAX_SUMS_BYTES, MAX_TAR_MEMBERS, MAX_TAR_BYTES, MAX_REDIRECTS = 100 * 1024 * 1024, 1024 * 1024, 10_000, 250 * 1024 * 1024, 5

def _expand_home(raw, home):
    s = str(raw or "").strip()
    return pathlib.Path(home) if s == "~" else (pathlib.Path(home) / s[2:] if s.startswith("~/") else pathlib.Path(s))

def _fsync_path(path, required=True):
    if not required and os.name != "posix":
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        if required:
            raise
        return
    try:
        os.fsync(fd)
    except OSError:
        if required:
            raise
    finally:
        os.close(fd)

def _check_sqlite(db_file, expected_schema=None):
    conn = sqlite3.connect(str(db_file))
    try:
        chk = conn.execute("PRAGMA quick_check").fetchone()
        if not chk or str(chk[0]).lower() != "ok":
            raise RuntimeError(f"SQLite quick_check failed: {chk}")
        if expected_schema is not None:
            row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
            got = int(row[0]) if row and row[0] is not None else None
            if got != expected_schema:
                raise RuntimeError(f"Restored schema mismatch: expected={expected_schema} got={got}")
    finally:
        conn.close()

@contextlib.contextmanager
def deploy_lock(lock_path, lock_fd=None):
    lp = pathlib.Path(lock_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.chmod(lp.parent, 0o700)
    if lock_fd is not None:
        st_fd, st_p = os.fstat(int(lock_fd)), os.stat(str(lp))
        if (st_fd.st_dev, st_fd.st_ino) != (st_p.st_dev, st_p.st_ino):
            raise BlockingIOError("inherited lock_fd does not match deploy.lock")
        yield lp
        return
    fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from exc
        yield lp
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

def validate_https_archive_url(url):
    p = urlparse(url)
    if p.scheme != "https" or (p.hostname or "").lower() not in ALLOWED_ARCHIVE_HOSTS or p.username is not None or p.password is not None:
        raise ValueError(f"Disallowed HTTPS download URL: {url}")
    return url
class AllowlistedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self):
        self.hops = 0
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.hops += 1
        if self.hops > MAX_REDIRECTS:
            raise ValueError("Too many HTTP redirects")
        resolved = urljoin(req.full_url, newurl)
        validate_https_archive_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)
class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Redirects are not permitted for /healthz")
def safe_download(url, max_bytes, timeout=60):
    validate_https_archive_url(url)
    opener = urllib.request.build_opener(AllowlistedRedirectHandler())
    chunks, total = [], 0
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "herdr-flock-upgrader"}), timeout=timeout) as resp:
        while chunk := resp.read(65536):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Download exceeded {max_bytes} bytes")
            chunks.append(chunk)
    return b"".join(chunks)

def validate_sums_url(url, repo):
    cleaned, lowered = url.strip(), url.strip().lower()
    owner, name = repo.split("/", 1)
    p, parts = urlparse(cleaned), urlparse(cleaned).path.split("/")
    if (
        "\\" in cleaned or "%2e" in lowered or "%2f" in lowered or p.scheme != "https" or (p.hostname or "").lower() != "github.com"
        or p.port is not None or p.username is not None or p.password is not None or p.params or p.query or p.fragment
        or len(parts) != 7 or parts[1] != owner or parts[2] != name or parts[3:5] != ["releases", "download"]
        or parts[6] != "SHA256SUMS.txt" or not SAFE_REF_RE.fullmatch(parts[5]) or ".." in parts[5]
    ):
        raise ValueError("Invalid SHA256SUMS URL")
    return cleaned

def safe_extract(tar_path, dest_dir):
    dest_res = dest_dir.resolve()
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        if len(members) > MAX_TAR_MEMBERS:
            raise ValueError(f"Archive exceeds {MAX_TAR_MEMBERS} members")
        validated, pre_bytes = [], 0
        for m in members:
            if m.issym() or m.islnk() or not (m.isreg() or m.isdir()):
                raise ValueError(f"Disallowed archive entry type: {m.name}")
            if m.isreg():
                pre_bytes += m.size if m.size >= 0 else (_ for _ in ()).throw(ValueError(f"Unsafe archive entry size: {m.name}"))
                if pre_bytes > MAX_TAR_BYTES:
                    raise ValueError("tarball exceeds maximum extracted size")
            name = m.name
            if not name or "\x00" in name or "\\" in name or name.startswith("/") or DRIVE_RE.match(name):
                raise ValueError(f"Unsafe archive entry path: {name}")
            parts = [seg for seg in name.split("/") if seg]
            if not parts or any(seg in (".", "..") for seg in parts):
                raise ValueError(f"Unsafe archive path segment: {name}")
            rel = pathlib.Path(*parts)
            out_res = (dest_res / rel).resolve()
            if (out_res != dest_res and dest_res not in out_res.parents) or (out_res.parent.resolve() != dest_res and dest_res not in out_res.parent.resolve().parents):
                raise ValueError(f"Archive entry escapes destination: {name}")
            validated.append((m, rel))
        dest_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = 0
        for m, rel in validated:
            out = dest_dir / rel
            if out.is_symlink():
                raise ValueError(f"Refusing to write through symlink: {out}")
            if m.isdir():
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            extracted = tf.extractfile(m)
            if extracted is None:
                raise ValueError(f"Unreadable archive member: {m.name}")
            try:
                with extracted as fh, out.open("wb") as dst:
                    while chunk := fh.read(65536):
                        total_bytes += len(chunk)
                        if total_bytes > MAX_TAR_BYTES:
                            raise ValueError("tarball exceeds maximum extracted size")
                        dst.write(chunk)
            except Exception:
                out.unlink(missing_ok=True)
                raise
            os.chmod(out, 0o755 if (m.mode & 0o111) else 0o644)

def read_pkg_version(root, target_ref=""):
    for rel, kind in (("herdr/mods/team/mod.json", "json"), ("pyproject.toml", "toml")):
        p = root / rel
        if p.is_file():
            try:
                d = json.loads(p.read_text(encoding="utf-8")) if kind == "json" else tomllib.loads(p.read_text(encoding="utf-8"))
                v = str((d.get("version") if kind == "json" else (d.get("project") or {}).get("version")) or "").strip()
                if v:
                    return v
            except Exception:
                pass
    init_py = root / "src/herdr_team/__init__.py"
    if init_py.is_file():
        m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init_py.read_text(encoding="utf-8"), re.M)
        if m:
            return m.group(1).strip()
    return target_ref.lstrip("v") if re.fullmatch(r"v?\d+\.\d+\.\d+", target_ref) else ""

def backup_sqlite(src_db, stamp):
    if not src_db.is_file():
        return ""
    src_db.parent.mkdir(parents=True, exist_ok=True)
    dst = src_db.parent / f"{src_db.name}.bak-{stamp}"
    os.close(os.open(str(dst), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    sc = dc = None
    try:
        sc, dc = sqlite3.connect(str(src_db)), sqlite3.connect(str(dst))
        sc.backup(dc)
    except Exception:
        for c in (dc, sc):
            if c is not None:
                c.close()
        dst.unlink(missing_ok=True)
        raise
    dc.close()
    sc.close()
    try:
        if dst.stat().st_size <= 0:
            raise RuntimeError("SQLite backup is empty")
        _check_sqlite(dst)
    except Exception:
        dst.unlink(missing_ok=True)
        raise
    os.chmod(dst, 0o600)
    _fsync_path(dst, required=True)
    _fsync_path(src_db.parent, required=False)
    for stale in sorted((p for p in src_db.parent.iterdir() if p.is_file() and p.name.startswith(f"{src_db.name}.bak-")), key=lambda p: p.name, reverse=True)[5:]:
        stale.unlink(missing_ok=True)
    return str(dst)

def read_schema_version(db_file):
    if not db_file.is_file():
        return None
    conn = None
    try:
        conn = sqlite3.connect(str(db_file))
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        return int(row[0]) if row and row[0] is not None else None
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()

def restore_sqlite_backup(db_file, bak_path_str, stamp, expected_schema=None, copy_fn=None):
    bak_file = pathlib.Path(bak_path_str) if bak_path_str else None
    if bak_file is None or not bak_file.is_file():
        return False
    tmp = db_file.parent / f".{db_file.name}.restore-{stamp}"
    try:
        (copy_fn or shutil.copy2)(str(bak_file), str(tmp))
        if not tmp.is_file() or tmp.stat().st_size <= 0:
            raise RuntimeError("Restored SQLite temp file is empty")
        os.chmod(tmp, 0o600)
        _fsync_path(tmp, required=True)
        _check_sqlite(tmp, expected_schema=expected_schema)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    for suffix in ("-wal", "-shm"):
        pathlib.Path(f"{db_file}{suffix}").unlink(missing_ok=True)
    os.replace(str(tmp), str(db_file))
    os.chmod(db_file, 0o600)
    _fsync_path(db_file.parent, required=False)
    return True

def resolve_health_url(hub_url, exec_host, exec_port):
    if exec_port:
        if not str(exec_port).isdigit() or not (1 <= int(exec_port) <= 65535):
            raise ValueError(f"Invalid ExecStart port: {exec_port}")
        h = "127.0.0.1" if exec_host in ("", "0.0.0.0", "::", "localhost", "127.0.0.1") else exec_host
        cand = f"http://[{h}]:{exec_port}" if (":" in h and not h.startswith("[")) else f"http://{h}:{exec_port}"
    else:
        cand = hub_url
    if "${" in cand or "$" in cand or any(ch.isspace() for ch in cand):
        raise ValueError(f"Invalid healthz URL: {cand}")
    p = urlparse(cand)
    if p.scheme not in ("http", "https") or not p.hostname or p.username is not None or p.password is not None:
        raise ValueError(f"Invalid healthz URL: {cand}")
    return cand

def resolve_token(exec_token_file, home):
    cands = [_expand_home(exec_token_file, home)] if exec_token_file else [home / ".config/herdr-team/hub-token", home / ".local/state/herdr-team/hub-token"]
    for tf in cands:
        if tf.is_file():
            try:
                tok = tf.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if tok:
                return tf, tok
    return None, ""

def sha_matches(reported, expected):
    rep, exp = str(reported or "").strip().lower(), str(expected or "").strip().lower()
    if not rep or not exp or len(exp) < 7:
        return True
    n = min(len(rep), len(exp))
    return n >= 7 and rep[:n] == exp[:n]

def poll_healthz(hub_url, exec_host, exec_port, exec_token_file, home, timeout_sec=30.0, expected_git_sha="", is_rollback=False):
    url = resolve_health_url(hub_url, exec_host, exec_port)
    _tf, tok = resolve_token(exec_token_file, home)
    if not tok:
        return False, {"error": "missing_hub_token"}
    headers = {"Accept": "application/json", "Authorization": f"Bearer {tok}"}
    opener = urllib.request.build_opener(NoRedirectHandler())
    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    last_data = {}
    while True:
        try:
            with opener.open(urllib.request.Request(f"{url}/healthz", headers=headers), timeout=5) as r:
                if r.status == 200:
                    raw = r.read(65536).decode("utf-8", errors="replace")
                    data = json.loads(raw) if raw.strip() else {}
                    if isinstance(data, dict):
                        last_data = data
                        if data.get("status") in (None, "ok"):
                            if is_rollback or sha_matches(data.get("git_sha"), expected_git_sha):
                                return True, data
                            return False, {**data, "error": "healthz_sha_mismatch"}
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False, last_data
        time.sleep(min(0.5, max(0.05, deadline - time.monotonic())))

def verify_provenance(py_exe, target_live, run_sys):
    if not py_exe.is_file():
        return False, f"python missing: {py_exe}"
    code = "import importlib.metadata as m,pathlib,sys,herdr_team;exp=(pathlib.Path(sys.argv[1]).resolve()/'src'/'herdr_team').resolve();act=pathlib.Path(herdr_team.__file__).resolve().parent;sys.exit(0 if (act==exp and m.version('herdr-team')==herdr_team.__version__) else 1)"
    chk = run_sys([str(py_exe), "-c", code, str(target_live)], timeout=30)
    return chk.returncode == 0, ((chk.stderr or "") + (chk.stdout or "")).strip()
def snapshot_uv_venv(uv_tool_venv, local_bin_hub, stamp):
    if not uv_tool_venv.is_dir():
        return None, None
    uv_bak = uv_tool_venv.parent / f"{uv_tool_venv.name}.bak-{stamp}"
    shutil.copytree(uv_tool_venv, uv_bak, symlinks=True)
    bin_bak = None
    if local_bin_hub.is_file() and not local_bin_hub.is_symlink():
        bin_bak = local_bin_hub.parent / f"{local_bin_hub.name}.bak-{stamp}"
        shutil.copy2(str(local_bin_hub), str(bin_bak))
    return uv_bak, bin_bak
def restore_uv_venv(uv_tool_venv, uv_bak, local_bin_hub, bin_bak, stamp):
    if uv_bak is None or not uv_bak.is_dir():
        return False
    failed_uv, moved_failed = uv_tool_venv.parent / f"{uv_tool_venv.name}.failed-{stamp}", False
    try:
        if uv_tool_venv.exists():
            os.rename(uv_tool_venv, failed_uv)
            moved_failed = True
        os.rename(uv_bak, uv_tool_venv)
        if bin_bak is not None and bin_bak.is_file():
            os.replace(str(bin_bak), str(local_bin_hub))
    except OSError:
        if moved_failed and failed_uv.exists() and not uv_tool_venv.exists():
            with contextlib.suppress(OSError):
                os.rename(failed_uv, uv_tool_venv)
        return False
    if moved_failed:
        shutil.rmtree(failed_uv, ignore_errors=True)
    return True
def _cleanup_uv_bak(uv_bak, bin_bak):
    if uv_bak is not None and uv_bak.exists():
        shutil.rmtree(uv_bak, ignore_errors=True)
    if bin_bak is not None and bin_bak.exists():
        bin_bak.unlink(missing_ok=True)
def _unique_sibling(parent, base_name, suffix):
    cand, n = parent / f"{base_name}.{suffix}", 1
    while cand.exists():
        cand, n = parent / f"{base_name}.{suffix}-{n:03d}", n + 1
    return cand
def _stage_archive(cfg, live_dir, staged_new):
    repo, archive_url = str(cfg["repo"]), str(cfg["archive_url"])
    channel, target_ref, git_sha = str(cfg.get("channel") or "releases"), str(cfg["target_ref"]), str(cfg.get("git_sha") or "")
    if not archive_url.startswith(f"https://github.com/{repo}/archive/"):
        raise ValueError("invalid_archive_url")
    with tempfile.TemporaryDirectory(prefix="herdr-hub-up-", dir=str(live_dir.parent)) as td:
        tp, tar_path = pathlib.Path(td), pathlib.Path(td) / "release.tar.gz"
        raw_tar = safe_download(archive_url, MAX_ARCHIVE_BYTES, timeout=60)
        tar_path.write_bytes(raw_tar)
        sums_url = str(cfg.get("sha256sums_url") or "").strip()
        if sums_url:
            sums_text = safe_download(validate_sums_url(sums_url, repo), MAX_SUMS_BYTES, timeout=30).decode("utf-8", errors="replace")
            arc_name = pathlib.PurePosixPath(urlparse(archive_url).path).name
            exp_hex = next((ln.strip().split()[0].lower() for ln in sums_text.splitlines() if len(ln.strip().split()) >= 2 and pathlib.PurePosixPath(ln.strip().split()[-1].lstrip("*")).name == arc_name), "")
            if not SHA256_RE.fullmatch(exp_hex):
                raise RuntimeError("sha256_entry_missing")
            if not hmac.compare_digest(hashlib.sha256(raw_tar).hexdigest().lower(), exp_hex):
                raise RuntimeError("sha256_mismatch")
        safe_extract(tar_path, tp / "ext")
        kids = [p for p in (tp / "ext").iterdir() if p.is_dir()]
        root = kids[0] if len(kids) == 1 and (kids[0] / "pyproject.toml").is_file() else (tp / "ext")
        meta = {"version": read_pkg_version(root, target_ref), "git_sha": git_sha, "channel": channel, "tag": target_ref if channel == "releases" else "", "source": "tarball", "installed_at": datetime.now(timezone.utc).isoformat()}
        (root / "install-meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        shutil.move(str(root), str(staged_new))

def _prepare_stage(cfg, mode, live_dir, venv_dir, uv_py, u_home, proc_env, run_sys, stamp, steps):
    provided = str(cfg.get("staged_dir") or "").strip()
    owns_staged = not provided
    staged_new = _expand_home(provided, u_home) if provided else _unique_sibling(live_dir.parent, live_dir.name, f"new-{stamp}")
    if owns_staged:
        try:
            _stage_archive(cfg, live_dir, staged_new)
        except Exception as exc:
            shutil.rmtree(staged_new, ignore_errors=True)
            code = str(exc) if str(exc) in ("invalid_archive_url", "sha256_entry_missing", "sha256_mismatch") else "stage_failed"
            return None, owns_staged, {"ok": False, "error": code, "detail": str(exc), "rolled_back": False, "steps": steps}
    elif not staged_new.is_dir():
        return None, owns_staged, {"ok": False, "error": "stage_missing", "detail": f"missing staged_dir: {staged_new}", "rolled_back": False, "steps": steps}
    if cfg.get("require_app_marker") and (not (staged_new / "src/herdr_team/hub/app.py").is_file() or not (staged_new / "LICENSE").is_file()):
        return None, owns_staged, {"ok": False, "error": "stage_incomplete", "detail": "missing app.py or LICENSE in staged tree", "rolled_back": False, "steps": steps}
    if mode == "systemd_src" and (live_dir / ".venv").is_dir() and not (staged_new / ".venv").exists():
        try:
            shutil.copytree(live_dir / ".venv", staged_new / ".venv", symlinks=True)
        except Exception as exc:
            if owns_staged:
                shutil.rmtree(staged_new, ignore_errors=True)
            return None, owns_staged, {"ok": False, "error": "venv_copy_failed", "detail": str(exc), "rolled_back": False, "steps": steps}
    py_override = str(cfg.get("venv_python") or "").strip()
    py_cands = ([_expand_home(py_override, u_home)] if py_override else []) + [staged_new / ".venv/bin/python", venv_dir / "bin/python", uv_py, pathlib.Path(sys.executable)]
    py_bin = next((c for c in py_cands if c.is_file()), pathlib.Path(sys.executable))
    imp = run_sys([str(py_bin), "-c", "import herdr_team.hub_server, herdr_team.cli"], timeout=30, extra_env={**proc_env, "PYTHONPATH": str(staged_new / "src")})
    steps.append({"name": "cold_import", "ok": imp.returncode == 0})
    if imp.returncode != 0:
        if owns_staged:
            shutil.rmtree(staged_new, ignore_errors=True)
        return None, owns_staged, {"ok": False, "error": "cold_import_failed", "detail": ((imp.stderr or "") + (imp.stdout or "")).strip(), "rolled_back": False, "steps": steps}
    return staged_new, owns_staged, None

def _recover_and_fail(st, err_code, detail="", include_journal=True):
    run_sys, mode, unit, live_dir, prev_dir = st["run_sys"], st["mode"], st["unit"], st["live_dir"], st["prev_dir"]
    db_path, bak, schema_before, stamp = st["db_path"], st["bak"], st["schema_before"], st["stamp"]
    if mode in ("systemd_uv", "systemd_src"):
        with contextlib.suppress(Exception):
            run_sys(["systemctl", "--user", "stop", "--", unit], timeout=30)
    failed_ok = True
    if st["new_installed"] and live_dir.exists():
        try:
            os.rename(live_dir, _unique_sibling(live_dir.parent, live_dir.name, f"failed-{stamp}"))
        except OSError:
            failed_ok = False
    restored_src = False
    if st["moved_live"] and prev_dir.exists() and not live_dir.exists():
        try:
            os.rename(prev_dir, live_dir)
            restored_src = True
        except OSError:
            restored_src = False
    prior_code_intact = not st["new_installed"] and not st["moved_live"] and (live_dir.exists() or (mode == "systemd_uv" and not st["uv_modified"] and st["uv_tool_venv"].is_dir()))
    restored_uv_backup = False
    if st["uv_modified"] and st["uv_bak"] is not None:
        restored_uv_backup = restore_uv_venv(st["uv_tool_venv"], st["uv_bak"], st["local_bin_hub"], st["bin_bak"], stamp)
    elif st["uv_bak"] is not None:
        _cleanup_uv_bak(st["uv_bak"], st["bin_bak"])
    code_restored_ok = bool(failed_ok and (restored_src or restored_uv_backup or prior_code_intact))
    schema_after = read_schema_version(db_path)
    db_needed_restore = schema_before is not None and (schema_after is None or schema_after != schema_before)
    db_restored = False
    if db_needed_restore and bak:
        try:
            db_restored = restore_sqlite_backup(db_path, bak, stamp, expected_schema=schema_before, copy_fn=st["copy_fn"])
        except Exception:
            db_restored = False
    db_gate_ok = (not db_needed_restore) or db_restored
    uv_rb_ok = True
    if mode == "systemd_uv" and restored_src and st["uv_modified"]:
        if not restored_uv_backup:
            try:
                uv_rb_ok = st["run_uv_editable"](live_dir, offline_first=True).returncode == 0
            except Exception:
                uv_rb_ok = False
    elif mode == "systemd_uv" and st["uv_modified"] and not restored_uv_backup:
        uv_rb_ok = False
    rb_restart_ok, rb_healthz_ok, rb_prov_ok = False, False, True
    if st["service_was_active"] and db_gate_ok and code_restored_ok and uv_rb_ok:
        with contextlib.suppress(Exception):
            rb_restart_ok = run_sys(["systemctl", "--user", "restart", "--", unit], timeout=30).returncode == 0
        rb_healthz_ok = st["check_health"](is_rollback=True)[0] if rb_restart_ok else False
        if mode == "systemd_uv" and restored_src and not restored_uv_backup:
            try:
                rb_prov_ok, _ = verify_provenance(st["uv_py"], live_dir, run_sys)
            except Exception:
                rb_prov_ok = False
    rollback_ok = bool(db_gate_ok and code_restored_ok and uv_rb_ok and (not st["service_was_active"] or (rb_restart_ok and rb_healthz_ok and rb_prov_ok)))
    st["steps"].append({"name": "rollback", "ok": rollback_ok, "restored": str(prev_dir) if restored_src else ""})
    payload = {
        "ok": False, "error": err_code, "detail": detail, "rolled_back": rollback_ok,
        "fresh_install_failed": (not code_restored_ok and not st["moved_live"] and not restored_uv_backup),
        "rollback": {"ok": rollback_ok, "restored": str(prev_dir) if restored_src else "", "uv_backup_restored": restored_uv_backup, "db_needed_restore": db_needed_restore, "db_restored": db_restored, "uv_ok": uv_rb_ok, "restarted": rb_restart_ok, "healthz_ok": rb_healthz_ok, "provenance_ok": rb_prov_ok},
        "backed_up_db": bak, "backup_db": bak, "steps": st["steps"],
    }
    if include_journal:
        payload["journal"] = ""
        with contextlib.suppress(Exception):
            j = run_sys(["journalctl", "--user", "-u", unit, "-n", "30", "--no-pager"], timeout=15)
            payload["journal"] = ((j.stdout or "") + (j.stderr or "")).strip()
    return payload

def _execute_post_stop(st, staged_new, owns_staged, max_prev):
    run_sys, mode, unit, live_dir, prev_dir, steps = st["run_sys"], st["mode"], st["unit"], st["live_dir"], st["prev_dir"], st["steps"]
    try:
        st["bak"] = backup_sqlite(st["db_path"], st["stamp"])
        st["schema_before"] = read_schema_version(st["db_path"])
        steps.append({"name": "backup_db", "ok": True, "path": st["bak"]})
        if live_dir.exists():
            os.rename(live_dir, prev_dir)
            st["moved_live"] = True
        os.rename(staged_new, live_dir)
        st["new_installed"] = True
        steps.append({"name": "atomic_swap", "ok": True, "prev_dir": str(prev_dir) if st["moved_live"] else ""})
        if mode == "systemd_uv":
            st["uv_modified"] = True
            uv_p = st["run_uv_editable"](live_dir, offline_first=False)
            steps.append({"name": "install_uv_tool", "ok": uv_p.returncode == 0})
            if uv_p.returncode != 0:
                return _recover_and_fail(st, "uv_install_failed", (uv_p.stderr or "").strip())
            prov_ok, prov_detail = verify_provenance(st["uv_py"], live_dir, run_sys)
            if not prov_ok:
                return _recover_and_fail(st, "provenance_failed", prov_detail)
        rst = run_sys(["systemctl", "--user", "restart", "--", unit], timeout=30)
        steps.append({"name": "restart_unit", "ok": rst.returncode == 0})
        if rst.returncode != 0:
            return _recover_and_fail(st, "restart_failed", (rst.stderr or "").strip(), include_journal=True)
        hz_ok, hz_data = st["check_health"](is_rollback=False)
        steps.append({"name": "healthz", "ok": hz_ok})
        if not hz_ok:
            return _recover_and_fail(st, "healthz_sha_mismatch" if hz_data.get("error") == "healthz_sha_mismatch" else "healthz_failed", str(hz_data.get("error") or ""), include_journal=True)
        if mode == "systemd_uv":
            prov_ok, prov_detail = verify_provenance(st["uv_py"], live_dir, run_sys)
            if not prov_ok:
                return _recover_and_fail(st, "provenance_failed", prov_detail, include_journal=True)
    except BaseException as exc:
        if not st["new_installed"] and owns_staged:
            shutil.rmtree(staged_new, ignore_errors=True)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            _recover_and_fail(st, "interrupted", str(exc))
            raise
        return _recover_and_fail(st, "swap_exception", f"{type(exc).__name__}: {exc}")
    _cleanup_uv_bak(st["uv_bak"], st["bin_bak"])
    for prefix in (f"{live_dir.name}.prev", f"{live_dir.name}.failed"):
        for stale in sorted((p for p in live_dir.parent.iterdir() if p.is_dir() and p.name.startswith(prefix)), key=lambda p: p.name, reverse=True)[max(1, int(max_prev or 3)):]:
            shutil.rmtree(stale, ignore_errors=True)
    return {"ok": True, "layout": mode, "mode": mode, "rolled_back": False, "backed_up_db": st["bak"], "backup_db": st["bak"], "prev_dir": str(prev_dir) if st["moved_live"] else "", "live_dir": str(live_dir), "cold_import_ok": True, "restarted": True, "healthz_ok": True, "healthz": hz_data, "steps": steps}

def run_swap_transaction(cfg, *, run_cmd=None, health_check=None, copy_fn=None, home=None, env=None, lock_held=False):
    mode, unit = str(cfg.get("mode") or "systemd_src"), str(cfg.get("unit") or "herdr-team-hub.service")
    if not UNIT_RE.fullmatch(unit):
        return {"ok": False, "error": "invalid_unit_name", "rolled_back": False, "steps": []}
    if mode not in ("systemd_uv", "systemd_src"):
        return {"ok": False, "error": "unsupported_hub_layout", "rolled_back": False, "steps": []}
    u_home = pathlib.Path(home) if home is not None else pathlib.Path.home()
    proc_env = dict(os.environ if env is None else env)
    if run_cmd is None:
        proc_env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        proc_env["PATH"] = f"{u_home / '.local/bin'}:{u_home / '.cargo/bin'}:{proc_env.get('PATH', '')}"
    runner = run_cmd or subprocess.run
    run_sys = lambda args, timeout=30, extra_env=None: runner(args, env=extra_env or proc_env, capture_output=True, text=True, check=False, timeout=timeout)  # noqa: E731
    def run_uv_editable(target_live, *, offline_first=False):
        if offline_first:
            p = run_sys(["uv", "tool", "install", "--editable", "--force", "--reinstall-package", "herdr-team", "--offline", str(target_live)], timeout=120)
            if p.returncode == 0:
                return p
        return run_sys(["uv", "tool", "install", "--editable", "--force", "--reinstall-package", "herdr-team", str(target_live)], timeout=120)
    hub_url = str(cfg.get("hub_url") or "http://127.0.0.1:8421").strip().rstrip("/")
    exec_host, exec_port, exec_tok = str(cfg.get("exec_host") or "").strip(), str(cfg.get("exec_port") or "").strip(), str(cfg.get("token_file") or "").strip()
    expected_sha, hz_timeout = str(cfg.get("git_sha") or "").strip(), max(0.1, min(300.0, float(cfg.get("healthz_timeout_sec") or 30.0)))
    db_path = _expand_home(cfg.get("db_path") or (u_home / ".local/state/herdr-team/hub.db"), u_home)
    live_dir = _expand_home(cfg.get("src_dir") or (u_home / ".local/share/herdr-team-src"), u_home)
    venv_dir = _expand_home(cfg.get("venv_dir") or (live_dir / ".venv"), u_home)
    uv_tool_venv = u_home / ".local/share/uv/tools/herdr-team"
    uv_py, local_bin_hub = uv_tool_venv / "bin/python", u_home / ".local/bin/team-hub"
    def check_health(*, is_rollback=False):
        if health_check is not None:
            try:
                return bool(health_check(is_rollback=is_rollback) if getattr(health_check, "_supports_is_rollback", False) else health_check()), {}
            except Exception:
                return False, {}
        return poll_healthz(hub_url, exec_host, exec_port, exec_tok, u_home, timeout_sec=hz_timeout, expected_git_sha=expected_sha, is_rollback=is_rollback)
    if health_check is None:
        try:
            resolve_health_url(hub_url, exec_host, exec_port)
        except ValueError as exc:
            return {"ok": False, "error": "invalid_health_url", "detail": str(exc), "rolled_back": False, "steps": []}
    lock_cm = contextlib.nullcontext() if lock_held else deploy_lock(u_home / ".local/state/herdr-team/deploy.lock", lock_fd=cfg.get("lock_fd"))
    try:
        with lock_cm:
            stamp = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')}-{os.getpid()}"
            live_dir.parent.mkdir(parents=True, exist_ok=True)
            steps = []
            staged_new, owns_staged, stage_err = _prepare_stage(cfg, mode, live_dir, venv_dir, uv_py, u_home, proc_env, run_sys, stamp, steps)
            if stage_err is not None:
                return stage_err
            if health_check is None and not resolve_token(exec_tok, u_home)[1]:
                if owns_staged:
                    shutil.rmtree(staged_new, ignore_errors=True)
                return {"ok": False, "error": "missing_hub_token", "detail": "hub token file missing or empty", "rolled_back": False, "steps": steps}
            uv_bak = bin_bak = None
            if mode == "systemd_uv" and uv_tool_venv.is_dir() and not (live_dir.exists() and verify_provenance(uv_py, live_dir, run_sys)[0]):
                try:
                    uv_bak, bin_bak = snapshot_uv_venv(uv_tool_venv, local_bin_hub, stamp)
                except Exception as exc:
                    if owns_staged:
                        shutil.rmtree(staged_new, ignore_errors=True)
                    return {"ok": False, "error": "uv_backup_failed", "detail": str(exc), "rolled_back": False, "steps": steps}
            service_was_active = False
            if mode in ("systemd_uv", "systemd_src"):
                service_was_active = run_sys(["systemctl", "--user", "is-active", "--quiet", "--", unit], timeout=15).returncode == 0
                stp = run_sys(["systemctl", "--user", "stop", "--", unit], timeout=30)
                if stp.returncode != 0:
                    _cleanup_uv_bak(uv_bak, bin_bak)
                    if owns_staged:
                        shutil.rmtree(staged_new, ignore_errors=True)
                    return {"ok": False, "error": "stop_failed", "detail": (stp.stderr or "").strip(), "rolled_back": False, "steps": steps}
            st = {
                "run_sys": run_sys, "run_uv_editable": run_uv_editable, "check_health": check_health, "copy_fn": copy_fn,
                "mode": mode, "unit": unit, "live_dir": live_dir, "prev_dir": _unique_sibling(live_dir.parent, live_dir.name, f"prev-{stamp}"),
                "db_path": db_path, "bak": "", "schema_before": None, "stamp": stamp, "service_was_active": service_was_active,
                "moved_live": False, "new_installed": False, "uv_modified": False, "uv_bak": uv_bak, "bin_bak": bin_bak,
                "uv_tool_venv": uv_tool_venv, "uv_py": uv_py, "local_bin_hub": local_bin_hub, "steps": steps,
            }
            return _execute_post_stop(st, staged_new, owns_staged, cfg.get("max_prev") or 3)
    except BlockingIOError as exc:
        return {"ok": False, "error": "deploy_in_progress", "detail": str(exc) or "another hub deploy is already in progress", "rolled_back": False, "steps": []}

if __name__ == "__main__":
    _res = run_swap_transaction(json.loads(sys.stdin.read()))
    print(json.dumps(_res))
    sys.exit(0 if _res.get("ok") else (8 if _res.get("error") == "deploy_in_progress" else 1))
""".strip()


def _load_script(src: str, name: str) -> dict[str, Any]:
    ns: dict[str, Any] = {"__name__": name}
    exec(compile(src, f"<{name}>", "exec"), ns)  # noqa: S102 - load embedded pure-stdlib script once
    return ns


@functools.cache
def load_detect_namespace() -> dict[str, Any]:
    """Compile and return the shared pure-stdlib systemd probe namespace."""
    return _load_script(REMOTE_DETECT_SCRIPT, "REMOTE_DETECT_SCRIPT")


@functools.cache
def load_swap_namespace() -> dict[str, Any]:
    """Compile and return the shared pure-stdlib hub-swap transaction namespace."""
    return _load_script(REMOTE_SWAP_SCRIPT, "REMOTE_SWAP_SCRIPT")


__all__ = ["REMOTE_DETECT_SCRIPT", "REMOTE_SWAP_SCRIPT", "load_detect_namespace", "load_swap_namespace"]
