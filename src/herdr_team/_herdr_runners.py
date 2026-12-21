"""Raw vs. JSON runner adaptation and timeout-propagating shell command execution."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from typing import Any


def adapt_hc_runner_for_raw_exec(
    hc_runner: Callable[[list[str]], Any],
    *,
    cmd_runner: Callable[..., Any] | None = None,
    raw_runner: Callable[..., Any] | None = None,
) -> Callable[..., Any]:
    """Adapt hub-style `hc_runner(args)` to `HcRunner`; raw `hc read`/`hc exec` bypass JSON default."""

    def _run(argv: list[str], **kwargs: Any) -> Any:
        from herdr_team import herdr as _herdr

        if cmd_runner is not None:
            return _herdr._invoke_hc_runner(
                cmd_runner,
                argv,
                input_text=kwargs.get("input_text"),
                cwd=kwargs.get("cwd"),
                timeout=kwargs.get("timeout"),
            )
        args = argv[1:] if argv and argv[0] == "hc" else list(argv)
        if hc_runner is _herdr.default_json_hc_runner and args[:1] in (["read"], ["exec"]):
            eff_raw = raw_runner or _herdr.default_hc_runner
            raw_kwargs: dict[str, Any] = {"timeout": kwargs.get("timeout")}
            if kwargs.get("input_text") is not None:
                raw_kwargs["input_text"] = kwargs.get("input_text")
            if kwargs.get("cwd") is not None:
                raw_kwargs["cwd"] = kwargs.get("cwd")
            return eff_raw(["hc", *args], **raw_kwargs)
        res = hc_runner(args)
        if isinstance(res, dict):
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(res), stderr="")
        return res

    return _run


def run_target_shell_command(
    cmd: str,
    *,
    on: str | None = None,
    cwd: str | None = None,
    paths: Sequence[str | None] = (),
    runner: Callable[..., Any] | None = None,
    timeout_sec: float | None = None,
) -> tuple[Any, list[str]]:
    """Run a shell command locally or via `hc exec`, forwarding `timeout_sec` uniformly."""
    from herdr_team import herdr as _herdr

    eff_timeout = _herdr.DEFAULT_SUBPROCESS_TIMEOUT if timeout_sec is None else timeout_sec
    eff_on = None if (not on or on == "local") else on
    argv = _herdr.build_shell_command_argv(cmd, on=eff_on, paths=paths, runner=runner)
    if eff_on is None:
        if runner is not None:
            proc = _herdr._invoke_hc_runner(runner, argv, input_text=None, cwd=cwd, timeout=eff_timeout)
        else:
            try:
                proc = subprocess.run(
                    argv,
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=eff_timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise _herdr.HerdrError(
                    _herdr.format_timeout_error(exc, cmd=argv, timeout=eff_timeout),
                    returncode=124,
                    kind="timeout",
                    stderr=str(exc),
                ) from exc
    else:
        proc = _herdr.hc_exec(
            argv,
            on=eff_on,
            cwd=cwd,
            runner=runner,
            timeout=eff_timeout,
        )
    return proc, argv


__all__ = ["adapt_hc_runner_for_raw_exec", "run_target_shell_command"]
