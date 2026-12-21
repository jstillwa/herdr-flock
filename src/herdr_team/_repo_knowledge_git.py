"""Git and filesystem I/O helpers for repo-knowledge promotion (local and remote)."""

from __future__ import annotations

import errno
import inspect
import json
import os
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from herdr_team._worktree_probe import (
    GIT_STATUS_PORCELAIN_ALL,
    WorktreeError,
    _is_local,
    _run_cmd,
    _run_python_script,
)
from herdr_team.config import TeamConfig
from herdr_team.core.atomic_io import atomic_write_text, write_temp_file
from herdr_team.herdr import HcRunner
from herdr_team.identity import (
    IdentityContext,
    IdentityError,
    is_canonical_machine,
    resolve_observer_machine_route,
)

_REMOTE_READ_PY = (
    "import json, os, sys\n"
    "repo = os.path.abspath(sys.argv[1])\n"
    "rels = json.loads(sys.argv[2] if len(sys.argv) > 2 else sys.stdin.buffer.read().decode('utf-8'))\n"
    "def check_no_symlink(rel):\n"
    "    cur = repo\n"
    "    for part in rel.split('/'):\n"
    "        cur = os.path.join(cur, part)\n"
    "        if os.path.lexists(cur) and os.path.islink(cur):\n"
    "            raise SystemExit(f'symlink_not_allowed:{rel}')\n"
    "out = {}\n"
    "for rel in rels:\n"
    "    check_no_symlink(rel)\n"
    "    p = os.path.join(repo, rel)\n"
    "    if os.path.lexists(p):\n"
    "        if not os.path.isfile(p):\n"
    "            raise SystemExit(f'not_a_file:{rel}')\n"
    "        with open(p, 'r', encoding='utf-8') as fh:\n"
    "            out[rel] = fh.read()\n"
    "    else:\n"
    "        out[rel] = None\n"
    "print(json.dumps(out))\n"
)

_REMOTE_WRITE_PY = "\n\n".join(
    [
        "from __future__ import annotations\n\nimport json, os, sys, tempfile\nfrom pathlib import Path",
        inspect.getsource(write_temp_file).strip(),
        inspect.getsource(atomic_write_text).strip(),
        (
            "repo = os.path.abspath(sys.argv[1])\n"
            "files = json.loads(sys.argv[2] if len(sys.argv) > 2 else sys.stdin.buffer.read().decode('utf-8'))\n"
            "for rel, content in files.items():\n"
            "    cur = repo\n"
            "    parts = rel.split('/')\n"
            "    for part in parts[:-1]:\n"
            "        cur = os.path.join(cur, part)\n"
            "        if os.path.lexists(cur):\n"
            "            if os.path.islink(cur) or not os.path.isdir(cur):\n"
            "                raise SystemExit(f'invalid_parent:{rel}')\n"
            "        else:\n"
            "            os.makedirs(cur, exist_ok=True)\n"
            "    dest = os.path.join(repo, rel)\n"
            "    if os.path.lexists(dest) and (os.path.islink(dest) or os.path.isdir(dest)):\n"
            "        raise SystemExit(f'invalid_target:{rel}')\n"
            "    atomic_write_text(dest, content, prefix='.rk-', suffix='.tmp', fsync=False, make_parents=False)"
        ),
    ]
)


def is_allowed_repo_knowledge_commit_path(rel_path: str) -> bool:
    """Return True iff `rel_path` is `PROJECT_AGENTS.md` or strictly under `.agent/project/`."""
    clean = str(rel_path or "").strip()
    if not clean or "\\" in clean or clean.startswith("/") or clean.endswith("/"):
        return False
    if clean == "PROJECT_AGENTS.md":
        return True
    parts = clean.split("/")
    if len(parts) < 3 or parts[0] != ".agent" or parts[1] != "project":
        return False
    return not any(p in ("", ".", "..") for p in parts)


def resolve_contained_project_doc(repo_dir: str | Path, rel_path: str) -> Path:
    """Resolve `rel_path` strictly inside `repo_dir/.agent/project/`, rejecting symlinks at every component."""
    clean = str(rel_path or "").strip()
    if not clean or "\x00" in clean or "\\" in clean or clean.startswith("/") or clean.endswith("/"):
        raise ValueError(f"path_escapes_agent_project: invalid relative path {rel_path!r}")
    parts = clean.split("/")
    if len(parts) < 3 or parts[0] != ".agent" or parts[1] != "project":
        raise ValueError(f"path_escapes_agent_project: must be inside .agent/project/: {rel_path!r}")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"path_escapes_agent_project: disallowed path segment in {rel_path!r}")

    real_repo = Path(repo_dir).expanduser().resolve()
    project_root = real_repo / ".agent" / "project"
    cur = real_repo
    for idx, part in enumerate(parts):
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"path_escapes_agent_project: symlink not allowed at {rel_path!r}")
        if idx < len(parts) - 1 and cur.exists() and not cur.is_dir():
            raise ValueError(f"path_escapes_agent_project: non-directory parent in {rel_path!r}")
    resolved_target = cur.resolve()
    try:
        resolved_target.relative_to(project_root)
    except ValueError as exc:
        raise ValueError(f"path_escapes_agent_project: {rel_path!r}") from exc
    return cur


def _open_nofollow_fd(
    repo_dir: str | Path,
    rel_path: str,
    *,
    write: bool = False,
    require_project_dir: bool = True,
) -> int:
    clean = str(rel_path or "").strip()
    if require_project_dir:
        target = resolve_contained_project_doc(repo_dir, clean)
        real_repo = Path(repo_dir).expanduser().resolve()
    else:
        if not is_allowed_repo_knowledge_commit_path(clean):
            raise ValueError(f"Refusing path outside .agent/project/ and PROJECT_AGENTS.md: {rel_path}")
        real_repo = Path(repo_dir).expanduser().resolve()
        cur = real_repo
        for part in clean.split("/"):
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"Refusing symlink path in repository: {rel_path}")
        target = cur
        if target.exists() and target.resolve().parent != target.parent.resolve():
            raise ValueError(f"Refusing path resolving outside repository: {rel_path}")

    parts = clean.split("/")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    o_dir = getattr(os, "O_DIRECTORY", 0)
    use_dir_fd = bool(nofollow and o_dir and os.open in os.supports_dir_fd)

    if use_dir_fd:
        dir_fd = os.open(str(real_repo), os.O_RDONLY | o_dir | cloexec)
        try:
            for part in parts[:-1]:
                next_fd = os.open(part, os.O_RDONLY | o_dir | nofollow | cloexec, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = next_fd
            flags = (os.O_WRONLY if write else os.O_RDONLY) | nofollow | cloexec
            fd = os.open(parts[-1], flags, dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f"path_escapes_agent_project: symlink not allowed at {rel_path!r}") from exc
            raise
        finally:
            os.close(dir_fd)
    else:
        flags = (os.O_WRONLY if write else os.O_RDONLY) | nofollow | cloexec
        try:
            fd = os.open(str(target), flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f"path_escapes_agent_project: symlink not allowed at {rel_path!r}") from exc
            raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"path_escapes_agent_project: not a regular file: {rel_path!r}")
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_contained_project_doc(repo_dir: str | Path, rel_path: str) -> str:
    """Read a regular file strictly inside `repo_dir/.agent/project/` using `O_NOFOLLOW`."""
    fd = _open_nofollow_fd(repo_dir, rel_path, write=False, require_project_dir=True)
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        return fh.read()


def write_contained_project_doc(repo_dir: str | Path, rel_path: str, content: str) -> None:
    """Rewrite an existing regular file strictly inside `repo_dir/.agent/project/` using `O_NOFOLLOW`."""
    fd = _open_nofollow_fd(repo_dir, rel_path, write=True, require_project_dir=True)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.truncate(0)
        fh.write(content)


def _normalize_repo_key(path: str) -> str:
    clean = (path or "").strip()
    if not clean:
        return ""
    norm = PurePosixPath(clean).as_posix().rstrip("/")
    return norm or "/"


def resolve_repo_main_branch(
    repo: str,
    *,
    cfg: TeamConfig | None = None,
    hub_client: Any = None,
    repo_main_branches: dict[str, str] | None = None,
    default_branch: str = "main",
) -> str:
    """Resolve the configured integration/main branch for `repo` (default `'main'`)."""
    clean_repo = (repo or "").strip()
    norm_repo = _normalize_repo_key(clean_repo)

    maps: list[dict[str, str]] = []
    if isinstance(repo_main_branches, dict) and repo_main_branches:
        maps.append(repo_main_branches)
    if hub_client is not None and callable(getattr(hub_client, "get_settings", None)):
        try:
            settings = hub_client.get_settings()
            if isinstance(settings, dict) and isinstance(settings.get("repo_main_branches"), dict):
                maps.append(settings["repo_main_branches"])
        except Exception:
            pass
    if cfg is not None and isinstance(getattr(cfg, "repo_main_branches", None), dict):
        maps.append(cfg.repo_main_branches)

    for mapping in maps:
        for candidate in (norm_repo, clean_repo, "default"):
            if not candidate:
                continue
            val = mapping.get(candidate)
            if isinstance(val, str) and val.strip():
                return val.strip()
        if clean_repo:
            try:
                resolved = str(Path(clean_repo).resolve())
            except OSError:
                resolved = ""
            if resolved:
                norm_resolved = _normalize_repo_key(resolved)
                for cand in (resolved, norm_resolved):
                    val = mapping.get(cand)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
    return default_branch or "main"


def resolve_target_repo_and_machine(
    *,
    target_run: dict[str, Any] | None,
    id_ctx: IdentityContext | None,
) -> tuple[str, str, str | None, str | None]:
    """Return `(repo_path, raw_machine, hc_on, error_detail)`."""
    raw_repo = str((target_run or {}).get("repo") or os.environ.get("TEAM_REPO") or "").strip()
    if not raw_repo:
        return "", "", None, "No repository path linked to the active run or TEAM_REPO."
    raw_machine = str((target_run or {}).get("machine") or "").strip()
    if not raw_machine or raw_machine == "local":
        return raw_repo, raw_machine, None, None
    if is_canonical_machine(raw_machine):
        if id_ctx is None:
            return (
                raw_repo,
                raw_machine,
                None,
                f"Cannot route canonical machine '{raw_machine}' without identity discovery.",
            )
        try:
            _, hc_on = resolve_observer_machine_route(raw_machine, id_ctx)
            return raw_repo, raw_machine, hc_on, None
        except (IdentityError, ValueError) as exc:
            return raw_repo, raw_machine, None, str(exc)
    return raw_repo, raw_machine, raw_machine, None


def read_repo_files(
    repo: str,
    rel_paths: list[str],
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, str | None]:
    """Read allowed repo-knowledge files from local or remote target repository."""
    if _is_local(machine):
        out: dict[str, str | None] = {}
        for rel in rel_paths:
            if not is_allowed_repo_knowledge_commit_path(rel):
                raise WorktreeError(f"Refusing path outside .agent/project/ and PROJECT_AGENTS.md: {rel}")
            try:
                fd = _open_nofollow_fd(repo, rel, write=False, require_project_dir=False)
            except FileNotFoundError:
                out[rel] = None
                continue
            except ValueError as exc:
                raise WorktreeError(str(exc)) from exc
            with os.fdopen(fd, "r", encoding="utf-8") as fh:
                out[rel] = fh.read()
        return out

    proc = _run_python_script(
        _REMOTE_READ_PY,
        [repo],
        machine=machine,
        input_text=json.dumps(rel_paths),
        runner=runner,
    )
    rc = int(getattr(proc, "returncode", 1))
    if rc != 0:
        err = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or f"remote read failed ({rc})").strip()
        raise WorktreeError(err)
    return dict(json.loads(getattr(proc, "stdout", "") or "{}"))


def write_repo_files(
    repo: str,
    files: dict[str, str],
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> None:
    """Atomically write allowed repo-knowledge files to local or remote repository."""
    for rel in files:
        if not is_allowed_repo_knowledge_commit_path(rel):
            raise WorktreeError(f"Refusing write outside .agent/project/ and PROJECT_AGENTS.md: {rel}")

    if _is_local(machine):
        repo_root = Path(repo).resolve()
        for rel, content in files.items():
            cur = repo_root
            parts = rel.split("/")
            for part in parts[:-1]:
                cur = cur / part
                if cur.exists() or cur.is_symlink():
                    if cur.is_symlink() or not cur.is_dir():
                        raise WorktreeError(f"Invalid parent directory for {rel}")
                else:
                    cur.mkdir(parents=True, exist_ok=True)
            dest = repo_root / rel
            if dest.is_symlink() or dest.is_dir():
                raise WorktreeError(f"Invalid target file path: {rel}")
            atomic_write_text(dest, content, prefix=".rk-", suffix=".tmp", fsync=False, make_parents=False)
        return

    proc = _run_python_script(
        _REMOTE_WRITE_PY,
        [repo],
        machine=machine,
        input_text=json.dumps(files),
        runner=runner,
    )
    rc = int(getattr(proc, "returncode", 1))
    if rc != 0:
        err = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or f"remote write failed ({rc})").strip()
        raise WorktreeError(err)


def restore_repo_files(
    repo: str,
    previous_contents: dict[str, str | None],
    *,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> None:
    """Best-effort rollback of written/staged repo-knowledge files on commit error."""
    if not previous_contents:
        return
    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    try:
        _run_cmd(["git", "reset", "-q", "HEAD", "--", *previous_contents.keys()], **kw)
    except Exception:
        pass
    to_write = {k: v for k, v in previous_contents.items() if v is not None}
    to_remove = [k for k, v in previous_contents.items() if v is None]
    if to_write:
        try:
            write_repo_files(repo, to_write, machine=machine, runner=runner)
        except Exception:
            pass
    if to_remove:
        if _is_local(machine):
            repo_root = Path(repo).resolve()
            for rel in to_remove:
                try:
                    (repo_root / rel).unlink(missing_ok=True)
                except OSError:
                    pass
        else:
            try:
                _run_cmd(["rm", "-f", "--", *to_remove], **kw)
            except Exception:
                pass


def inspect_repo_knowledge_readiness(
    repo: str,
    *,
    expected_branch: str,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> dict[str, Any]:
    """Check whether `repo` is clean and checked out on `expected_branch`."""
    if _is_local(machine) and not Path(repo).is_dir():
        return {
            "ready": False,
            "reason": "repo_unavailable",
            "detail": f"Repository directory '{repo}' does not exist.",
            "current_branch": "",
            "expected_branch": expected_branch,
        }
    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    try:
        wt_proc = _run_cmd(["git", "rev-parse", "--is-inside-work-tree"], **kw)
    except WorktreeError as exc:
        return {
            "ready": False,
            "reason": "repo_unavailable",
            "detail": str(exc),
            "current_branch": "",
            "expected_branch": expected_branch,
        }
    if int(getattr(wt_proc, "returncode", 1)) != 0 or (getattr(wt_proc, "stdout", "") or "").strip().lower() != "true":
        err = (getattr(wt_proc, "stderr", "") or getattr(wt_proc, "stdout", "") or "Not a git repository").strip()
        return {
            "ready": False,
            "reason": "repo_unavailable",
            "detail": err,
            "current_branch": "",
            "expected_branch": expected_branch,
        }

    head_proc = _run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], **kw)
    if int(getattr(head_proc, "returncode", 1)) != 0:
        err = (getattr(head_proc, "stderr", "") or getattr(head_proc, "stdout", "") or "git rev-parse failed").strip()
        return {
            "ready": False,
            "reason": "repo_unavailable",
            "detail": err,
            "current_branch": "",
            "expected_branch": expected_branch,
        }
    current_branch = (getattr(head_proc, "stdout", "") or "").strip() or "HEAD"
    if current_branch == "HEAD":
        return {
            "ready": False,
            "reason": "detached_head",
            "detail": f"Repository '{repo}' is in detached HEAD state (expected branch '{expected_branch}').",
            "current_branch": current_branch,
            "expected_branch": expected_branch,
        }
    if current_branch != expected_branch:
        return {
            "ready": False,
            "reason": "wrong_branch",
            "detail": f"Repository '{repo}' is on branch '{current_branch}', expected '{expected_branch}'.",
            "current_branch": current_branch,
            "expected_branch": expected_branch,
        }

    st_proc = _run_cmd(list(GIT_STATUS_PORCELAIN_ALL), **kw)
    if int(getattr(st_proc, "returncode", 1)) != 0:
        err = (getattr(st_proc, "stderr", "") or getattr(st_proc, "stdout", "") or "git status failed").strip()
        return {
            "ready": False,
            "reason": "repo_unavailable",
            "detail": err,
            "current_branch": current_branch,
            "expected_branch": expected_branch,
        }
    dirty_lines = [ln for ln in (getattr(st_proc, "stdout", "") or "").splitlines() if ln.strip()]
    if dirty_lines:
        return {
            "ready": False,
            "reason": "dirty_tree",
            "detail": f"Repository '{repo}' has {len(dirty_lines)} uncommitted change(s).",
            "current_branch": current_branch,
            "expected_branch": expected_branch,
            "dirty_files": dirty_lines,
        }
    return {
        "ready": True,
        "reason": "",
        "detail": "",
        "current_branch": current_branch,
        "expected_branch": expected_branch,
    }


def commit_allowed_files(
    repo: str,
    files_to_write: dict[str, str],
    previous_contents: dict[str, str | None],
    *,
    commit_message: str,
    machine: str | None = None,
    runner: HcRunner | None = None,
) -> str:
    """Write and commit ONLY `.agent/project/` and `PROJECT_AGENTS.md` files (never pushes)."""
    rel_paths = sorted(files_to_write.keys())
    for rel in rel_paths:
        if not is_allowed_repo_knowledge_commit_path(rel):
            raise WorktreeError(f"Refusing commit outside .agent/project/ and PROJECT_AGENTS.md: {rel}")

    kw: dict[str, Any] = {"machine": machine, "cwd": repo, "runner": runner}
    try:
        write_repo_files(repo, files_to_write, machine=machine, runner=runner)
        add_proc = _run_cmd(["git", "add", "--", *rel_paths], **kw)
        if int(getattr(add_proc, "returncode", 1)) != 0:
            err = (getattr(add_proc, "stderr", "") or getattr(add_proc, "stdout", "") or "git add failed").strip()
            raise WorktreeError(err)

        staged_proc = _run_cmd(["git", "diff", "--cached", "--name-only"], **kw)
        if int(getattr(staged_proc, "returncode", 1)) != 0:
            err = (
                getattr(staged_proc, "stderr", "") or getattr(staged_proc, "stdout", "") or "git diff failed"
            ).strip()
            raise WorktreeError(err)
        staged_paths = [p.strip() for p in (getattr(staged_proc, "stdout", "") or "").splitlines() if p.strip()]
        unexpected = [
            p for p in staged_paths if p not in files_to_write or not is_allowed_repo_knowledge_commit_path(p)
        ]
        if unexpected:
            raise WorktreeError(f"Refusing staged path outside allowed scope: {', '.join(unexpected)}")
        if not staged_paths:
            return ""

        commit_proc = _run_cmd(["git", "commit", "--only", "-m", commit_message, "--", *rel_paths], **kw)
        if int(getattr(commit_proc, "returncode", 1)) != 0:
            err = (
                getattr(commit_proc, "stderr", "") or getattr(commit_proc, "stdout", "") or "git commit failed"
            ).strip()
            raise WorktreeError(err)

        rev_proc = _run_cmd(["git", "rev-parse", "HEAD"], **kw)
        if int(getattr(rev_proc, "returncode", 1)) != 0:
            return ""
        return (getattr(rev_proc, "stdout", "") or "").strip()
    except Exception:
        restore_repo_files(repo, previous_contents, machine=machine, runner=runner)
        raise
