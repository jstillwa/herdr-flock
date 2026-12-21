"""Unit tests for binary atomic I/O, safe tarball extraction, and pure-Python mod installation."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

import pytest


def _make_tar_gz(archive_path: Path, entries: list[tuple[str, str, bytes | str]]) -> str:
    """Build a `.tar.gz` archive from `(kind, name, payload)` tuples and return its SHA-256 hex digest.

    Supported kinds: `"file"`, `"symlink"`, `"hardlink"`, `"dir"`, `"fifo"`.
    """
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "w:gz") as tf:
        for kind, name, payload in entries:
            info = tarfile.TarInfo(name=name)
            if kind == "file":
                data = payload.encode("utf-8") if isinstance(payload, str) else payload
                info.type = tarfile.REGTYPE
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = str(payload)
                tf.addfile(info)
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = str(payload)
                tf.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                info.mode = 0o644
                tf.addfile(info)
            else:
                raise ValueError(f"Unsupported tar entry kind: {kind}")
    return hashlib.sha256(archive_path.read_bytes()).hexdigest()


def _make_source_tree(
    root: Path,
    *,
    version: str = "0.3.0",
    include_mod_json: bool = True,
    include_main_js: bool = True,
) -> Path:
    team_dir = root / "herdr" / "mods" / "team"
    (team_dir / "views" / "room").mkdir(parents=True, exist_ok=True)
    (team_dir / "icons" / "sub").mkdir(parents=True, exist_ok=True)
    if include_mod_json:
        (team_dir / "mod.json").write_text(
            json.dumps({"name": "team", "version": version, "place": "none"}),
            encoding="utf-8",
        )
    if include_main_js:
        (team_dir / "main.js").write_text(f"// team main {version}\n", encoding="utf-8")
    (team_dir / "client.js").write_text("// client\n", encoding="utf-8")
    (team_dir / "helper.py").write_text("# helper\n", encoding="utf-8")
    (team_dir / "helper.ps1").write_text("# ps helper\n", encoding="utf-8")
    (team_dir / "views" / "ui.js").write_text("// ui\n", encoding="utf-8")
    (team_dir / "views" / "room" / "index.js").write_text("// room\n", encoding="utf-8")
    (team_dir / "icons" / "board.svg").write_text("<svg>board</svg>\n", encoding="utf-8")
    (team_dir / "icons" / "sub" / "badge.svg").write_text("<svg>badge</svg>\n", encoding="utf-8")

    pf_dir = root / "herdr" / "mods" / "port-forward"
    pf_dir.mkdir(parents=True, exist_ok=True)
    (pf_dir / "mod.json").write_text(
        json.dumps({"name": "port-forward", "version": version, "link_handlers": [{"pattern": "http://localhost"}]}),
        encoding="utf-8",
    )
    (pf_dir / "link.js").write_text("// port-forward link\n", encoding="utf-8")

    rf_dir = root / "herdr" / "mods" / "remote-files"
    rf_dir.mkdir(parents=True, exist_ok=True)
    (rf_dir / "mod.json").write_text(
        json.dumps({"name": "remote-files", "version": version, "link_handlers": [{"pattern": "file://"}]}),
        encoding="utf-8",
    )
    (rf_dir / "link.js").write_text("// remote-files link\n", encoding="utf-8")

    layouts_dir = root / "herdr" / "layouts"
    layouts_dir.mkdir(parents=True, exist_ok=True)
    (layouts_dir / "team.json").write_text(
        json.dumps({"name": "team", "link_handlers": ["port-forward", "remote-files"]}) + "\n",
        encoding="utf-8",
    )
    (layouts_dir / "team.svg").write_text("<svg>team-layout</svg>\n", encoding="utf-8")
    return root


def test_write_temp_bytes_writes_exact_binary_and_cleans_up_on_error(tmp_path: Path) -> None:
    from herdr_team.core.atomic_io import write_temp_bytes

    target_dir = tmp_path / "nested" / "bin"
    payload = b"\x89PNG\r\n\x1a\n\x00\xff\xfe\x7f"
    tmp_file = write_temp_bytes(
        target_dir,
        payload,
        prefix=".bin-",
        suffix=".part",
        mode=0o600,
        fsync=True,
        make_parents=True,
    )
    assert tmp_file.parent == target_dir
    assert tmp_file.name.startswith(".bin-")
    assert tmp_file.name.endswith(".part")
    assert tmp_file.read_bytes() == payload
    if os.name == "posix":
        assert stat.S_IMODE(tmp_file.stat().st_mode) == 0o600

    # Invalid content type raises and leaves zero temp files behind.
    err_dir = tmp_path / "err_dir"
    with pytest.raises(TypeError):
        write_temp_bytes(err_dir, "not-bytes", prefix=".err-", suffix=".tmp")  # type: ignore[arg-type]
    assert list(err_dir.glob(".err-*")) == []


def test_atomic_write_bytes_replaces_and_cleans_up_on_replace_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team.core.atomic_io import atomic_write_bytes

    dest = tmp_path / "deep" / "blob.bin"
    initial = b"\x00\x01\x02initial"
    updated = b"\xfe\xff\x00updated"

    out = atomic_write_bytes(dest, initial, prefix=".blob-", mode=0o600, fsync=True)
    assert out == dest
    assert dest.read_bytes() == initial
    if os.name == "posix":
        assert stat.S_IMODE(dest.stat().st_mode) == 0o600

    atomic_write_bytes(dest, updated, prefix=".blob-", fsync=True)
    assert dest.read_bytes() == updated
    assert [p.name for p in dest.parent.iterdir() if p.name.startswith(".blob-")] == []

    def boom(_src: Any, _dst: Any) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="simulated replace failure"):
        atomic_write_bytes(dest, b"corrupt", prefix=".blob-")

    assert dest.read_bytes() == updated
    assert [p.name for p in dest.parent.iterdir() if p.name.startswith(".blob-")] == []


def test_safe_extract_tarball_valid_archive_and_sha256_check(tmp_path: Path) -> None:
    from herdr_team._mod_installer import safe_extract_tarball

    archive = tmp_path / "release.tar.gz"
    digest = _make_tar_gz(
        archive,
        [
            ("dir", "herdr-flock-0.3.0", b""),
            ("file", "herdr-flock-0.3.0/herdr/mods/team/mod.json", '{"name":"team"}'),
            ("file", "herdr-flock-0.3.0/herdr/mods/team/main.js", "// main\n"),
        ],
    )

    bad_dest = tmp_path / "bad_sha_dest"
    with pytest.raises(ValueError):
        safe_extract_tarball(archive, bad_dest, expected_sha256="0" * 64)
    assert not (bad_dest / "herdr-flock-0.3.0" / "herdr" / "mods" / "team" / "main.js").exists()

    good_dest = tmp_path / "good_dest"
    extracted = safe_extract_tarball(archive, good_dest, expected_sha256=digest)
    assert extracted is not None
    assert (good_dest / "herdr-flock-0.3.0" / "herdr" / "mods" / "team" / "mod.json").is_file()
    assert (good_dest / "herdr-flock-0.3.0" / "herdr" / "mods" / "team" / "main.js").read_text(encoding="utf-8") == (
        "// main\n"
    )


def test_safe_extract_tarball_rejects_traversal_absolute_symlink_hardlink_backslash_fifo_and_prescans(
    tmp_path: Path,
) -> None:
    from herdr_team._mod_installer import safe_extract_tarball

    cases: list[tuple[str, list[tuple[str, str, bytes | str]]]] = [
        ("parent_traversal", [("file", "../escape.txt", "pwned")]),
        ("nested_traversal", [("file", "a/b/../../../escape.txt", "pwned")]),
        ("windows_backslash_traversal", [("file", "..\\escape.txt", "pwned")]),
        ("windows_nested_backslash_traversal", [("file", "a\\..\\..\\escape.txt", "pwned")]),
        ("absolute_path", [("file", "/etc/evil.txt", "pwned")]),
        ("escaping_rel_symlink", [("symlink", "pkg/link", "../../outside.txt")]),
        ("escaping_abs_symlink", [("symlink", "pkg/link", "/etc/passwd")]),
        ("escaping_hardlink", [("hardlink", "pkg/hard", "../../outside.txt")]),
        ("fifo_special_device", [("fifo", "pkg/evil.fifo", b"")]),
    ]

    for label, entries in cases:
        archive = tmp_path / f"{label}.tar.gz"
        _make_tar_gz(archive, entries)
        dest = tmp_path / f"dest_{label}"
        with pytest.raises(ValueError):
            safe_extract_tarball(archive, dest)
        assert not (tmp_path / "escape.txt").exists()

    # Mixed valid + traversal archive MUST pre-scan before writing ANY file.
    mixed_archive = tmp_path / "mixed_good_then_bad.tar.gz"
    _make_tar_gz(
        mixed_archive,
        [
            ("file", "pkg/good.txt", "should not be written"),
            ("file", "../escape.txt", "pwned"),
        ],
    )
    mixed_dest = tmp_path / "dest_mixed"
    with pytest.raises(ValueError):
        safe_extract_tarball(mixed_archive, mixed_dest)
    assert not (mixed_dest / "pkg" / "good.txt").exists()
    assert not (tmp_path / "escape.txt").exists()


def test_install_mods_aborts_before_mutating_on_validation_or_check_failure(tmp_path: Path) -> None:
    from herdr_team._mod_installer import install_mods_from_source

    herdr_home = tmp_path / "herdr-home"
    existing_team = herdr_home / "mods" / "team"
    existing_team.mkdir(parents=True)
    sentinel = existing_team / "main.js"
    sentinel.write_text("// original sentinel\n", encoding="utf-8")

    # 1. Missing mod.json aborts before touching herdr_home/mods
    src_no_manifest = _make_source_tree(tmp_path / "src_no_manifest", include_mod_json=False)
    with pytest.raises((ValueError, FileNotFoundError, RuntimeError)):
        install_mods_from_source(src_no_manifest, herdr_home=herdr_home, run_check=False)
    assert sentinel.read_text(encoding="utf-8") == "// original sentinel\n"

    # 2. Missing main.js and link.js aborts before touching herdr_home/mods
    src_no_entry = _make_source_tree(tmp_path / "src_no_entry", include_main_js=False)
    with pytest.raises((ValueError, FileNotFoundError, RuntimeError)):
        install_mods_from_source(src_no_entry, herdr_home=herdr_home, run_check=False)
    assert sentinel.read_text(encoding="utf-8") == "// original sentinel\n"

    # 3. Failing `herdr-app check` aborts before touching live mods (or leaves sentinel intact)
    src_valid = _make_source_tree(tmp_path / "src_valid")
    check_calls: list[list[str]] = []

    def failing_check(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        check_calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="syntax error in mod")

    with pytest.raises((RuntimeError, ValueError)):
        install_mods_from_source(
            src_valid,
            herdr_home=herdr_home,
            backup_root=tmp_path / "backups",
            run_check=True,
            cmd_runner=failing_check,
        )
    assert len(check_calls) >= 1
    assert sentinel.read_text(encoding="utf-8") == "// original sentinel\n"


def test_install_mods_ordering_pruning_preservation_and_install_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from herdr_team._install_meta import INSTALL_META_FILENAME
    from herdr_team._mod_installer import install_mods_from_source

    herdr_home = tmp_path / "herdr-home"
    dest_team = herdr_home / "mods" / "team"
    (dest_team / "views" / "obsolete").mkdir(parents=True)
    (dest_team / "icons" / "obsolete").mkdir(parents=True)
    (dest_team / "stale.js").write_text("// stale\n", encoding="utf-8")
    (dest_team / "old.py").write_text("# stale py\n", encoding="utf-8")
    (dest_team / "old.ps1").write_text("# stale ps1\n", encoding="utf-8")
    (dest_team / "views" / "obsolete" / "dead.js").write_text("// dead\n", encoding="utf-8")
    (dest_team / "icons" / "obsolete" / "dead.svg").write_text("<svg/>\n", encoding="utf-8")
    (dest_team / "gpui-kit.d.ts").write_text("declare module 'gpui';\n", encoding="utf-8")
    (dest_team / "jsconfig.json").write_text('{"compilerOptions":{}}\n', encoding="utf-8")

    src = _make_source_tree(tmp_path / "src", version="0.3.0")

    replaced_team_files: list[str] = []
    real_replace = os.replace

    def tracking_replace(src_p: Any, dst_p: Any) -> None:
        dst_path = Path(dst_p)
        try:
            rel = dst_path.relative_to(dest_team).as_posix()
            replaced_team_files.append(rel)
        except ValueError:
            pass
        real_replace(src_p, dst_p)

    monkeypatch.setattr(os, "replace", tracking_replace)

    meta = {
        "version": "0.3.0",
        "git_sha": "abc1234deadbeef",
        "channel": "releases",
        "tag": "v0.3.0",
        "source": "tarball",
    }
    res = install_mods_from_source(
        src,
        herdr_home=herdr_home,
        backup_root=tmp_path / "backups",
        install_meta=meta,
        run_check=False,
    )
    assert isinstance(res, dict)

    # mod.json MUST be copied FIRST and main.js LAST for atomic hot-reload
    assert "mod.json" in replaced_team_files
    assert "main.js" in replaced_team_files
    assert replaced_team_files[0] == "mod.json"
    mod_code_writes = [f for f in replaced_team_files if f != INSTALL_META_FILENAME]
    assert mod_code_writes[-1] == "main.js"

    # Stale files and empty dirs pruned
    assert not (dest_team / "stale.js").exists()
    assert not (dest_team / "old.py").exists()
    assert not (dest_team / "old.ps1").exists()
    assert not (dest_team / "views" / "obsolete").exists()
    assert not (dest_team / "icons" / "obsolete").exists()

    # Generated tooling files preserved untouched
    assert (dest_team / "gpui-kit.d.ts").read_text(encoding="utf-8") == "declare module 'gpui';\n"
    assert (dest_team / "jsconfig.json").read_text(encoding="utf-8") == '{"compilerOptions":{}}\n'

    # New files synced + install-meta.json stamped
    assert (dest_team / "views" / "room" / "index.js").is_file()
    assert (dest_team / "icons" / "sub" / "badge.svg").is_file()
    assert (herdr_home / "mods" / "port-forward" / "link.js").is_file()
    assert (herdr_home / "mods" / "remote-files" / "link.js").is_file()
    stamped = json.loads((dest_team / INSTALL_META_FILENAME).read_text(encoding="utf-8"))
    assert stamped["version"] == "0.3.0"
    assert stamped["git_sha"] == "abc1234deadbeef"
    assert stamped["tag"] == "v0.3.0"
    assert stamped["channel"] == "releases"


def test_install_mods_backup_retention_keeps_three_newest_versions(tmp_path: Path) -> None:
    from herdr_team._mod_installer import install_mods_from_source

    herdr_home = tmp_path / "herdr-home"
    backup_root = tmp_path / "backups"

    # Seed 0.1.0, then install 0.2.0..0.6.0 so backups are created for 0.1.0, 0.2.0, 0.3.0, 0.4.0, 0.5.0.
    seed_src = _make_source_tree(tmp_path / "src_0", version="0.1.0")
    install_mods_from_source(seed_src, herdr_home=herdr_home, backup_root=backup_root, run_check=False)

    for idx in range(1, 6):
        time.sleep(0.02)
        src = _make_source_tree(tmp_path / f"src_{idx}", version=f"0.{idx + 1}.0")
        install_mods_from_source(src, herdr_home=herdr_home, backup_root=backup_root, run_check=False)

    backups = [p for p in backup_root.iterdir() if p.is_dir()]
    assert len(backups) == 3

    retained_versions: set[str] = set()
    for bdir in backups:
        manifests = list(bdir.rglob("team/mod.json"))
        assert len(manifests) == 1, f"Expected team/mod.json inside backup {bdir}"
        retained_versions.add(json.loads(manifests[0].read_text(encoding="utf-8"))["version"])
    assert retained_versions == {"0.3.0", "0.4.0", "0.5.0"}


def test_install_mods_copies_layouts_merges_link_handlers_and_preserves_keys_json(tmp_path: Path) -> None:
    from herdr_team._mod_installer import install_mods_from_source

    herdr_home = tmp_path / "herdr-home"
    layouts_dir = herdr_home / "layouts"
    layouts_dir.mkdir(parents=True)

    keys_path = herdr_home / "keys.json"
    keys_original = b'{"bindings": [{"key": "ctrl-k", "action": "custom"}]}\n'
    keys_path.write_bytes(keys_original)

    custom_layout = layouts_dir / "custom.json"
    custom_layout.write_text(
        json.dumps({"name": "custom", "link_handlers": ["existing-handler", "remote-files"]}),
        encoding="utf-8",
    )
    empty_handlers_layout = layouts_dir / "other.json"
    empty_handlers_layout.write_text(
        json.dumps({"name": "other", "link_handlers": []}),
        encoding="utf-8",
    )

    src = _make_source_tree(tmp_path / "src", version="0.3.0")
    install_mods_from_source(src, herdr_home=herdr_home, run_check=False)

    assert (layouts_dir / "team.json").is_file()
    assert (layouts_dir / "team.svg").read_text(encoding="utf-8") == "<svg>team-layout</svg>\n"

    custom_after = json.loads(custom_layout.read_text(encoding="utf-8"))
    assert custom_after["link_handlers"] == ["existing-handler", "port-forward", "remote-files"]

    other_after = json.loads(empty_handlers_layout.read_text(encoding="utf-8"))
    assert other_after["link_handlers"] == ["port-forward", "remote-files"]

    # keys.json MUST NEVER be modified
    assert keys_path.read_bytes() == keys_original


def test_validate_tar_members_streams_and_aborts_at_member_limit(tmp_path: Path) -> None:
    from herdr_team._mod_installer import _MAX_TAR_MEMBERS, _validate_tar_members

    consumed = 0

    def _member_stream():
        nonlocal consumed
        for idx in range(_MAX_TAR_MEMBERS + 50):
            consumed += 1
            info = tarfile.TarInfo(name=f"pkg/file_{idx}.txt")
            info.type = tarfile.REGTYPE
            info.size = 1
            yield info

    with pytest.raises(ValueError, match="exceeds member limit"):
        _validate_tar_members(_member_stream(), tmp_path.resolve())
    assert consumed == _MAX_TAR_MEMBERS + 1


def test_install_mods_rolls_back_mods_and_layouts_on_mid_install_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C-172: failing mid-install restores backed-up mods/layouts and removes newly created mods."""
    import herdr_team._mod_installer as mod_inst

    herdr_home = tmp_path / "herdr-home"
    backup_root = tmp_path / "backups"
    old_src = _make_source_tree(tmp_path / "src_old", version="0.1.0")
    mod_inst.install_mods_from_source(old_src, herdr_home=herdr_home, backup_root=backup_root, run_check=False)

    # Record original bytes of pre-existing mods and layouts, and remove remote-files to test new-mod cleanup.
    shutil.rmtree(herdr_home / "mods" / "remote-files")
    custom_layout = herdr_home / "layouts" / "custom.json"
    custom_orig = '{"name": "custom", "link_handlers": ["existing"]}\n'
    custom_layout.write_text(custom_orig, encoding="utf-8")
    pf_orig = (herdr_home / "mods" / "port-forward" / "link.js").read_text(encoding="utf-8")
    team_layout_orig = (herdr_home / "layouts" / "team.json").read_text(encoding="utf-8")

    new_src = _make_source_tree(tmp_path / "src_new", version="0.2.0")
    (new_src / "herdr" / "mods" / "port-forward" / "link.js").write_text("// new pf\n", encoding="utf-8")
    (new_src / "herdr" / "layouts" / "team.json").write_text('{"name": "team", "v": 2}\n', encoding="utf-8")

    # 1. Fail while installing 2nd mod (remote-files) -> port-forward restored, remote-files removed
    real_install_single = mod_inst._install_single_mod

    def boom_second(src_mod: Path, dest_mod: Path, **kw: Any) -> None:
        if src_mod.name == "remote-files":
            dest_mod.mkdir(parents=True, exist_ok=True)
            (dest_mod / "partial.js").write_text("// partial\n", encoding="utf-8")
            raise OSError("disk full on remote-files")
        real_install_single(src_mod, dest_mod, **kw)

    monkeypatch.setattr(mod_inst, "_install_single_mod", boom_second)
    with pytest.raises(OSError, match="disk full on remote-files"):
        mod_inst.install_mods_from_source(new_src, herdr_home=herdr_home, backup_root=backup_root, run_check=False)

    assert (herdr_home / "mods" / "port-forward" / "link.js").read_text(encoding="utf-8") == pf_orig
    assert not (herdr_home / "mods" / "remote-files").exists()
    assert custom_layout.read_text(encoding="utf-8") == custom_orig
    assert (herdr_home / "layouts" / "team.json").read_text(encoding="utf-8") == team_layout_orig

    # 2. Fail mid-layout sync after team.json was written -> mods AND all layouts restored byte-for-byte
    monkeypatch.setattr(mod_inst, "_install_single_mod", real_install_single)
    real_atomic_text = mod_inst.atomic_write_text

    def boom_layout_write(path: Path, text: str, **kw: Any) -> Any:
        if Path(path) == custom_layout:
            raise OSError("layout write failed")
        return real_atomic_text(path, text, **kw)

    monkeypatch.setattr(mod_inst, "atomic_write_text", boom_layout_write)
    with pytest.raises(OSError, match="layout write failed"):
        mod_inst.install_mods_from_source(new_src, herdr_home=herdr_home, backup_root=backup_root, run_check=False)

    assert (herdr_home / "mods" / "port-forward" / "link.js").read_text(encoding="utf-8") == pf_orig
    assert not (herdr_home / "mods" / "remote-files").exists()
    assert custom_layout.read_text(encoding="utf-8") == custom_orig
    assert (herdr_home / "layouts" / "team.json").read_text(encoding="utf-8") == team_layout_orig
