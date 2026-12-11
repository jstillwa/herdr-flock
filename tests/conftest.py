"""Shared pytest defaults for fast fixture-driven tests."""

from __future__ import annotations

import _thread
import os
import signal
import threading
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest

from herdr_team.commands import spawn as spawn_cmd
from tests._clean_fixtures import env
from tests._git_fixtures import get_or_create_git_template, set_git_template_root
from tests._spawn_fixtures import env_setup, shepherd_env

__all__ = ["PytestTimeoutError", "env", "env_setup", "shepherd_env"]

DEFAULT_PYTEST_TIMEOUT_SEC = 120.0
_ORIG_PATH_HOME = Path.home
_TIMEOUT_STATE_KEY = pytest.StashKey[tuple[threading.Event, float]]()


class PytestTimeoutError(BaseException):
    """Raised when a pytest item exceeds its per-test timeout."""


def _pytest_timeout_seconds() -> float:
    raw = os.environ.get("HERDR_PYTEST_TIMEOUT_SEC", "").strip()
    if not raw:
        return DEFAULT_PYTEST_TIMEOUT_SEC
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_PYTEST_TIMEOUT_SEC


def _make_windows_expanduser(orig_expanduser: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Prefer HOME over USERPROFILE on Windows so tests setting only HOME stay isolated."""

    def _expanduser(path: Any) -> Any:
        raw = os.fspath(path)
        home = os.environ.get("HOME") or os.environ.get("USERPROFILE")
        if not home:
            return orig_expanduser(path)
        if isinstance(raw, bytes):
            if raw == b"~" or raw.startswith((b"~/", b"~\\")):
                return os.fsencode(home) + raw[1:]
            return orig_expanduser(path)
        if isinstance(raw, str):
            if raw == "~" or raw.startswith(("~/", "~\\")):
                return home + raw[1:]
            return orig_expanduser(path)
        return orig_expanduser(path)

    return _expanduser


def _run_phase_translating_timeout(item: pytest.Item) -> Generator[None, object, object]:
    try:
        return (yield)
    except KeyboardInterrupt as exc:
        state = item.stash.get(_TIMEOUT_STATE_KEY, None)
        if state is not None and state[0].is_set():
            timed_out, timeout_sec = state
            timed_out.clear()
            raise PytestTimeoutError(f"Test {item.nodeid} timed out after {timeout_sec:g}s") from exc
        raise


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, object, object]:
    return (yield from _run_phase_translating_timeout(item))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    return (yield from _run_phase_translating_timeout(item))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None, object, object]:
    del nextitem
    return (yield from _run_phase_translating_timeout(item))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None, object, object]:
    """Enforce a per-test timeout (~120s default) so hung tests fail fast."""
    del nextitem
    timeout_sec = _pytest_timeout_seconds()
    if timeout_sec <= 0:
        return (yield)

    if os.name == "posix" and hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread():

        def _on_alarm(_signum: int, _frame: object) -> None:
            raise PytestTimeoutError(f"Test {item.nodeid} timed out after {timeout_sec:g}s")

        prev_handler = signal.signal(signal.SIGALRM, _on_alarm)
        signal.setitimer(signal.ITIMER_REAL, timeout_sec)
        try:
            return (yield)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            signal.signal(signal.SIGALRM, prev_handler)

    timed_out = threading.Event()
    item.stash[_TIMEOUT_STATE_KEY] = (timed_out, timeout_sec)

    def _fire() -> None:
        timed_out.set()
        try:
            signal.raise_signal(signal.SIGINT)
        except OSError:
            _thread.interrupt_main()

    timer = threading.Timer(timeout_sec, _fire)
    timer.daemon = True
    timer.start()
    try:
        return (yield)
    except KeyboardInterrupt as exc:
        if timed_out.is_set():
            timed_out.clear()
            raise PytestTimeoutError(f"Test {item.nodeid} timed out after {timeout_sec:g}s") from exc
        raise
    finally:
        timer.cancel()
        if _TIMEOUT_STATE_KEY in item.stash:
            del item.stash[_TIMEOUT_STATE_KEY]


@pytest.fixture(scope="session", autouse=True)
def _session_git_template(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Create one template git repository per pytest session for fast per-test copying."""
    set_git_template_root(tmp_path_factory.mktemp("git_templates"))
    if _pytest_timeout_seconds() >= 5.0:
        get_or_create_git_template()


@pytest.fixture(autouse=True)
def _isolate_user_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate HOME/USERPROFILE per test and bridge HOME into expanduser/Path.home on Windows."""
    real_home = _ORIG_PATH_HOME()
    if not os.environ.get("HERDR_GPUI_KIT_DTS"):
        for cand in (
            real_home / ".config" / "herdr-app" / "gpui-kit.d.ts",
            real_home / ".config" / "herdr-app" / "mods" / "team" / "gpui-kit.d.ts",
        ):
            if cand.is_file():
                monkeypatch.setenv("HERDR_GPUI_KIT_DTS", str(cand))
                break
    if not os.environ.get("UV_CACHE_DIR"):
        for uv_cache in (
            real_home / "Library" / "Caches" / "uv",
            real_home / ".cache" / "uv",
            real_home / "AppData" / "Local" / "uv" / "cache",
        ):
            if uv_cache.is_dir():
                monkeypatch.setenv("UV_CACHE_DIR", str(uv_cache))
                break
    default_home = str(tmp_path_factory.mktemp("isolated_home"))
    monkeypatch.setenv("HOME", default_home)
    monkeypatch.setenv("USERPROFILE", default_home)
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    if os.name != "nt":
        return

    orig_expanduser = os.path.expanduser
    monkeypatch.setattr(os.path, "expanduser", _make_windows_expanduser(orig_expanduser))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: cls("~").expanduser()))

    orig_setenv = monkeypatch.setenv

    def _setenv_syncing_home(name: str, value: object, prepend: str | None = None) -> None:
        orig_setenv(name, value, prepend=prepend)
        if name == "HOME" and prepend is None:
            orig_setenv("USERPROFILE", value)

    monkeypatch.setattr(monkeypatch, "setenv", _setenv_syncing_home)


@pytest.fixture(autouse=True)
def _zero_default_spawn_probe_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the 1s post-launch sleep window unless a test passes `launch_probe_delay_sec` explicitly."""
    monkeypatch.setattr(spawn_cmd, "DEFAULT_LAUNCH_PROBE_DELAY_SEC", 0.0)
