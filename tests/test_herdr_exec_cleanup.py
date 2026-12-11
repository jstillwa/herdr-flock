"""Tests that hc_exec_python_script cleans up its temporary script directory on exit or failure."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from herdr_team.herdr import hc_exec_python_script


def _local_bootstrap_runner(env: dict[str, str]):
    def _run(
        argv: list[str],
        *,
        input_text: str | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        assert "--" in argv
        prog = argv[argv.index("--") + 1 :]
        if prog[0] == "python3":
            prog = [sys.executable, *prog[1:]]
        return subprocess.run(
            prog,
            input=input_text,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    return _run


def test_hc_script_bootstrap_cleans_tempdir_on_success_nonzero_and_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_root = tmp_path / "isolated-tmp"
    tmp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_root))
    env = {**os.environ, "TMPDIR": str(tmp_root), "TEMP": str(tmp_root), "TMP": str(tmp_root)}
    runner = _local_bootstrap_runner(env)

    # 1. Normal return (exit code 0)
    proc_ok = hc_exec_python_script(
        "import sys; print('ok:' + sys.stdin.read())",
        [],
        input_text="hello",
        runner=runner,
    )
    assert proc_ok.returncode == 0
    assert proc_ok.stdout.strip() == "ok:hello"
    assert list(tmp_root.glob("herdr-script-*")) == []

    # 2. Non-zero exit via sys.exit(3)
    proc_exit = hc_exec_python_script(
        "import sys; sys.exit(3)",
        [],
        runner=runner,
    )
    assert proc_exit.returncode == 3
    assert list(tmp_root.glob("herdr-script-*")) == []

    # 3. Unhandled exception in executed script
    proc_exc = hc_exec_python_script(
        "raise RuntimeError('boom')",
        [],
        runner=runner,
    )
    assert proc_exc.returncode != 0
    assert "RuntimeError: boom" in proc_exc.stderr
    assert list(tmp_root.glob("herdr-script-*")) == []
