"""Pytest wrapper that runs all Herdr JS regression suites via Node."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_JS_SUITES = (
    "test_mod_auto_reconcile.mjs",
    "test_mod_bead_deps_handoffs_leases.mjs",
    "test_mod_bead_detail_and_gates.mjs",
    "test_mod_board_columns.mjs",
    "test_mod_board_projects.mjs",
    "test_mod_budget_radar.mjs",
    "test_mod_bulk_select.mjs",
    "test_mod_capability_permissions.mjs",
    "test_mod_ci_chains.mjs",
    "test_mod_classifier.mjs",
    "test_mod_config.mjs",
    "test_mod_config_states_and_errors.mjs",
    "test_mod_exit_tabs_and_window_chrome.mjs",
    "test_mod_harness.mjs",
    "test_mod_inbox_attention_drafts.mjs",
    "test_mod_inbox_filters_and_send.mjs",
    "test_mod_inbox_focus_queue.mjs",
    "test_mod_inbox_lead_suppression.mjs",
    "test_mod_inbox_prompt_cards.mjs",
    "test_mod_inbox_queue_delivery.mjs",
    "test_mod_jira_import.mjs",
    "test_mod_merge_queue.mjs",
    "test_mod_models.mjs",
    "test_mod_optimistic.mjs",
    "test_mod_optimistic_room_review.mjs",
    "test_mod_overview_and_dropdowns.mjs",
    "test_mod_path_picker_and_palette.mjs",
    "test_mod_port_forward.mjs",
    "test_mod_powerups.mjs",
    "test_mod_remote_files.mjs",
    "test_mod_render_perf.mjs",
    "test_mod_render_perf_indexes.mjs",
    "test_mod_request_timeouts.mjs",
    "test_mod_review_cockpit.mjs",
    "test_mod_room_drawer.mjs",
    "test_mod_room_shells.mjs",
    "test_mod_runbooks.mjs",
    "test_mod_screenshots.mjs",
    "test_mod_searchable_lists.mjs",
    "test_mod_session_map.mjs",
    "test_mod_shepherd_copilot.mjs",
    "test_mod_shepherd_views.mjs",
    "test_mod_sidebar_filters_and_views.mjs",
    "test_mod_sse_events.mjs",
    "test_mod_studio_agent_editor.mjs",
    "test_mod_studio_automations.mjs",
    "test_mod_studio_create_temp.mjs",
    "test_mod_studio_editors_and_state.mjs",
    "test_mod_team_load_and_titles.mjs",
    "test_mod_team_member_overrides.mjs",
    "test_mod_temps_cleanup.mjs",
    "test_mod_temps_overview.mjs",
    "test_mod_timeline.mjs",
    "test_mod_tooltips_audit.mjs",
    "test_mod_transport.mjs",
    "test_mod_ui.mjs",
    "test_mod_ui_hydration_and_races.mjs",
    "test_mod_ui_identity.mjs",
    "test_mod_ui_snapshot_and_api.mjs",
    "test_mod_ui_worker_cards.mjs",
    "test_mod_views_panels.mjs",
    "test_mod_voice_agent.mjs",
    "test_mod_window_labels.mjs",
)


def test_herdr_mod_ui_regression_suite() -> None:
    node_bin = shutil.which("node")
    assert node_bin is not None, "node executable not found on PATH"

    tests_dir = REPO_ROOT / "tests"
    discovered = sorted(tests_dir.glob("test_mod_*.mjs"))
    discovered_names = {p.name for p in discovered}
    for name in EXPECTED_JS_SUITES:
        assert name in discovered_names, f"missing JS test file: {tests_dir / name}"

    for suite_path in discovered:
        src = suite_path.read_text(encoding="utf-8")
        assert "_herdr_loader.mjs" in src or "_mod_test_helpers.mjs" in src or "_node_test_setup.mjs" in src, (
            f"{suite_path.name} must import _herdr_loader.mjs, _mod_test_helpers.mjs, or _node_test_setup.mjs"
        )

    concurrency_args = ["--test-concurrency=4"] if os.name == "nt" else []
    proc = subprocess.run(
        [node_bin, "--test", "--test-timeout=20000", *concurrency_args, *[str(p) for p in discovered]],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, (
        f"node --test exited with {proc.returncode}\n--- STDOUT ---\n{proc.stdout}\n--- STDERR ---\n{proc.stderr}"
    )
