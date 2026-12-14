"""Embedded remote Linux systemd hub probe and atomic-swap scripts."""

from __future__ import annotations

# Remote Linux systemd unit probe executed via hc_exec_python_script.
REMOTE_DETECT_SCRIPT = r"""
import json, os, pathlib, platform, re, shlex, subprocess, sys

UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]{0,127}\.service$")
unit = sys.argv[1] if len(sys.argv) > 1 else "herdr-team-hub.service"
os_name = platform.system()

def emit(obj):
    print(json.dumps(obj))
    sys.exit(0)

if not UNIT_RE.fullmatch(unit):
    emit({"os": os_name, "layout": "unsupported", "reason": f"Invalid systemd unit name: {unit}"})
if os_name != "Linux":
    emit({"os": os_name, "layout": "unsupported", "reason": f"Non-Linux hub OS: {os_name}"})

home = pathlib.Path.home()
env = dict(os.environ)
env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
extra_bin = f"{home / '.local/bin'}:{home / '.cargo/bin'}"
env["PATH"] = f"{extra_bin}:{env.get('PATH', '')}"

cmd = [
    "systemctl", "--user", "show",
    "-p", "LoadState", "-p", "WorkingDirectory", "-p", "ExecStart", "-p", "EnvironmentFile",
    "--", unit,
]
proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=15)
if proc.returncode != 0:
    emit({"os": os_name, "layout": "unsupported", "reason": "systemctl --user unavailable"})

props = {}
for line in proc.stdout.splitlines():
    if "=" in line:
        k, v = line.split("=", 1)
        props[k.strip()] = v.strip()
if props.get("LoadState") != "loaded":
    emit({"os": os_name, "layout": "unsupported", "reason": f"Unit {unit} is not loaded"})

exec_raw = props.get("ExecStart", "")
m_argv = re.search(r"argv\[\]=([^;]+)", exec_raw)
argv_str = m_argv.group(1).strip() if m_argv else exec_raw
try:
    argv_tokens = shlex.split(argv_str)
except ValueError:
    argv_tokens = argv_str.split()
exe_path = argv_tokens[0] if argv_tokens else ""

exec_host, exec_port, token_file = "", "", ""
for idx, tok in enumerate(argv_tokens):
    if tok == "--host" and idx + 1 < len(argv_tokens):
        exec_host = argv_tokens[idx + 1]
    elif tok.startswith("--host="):
        exec_host = tok.split("=", 1)[1]
    elif tok == "--port" and idx + 1 < len(argv_tokens):
        exec_port = argv_tokens[idx + 1]
    elif tok.startswith("--port="):
        exec_port = tok.split("=", 1)[1]
    elif tok == "--token-file" and idx + 1 < len(argv_tokens):
        token_file = argv_tokens[idx + 1]
    elif tok.startswith("--token-file="):
        token_file = tok.split("=", 1)[1]

is_uv_exec = ("uv/tools/herdr-team" in exe_path) or exe_path.endswith("/.local/bin/team-hub")
work_dir = pathlib.Path(props["WorkingDirectory"]) if props.get("WorkingDirectory") else None
default_src = home / ".local/share/herdr-team-src"
uv_tool_venv = home / ".local/share/uv/tools/herdr-team"

src_dir, venv_dir, layout = "", "", "systemd_uv"
if is_uv_exec:
    layout = "systemd_uv"
    src_dir = str(default_src)
    if uv_tool_venv.is_dir():
        venv_dir = str(uv_tool_venv)
else:
    cands = []
    if exe_path and "/.venv/bin/" in exe_path:
        cands.append(pathlib.Path(exe_path).parent.parent.parent)
    if work_dir:
        cands.append(work_dir)
    cands.append(default_src)
    for cand in cands:
        if cand and (cand / "pyproject.toml").is_file():
            src_dir = str(cand)
            venv_dir = str(cand / ".venv") if (cand / ".venv").is_dir() else ""
            layout = "systemd_src"
            break
    if layout == "systemd_uv" and uv_tool_venv.is_dir():
        venv_dir = str(uv_tool_venv)

emit({
    "os": os_name,
    "layout": layout,
    "unit": unit,
    "src_dir": src_dir,
    "venv_dir": venv_dir,
    "db_path": str(home / ".local/state/herdr-team/hub.db"),
    "exec_host": exec_host,
    "exec_port": exec_port,
    "token_file": token_file,
})
""".strip()

# Remote Linux systemd staged swap, backup, health check, and rollback script.
REMOTE_SWAP_SCRIPT = r"""
import hashlib, hmac, json, os, pathlib, re, shutil, sqlite3, subprocess, sys, tarfile, tempfile, time, tomllib, urllib.request
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]{0,127}\.service$")
SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DRIVE_RE = re.compile(r"^[A-Za-z]:")
ALLOWED_ARCHIVE_HOSTS = frozenset({
    "github.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_SUMS_BYTES = 1 * 1024 * 1024
MAX_TAR_MEMBERS = 10_000
MAX_TAR_BYTES = 250 * 1024 * 1024
MAX_REDIRECTS = 5

cfg = json.loads(sys.stdin.read())
mode = str(cfg.get("mode") or "systemd_src")
unit = str(cfg.get("unit") or "herdr-team-hub.service")
repo = str(cfg["repo"])
archive_url = str(cfg["archive_url"])
channel = str(cfg.get("channel") or "releases")
target_ref = str(cfg["target_ref"])
git_sha = str(cfg.get("git_sha") or "")
hub_url = str(cfg.get("hub_url") or "http://127.0.0.1:8421").strip().rstrip("/")
exec_host = str(cfg.get("exec_host") or "").strip()
exec_port = str(cfg.get("exec_port") or "").strip()
exec_token_file = str(cfg.get("token_file") or "").strip()
home = pathlib.Path.home()
db_path = pathlib.Path(cfg.get("db_path") or (home / ".local/state/herdr-team/hub.db"))
live_dir = pathlib.Path(cfg.get("src_dir") or (home / ".local/share/herdr-team-src"))
venv_dir = pathlib.Path(cfg.get("venv_dir") or (live_dir / ".venv"))

env = dict(os.environ)
env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
extra_bin = f"{home / '.local/bin'}:{home / '.cargo/bin'}"
env["PATH"] = f"{extra_bin}:{env.get('PATH', '')}"

def fail(payload):
    print(json.dumps({"ok": False, **payload}))
    sys.exit(1)

if not UNIT_RE.fullmatch(unit):
    fail({"error": "invalid_unit_name"})
if not archive_url.startswith(f"https://github.com/{repo}/archive/"):
    fail({"error": "invalid_archive_url"})

def validate_https_archive_url(url):
    p = urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme != "https" or host not in ALLOWED_ARCHIVE_HOSTS or p.username is not None or p.password is not None:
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
    req = urllib.request.Request(url, headers={"User-Agent": "herdr-flock-upgrader"})
    chunks, total = [], 0
    with opener.open(req, timeout=timeout) as resp:
        while chunk := resp.read(65536):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Download exceeded {max_bytes} bytes")
            chunks.append(chunk)
    return b"".join(chunks)

def validate_sums_url(url):
    cleaned = url.strip()
    lowered = cleaned.lower()
    if "\\" in cleaned or "%2e" in lowered or "%2f" in lowered:
        raise ValueError("Invalid SHA256SUMS URL")
    p = urlparse(cleaned)
    owner, name = repo.split("/", 1)
    parts = p.path.split("/")
    if (
        p.scheme != "https"
        or (p.hostname or "").lower() != "github.com"
        or p.port is not None
        or p.username is not None
        or p.password is not None
        or p.params or p.query or p.fragment
        or len(parts) != 7
        or parts[1] != owner or parts[2] != name
        or parts[3] != "releases" or parts[4] != "download"
        or parts[6] != "SHA256SUMS.txt"
        or not SAFE_REF_RE.fullmatch(parts[5]) or ".." in parts[5]
    ):
        raise ValueError("Invalid SHA256SUMS URL")
    return cleaned

def safe_extract(tar_path, dest_dir):
    dest_res = dest_dir.resolve()
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        if len(members) > MAX_TAR_MEMBERS:
            raise ValueError(f"Archive exceeds {MAX_TAR_MEMBERS} members")
        validated = []
        pre_bytes = 0
        for m in members:
            if m.issym() or m.islnk() or not (m.isreg() or m.isdir()):
                raise ValueError(f"Disallowed archive entry type: {m.name}")
            if m.isreg():
                if m.size < 0:
                    raise ValueError(f"Unsafe archive entry size: {m.name}")
                pre_bytes += m.size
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
            if out_res != dest_res and dest_res not in out_res.parents:
                raise ValueError(f"Archive entry escapes destination: {name}")
            parent_res = out_res.parent.resolve()
            if parent_res != dest_res and dest_res not in parent_res.parents:
                raise ValueError(f"Archive parent escapes destination: {name}")
            validated.append((m, rel))
        dest_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = 0
        for m, rel in validated:
            out = dest_dir / rel
            if out.is_symlink():
                raise ValueError(f"Refusing to write through symlink: {out}")
            if m.isdir():
                out.mkdir(parents=True, exist_ok=True)
            else:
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

def read_pkg_version(root):
    mj = root / "herdr/mods/team/mod.json"
    if mj.is_file():
        try:
            d = json.loads(mj.read_text(encoding="utf-8"))
            if isinstance(d, dict) and str(d.get("version") or "").strip():
                return str(d["version"]).strip()
        except Exception:
            pass
    pp = root / "pyproject.toml"
    if pp.is_file():
        try:
            d = tomllib.loads(pp.read_text(encoding="utf-8"))
            v = str((d.get("project") or {}).get("version") or "").strip()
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
    dst = src_db.parent / f"{src_db.name}.bak-{stamp}"
    fd = os.open(str(dst), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    sc = dc = None
    try:
        sc = sqlite3.connect(str(src_db))
        dc = sqlite3.connect(str(dst))
        sc.backup(dc)
    except Exception:
        if dc is not None:
            dc.close()
        if sc is not None:
            sc.close()
        dst.unlink(missing_ok=True)
        raise
    else:
        dc.close()
        sc.close()
    os.chmod(dst, 0o600)
    baks = sorted((p for p in src_db.parent.iterdir() if p.is_file() and p.name.startswith(f"{src_db.name}.bak-")), key=lambda p: p.name, reverse=True)
    for stale in baks[5:]:
        stale.unlink(missing_ok=True)
    return str(dst)

def resolve_health_url():
    if exec_port.isdigit():
        h = "127.0.0.1" if exec_host in ("", "0.0.0.0", "::", "localhost", "127.0.0.1") else exec_host
        cand = f"http://{h}:{exec_port}"
    else:
        cand = hub_url
    p = urlparse(cand)
    if p.scheme not in ("http", "https") or not p.hostname or p.username is not None or p.password is not None or any(ch.isspace() for ch in cand):
        raise ValueError(f"Invalid healthz URL: {cand}")
    return cand

def poll_healthz(timeout_sec=30.0):
    url = resolve_health_url()
    tok_cands = [pathlib.Path(exec_token_file).expanduser()] if exec_token_file else []
    tok_cands.extend([home / ".local/state/herdr-team/hub-token", home / ".config/herdr-team/hub-token"])
    headers = {"Accept": "application/json"}
    for tf in tok_cands:
        if tf.is_file():
            tok = tf.read_text(encoding="utf-8").strip()
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
                break
    opener = urllib.request.build_opener(NoRedirectHandler())
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with opener.open(urllib.request.Request(f"{url}/healthz", headers=headers), timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1.0)
    return False

def run_sys(args, timeout=30, extra_env=None):
    return subprocess.run(args, env=extra_env or env, capture_output=True, text=True, check=False, timeout=timeout)

stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
live_dir.parent.mkdir(parents=True, exist_ok=True)
staged_new = live_dir.parent / f"{live_dir.name}.new-{stamp}"
prev_dir = live_dir.parent / f"{live_dir.name}.prev-{stamp}"

try:
    with tempfile.TemporaryDirectory(prefix="herdr-hub-up-", dir=str(live_dir.parent)) as td:
        tp = pathlib.Path(td)
        tar_path = tp / "release.tar.gz"
        raw_tar = safe_download(archive_url, MAX_ARCHIVE_BYTES, timeout=60)
        tar_path.write_bytes(raw_tar)
        sums_url = str(cfg.get("sha256sums_url") or "").strip()
        if sums_url:
            valid_sums = validate_sums_url(sums_url)
            sums_text = safe_download(valid_sums, MAX_SUMS_BYTES, timeout=30).decode("utf-8", errors="replace")
            arc_name = pathlib.PurePosixPath(urlparse(archive_url).path).name
            exp_hex = ""
            for ln in sums_text.splitlines():
                parts = ln.strip().split()
                if len(parts) >= 2 and pathlib.PurePosixPath(parts[-1].lstrip("*")).name == arc_name:
                    exp_hex = parts[0].lower()
                    break
            if not SHA256_RE.fullmatch(exp_hex):
                fail({"error": "sha256_entry_missing", "detail": f"No valid SHA-256 entry for {arc_name}"})
            if not hmac.compare_digest(hashlib.sha256(raw_tar).hexdigest().lower(), exp_hex):
                fail({"error": "sha256_mismatch"})
        ext_dir = tp / "ext"
        safe_extract(tar_path, ext_dir)
        kids = [p for p in ext_dir.iterdir() if p.is_dir()]
        root = kids[0] if len(kids) == 1 and (kids[0] / "pyproject.toml").is_file() else ext_dir
        meta = {
            "version": read_pkg_version(root),
            "git_sha": git_sha,
            "channel": channel,
            "tag": target_ref if channel == "releases" else "",
            "source": "tarball",
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        (root / "install-meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        shutil.move(str(root), str(staged_new))
except Exception as exc:
    shutil.rmtree(staged_new, ignore_errors=True)
    fail({"error": "stage_failed", "detail": str(exc), "rolled_back": False})

if mode == "systemd_src" and (live_dir / ".venv").is_dir() and not (staged_new / ".venv").exists():
    try:
        shutil.copytree(live_dir / ".venv", staged_new / ".venv", symlinks=True)
    except Exception as exc:
        shutil.rmtree(staged_new, ignore_errors=True)
        fail({"error": "venv_copy_failed", "detail": str(exc), "rolled_back": False})

py_cands = [
    staged_new / ".venv/bin/python",
    venv_dir / "bin/python",
    home / ".local/share/uv/tools/herdr-team/bin/python",
    pathlib.Path(sys.executable),
]
py_bin = next((c for c in py_cands if c.is_file()), pathlib.Path(sys.executable))
imp = run_sys([str(py_bin), "-c", "import herdr_team.hub_server, herdr_team.cli"], timeout=30, extra_env={**env, "PYTHONPATH": str(staged_new / "src")})
if imp.returncode != 0:
    shutil.rmtree(staged_new, ignore_errors=True)
    fail({"error": "cold_import_failed", "detail": imp.stderr.strip(), "rolled_back": False})

bak = backup_sqlite(db_path, stamp)
moved_live = False
try:
    if live_dir.exists():
        os.rename(live_dir, prev_dir)
        moved_live = True
    os.rename(staged_new, live_dir)
except OSError as exc:
    if moved_live and prev_dir.exists() and not live_dir.exists():
        os.rename(prev_dir, live_dir)
    shutil.rmtree(staged_new, ignore_errors=True)
    fail({"error": "swap_failed", "detail": str(exc), "rolled_back": moved_live, "backed_up_db": bak})

if mode == "systemd_uv":
    uv_p = run_sys(["uv", "tool", "install", "--force", str(live_dir)], timeout=120)
    if uv_p.returncode != 0:
        os.rename(live_dir, live_dir.parent / f"{live_dir.name}.failed-{stamp}")
        if moved_live and prev_dir.exists():
            os.rename(prev_dir, live_dir)
            run_sys(["uv", "tool", "install", "--force", str(live_dir)], timeout=120)
        fail({"error": "uv_install_failed", "detail": uv_p.stderr.strip(), "rolled_back": True, "backed_up_db": bak})

rst = run_sys(["systemctl", "--user", "restart", "--", unit], timeout=30)
if rst.returncode != 0 or not poll_healthz(30.0):
    os.rename(live_dir, live_dir.parent / f"{live_dir.name}.failed-{stamp}")
    if moved_live and prev_dir.exists():
        os.rename(prev_dir, live_dir)
        if mode == "systemd_uv":
            run_sys(["uv", "tool", "install", "--force", str(live_dir)], timeout=120)
    rb = run_sys(["systemctl", "--user", "restart", "--", unit], timeout=30)
    j = run_sys(["journalctl", "--user", "-u", unit, "-n", "30", "--no-pager"], timeout=15)
    fail({
        "error": "healthz_failed" if rst.returncode == 0 else "restart_failed",
        "rolled_back": True,
        "rollback": {"ok": rb.returncode == 0, "restored": str(prev_dir)},
        "backed_up_db": bak,
        "journal": j.stdout.strip(),
    })

prevs = sorted((p for p in live_dir.parent.iterdir() if p.is_dir() and p.name.startswith(f"{live_dir.name}.prev")), key=lambda p: p.name, reverse=True)
for stale in prevs[3:]:
    shutil.rmtree(stale, ignore_errors=True)
print(json.dumps({
    "ok": True,
    "layout": mode,
    "backed_up_db": bak,
    "cold_import_ok": True,
    "restarted": True,
    "healthz_ok": True,
}))
""".strip()

__all__ = ["REMOTE_DETECT_SCRIPT", "REMOTE_SWAP_SCRIPT"]
