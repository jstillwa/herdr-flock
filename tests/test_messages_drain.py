"""Regression tests for `team messages drain` and per-machine user drain service."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import stat
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from herdr_team import cli
from herdr_team.commands.messages import drain_local_messages_once, watch_local_messages
from herdr_team.commands.messaging import send_message
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import create_app, deliver_queued_messages_once
from herdr_team.identity import discover_identity_context
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import FlexibleHcRunner

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_DRAIN_SCRIPT = REPO_ROOT / "scripts" / "install_drain_service.sh"
INSTALL_DRAIN_PS1 = REPO_ROOT / "scripts" / "install_drain_service.ps1"
HUB_TOKEN = "drain-test-token-1234"
HUB_CORE = "hub-core-000000000000000000000001"
DESKTOP_CORE = "desk-core-000000000000000000000002"
OTHER_CORE = "other-core-00000000000000000000003"


def _make_drain_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TeamConfig, Any, HubClient, FlexibleHcRunner, FlexibleHcRunner]:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.delenv("TEAM_AGENT_NAME", raising=False)
    monkeypatch.delenv("TEAM_RUN_ID", raising=False)
    monkeypatch.delenv("TEAM_LEAD_ADDR", raising=False)
    monkeypatch.delenv("TEAM_PROJECT", raising=False)

    hub_hc = FlexibleHcRunner(
        core_id=HUB_CORE,
        core_name="hub-host",
        machines_ls=[],
        ls_payload={"machines": [], "terminals": []},
    )
    hub_id_ctx = discover_identity_context(hc_runner=hub_hc)
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        hc_runner=lambda argv: json.loads(hub_hc(["hc", *argv]).stdout),
        hub_machine=f"core:{HUB_CORE}",
        identity_context=hub_id_ctx,
        strict_identity=True,
        start_scheduler=False,
    )
    client = HubClient(
        "http://testserver",
        token=HUB_TOKEN,
        transport=SyncASGITransport(app),
    )
    desktop_hc = FlexibleHcRunner(
        core_id=DESKTOP_CORE,
        core_name="mac-desktop",
        machines_ls=[],
        ls_payload={
            "machines": [],
            "terminals": [
                {"address": "t1", "name": "lead", "state": "live", "status": "working"},
            ],
        },
    )
    cfg = TeamConfig(
        default_machine="local",
        hub_machine="hub-host",
        worktree_root=str(tmp_path / "wt"),
        default_repo=str(tmp_path / "repo"),
    )
    return cfg, app, client, hub_hc, desktop_hc


def test_busy_target_message_to_desktop_core_delivered_within_one_poll_without_team_layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for herdr-yd8.11: deliver to Desktop core even when team layout is closed."""
    _, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:

        def _desktop_send_handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
            target = argv[-2]
            term = next(
                (t for t in desktop_hc.ls_payload["terminals"] if t["address"] == target),
                None,
            )
            if term is None:
                return subprocess.CompletedProcess(
                    argv, 1, stdout=json.dumps({"error": {"kind": "not_found", "message": "not found"}}), stderr=""
                )
            if "--if" in argv:
                req_status = argv[argv.index("--if") + 1]
                if term.get("status") != req_status:
                    return subprocess.CompletedProcess(
                        argv,
                        1,
                        stdout=json.dumps(
                            {
                                "error": {
                                    "kind": "status_mismatch",
                                    "message": f"{target} is {term.get('status')}, not {req_status}",
                                }
                            }
                        ),
                        stderr="",
                    )
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        desktop_hc.send_handler = _desktop_send_handler

        # 1. Target t1 on Desktop core is busy (working) when message is sent -> queued in hub.
        send_res = send_message(
            target="t1",
            message="Worker completed bead herdr-yd8.11",
            hub_client=client,
            kind="report",
            hc_runner=desktop_hc,
        )
        assert send_res["queued"] is True
        msg_id = send_res["message"]["id"]
        assert send_res["message"]["to_addr"] == f"core:{DESKTOP_CORE}/t1"

        # 2. Hub cannot route to Desktop core (hub hc machine ls is empty): hub drain leaves 0 attempts.
        hub_ctx = app.state.ctx
        hub_tick = deliver_queued_messages_once(
            app.state.store,
            {"machines": [], "terminals": []},
            hub_machine=hub_ctx.hub_machine,
            identity_ctx=hub_ctx.identity_context,
            strict_identity=True,
        )
        assert hub_tick["delivered"] == []
        assert app.state.store.get_message(msg_id)["attempts"] == 0

        # 3. Desktop user drain loop runs while team layout is closed:
        #    Tick 1 sees t1 is working -> defers without consuming attempts.
        #    Before Tick 2, t1 becomes idle -> Tick 2 delivers within one poll interval.
        ticks_seen: list[dict[str, Any]] = []

        def _after_sleep(_sec: float) -> None:
            desktop_hc.ls_payload["terminals"][0]["status"] = "idle"

        ticks = watch_local_messages(
            client,
            interval_sec=0.5,
            hc_runner=desktop_hc,
            sleep_fn=_after_sleep,
            max_ticks=2,
            on_tick=ticks_seen.append,
        )
        assert len(ticks) == 2
        assert ticks[0]["delivered"] == []
        assert ticks[0]["deferred"] == 1
        assert len(ticks[1]["delivered"]) == 1
        delivered_msg = ticks[1]["delivered"][0]
        assert delivered_msg["id"] == msg_id
        assert delivered_msg["status"] == "delivered"
        assert delivered_msg["to_addr"] == f"core:{DESKTOP_CORE}/t1"
        assert delivered_msg["delivered_at"]

        send_calls = [c for c in desktop_hc.calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls) == 2  # initial busy send_message + Tick 2 delivery
        assert "--if" in send_calls[1]
        assert "idle" in send_calls[1]
        assert send_calls[1][-2:] == [
            "t1",
            "[kind=report: terminal, do not reply with ack] Worker completed bead herdr-yd8.11",
        ]
    finally:
        client.close()


def test_drain_fifo_one_per_target_and_respects_in_flight_delivering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
            {"address": "t2", "name": "worker", "state": "live", "status": "idle"},
        ]
        m1 = client.post_message("human", f"core:{DESKTOP_CORE}/t1", "first to t1", status="queued")
        m2 = client.post_message("human", f"core:{DESKTOP_CORE}/t1", "second to t1", status="queued")
        m3 = client.post_message("human", f"core:{DESKTOP_CORE}/t2", "first to t2", status="queued")

        # Simulate m1 currently held in 'delivering' by Desktop mod; drain must respect FIFO for t1.
        claimed_m1 = client.claim_message(m1["id"], owner="desktop", lease_sec=30, require_fifo=True)
        res1 = drain_local_messages_once(client, hc_runner=desktop_hc)
        assert [m["id"] for m in res1["delivered"]] == [m3["id"]]
        assert res1["deferred"] == 1
        assert app.state.store.get_message(m2["id"])["status"] == "queued"

        # Finish m1; next drain delivers m2.
        client.ack_message(
            m1["id"],
            status="delivered",
            claim_token=claimed_m1["claim_token"],
            delivered_to=f"core:{DESKTOP_CORE}/t1",
        )
        res2 = drain_local_messages_once(client, hc_runner=desktop_hc)
        assert [m["id"] for m in res2["delivered"]] == [m2["id"]]
    finally:
        client.close()


def test_drain_handles_done_empty_status_and_busy_race_without_attempt_loss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "done-term", "state": "live", "status": "done"},
            {"address": "t2", "name": "shell-term", "state": "live", "status": ""},
            {"address": "t3", "name": "raced-term", "state": "live", "status": "idle"},
        ]
        m_done = client.post_message("human", f"core:{DESKTOP_CORE}/t1", "msg done", status="queued")
        m_empty = client.post_message("human", f"core:{DESKTOP_CORE}/t2", "msg shell", status="queued")
        m_race = client.post_message("human", f"core:{DESKTOP_CORE}/t3", "msg race", status="queued")

        def _send_handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
            target = argv[-2]
            if target == "t3":
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "status_mismatch", "message": "t3 is working, not idle"}}),
                    stderr="",
                )
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        desktop_hc.send_handler = _send_handler
        res = drain_local_messages_once(client, hc_runner=desktop_hc)
        assert {m["id"] for m in res["delivered"]} == {m_done["id"], m_empty["id"]}
        assert res["deferred"] == 1

        # m_done and m_empty omitted --if idle; m_race kept attempts=0 after busy race.
        send_calls = [c for c in desktop_hc.calls if len(c) > 1 and c[1] == "send"]
        for call in send_calls:
            if call[-2] in ("t1", "t2"):
                assert "--if" not in call
            else:
                assert "--if" in call
        raced_row = app.state.store.get_message(m_race["id"])
        assert raced_row["status"] == "queued"
        assert raced_row["attempts"] == 0
    finally:
        client.close()


def test_drain_marks_exited_and_missing_local_terminals_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "exited", "state": "finished", "status": "exited"},
        ]
        m_fin = client.post_message("human", f"core:{DESKTOP_CORE}/t1", "to finished", status="queued")
        m_miss = client.post_message("human", f"core:{DESKTOP_CORE}/t99", "to missing", status="queued")

        res = drain_local_messages_once(client, hc_runner=desktop_hc)
        assert {m["id"] for m in res["failed"]} == {m_fin["id"], m_miss["id"]}
        for mid in (m_fin["id"], m_miss["id"]):
            row = app.state.store.get_message(mid)
            assert row["status"] == "failed"
            assert row["last_error"] == "target terminal exited"
    finally:
        client.close()


def test_drain_local_messages_bounces_to_live_sender_and_prevents_loops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for herdr-e6s.4: local drain closes bounce drift on exited/dead recipients."""
    _, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
            {"address": "t2", "name": "gone", "state": "finished", "exit_code": 0},
            {"address": "t3", "name": "vanished", "state": "live", "status": "idle"},
        ]

        def _send_handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
            target = argv[-2]
            if target == "t3":
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout=json.dumps({"error": {"kind": "not_found", "message": "t3 vanished"}}),
                    stderr="",
                )
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True}), stderr="")

        desktop_hc.send_handler = _send_handler

        m_fin = client.post_message(
            f"core:{DESKTOP_CORE}/t1",
            f"core:{DESKTOP_CORE}/t2",
            "ping finished",
            bead_id="bd-e6s4",
            project="herdr-app",
            from_agent="lead",
            to_agent="gone",
            status="queued",
        )
        m_dead_send = client.post_message(
            f"core:{DESKTOP_CORE}/t1",
            f"core:{DESKTOP_CORE}/t3",
            "ping vanished",
            bead_id="bd-e6s4",
            project="herdr-app",
            from_agent="lead",
            to_agent="vanished",
            status="queued",
        )
        m_bounce_loop = client.post_message(
            "watchdog",
            f"core:{DESKTOP_CORE}/t2",
            "[kind=report: terminal, do not reply with ack] Delivery failed: old (t9) exited.",
            bead_id="bd-e6s4",
            project="herdr-app",
            from_agent="watchdog",
            to_agent="gone",
            status="queued",
        )

        # Tick 1: fails m_fin (pre-send finished) and m_dead_send (not_found during hc_send) -> both bounce to t1
        res1 = drain_local_messages_once(client, hc_runner=desktop_hc)
        assert {m["id"] for m in res1["failed"]} == {m_fin["id"], m_dead_send["id"]}
        for mid in (m_fin["id"], m_dead_send["id"]):
            row = app.state.store.get_message(mid)
            assert row is not None
            assert row["status"] == "failed"
            assert row["bounced_to"] == f"core:{DESKTOP_CORE}/t1"

        bounces = [
            m
            for m in app.state.store.list_messages(to_addr=f"core:{DESKTOP_CORE}/t1", status="queued")
            if m["body"].startswith("[kind=report: terminal, do not reply with ack] Delivery failed:")
        ]
        assert len(bounces) == 2
        assert any("gone" in b["body"] and "ping finished" in b["body"] for b in bounces)
        assert any("vanished" in b["body"] and "ping vanished" in b["body"] for b in bounces)
        assert all(b["bead_id"] == "bd-e6s4" and b["project"] == "herdr-app" for b in bounces)

        # Tick 2: m_bounce_loop (queued behind m_fin on t2) fails without creating another bounce
        res2 = drain_local_messages_once(client, hc_runner=desktop_hc)
        assert [m["id"] for m in res2["failed"]] == [m_bounce_loop["id"]]
        loop_row = app.state.store.get_message(m_bounce_loop["id"])
        assert loop_row is not None
        assert loop_row["bounced_to"] == ""
        assert loop_row["last_error"] == "undeliverable: recipient exited"
    finally:
        client.close()


def test_drain_ignores_remote_sentinels_unresolved_and_future_backoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
        ]
        m_remote = client.post_message("human", f"core:{OTHER_CORE}/t1", "remote msg", status="queued")
        m_human = client.post_message(f"core:{DESKTOP_CORE}/t1", "human", "for human", status="queued")
        m_auto = client.post_message("automation", f"core:{OTHER_CORE}/t2", "for remote auto", status="queued")

        now = datetime.now(UTC)
        future_iso = (now + timedelta(seconds=60)).isoformat()
        m_backoff = app.state.store.post_message(
            from_addr="human",
            to_addr=f"core:{DESKTOP_CORE}/t1",
            body="backed off",
            status="queued",
            attempts=2,
            next_retry_at=future_iso,
        )

        # Insert an unresolved legacy row directly in SQLite to simulate pre-repair message.
        app.state.store._conn.execute(
            """
            INSERT INTO messages (
                id, from_addr, to_addr, bead_id, run_id, kind, mode, body, created_at,
                status, from_agent, to_agent, project, identity_state
            ) VALUES (?, ?, ?, '', '', 'request', 'send', ?, ?, 'queued', '', '', '', 'unresolved')
            """,
            ("unres-msg-1", "human", "", "legacy", now.isoformat()),
        )
        app.state.store._conn.commit()

        res = drain_local_messages_once(client, hc_runner=desktop_hc, now_ts=now)
        assert res["delivered"] == []
        assert res["failed"] == []
        assert res["deferred"] == 1  # m_backoff
        assert app.state.store.get_message(m_remote["id"])["status"] == "queued"
        assert app.state.store.get_message(m_human["id"])["status"] == "queued"
        assert app.state.store.get_message(m_auto["id"])["status"] == "queued"
        assert app.state.store.get_message(m_backoff["id"])["status"] == "queued"
        assert app.state.store.get_message("unres-msg-1")["status"] == "queued"
    finally:
        client.close()


def test_drain_pending_ack_retries_only_ack_without_resending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
        ]
        m1 = client.post_message("human", f"core:{DESKTOP_CORE}/t1", "deliver once", status="queued")

        orig_ack = client.ack_message
        ack_attempts = {"count": 0}

        def _flaky_ack(msg_id: str, **kwargs: Any) -> dict[str, Any]:
            ack_attempts["count"] += 1
            if ack_attempts["count"] <= 3:
                raise HubError(503, "temporary hub outage")
            return orig_ack(msg_id, **kwargs)

        monkeypatch.setattr(client, "ack_message", _flaky_ack)

        ticks = watch_local_messages(
            client,
            interval_sec=0.5,
            hc_runner=desktop_hc,
            sleep_fn=lambda _s: None,
            max_ticks=2,
        )
        assert len(ticks) == 2
        assert ticks[0]["delivered"] == []
        assert len(ticks[0]["errors"]) == 1
        # Tick 2 flushes pending ack without calling hc send a second time!
        assert [m["id"] for m in ticks[1]["delivered"]] == [m1["id"]]
        send_calls = [c for c in desktop_hc.calls if len(c) > 1 and c[1] == "send"]
        assert len(send_calls) == 1
        assert app.state.store.get_message(m1["id"])["status"] == "delivered"
    finally:
        client.close()


def test_cli_messages_drain_dry_run_execute_and_invalid_interval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg, app, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
        ]
        m1 = client.post_message("human", f"core:{DESKTOP_CORE}/t1", "hello mac", status="queued")

        rc_dry = cli.main(
            ["messages", "drain", "--dry-run", "--json"],
            cfg=cfg,
            hub_client=client,
            hc_runner=desktop_hc,
        )
        assert rc_dry == 0
        dry_out = json.loads(capsys.readouterr().out)
        assert dry_out["dry_run"] is True
        assert [q["id"] for q in dry_out["queued"]] == [m1["id"]]
        assert app.state.store.get_message(m1["id"])["status"] == "queued"

        rc_run = cli.main(
            ["messages", "drain", "--json"],
            cfg=cfg,
            hub_client=client,
            hc_runner=desktop_hc,
        )
        assert rc_run == 0
        run_out = json.loads(capsys.readouterr().out)
        assert [m["id"] for m in run_out["delivered"]] == [m1["id"]]

        rc_bad = cli.main(
            ["messages", "drain", "--watch", "--interval", "0.1", "--json"],
            cfg=cfg,
            hub_client=client,
            hc_runner=desktop_hc,
        )
        assert rc_bad == 1
        err_out = json.loads(capsys.readouterr().out)
        assert err_out["error"] == "invalid_interval"
    finally:
        client.close()


def test_watch_local_messages_survives_transient_tick_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, client, _, desktop_hc = _make_drain_env(tmp_path, monkeypatch)
    try:
        desktop_hc.ls_payload["terminals"] = [
            {"address": "t1", "name": "lead", "state": "live", "status": "idle"},
        ]
        m1 = client.post_message("human", f"core:{DESKTOP_CORE}/t1", "after outage", status="queued")

        orig_list = client.list_messages
        calls = {"n": 0}

        def _flaky_list(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise HubError(0, "network down")
            return orig_list(*args, **kwargs)

        monkeypatch.setattr(client, "list_messages", _flaky_list)
        errs: list[Exception] = []
        stop = threading.Event()
        ticks = watch_local_messages(
            client,
            interval_sec=0.5,
            hc_runner=desktop_hc,
            stop_event=stop,
            sleep_fn=lambda _s: None,
            max_ticks=2,
            on_error=errs.append,
        )
        assert len(errs) == 1
        assert len(ticks) == 1
        assert [m["id"] for m in ticks[0]["delivered"]] == [m1["id"]]
    finally:
        client.close()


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


def _run_drain_sh(
    args: list[str],
    *,
    env: dict[str, str],
    prepend_dirs: tuple[Path, ...] = (),
) -> subprocess.CompletedProcess[str]:
    bash_bin = _resolve_bash_bin()
    if bash_bin is None:
        pytest.skip("Git Bash not found")
    if prepend_dirs:
        cmd = [
            bash_bin,
            "-c",
            _BASH_PATH_BOOTSTRAP,
            "_",
            *(d.as_posix() for d in prepend_dirs),
            "--",
            INSTALL_DRAIN_SCRIPT.as_posix(),
            *args,
        ]
    else:
        cmd = [bash_bin, INSTALL_DRAIN_SCRIPT.as_posix(), *args]
    return subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def test_install_drain_service_darwin_and_linux(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_team = fake_bin / "team"
    _write_exec(fake_team, "#!/usr/bin/env bash\nexit 0\n")

    launchctl_log = tmp_path / "launchctl.log"
    _write_exec(
        fake_bin / "launchctl",
        f'#!/usr/bin/env bash\necho "$*" >> "{launchctl_log.as_posix()}"\nexit 0\n',
    )
    systemctl_log = tmp_path / "systemctl.log"
    _write_exec(
        fake_bin / "systemctl",
        f'#!/usr/bin/env bash\necho "$*" >> "{systemctl_log.as_posix()}"\nexit 0\n',
    )

    home_dir = tmp_path / "home"
    home_dir.mkdir()
    base_env = {
        **os.environ,
        "HOME": home_dir.as_posix(),
        "HERDR_TEAM_BIN": fake_team.as_posix(),
    }

    # 1. Darwin install & uninstall
    res_mac = _run_drain_sh(
        ["--interval", "5"],
        env={**base_env, "HERDR_DRAIN_OS": "Darwin"},
        prepend_dirs=(fake_bin,),
    )
    assert res_mac.returncode == 0, res_mac.stderr
    plist_path = home_dir / "Library" / "LaunchAgents" / "io.herdr.team-drain.plist"
    assert plist_path.is_file()
    if os.name != "nt":
        assert (plist_path.stat().st_mode & 0o777) == 0o600
    plist_data = plistlib.loads(plist_path.read_bytes())
    assert plist_data["Label"] == "io.herdr.team-drain"
    assert plist_data["ProgramArguments"] == [
        fake_team.as_posix(),
        "messages",
        "drain",
        "--watch",
        "--interval",
        "5",
    ]
    assert plist_data["RunAtLoad"] is True
    assert plist_data["KeepAlive"] is True
    mac_calls = launchctl_log.read_text(encoding="utf-8")
    assert "bootstrap gui/" in mac_calls

    res_mac_un = _run_drain_sh(
        ["--uninstall"],
        env={**base_env, "HERDR_DRAIN_OS": "Darwin"},
        prepend_dirs=(fake_bin,),
    )
    assert res_mac_un.returncode == 0, res_mac_un.stderr
    assert not plist_path.exists()

    # 2. Linux install & uninstall
    res_lin = _run_drain_sh(
        ["--interval", "7"],
        env={**base_env, "HERDR_DRAIN_OS": "Linux"},
        prepend_dirs=(fake_bin,),
    )
    assert res_lin.returncode == 0, res_lin.stderr
    unit_path = home_dir / ".config" / "systemd" / "user" / "herdr-team-drain.service"
    assert unit_path.is_file()
    unit_text = unit_path.read_text(encoding="utf-8")
    assert f"ExecStart={fake_team.as_posix()} messages drain --watch --interval 7" in unit_text
    lin_calls = systemctl_log.read_text(encoding="utf-8")
    assert "--user daemon-reload" in lin_calls
    assert "--user enable --now herdr-team-drain.service" in lin_calls

    res_lin_un = _run_drain_sh(
        ["--uninstall"],
        env={**base_env, "HERDR_DRAIN_OS": "Linux"},
        prepend_dirs=(fake_bin,),
    )
    assert res_lin_un.returncode == 0, res_lin_un.stderr
    assert not unit_path.exists()

    # 3. Invalid interval rejected
    res_bad = _run_drain_sh(
        ["--interval", "abc"],
        env={**base_env, "HERDR_DRAIN_OS": "Darwin", "HERDR_DRAIN_NO_LOAD": "1"},
        prepend_dirs=(fake_bin,),
    )
    assert res_bad.returncode == 2


def test_install_drain_service_sh_windows_delegation(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_team = fake_bin / "team"
    _write_exec(fake_team, "#!/usr/bin/env bash\nexit 0\n")

    pwsh_log = tmp_path / "pwsh.log"
    fake_pwsh = fake_bin / "pwsh"
    _write_exec(
        fake_pwsh,
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$@" >> "{pwsh_log.as_posix()}"\nexit 0\n',
    )

    env = {
        **os.environ,
        "HERDR_DRAIN_OS": "MINGW64_NT-10.0",
        "HERDR_DRAIN_NO_LOAD": "1",
        "HERDR_PWSH_BIN": fake_pwsh.as_posix(),
        "HERDR_TEAM_BIN": str(fake_team),
    }

    res_in = _run_drain_sh(["--interval", "7"], env=env)
    assert res_in.returncode == 0, res_in.stderr
    logged = pwsh_log.read_text(encoding="utf-8").splitlines()
    assert "-File" in logged
    assert str(INSTALL_DRAIN_PS1) in logged
    assert "-Interval" in logged
    assert logged[logged.index("-Interval") + 1] == "7"
    assert "-NoRegister" in logged
    assert "-TeamBin" in logged
    assert logged[logged.index("-TeamBin") + 1] == str(fake_team)
    assert "-Uninstall" not in logged

    pwsh_log.write_text("", encoding="utf-8")
    res_un = _run_drain_sh(["--uninstall"], env=env)
    assert res_un.returncode == 0, res_un.stderr
    logged_un = pwsh_log.read_text(encoding="utf-8").splitlines()
    assert "-Uninstall" in logged_un


def test_install_drain_service_ps1_runner_logging_and_uninstall(tmp_path: Path) -> None:
    pwsh_bin = shutil.which("pwsh")
    if not pwsh_bin:
        pytest.skip("pwsh not installed on host")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    if os.name == "nt":
        fake_team = fake_bin / "team.cmd"
        fake_team.write_text(
            "@echo off\r\necho stdout-args:%*\r\n(echo stderr-line)>&2\r\nexit /b 0\r\n",
            encoding="utf-8",
        )
    else:
        fake_team = fake_bin / "team"
        _write_exec(
            fake_team,
            '#!/usr/bin/env bash\necho "stdout-args:$*"\necho "stderr-line" >&2\nexit 0\n',
        )

    home_dir = tmp_path / "home"
    home_dir.mkdir()
    local_app_data = tmp_path / "localappdata"
    env = {
        **os.environ,
        "HOME": str(home_dir),
        "LOCALAPPDATA": str(local_app_data),
        "HERDR_TEAM_BIN": str(fake_team),
        "HERDR_DRAIN_NO_LOAD": "1",
    }

    # Install via sh Windows delegation using real pwsh
    res_in = _run_drain_sh(
        ["--interval", "6"],
        env={**env, "HERDR_DRAIN_OS": "Windows_NT", "HERDR_PWSH_BIN": Path(pwsh_bin).as_posix()},
    )
    assert res_in.returncode == 0, res_in.stderr
    runner_path = local_app_data / "herdr-team" / "drain-runner.ps1"
    log_path = local_app_data / "herdr-team" / "drain.log"
    assert runner_path.is_file()
    runner_text = runner_path.read_text(encoding="utf-8")
    assert str(fake_team) in runner_text
    assert str(log_path) in runner_text

    # Execute generated runner script and verify stdout+stderr capture into drain.log
    res_run = subprocess.run(
        [pwsh_bin, "-NoProfile", "-File", str(runner_path)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_run.returncode == 0, res_run.stderr
    assert log_path.is_file()
    log_text = log_path.read_text(encoding="utf-8")
    assert "messages drain --watch --interval 6" in log_text
    assert "stdout-args:messages drain --watch --interval 6" in log_text
    assert "stderr-line" in log_text

    # Uninstall removes runner script
    res_un = subprocess.run(
        [pwsh_bin, "-NoProfile", "-File", str(INSTALL_DRAIN_PS1), "-Uninstall"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_un.returncode == 0, res_un.stderr
    assert not runner_path.exists()

    # Invalid interval rejected
    res_bad = subprocess.run(
        [pwsh_bin, "-NoProfile", "-File", str(INSTALL_DRAIN_PS1), "-Interval", "0.1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad.returncode == 2


@pytest.mark.parametrize(
    ("interval_raw", "expected_ok"),
    [
        ("abc", False),
        ("0", False),
        ("0.0", False),
        ("0.1", False),
        ("0.49", False),
        ("-1", False),
        ("inf", False),
        ("nan", False),
        ("9" * 400, False),
        ("0.5", True),
        ("0.50", True),
        ("5", True),
    ],
)
def test_install_drain_interval_parity_matrix(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    interval_raw: str,
    expected_ok: bool,
) -> None:
    """F-028: POSIX (Darwin + Linux), PowerShell, and drain CLI enforce the exact >= 0.5 finite contract."""
    from herdr_team.commands.messages import _MIN_DRAIN_INTERVAL_SEC

    assert _MIN_DRAIN_INTERVAL_SEC == 0.5

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_team = fake_bin / "team"
    _write_exec(fake_team, "#!/usr/bin/env bash\nexit 0\n")

    # 1. CLI parity (anchored to _MIN_DRAIN_INTERVAL_SEC)
    cli_cfg = TeamConfig(hub_url="http://127.0.0.1:8421", hub_token_file=str(tmp_path / "missing-tok"))
    try:
        cli_rc = cli.main(["messages", "drain", "--watch", "--interval", interval_raw, "--json"], cfg=cli_cfg)
    except SystemExit as exc:
        cli_rc = int(exc.code) if isinstance(exc.code, int) else 2
    cli_captured = capsys.readouterr()
    cli_out = f"{cli_captured.out}\n{cli_captured.err}".lower()
    if expected_ok:
        # Watch fails only later on missing token/config, not interval validation.
        assert "invalid_interval" not in cli_out
        assert "invalid --interval" not in cli_out
    else:
        assert cli_rc in (1, 2)
        assert ("invalid_interval" in cli_out) or ("--interval" in cli_out)

    # 2. POSIX installer parity across Darwin and Linux with zero writes on invalid values
    for os_name in ("Darwin", "Linux"):
        home_dir = tmp_path / f"home-{os_name}"
        home_dir.mkdir(exist_ok=True)
        env = {
            **os.environ,
            "HOME": str(home_dir),
            "XDG_CONFIG_HOME": str(home_dir / ".config"),
            "HERDR_DRAIN_OS": os_name,
            "HERDR_DRAIN_NO_LOAD": "1",
            "HERDR_TEAM_BIN": str(fake_team),
        }
        res_sh = _run_drain_sh(["--interval", interval_raw], env=env, prepend_dirs=(fake_bin,))
        if expected_ok:
            assert res_sh.returncode == 0, f"{os_name} {interval_raw!r}: {res_sh.stderr}"
        else:
            assert res_sh.returncode == 2, f"{os_name} {interval_raw!r}: rc={res_sh.returncode} out={res_sh.stdout}"
            assert list(home_dir.rglob("*")) == []

    # 3. PowerShell installer parity when pwsh is available
    pwsh_bin = shutil.which("pwsh")
    if pwsh_bin:
        ps_home = tmp_path / "home-ps"
        ps_data = tmp_path / "data-ps"
        ps_home.mkdir()
        env_ps = {
            **os.environ,
            "HOME": str(ps_home),
            "LOCALAPPDATA": str(ps_data),
            "HERDR_TEAM_BIN": str(fake_team),
            "HERDR_DRAIN_NO_LOAD": "1",
        }
        res_ps = subprocess.run(
            [pwsh_bin, "-NoProfile", "-File", str(INSTALL_DRAIN_PS1), "-Interval", interval_raw, "-NoRegister"],
            env=env_ps,
            capture_output=True,
            text=True,
            check=False,
        )
        if expected_ok:
            assert res_ps.returncode == 0, f"pwsh {interval_raw!r}: {res_ps.stderr}"
        else:
            assert res_ps.returncode == 2, f"pwsh {interval_raw!r}: rc={res_ps.returncode}"
            assert not ps_data.exists()
