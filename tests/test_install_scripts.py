"""Subprocess tests for scripts/install_mod.sh and scripts/uninstall_mod.sh."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install_mod.sh"
UNINSTALL_SCRIPT = REPO_ROOT / "scripts" / "uninstall_mod.sh"


def _make_mini_repo(root: Path, *, include_main: bool = True, include_mod_json: bool = True) -> Path:
    scripts_dir = root / "scripts"
    mod_dir = root / "herdr" / "mods" / "team"
    views_nested = mod_dir / "views" / "room"
    icons_nested = mod_dir / "icons" / "sub"
    layouts_dir = root / "herdr" / "layouts"

    scripts_dir.mkdir(parents=True, exist_ok=True)
    views_nested.mkdir(parents=True, exist_ok=True)
    icons_nested.mkdir(parents=True, exist_ok=True)
    layouts_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(INSTALL_SCRIPT, scripts_dir / "install_mod.sh")
    shutil.copy2(UNINSTALL_SCRIPT, scripts_dir / "uninstall_mod.sh")

    if include_mod_json:
        (mod_dir / "mod.json").write_text('{"name":"team","place":"none"}\n', encoding="utf-8")
    if include_main:
        (mod_dir / "main.js").write_text("// main\n", encoding="utf-8")
    (mod_dir / "client.js").write_text("// client\n", encoding="utf-8")
    (mod_dir / "views" / "ui.js").write_text("// ui\n", encoding="utf-8")
    (views_nested / "index.js").write_text("// room index\n", encoding="utf-8")
    (mod_dir / "icons" / "board.svg").write_text("<svg>board</svg>\n", encoding="utf-8")
    (icons_nested / "badge.svg").write_text("<svg>badge</svg>\n", encoding="utf-8")
    (layouts_dir / "team.json").write_text('{"layout":"team"}\n', encoding="utf-8")
    (layouts_dir / "team.svg").write_text("<svg>team</svg>\n", encoding="utf-8")
    return scripts_dir / "install_mod.sh"


_BASH_PATH_BOOTSTRAP = """\
NEW_PATH=""
while [[ $# -gt 0 ]]; do
  [[ "$1" == "--" ]] && { shift; break; }
  d="$1"
  if command -v cygpath >/dev/null 2>&1; then d="$(cygpath -u "$d")"; fi
  NEW_PATH="${NEW_PATH:+${NEW_PATH}:}${d}"
  shift
done
export PATH="${NEW_PATH:+${NEW_PATH}:}${PATH}"
exec "$BASH" "$@"
"""


def _resolve_bash_bin() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    candidates: list[Path] = [
        Path(r"C:\Program Files\Git\bin\bash.exe"),
        Path(r"C:\Program Files (x86)\Git\bin\bash.exe"),
    ]
    for env_key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if base:
            candidates.append(Path(base) / "Git" / "bin" / "bash.exe")
            candidates.append(Path(base) / "Programs" / "Git" / "bin" / "bash.exe")
    git_exe = shutil.which("git")
    if git_exe:
        candidates.append(Path(git_exe).resolve().parents[1] / "bin" / "bash.exe")
    which_bash = shutil.which("bash")
    if which_bash:
        lowered = which_bash.lower()
        if "system32" not in lowered and "windowsapps" not in lowered:
            candidates.append(Path(which_bash))
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def _run_bash(
    script: Path,
    *,
    herdr_home: Path,
    extra_path: Path | None = None,
    isolate_path: bool = False,
) -> subprocess.CompletedProcess[str]:
    bash_bin = _resolve_bash_bin()
    if bash_bin is None:
        pytest.skip("Git Bash not found")
    env = os.environ.copy()
    env["HERDR_APP_HOME"] = herdr_home.as_posix()
    if isolate_path:
        env["HOME"] = herdr_home.parent.as_posix()
        return subprocess.run(
            [bash_bin, "-c", 'export PATH="/usr/bin:/bin"; exec "$BASH" "$1"', "_", script.as_posix()],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=90,
        )
    prepend_dirs: list[str] = []
    if extra_path is not None:
        prepend_dirs.append(extra_path.as_posix())
    if os.name == "nt":
        py_shim_dir = herdr_home.parent / ".py3_shim"
        py_shim_dir.mkdir(parents=True, exist_ok=True)
        _write_executable(
            py_shim_dir / "python3",
            f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" "$@"\n',
        )
        prepend_dirs.append(py_shim_dir.as_posix())
    # Explicit bound: under full-suite load this shell-out can outlive pytest's per-test limit and
    # be killed, which looks like a test failure rather than a slow host.
    if prepend_dirs:
        argv = [bash_bin, "-c", _BASH_PATH_BOOTSTRAP, "_", *prepend_dirs, "--", script.as_posix()]
    else:
        argv = [bash_bin, script.as_posix()]
    return subprocess.run(
        argv,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=90,
    )


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def test_install_preserves_files_with_glob_metacharacters_and_prunes_stale(tmp_path: Path) -> None:
    # Include '[' and ']' and space (plus '*' and '?' on POSIX where NTFS allows them).
    suffix = " (1)" if os.name == "nt" else "*?1"
    repo_root = tmp_path / f"repo [src]{suffix}"
    install_sh = _make_mini_repo(repo_root)
    herdr_home = tmp_path / f"herdr [home]{suffix}"

    dest_mod = herdr_home / "mods" / "team"
    (dest_mod / "views" / "stale_dir").mkdir(parents=True, exist_ok=True)
    (dest_mod / "icons" / "stale_dir").mkdir(parents=True, exist_ok=True)
    (herdr_home / "mods" / "other").mkdir(parents=True, exist_ok=True)
    (herdr_home / "layouts").mkdir(parents=True, exist_ok=True)

    # Stale files that must be pruned.
    (dest_mod / "stale_top.js").write_text("// stale top\n", encoding="utf-8")
    (dest_mod / "views" / "stale_dir" / "old.js").write_text("// stale nested\n", encoding="utf-8")
    (dest_mod / "icons" / "old.svg").write_text("<svg>old</svg>\n", encoding="utf-8")
    (dest_mod / "icons" / "stale_dir" / "old_nested.svg").write_text("<svg>old2</svg>\n", encoding="utf-8")

    # Files that must be preserved untouched.
    (dest_mod / "gpui-kit.d.ts").write_text("// dts\n", encoding="utf-8")
    (dest_mod / "jsconfig.json").write_text('{"compilerOptions":{}}\n', encoding="utf-8")
    (dest_mod / "notes.txt").write_text("keep me\n", encoding="utf-8")
    (herdr_home / "mods" / "other" / "main.js").write_text("// other mod\n", encoding="utf-8")
    (herdr_home / "layouts" / "main.json").write_text('{"layout":"main"}\n', encoding="utf-8")

    res = _run_bash(install_sh, herdr_home=herdr_home)
    assert res.returncode == 0, res.stderr

    # Current files installed into exact expected locations (not mangled).
    assert (dest_mod / "mod.json").read_text(encoding="utf-8") == '{"name":"team","place":"none"}\n'
    assert (dest_mod / "main.js").read_text(encoding="utf-8") == "// main\n"
    assert (dest_mod / "client.js").read_text(encoding="utf-8") == "// client\n"
    assert (dest_mod / "views" / "ui.js").read_text(encoding="utf-8") == "// ui\n"
    assert (dest_mod / "views" / "room" / "index.js").read_text(encoding="utf-8") == "// room index\n"
    assert (dest_mod / "icons" / "board.svg").read_text(encoding="utf-8") == "<svg>board</svg>\n"
    assert (dest_mod / "icons" / "sub" / "badge.svg").read_text(encoding="utf-8") == "<svg>badge</svg>\n"
    assert (herdr_home / "layouts" / "team.json").read_text(encoding="utf-8") == '{"layout":"team"}\n'
    assert (herdr_home / "layouts" / "team.svg").read_text(encoding="utf-8") == "<svg>team</svg>\n"

    # Stale .js, stale icons, and empty stale subdirectories removed.
    assert not (dest_mod / "stale_top.js").exists()
    assert not (dest_mod / "views" / "stale_dir").exists()
    assert not (dest_mod / "icons" / "old.svg").exists()
    assert not (dest_mod / "icons" / "stale_dir").exists()

    # Preserved files remain intact.
    assert (dest_mod / "gpui-kit.d.ts").read_text(encoding="utf-8") == "// dts\n"
    assert (dest_mod / "jsconfig.json").read_text(encoding="utf-8") == '{"compilerOptions":{}}\n'
    assert (dest_mod / "notes.txt").read_text(encoding="utf-8") == "keep me\n"
    assert (herdr_home / "mods" / "other" / "main.js").read_text(encoding="utf-8") == "// other mod\n"
    assert (herdr_home / "layouts" / "main.json").read_text(encoding="utf-8") == '{"layout":"main"}\n'


def _stage_real_repo_subset_for_windows(dst_root: Path) -> Path:
    """Stage real repo scripts, layouts, and representative real mod files to avoid 1200+ MSYS2 forks."""
    for mod_dir in sorted((REPO_ROOT / "herdr" / "mods").iterdir()):
        if mod_dir.is_dir():
            assert (mod_dir / "mod.json").is_file()
            assert (mod_dir / "main.js").is_file() or (mod_dir / "link.js").is_file()

    (dst_root / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(INSTALL_SCRIPT, dst_root / "scripts" / "install_mod.sh")
    shutil.copytree(REPO_ROOT / "herdr" / "layouts", dst_root / "herdr" / "layouts")
    for mod_name in ("port-forward", "remote-files"):
        shutil.copytree(REPO_ROOT / "herdr" / "mods" / mod_name, dst_root / "herdr" / "mods" / mod_name)

    src_team = REPO_ROOT / "herdr" / "mods" / "team"
    dst_team = dst_root / "herdr" / "mods" / "team"
    for rel in ("mod.json", "main.js", "client.js", "constants.js", "views/ui.js", "views/room/index.js"):
        src_f = src_team / rel
        if src_f.is_file():
            dst_f = dst_team / rel
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_f)
    for svg in sorted((src_team / "icons").glob("*.svg"))[:2]:
        dst_svg = dst_team / "icons" / svg.name
        dst_svg.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(svg, dst_svg)
    return dst_root / "scripts" / "install_mod.sh"


def test_install_real_repo_copies_mod_json_first_main_last_and_atomically(tmp_path: Path) -> None:
    herdr_home = tmp_path / "herdr home [real]"
    shim_bin = tmp_path / "bin dir"
    shim_bin.mkdir()
    mv_log = tmp_path / "mv calls.log"
    bash_bin = _resolve_bash_bin()
    if bash_bin is None:
        pytest.skip("Git Bash not found")
    mv_probe = subprocess.run(
        [bash_bin, "-c", "command -v mv"],
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    real_mv = mv_probe.stdout.strip() or shutil.which("mv")
    assert real_mv is not None

    _write_executable(
        shim_bin / "mv",
        f"""#!/bin/sh
for arg in "$@"; do
  printf '%s\\0' "$arg" >> "{mv_log.as_posix()}"
done
printf '\\0' >> "{mv_log.as_posix()}"
exec "{real_mv}" "$@"
""",
    )

    target_install_sh = (
        _stage_real_repo_subset_for_windows(tmp_path / "real_subset") if os.name == "nt" else INSTALL_SCRIPT
    )
    res = _run_bash(target_install_sh, herdr_home=herdr_home, extra_path=shim_bin)
    assert res.returncode == 0, res.stderr

    dest_team = herdr_home / "mods" / "team"
    dest_pf = herdr_home / "mods" / "port-forward"
    dest_rf = herdr_home / "mods" / "remote-files"
    dest_layouts = herdr_home / "layouts"

    # Parse NUL-delimited mv invocations (mv -f -- <tmp> <dst>) so paths with spaces stay intact.
    mv_pairs: list[tuple[Path, Path]] = []
    for rec in mv_log.read_bytes().split(b"\x00\x00"):
        if not rec:
            continue
        parts = [part.decode("utf-8", errors="surrogateescape") for part in rec.split(b"\x00")]
        assert len(parts) >= 4, f"Unexpected mv argv record: {parts!r}"
        src_p = Path(parts[-2])
        dst_p = Path(parts[-1])
        mv_pairs.append((src_p, dst_p))

    assert len(mv_pairs) > 5
    # Every copy used a same-directory temp file + mv.
    for src_p, dst_p in mv_pairs:
        assert src_p.parent == dst_p.parent
        assert src_p.name.startswith(".tmp.")

    # Each mod copies mod.json first; mods with main.js copy main.js last.
    team_moves = [dst for _, dst in mv_pairs if dest_team in dst.parents]
    assert team_moves[0] == dest_team / "mod.json"
    assert team_moves[-1] == dest_team / "main.js"

    pf_moves = [dst for _, dst in mv_pairs if dest_pf in dst.parents]
    assert pf_moves[0] == dest_pf / "mod.json"

    rf_moves = [dst for _, dst in mv_pairs if dest_rf in dst.parents]
    assert rf_moves[0] == dest_rf / "mod.json"
    assert rf_moves[-1] == dest_rf / "main.js"

    # No stray temp files remain anywhere under herdr_home.
    assert not list(herdr_home.rglob(".tmp.*"))
    assert (dest_team / "mod.json").is_file()
    assert (dest_team / "main.js").is_file()
    assert (dest_pf / "mod.json").is_file()
    assert (dest_pf / "link.js").is_file()
    assert (dest_pf / "logic.js").is_file()
    assert (dest_pf / "forward.py").is_file()
    assert (dest_pf / "forward.ps1").is_file()
    assert (dest_rf / "mod.json").is_file()
    assert (dest_rf / "link.js").is_file()
    assert (dest_rf / "main.js").is_file()
    assert (dest_layouts / "team.json").is_file()
    assert (dest_layouts / "team.svg").is_file()


def test_install_syncs_multiple_mods_including_link_only_and_prunes_stale_py(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo_multi"
    install_sh = _make_mini_repo(repo_root)
    pf_src = repo_root / "herdr" / "mods" / "port-forward"
    pf_src.mkdir(parents=True, exist_ok=True)
    (pf_src / "mod.json").write_text('{"place":"none","link_handlers":[]}\n', encoding="utf-8")
    (pf_src / "link.js").write_text("export async function handleLink() { return 'pass'; }\n", encoding="utf-8")
    (pf_src / "forward.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    (pf_src / "forward.ps1").write_text("Write-Output 1\n", encoding="utf-8")

    herdr_home = tmp_path / "herdr_multi"
    dest_pf = herdr_home / "mods" / "port-forward"
    dest_pf.mkdir(parents=True, exist_ok=True)
    (dest_pf / "stale.py").write_text("# stale\n", encoding="utf-8")
    (dest_pf / "stale.ps1").write_text("# stale\n", encoding="utf-8")
    (dest_pf / "stale.js").write_text("// stale\n", encoding="utf-8")
    (dest_pf / "gpui-kit.d.ts").write_text("// keep\n", encoding="utf-8")

    res = _run_bash(install_sh, herdr_home=herdr_home)
    assert res.returncode == 0, res.stderr
    assert (dest_pf / "mod.json").is_file()
    assert (dest_pf / "link.js").is_file()
    assert (dest_pf / "forward.py").is_file()
    assert (dest_pf / "forward.ps1").is_file()
    assert not (dest_pf / "stale.py").exists()
    assert not (dest_pf / "stale.ps1").exists()
    assert not (dest_pf / "stale.js").exists()
    assert (dest_pf / "gpui-kit.d.ts").read_text(encoding="utf-8") == "// keep\n"
    assert (herdr_home / "mods" / "team" / "main.js").is_file()


def test_install_fails_fast_when_main_js_or_mod_json_missing(tmp_path: Path) -> None:
    repo_no_main = tmp_path / "repo_no_main"
    install_no_main = _make_mini_repo(repo_no_main, include_main=False)
    herdr_home = tmp_path / "herdr_fail_fast"
    dest_mod = herdr_home / "mods" / "team"
    dest_mod.mkdir(parents=True)
    (dest_mod / "mod.json").write_text("existing-sentinel\n", encoding="utf-8")

    res_main = _run_bash(install_no_main, herdr_home=herdr_home)
    assert res_main.returncode != 0
    assert "main.js" in res_main.stderr
    # Must fail before touching DEST_MOD/mod.json.
    assert (dest_mod / "mod.json").read_text(encoding="utf-8") == "existing-sentinel\n"

    repo_no_mod = tmp_path / "repo_no_mod"
    install_no_mod = _make_mini_repo(repo_no_mod, include_mod_json=False)
    res_mod = _run_bash(install_no_mod, herdr_home=herdr_home)
    assert res_mod.returncode != 0
    assert "mod.json" in res_mod.stderr


def test_uninstall_continues_past_layout_switch_failure_and_removes_state_file(tmp_path: Path) -> None:
    herdr_home = tmp_path / "herdr[uninstall]"
    dest_mod = herdr_home / "mods" / "team"
    other_mod = herdr_home / "mods" / "other"
    layouts = herdr_home / "layouts"
    state_dir = layouts / ".state"

    (dest_mod / "views").mkdir(parents=True)
    other_mod.mkdir(parents=True)
    state_dir.mkdir(parents=True)

    (dest_mod / "main.js").write_text("// team\n", encoding="utf-8")
    (other_mod / "main.js").write_text("// other\n", encoding="utf-8")
    (layouts / "team.json").write_text("{}\n", encoding="utf-8")
    (layouts / "team.svg").write_text("<svg/>\n", encoding="utf-8")
    (layouts / "main.json").write_text("{}\n", encoding="utf-8")
    (state_dir / "team.json").write_text('{"open":true}\n', encoding="utf-8")
    (state_dir / "main.json").write_text('{"open":true}\n', encoding="utf-8")

    shim_bin = tmp_path / "bin"
    shim_bin.mkdir()
    call_log = tmp_path / "herdr_calls.log"
    _write_executable(
        shim_bin / "herdr-app",
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{call_log.as_posix()}"
if [[ "${{1:-}}" == "status" ]]; then
  printf '{{"layout":"team"}}\\n'
  exit 0
fi
if [[ "${{1:-}}" == "do" && "${{2:-}}" == "layout.switch" ]]; then
  echo "simulated layout.switch failure" >&2
  exit 1
fi
exit 0
""",
    )

    res = _run_bash(UNINSTALL_SCRIPT, herdr_home=herdr_home, extra_path=shim_bin)
    assert res.returncode == 0, res.stderr
    assert "warning:" in res.stderr

    calls = call_log.read_text(encoding="utf-8").splitlines()
    assert "status" in calls
    assert "do layout.switch --name main" in calls

    assert not dest_mod.exists()
    assert not (layouts / "team.json").exists()
    assert not (layouts / "team.svg").exists()
    assert not (state_dir / "team.json").exists()

    # Unrelated mods, layouts, and state files remain intact.
    assert (other_mod / "main.js").read_text(encoding="utf-8") == "// other\n"
    assert (layouts / "main.json").read_text(encoding="utf-8") == "{}\n"
    assert (state_dir / "main.json").read_text(encoding="utf-8") == '{"open":true}\n'


def test_uninstall_succeeds_without_herdr_app_binary(tmp_path: Path) -> None:
    herdr_home = tmp_path / "herdr[no_bin]"
    dest_mod = herdr_home / "mods" / "team"
    state_dir = herdr_home / "layouts" / ".state"
    dest_mod.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    (dest_mod / "main.js").write_text("// team\n", encoding="utf-8")
    (herdr_home / "layouts" / "team.json").write_text("{}\n", encoding="utf-8")
    (state_dir / "team.json").write_text("{}\n", encoding="utf-8")

    res = _run_bash(UNINSTALL_SCRIPT, herdr_home=herdr_home, isolate_path=True)
    assert res.returncode == 0, res.stderr
    assert not dest_mod.exists()
    assert not (herdr_home / "layouts" / "team.json").exists()
    assert not (state_dir / "team.json").exists()


def _make_manifest_repo(root: Path) -> Path:
    """Copy install_mod.sh, each real mod.json (with stub entrypoint), and shipped layouts into root."""
    scripts_dir = root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(INSTALL_SCRIPT, scripts_dir / "install_mod.sh")

    for src_mod in sorted((REPO_ROOT / "herdr" / "mods").iterdir()):
        if not src_mod.is_dir():
            continue
        dst_mod = root / "herdr" / "mods" / src_mod.name
        dst_mod.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_mod / "mod.json", dst_mod / "mod.json")
        if (src_mod / "main.js").is_file():
            (dst_mod / "main.js").write_text("// stub main\n", encoding="utf-8")
        if (src_mod / "link.js").is_file():
            (dst_mod / "link.js").write_text("// stub link\n", encoding="utf-8")

    layouts_dir = root / "herdr" / "layouts"
    layouts_dir.mkdir(parents=True, exist_ok=True)
    for name in ("team.json", "team.svg"):
        src_layout = REPO_ROOT / "herdr" / "layouts" / name
        if src_layout.is_file():
            shutil.copy2(src_layout, layouts_dir / name)

    return scripts_dir / "install_mod.sh"


def test_install_updates_personal_layouts_with_link_handlers_only_when_applicable(tmp_path: Path) -> None:
    install_sh = _make_manifest_repo(tmp_path / "repo")
    shim_bin = tmp_path / "bin"
    shim_bin.mkdir()
    _write_executable(shim_bin / "herdr-app", "#!/usr/bin/env bash\nexit 0\n")

    herdr_home = tmp_path / "herdr_layouts"
    layouts_dir = herdr_home / "layouts"
    state_dir = layouts_dir / ".state"
    state_dir.mkdir(parents=True)

    # Personal layout that only listed port-forward (e.g. cloned from older team.json).
    (layouts_dir / "personal-pf.json").write_text(
        json.dumps({"id": "root", "link_handlers": ["port-forward"]}) + "\n",
        encoding="utf-8",
    )
    # Personal layout with empty link_handlers array.
    (layouts_dir / "personal-empty.json").write_text(
        json.dumps({"id": "root", "link_handlers": []}) + "\n",
        encoding="utf-8",
    )
    # Personal layout with custom handler.
    (layouts_dir / "personal-custom.json").write_text(
        json.dumps({"id": "root", "link_handlers": ["custom-handler", "remote-files"]}) + "\n",
        encoding="utf-8",
    )
    # Layout without link_handlers (e.g. main.json) must remain untouched.
    (layouts_dir / "main.json").write_text('{"layout":"main"}\n', encoding="utf-8")
    # Layout state file must remain untouched.
    (state_dir / "personal-pf.json").write_text('{"link_handlers":[]}\n', encoding="utf-8")

    res = _run_bash(install_sh, herdr_home=herdr_home, extra_path=shim_bin)
    assert res.returncode == 0, res.stderr

    pf_data = json.loads((layouts_dir / "personal-pf.json").read_text(encoding="utf-8"))
    assert pf_data["link_handlers"] == ["port-forward", "remote-files"]

    empty_data = json.loads((layouts_dir / "personal-empty.json").read_text(encoding="utf-8"))
    assert empty_data["link_handlers"] == ["port-forward", "remote-files"]

    custom_data = json.loads((layouts_dir / "personal-custom.json").read_text(encoding="utf-8"))
    assert custom_data["link_handlers"] == ["custom-handler", "port-forward", "remote-files"]

    assert (layouts_dir / "main.json").read_text(encoding="utf-8") == '{"layout":"main"}\n'
    assert (state_dir / "personal-pf.json").read_text(encoding="utf-8") == '{"link_handlers":[]}\n'
    assert not list(layouts_dir.glob(".tmp.*"))

    # Running install_mod.sh a second time is idempotent.
    res2 = _run_bash(install_sh, herdr_home=herdr_home, extra_path=shim_bin)
    assert res2.returncode == 0, res2.stderr
    assert "layouts updated with link_handlers:" not in res2.stdout
