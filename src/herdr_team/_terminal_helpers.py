"""Pure terminal snapshot, status, and path helper functions."""

from __future__ import annotations

from typing import Any

from herdr_team.identity import IDENTITY_VERSION, is_canonical_machine


def normalize_repo_path(raw: str) -> str:
    """Normalize a repo or working-directory path for exact comparison."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    if cleaned == "/":
        return "/"
    return cleaned.rstrip("/") or "/"


def is_live_terminal(term: dict[str, Any]) -> bool:
    """Return True if a terminal entry represents a live (non-finished/exited) session."""
    if not isinstance(term, dict):
        return False
    state = str(term.get("state") or "").strip().lower()
    if state and state != "live":
        return False
    status = str(term.get("status") or "").strip().lower()
    return status != "exited"


def extract_status(term: dict[str, Any]) -> tuple[str, int, str]:
    """Extract normalized (status, turn, report_msg) from an hc terminal entry."""
    if not isinstance(term, dict):
        return "", 0, ""
    raw_status = term.get("status")
    if isinstance(raw_status, dict):
        term_status = str(raw_status.get("state") or raw_status.get("status") or "").strip().lower()
    else:
        term_status = str(raw_status or "").strip().lower()

    report = term.get("report")
    report_msg = ""
    if isinstance(report, dict):
        report_msg = str(report.get("msg") or "").strip()
        if not term_status:
            term_status = str(report.get("state") or "").strip().lower()

    raw_turn = term.get("turn")
    if isinstance(raw_turn, bool) or raw_turn is None:
        term_turn = 0
    else:
        try:
            term_turn = int(raw_turn)
        except (TypeError, ValueError):
            term_turn = 0

    return term_status, term_turn, report_msg


def format_terminal_addr(raw_addr: str, on_machine: str | None) -> str:
    """Qualify a bare terminal address with its remote machine prefix when needed."""
    addr = (raw_addr or "").strip()
    if not addr:
        return ""
    if on_machine and on_machine != "local" and "/" not in addr:
        return f"{on_machine}/{addr}"
    return addr


def _iter_snapshot_machines(snapshot: dict[str, Any]) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    use_id = snapshot.get("identity_version") == IDENTITY_VERSION
    for entry in snapshot.get("machines") or []:
        if isinstance(entry, dict):
            raw_id = str(entry.get("id") or entry.get("machine") or "").strip()
            name = raw_id if (use_id and is_canonical_machine(raw_id)) else str(entry.get("name") or "").strip()
            if name:
                out.append((name, entry.get("state")))
        elif isinstance(entry, str) and entry.strip():
            out.append((entry.strip(), None))
    return out


def visible_machines_from_snapshot(
    snapshot: dict[str, Any],
    default_local: str = "local",
) -> tuple[str, set[str]]:
    """Return (local_machine, visible_machines) from an `hc ls --all --json` snapshot."""
    local_machine = str(snapshot.get("local_machine") or "").strip() or (default_local or "local").strip() or "local"
    visible = {local_machine}
    for name, state in _iter_snapshot_machines(snapshot):
        if state is None or state == "connected":
            visible.add(name)
    return local_machine, visible


def infer_local_machine_for_snapshot(
    snapshot: dict[str, Any],
    *,
    hub_machine: str = "local",
    hostname: str | None = None,
) -> str:
    """Return explicit observer/local machine from snapshot without hostname guessing."""
    del hub_machine, hostname
    existing = str(snapshot.get("observer_machine") or snapshot.get("local_machine") or "").strip()
    return existing or "local"


def terminal_machine(
    term: dict[str, Any],
    snapshot_local: str = "",
    run_row: dict[str, Any] | None = None,
    *,
    default_machine: str = "local",
) -> str:
    """Determine normalized machine label ('local' or remote machine name) for a terminal."""
    for source in (run_row, term):
        if source and source.get("machine"):
            m = str(source["machine"]).strip()
            return "local" if m in ("", "local") else m
    addr = str(term.get("address") or "").strip()
    if "/" in addr:
        prefix = addr.split("/", 1)[0].strip()
        if prefix == "local" or (snapshot_local and prefix == snapshot_local):
            return "local"
        return prefix or default_machine
    return default_machine


def local_send_addr(term_or_addr: dict[str, Any] | str, hub_machine: str = "") -> str:
    """Strip `<hub_machine>/` prefix when targeting a terminal on the hub machine."""
    addr = (
        str(term_or_addr.get("address") or "").strip()
        if isinstance(term_or_addr, dict)
        else str(term_or_addr or "").strip()
    )
    eff_hub = (hub_machine or "").strip()
    if addr and eff_hub and addr.startswith(f"{eff_hub}/"):
        return addr[len(eff_hub) + 1 :]
    return addr
