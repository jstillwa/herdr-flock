#!/usr/bin/env python3
"""One-time idempotent migration from bare stage labels to namespaced `stage:*` labels.

Dry-run by default; pass `--apply` to mutate issues via `bd serve`.
Scans all issues across all projects (`herdr-app`, `cloaks-in-the-dark`, and
beads with no `project:*` label).

Rules:
- Closed beads (`status == "closed"`): remove all `stage:*` and bare legacy
  stage labels (`review`, `failed`, `needs-human`) so no closed bead keeps
  a stage label.
- Non-closed beads: replace bare legacy stage labels (`review`, `failed`,
  `needs-human`) with `stage:review`, `stage:failed`, `stage:needs-human`
  (adding `stage:<lbl>` only if not already present).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_SRC = Path(__file__).resolve().parent.parent / "src"
if str(REPO_SRC) not in sys.path:
    sys.path.insert(0, str(REPO_SRC))

from herdr_team.beads import BeadsError, BeadsHttpClient  # noqa: E402
from herdr_team.commands._common import (  # noqa: E402
    LEGACY_STAGE_LABELS,
    is_reserved_stage_label,
    open_bd_client,
)
from herdr_team.config import load_config  # noqa: E402


def plan_bead_stage_migration(bead: dict[str, Any]) -> dict[str, Any] | None:
    """Return the label migration plan for a single bead, or None if no changes are needed."""
    labels = [str(lbl).strip() for lbl in (bead.get("labels") or ()) if str(lbl).strip()]
    label_set = set(labels)
    status = str(bead.get("status") or "").strip()

    add_labels: list[str] = []
    remove_labels: list[str] = []

    if status == "closed":
        for lbl in labels:
            if is_reserved_stage_label(lbl) and lbl not in remove_labels:
                remove_labels.append(lbl)
    else:
        for lbl in labels:
            if lbl in LEGACY_STAGE_LABELS:
                if lbl not in remove_labels:
                    remove_labels.append(lbl)
                target = f"stage:{lbl}"
                if target not in label_set and target not in add_labels:
                    add_labels.append(target)

    if not add_labels and not remove_labels:
        return None

    project = ""
    for lbl in labels:
        if lbl.startswith("project:"):
            project = lbl.split(":", 1)[1].strip()
            break

    return {
        "bead_id": str(bead.get("id") or ""),
        "status": status,
        "project": project,
        "add_labels": add_labels,
        "remove_labels": remove_labels,
    }


def migrate_stage_labels(
    bd_client: BeadsHttpClient | Any,
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """Scan all beads across all projects and preview or apply stage-label migration."""
    issues = bd_client.list_issues(all_issues=True)
    changes: list[dict[str, Any]] = []
    for bead in issues:
        plan = plan_bead_stage_migration(bead)
        if plan is not None:
            changes.append(plan)

    applied = 0
    errors: list[dict[str, str]] = []
    if apply:
        for plan in changes:
            patch: dict[str, Any] = {}
            if plan["add_labels"]:
                patch["add_labels"] = plan["add_labels"]
            if plan["remove_labels"]:
                patch["remove_labels"] = plan["remove_labels"]
            try:
                bd_client.update_issue(plan["bead_id"], actor="stage-migration", **patch)
                applied += 1
            except BeadsError as exc:
                errors.append({"bead_id": plan["bead_id"], "error": str(exc)})

    return {
        "dry_run": not apply,
        "scanned": len(issues),
        "planned": len(changes),
        "applied": applied,
        "unchanged": len(issues) - len(changes),
        "changes": changes,
        "errors": errors,
    }


def _format_summary(report: dict[str, Any]) -> str:
    mode = "DRY-RUN" if report["dry_run"] else "APPLIED"
    lines = [
        (
            f"[{mode}] scanned={report['scanned']} planned={report['planned']} "
            f"applied={report['applied']} unchanged={report['unchanged']} errors={len(report['errors'])}"
        )
    ]
    for ch in report["changes"]:
        proj = ch["project"] or "(none)"
        add_s = ",".join(ch["add_labels"]) or "-"
        rem_s = ",".join(ch["remove_labels"]) or "-"
        lines.append(f"  {ch['bead_id']} [{ch['status']}] project={proj}: +{add_s} -{rem_s}")
    for err in report["errors"]:
        lines.append(f"  ERROR {err['bead_id']}: {err['error']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate legacy bare stage labels (review/failed/needs-human) to stage:* labels.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply changes to bd serve (default is dry-run).",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to herdr-team config.toml (optional).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON output.",
    )
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    with open_bd_client(cfg) as bd_client:
        report = migrate_stage_labels(bd_client, apply=bool(args.apply))

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(_format_summary(report))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
