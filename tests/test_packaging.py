"""Regression checks for packaging metadata, single version source, gitignore, and docs parity."""

from __future__ import annotations

import importlib.metadata
import json
import re
import tomllib
from pathlib import Path

from herdr_team import __version__
from herdr_team.hub.app import create_app
from herdr_team.hub.context import HUB_API_VERSION

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_metadata_dev_deps_and_single_version_source() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["readme"] == "README.md"
    assert "version" not in project
    assert "version" in project.get("dynamic", [])
    assert pyproject["tool"]["hatch"]["version"]["path"] == "src/herdr_team/__init__.py"

    runtime_deps = [re.split(r"[<>=!~;\[\s]", d, maxsplit=1)[0].lower() for d in project["dependencies"]]
    assert "pytest" not in runtime_deps

    dev_deps = [re.split(r"[<>=!~;\[\s]", d, maxsplit=1)[0].lower() for d in pyproject["dependency-groups"]["dev"]]
    assert "pytest" in dev_deps


def test_version_matches_changelog_metadata_mod_and_hub_app(tmp_path: Path) -> None:
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(r"^## \[(\d+\.\d+\.\d+)\]", changelog, flags=re.MULTILINE)
    assert match is not None
    assert __version__ == match.group(1)
    assert importlib.metadata.version("herdr-team") == __version__

    mod_manifest = json.loads((REPO_ROOT / "herdr" / "mods" / "team" / "mod.json").read_text(encoding="utf-8"))
    assert mod_manifest["version"] == __version__
    assert mod_manifest["hub_api_version"] == HUB_API_VERSION

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token="test-token",
        start_scheduler=False,
        discover_identity=False,
        agents_dir=tmp_path / "agents",
        teams_dir=tmp_path / "teams",
    )
    try:
        assert app.version == __version__
    finally:
        app.state.store.close()


def test_python_version_gitignore_and_cli_reference_host_default() -> None:
    py_ver = (REPO_ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert py_ver == "3.13"

    gitignore_lines = {
        line.strip()
        for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert {"jsconfig.json", "gpui-kit.d.ts", ".coverage"} <= gitignore_lines

    cli_ref = (REPO_ROOT / "docs" / "CLI-REFERENCE.md").read_text(encoding="utf-8")
    hub_section = cli_ref.split("## 2. `team-hub` Server Flags", maxsplit=1)[1].split("## 3.", maxsplit=1)[0]
    assert "| `--host` | `127.0.0.1` |" in hub_section
