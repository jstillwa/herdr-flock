"""Repository-wide architecture layering, single-definition, cold-import, and mod contract checks."""

from __future__ import annotations

import ast
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_toml_js_default_config_matches_python_defaults() -> None:
    from herdr_team.config import TeamConfig, config_to_dict

    node_bin = shutil.which("node")
    assert node_bin is not None, "node executable not found on PATH"
    loader_uri = (REPO_ROOT / "tests" / "_herdr_loader.mjs").as_uri()
    toml_uri = (REPO_ROOT / "herdr" / "mods" / "team" / "toml.js").as_uri()
    probe = (
        f"import {loader_uri!r}; "
        f"const {{ defaultConfig }} = await import({toml_uri!r}); "
        "process.stdout.write(JSON.stringify(defaultConfig()));"
    )
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    js_defaults = json.loads(proc.stdout)
    py_defaults = config_to_dict(TeamConfig(), include_token_status=False)
    assert js_defaults == py_defaults


def test_single_utc_iso_definition_outside_hub() -> None:
    from herdr_team import _delivery_helpers, activity, delivery, identity, models, summaries
    from herdr_team.commands import complete
    from herdr_team.core import time as core_time
    from herdr_team.hub import identity_repairs as hub_identity_repairs

    assert identity._utc_iso is core_time.utc_iso
    assert hub_identity_repairs._utc_iso is core_time.utc_iso
    assert models._utc_iso is core_time.utc_iso
    assert activity._utc_iso is core_time.utc_iso
    assert summaries._utc_iso is core_time.utc_iso
    assert complete._utc_iso is core_time.utc_iso
    assert _delivery_helpers._format_utc_iso is core_time.utc_iso
    assert _delivery_helpers._normalize_utc is core_time.normalize_utc
    assert delivery._format_utc_iso is core_time.utc_iso
    assert delivery._normalize_utc is core_time.normalize_utc
    assert delivery._parse_iso_utc is core_time.parse_iso

    utc_iso_defs = []
    for path in sorted((REPO_ROOT / "src" / "herdr_team").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if re.search(r"^def _?(?:format_)?utc_iso\b", text, re.MULTILINE):
            utc_iso_defs.append(path.relative_to(REPO_ROOT).as_posix())
    assert utc_iso_defs == ["src/herdr_team/core/time.py"]


def test_single_atomic_writer_definition() -> None:
    mkstemp_sites = []
    for path in sorted((REPO_ROOT / "src" / "herdr_team").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "mkstemp(" in text:
            mkstemp_sites.append(path.relative_to(REPO_ROOT).as_posix())
    assert mkstemp_sites == ["src/herdr_team/core/atomic_io.py"]


def _discover_known_modules(pkg_root: Path) -> set[str]:
    known: set[str] = {"herdr_team"}
    for path in pkg_root.rglob("*.py"):
        rel_parts = path.relative_to(pkg_root).with_suffix("").parts
        if rel_parts[-1] == "__init__":
            rel_parts = rel_parts[:-1]
        for end in range(1, len(rel_parts) + 1):
            known.add(".".join(["herdr_team", *rel_parts[:end]]))
    return known


def _find_import_layer_violations(
    rel: str,
    source: str,
    *,
    known_modules: set[str],
    allowed_domain_deferred: set[tuple[str, str]],
) -> tuple[list[str], list[str], list[str], list[str]]:
    core_violations: list[str] = []
    hub_violations: list[str] = []
    cmd_violations: list[str] = []
    domain_violations: list[str] = []

    tree = ast.parse(source, filename=rel)
    is_core = rel.startswith("core/")
    is_hub = rel.startswith("hub/") or rel == "hub_server.py"
    is_cmd = rel.startswith("commands/") or rel == "cli.py"
    is_domain = not is_core and not is_hub and not is_cmd and rel not in ("__init__.py", "hub_client.py")

    for node in ast.walk(tree):
        mods: list[str] = []
        if isinstance(node, ast.ImportFrom):
            base_mod = ""
            if node.level > 0:
                parts = rel.split("/")[:-1]
                up = node.level - 1
                base = parts[: len(parts) - up] if up <= len(parts) else []
                prefix = ".".join(["herdr_team", *base])
                base_mod = f"{prefix}.{node.module}" if node.module else prefix
            elif node.module:
                base_mod = node.module
            if base_mod:
                mods.append(base_mod)
            for alias in node.names:
                if alias.name == "*":
                    continue
                candidate = f"{base_mod}.{alias.name}" if base_mod else alias.name
                if candidate in known_modules:
                    mods.append(candidate)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                mods.append(alias.name)
        else:
            continue

        for mod in mods:
            if not mod.startswith("herdr_team"):
                continue
            loc = f"{rel}:{node.lineno} -> {mod}"
            if is_core:
                if mod != "herdr_team.core" and not mod.startswith("herdr_team.core."):
                    core_violations.append(loc)
            elif is_hub:
                if mod == "herdr_team.commands" or mod.startswith("herdr_team.commands.") or mod == "herdr_team.cli":
                    hub_violations.append(loc)
            elif is_cmd:
                if mod == "herdr_team.hub" or mod.startswith("herdr_team.hub.") or mod == "herdr_team.hub_server":
                    cmd_violations.append(loc)
            elif (
                is_domain
                and (
                    mod in ("herdr_team.hub", "herdr_team.hub_server", "herdr_team.commands", "herdr_team.cli")
                    or mod.startswith(("herdr_team.hub.", "herdr_team.commands."))
                )
                and (rel, mod) not in allowed_domain_deferred
            ):
                domain_violations.append(loc)

    return core_violations, hub_violations, cmd_violations, domain_violations


def test_import_direction_layering() -> None:
    pkg_root = REPO_ROOT / "src" / "herdr_team"
    known_modules = _discover_known_modules(pkg_root)
    core_violations: list[str] = []
    hub_violations: list[str] = []
    cmd_violations: list[str] = []
    domain_violations: list[str] = []
    allowed_domain_deferred: set[tuple[str, str]] = {
        ("ci_loop.py", "herdr_team.hub.delivery"),
        ("dispatch.py", "herdr_team.hub.delivery"),
        ("_runbook_ops.py", "herdr_team.commands.teams"),
    }

    for path in sorted(pkg_root.rglob("*.py")):
        rel = path.relative_to(pkg_root).as_posix()
        c_v, h_v, cmd_v, d_v = _find_import_layer_violations(
            rel,
            path.read_text(encoding="utf-8"),
            known_modules=known_modules,
            allowed_domain_deferred=allowed_domain_deferred,
        )
        core_violations.extend(c_v)
        hub_violations.extend(h_v)
        cmd_violations.extend(cmd_v)
        domain_violations.extend(d_v)

    assert not core_violations, "core imports non-core modules:\n" + "\n".join(core_violations)
    assert not hub_violations, "hub imports commands/cli modules:\n" + "\n".join(hub_violations)
    assert not cmd_violations, "commands import hub modules:\n" + "\n".join(cmd_violations)
    assert not domain_violations, "domain imports hub/commands modules:\n" + "\n".join(domain_violations)


def test_import_direction_layering_catches_package_level_submodule_imports() -> None:
    pkg_root = REPO_ROOT / "src" / "herdr_team"
    known_modules = _discover_known_modules(pkg_root)

    _, hub_v1, _, _ = _find_import_layer_violations(
        "hub/sample.py",
        "from herdr_team import commands\n",
        known_modules=known_modules,
        allowed_domain_deferred=set(),
    )
    assert hub_v1 == ["hub/sample.py:1 -> herdr_team.commands"]

    _, hub_v2, _, _ = _find_import_layer_violations(
        "hub/sample.py",
        "from .. import commands as cmds\n",
        known_modules=known_modules,
        allowed_domain_deferred=set(),
    )
    assert hub_v2 == ["hub/sample.py:1 -> herdr_team.commands"]

    _, _, cmd_v, _ = _find_import_layer_violations(
        "commands/sample.py",
        "from herdr_team import hub\n",
        known_modules=known_modules,
        allowed_domain_deferred=set(),
    )
    assert cmd_v == ["commands/sample.py:1 -> herdr_team.hub"]

    _, _, _, dom_v = _find_import_layer_violations(
        "sample_domain.py",
        "from . import hub, commands\n",
        known_modules=known_modules,
        allowed_domain_deferred=set(),
    )
    assert dom_v == [
        "sample_domain.py:1 -> herdr_team.hub",
        "sample_domain.py:1 -> herdr_team.commands",
    ]


def test_codex_trust_snippet_reuses_config_toml_str() -> None:
    from herdr_team import _worktree_trust, config

    for snippet in _worktree_trust.SNIPPETS.values():
        ast.parse(snippet)
    assert "0xD800 <= code <= 0xDFFF" in _worktree_trust._CODEX_TRUST_PY_SNIPPET
    assert "code > 0xFFFF" in _worktree_trust._CODEX_TRUST_PY_SNIPPET
    raw = (REPO_ROOT / "src" / "herdr_team" / "_worktree_trust.py").read_text(encoding="utf-8")
    assert "def _toml_str" not in raw
    assert "mkstemp(" not in raw
    assert config._toml_str('a"b\\c\U0001f600') == '"a\\"b\\\\c\\U0001f600"'


@pytest.mark.parametrize(
    "module",
    [
        "herdr_team.core",
        "herdr_team.core.errors",
        "herdr_team.core.time",
        "herdr_team.core.stage_labels",
        "herdr_team.core.atomic_io",
        "herdr_team.core.diag_log",
        "herdr_team.hub",
        "herdr_team.hub.logging_setup",
        "herdr_team.hub.runtime",
        "herdr_team.hub_server",
        "herdr_team.hub.http",
        "herdr_team.hub.roster_loader",
        "herdr_team.hub.webhook_catalog",
        "herdr_team.hub.migrations",
        "herdr_team.hub.db",
        "herdr_team.hub.core_repo",
        "herdr_team.hub.store_core",
        "herdr_team.hub.store_runs",
        "herdr_team.hub.store_runs_watchdog",
        "herdr_team.hub.store_questions",
        "herdr_team.hub.store_leases",
        "herdr_team.hub.store_messages",
        "herdr_team.hub.store_messages_delivery",
        "herdr_team.hub.store_automations",
        "herdr_team.hub.store_context_rules",
        "herdr_team.hub.store_wave",
        "herdr_team.hub.store_chains",
        "herdr_team.hub.store_webhooks",
        "herdr_team.hub.store_webhook_events",
        "herdr_team.hub.store_merge_queue",
        "herdr_team.hub.store_copilot",
        "herdr_team.hub.store_runbooks",
        "herdr_team.hub.store_state",
        "herdr_team.hub.store_bead_watch",
        "herdr_team.hub._reconciler_watchdog",
        "herdr_team.hub.identity_repairs",
        "herdr_team.cli",
        "herdr_team.runbooks",
        "herdr_team._runbook_ops",
        "herdr_team.hub_client",
        "herdr_team._hub_client_base",
        "herdr_team._hub_client_core",
        "herdr_team._hub_client_automation",
        "herdr_team._hub_client_ops",
        "herdr_team.commands.doctor",
        "herdr_team.commands.logs",
        "herdr_team.commands.messaging",
        "herdr_team.commands.upgrade",
        "herdr_team._config_upgrade",
        "herdr_team._install_meta",
        "herdr_team._mod_installer",
        "herdr_team._upgrade_client",
        "herdr_team._upgrade_server",
        "herdr_team._upgrade_server_scripts",
        "herdr_team.updates",
        "herdr_team.hub.routes.updates",
        "herdr_team.activity",
        "herdr_team.terminals",
        "herdr_team.identity",
        "herdr_team.herdr",
        "herdr_team.agents",
        "herdr_team.delivery",
        "herdr_team.dispatch",
    ],
)
def test_entry_points_import_cold(module: str) -> None:
    # A fresh interpreter catches import cycles that pytest's shared module cache hides
    # (team-hub crashed at startup on a runbooks -> commands -> hub cycle).
    proc = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, check=False, timeout=60
    )
    assert proc.returncode == 0, proc.stderr[-2000:]


def test_split_module_reexports_and_migrations_order() -> None:
    from herdr_team import (
        _hub_client_automation,
        _hub_client_base,
        _hub_client_core,
        _hub_client_ops,
        _runbook_ops,
        activity,
        agents,
        dispatch,
        herdr,
        hub_client,
        identity,
        runbooks,
        terminals,
    )
    from herdr_team.commands import doctor, messaging
    from herdr_team.hub import (
        _reconciler_watchdog,
        core_repo,
        db,
        http,
        identity_repairs,
        migrations,
        roster_loader,
        store_automations,
        store_bead_watch,
        store_chains,
        store_context_rules,
        store_copilot,
        store_core,
        store_leases,
        store_merge_queue,
        store_messages,
        store_questions,
        store_runbooks,
        store_runs,
        store_runs_watchdog,
        store_state,
        store_wave,
        store_webhook_events,
        store_webhooks,
        webhook_catalog,
    )

    assert not (REPO_ROOT / "src" / "herdr_team" / "hub" / "helpers.py").exists()
    assert not (REPO_ROOT / "src" / "herdr_team" / "hub" / "store_ci_loops.py").exists()
    assert not (REPO_ROOT / "src" / "herdr_team" / "hub" / "store_launch_batches.py").exists()
    for removed_client_mixin in (
        "_hub_client_chains.py",
        "_hub_client_copilot.py",
        "_hub_client_leases.py",
        "_hub_client_merge_queue.py",
        "_hub_client_resources.py",
        "_hub_client_runbooks.py",
        "_hub_client_wave.py",
    ):
        assert not (REPO_ROOT / "src" / "herdr_team" / removed_client_mixin).exists()

    expected_attrs = {
        http: (
            "_read_bounded_body",
            "_parse_json_object",
            "_parse_lease_sec",
            "validate_chosen_json",
            "_etag_matches",
        ),
        roster_loader: (
            "_read_roster_files",
            "_load_readonly_file_teams",
            "_cached_builtin_runbooks",
            "_load_readonly_file_runbooks",
            "_list_agent_entries",
            "_agent_payload",
        ),
        webhook_catalog: (
            "_WEBHOOK_EVENT_STATUSES",
            "_WEBHOOK_SLUG_RE",
            "_WEBHOOK_PUBLIC_COLS",
            "_sanitize_webhook_event_label",
            "_resolve_webhook_event_metadata",
            "_render_webhook_prompt",
        ),
        migrations: (
            "MIGRATIONS",
            "LATEST_SCHEMA_VERSION",
            "run_migrations",
            "_migration_1_base_schema",
            "_migration_20_shepherd_lease",
            "_migration_29_runbooks",
        ),
        db: ("HubDatabase", "row_identity_state"),
        core_repo: ("CoreRepo",),
        store_core: ("HubStore", "HubDatabase"),
        store_runs: ("RunsRepo", "DEFAULT_CRASH_REARM_COOLDOWN_SEC", "_UNSET", "_in_crash_cooldown", "row_to_run"),
        store_runs_watchdog: ("RunsWatchdogRepo",),
        store_questions: ("QuestionsRepo",),
        store_leases: ("LeasesRepo",),
        store_messages: ("MessagesRepo",),
        store_automations: ("AutomationsRepo",),
        store_context_rules: ("ContextRulesRepo",),
        store_wave: ("validate_wave_merge_into", "validate_wave_max_concurrent_runs"),
        store_chains: ("ChainsRepo", "_CHAIN_RUN_STATUSES"),
        store_webhooks: ("WebhooksRepo",),
        store_webhook_events: ("WebhookEventsRepo",),
        store_merge_queue: ("MergeQueueRepo", "compute_merge_repo_key"),
        store_copilot: ("CopilotRepo", "VALID_COPILOT_KINDS", "VALID_COPILOT_STATUSES", "VALID_TRIAGE_ACTIONS"),
        store_runbooks: ("RunbooksRepo",),
        store_state: ("StateRepo",),
        store_bead_watch: ("BeadWatchRepo",),
        _reconciler_watchdog: (
            "evaluate_run_watchdog",
            "coalesce_and_dispatch_watchdog_notices",
            "_prepare_lead_watchdog_notice",
            "_bead_has_open_children",
        ),
        identity_repairs: (
            "build_auto_repair_proposals",
            "evaluate_repair_plan",
            "apply_repair_plan",
            "rebuild_queue_targets",
            "quarantine_legacy_identities",
        ),
        _runbook_ops: ("preview_runbook", "launch_runbook", "save_epic_as_runbook"),
        runbooks: (
            "RunbookTemplate",
            "runbook_from_dict",
            "runbook_to_dict",
            "parse_runbook_yaml",
            "runbook_to_yaml",
            "load_runbook",
            "list_runbooks",
            "save_runbook",
            "compute_runbook_progress",
        ),
        doctor: ("run_doctor", "_check_mod", "_check_trust_files", "_check_hc", "register"),
        messaging: ("send_message", "ask_question", "answer_question", "register"),
        activity: (
            "probe_terminals_activity",
            "classify_descendants",
            "detect_pi_subagents",
            "detect_claude_open_subagents",
        ),
        terminals: (
            "TerminalIndex",
            "normalize_repo_path",
            "extract_status",
            "match_run_by_terminal",
            "resolve_message_target",
        ),
        identity: (
            "IdentityContext",
            "IdentityCache",
            "is_canonical_machine",
            "is_canonical_terminal",
            "validate_run_identity",
            "validate_snapshot_envelope",
            "_utc_iso",
        ),
        herdr: (
            "build_harness_argv",
            "compute_effective_permissions",
            "compute_effective_permissions_for_profile",
            "compute_effective_permissions_for_run",
            "validate_capability_enforcement",
            "extract_pi_provider_and_model",
            "hc_ls",
            "hc_send",
        ),
        agents: (
            "AgentProfile",
            "VALID_GROUPS",
            "resolve_capability_policy",
            "build_system_prompt",
            "build_context_rules_prompt_section",
            "save_agent",
            "load_agent",
        ),
        dispatch: (
            "dispatch_target",
            "select_persistent_target",
            "build_assign_brief",
            "build_spawn_brief",
            "classify_send_error",
        ),
    }
    for mod, attrs in expected_attrs.items():
        for attr in attrs:
            assert hasattr(mod, attr), f"{mod.__name__} missing re-exported attribute {attr}"

    for method in ("acquire_shepherd_lease", "release_shepherd_lease"):
        assert hasattr(core_repo.CoreRepo, method)
        assert hasattr(store_core.HubStore, method)
        assert hasattr(hub_client.HubClient, method)
    assert hasattr(store_context_rules.ContextRulesRepo, "list_context_rules")
    assert hasattr(store_core.HubStore, "list_context_rules")
    assert hasattr(store_webhook_events.WebhookEventsRepo, "admit_webhook_event")
    assert hasattr(store_core.HubStore, "admit_webhook_event")
    assert hasattr(store_webhooks.WebhooksRepo, "record_ci_webhook_attempt")
    assert hasattr(store_core.HubStore, "record_ci_webhook_attempt")
    assert hasattr(store_state.StateRepo, "create_team_launch_batch")
    assert hasattr(store_core.HubStore, "create_team_launch_batch")
    assert hasattr(store_bead_watch.BeadWatchRepo, "get_bead_watch_state")
    assert hasattr(store_core.HubStore, "get_bead_watch_state")
    assert hasattr(store_messages.MessagesRepo, "ack_message_delivery")
    assert hasattr(store_core.HubStore, "ack_message_delivery")
    assert store_core.HubStore.__mro__ == (store_core.HubStore, object)
    mro_names = {cls.__name__ for cls in store_core.HubStore.__mro__}
    for removed_mixin in (
        "StoreCoreMixin",
        "StoreRunEventsMixin",
        "StoreHandoffsMixin",
        "StoreShepherdMixin",
        "StoreRunsMixin",
        "StoreRunsWatchdogMixin",
        "StoreQuestionsMixin",
        "StoreLeasesMixin",
        "StoreMessagesMixin",
        "StoreMessagesDeliveryMixin",
        "StoreAutomationsMixin",
        "StoreContextRulesMixin",
        "StoreWaveMixin",
        "StoreChainsMixin",
        "StoreCiLoopsMixin",
        "StoreWebhooksMixin",
        "StoreWebhookEventsMixin",
        "StoreMergeQueueMixin",
        "StoreCopilotMixin",
        "StoreRunbooksMixin",
        "StoreStateMixin",
        "StoreLaunchBatchesMixin",
        "StoreBeadWatchMixin",
    ):
        assert removed_mixin not in mro_names, f"HubStore must compose instead of inheriting {removed_mixin}"

    assert hub_client.HubClient.__mro__ == (hub_client.HubClient, object)
    client_mro_names = {cls.__name__ for cls in hub_client.HubClient.__mro__}
    for removed_client_mixin_cls in (
        "HubClientLeasesMixin",
        "HubClientChainsMixin",
        "HubClientWaveMixin",
        "HubClientMergeQueueMixin",
        "HubClientCopilotMixin",
        "HubClientRunbooksMixin",
        "HubClientResourcesMixin",
    ):
        assert removed_client_mixin_cls not in client_mro_names, (
            f"HubClient must compose instead of inheriting {removed_client_mixin_cls}"
        )
    assert hasattr(_hub_client_base, "HubTransport")
    assert hasattr(_hub_client_base, "HubResource")
    assert hasattr(_hub_client_base, "bind_client_delegators")
    assert hasattr(_hub_client_core.RunsClient, "list_runs")
    assert hasattr(_hub_client_core.MessagesClient, "ack_message")
    assert hasattr(_hub_client_core.QuestionsClient, "answer_question")
    assert hasattr(_hub_client_core.LeasesClient, "acquire_bead_lease")
    assert hasattr(_hub_client_automation.AutomationsClient, "create_wave_automation")
    assert hasattr(_hub_client_automation.WebhooksClient, "rotate_webhook_secret")
    assert hasattr(_hub_client_automation.ChainsClient, "advance_chain_run")
    assert hasattr(_hub_client_automation.RunbooksClient, "launch_runbook")
    assert hasattr(_hub_client_ops.MergeQueueClient, "enqueue_merge_queue")
    assert hasattr(_hub_client_ops.CopilotClient, "approve_copilot_proposal")
    assert hasattr(_hub_client_ops.ResourcesClient, "create_team_launch_batch")

    versions = [v for v, _ in migrations.MIGRATIONS]
    assert versions == list(range(1, migrations.LATEST_SCHEMA_VERSION + 1))

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    assert migrations.run_migrations(conn) == migrations.LATEST_SCHEMA_VERSION
    assert migrations.run_migrations(conn) == migrations.LATEST_SCHEMA_VERSION
    applied = [int(r[0]) for r in conn.execute("SELECT version FROM schema_version ORDER BY version").fetchall()]
    assert applied == versions
    conn.close()


def test_no_bare_hc_calls_in_mods() -> None:
    allowed_helpers: dict[str, int] = {
        "herdr/mods/team/client_transport.js": 1,
        "herdr/mods/port-forward/link.js": 1,
        "herdr/mods/remote-files/transfer.js": 1,
        "plugins/voice-agent/mods/voice-agent/platform.js": 1,
    }
    call_re = re.compile(r"(?<![.\w$])hc\s*\(")
    import_re = re.compile(r"""import\s*\{[^}]*\bhc\b[^}]*\}\s*from\s*["']herdr["']""")
    mod_files = [
        *sorted((REPO_ROOT / "herdr" / "mods").rglob("*.js")),
        *sorted((REPO_ROOT / "plugins").glob("*/mods/**/*.js")),
    ]
    assert len(mod_files) > 0, "Expected mod JS files to inspect"
    violations: list[str] = []
    for path in mod_files:
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        stripped = re.sub(r"/\*[\s\S]*?\*/", "", text)
        stripped = re.sub(r"//[^\n]*", "", stripped)
        calls = call_re.findall(stripped)
        imports = import_re.findall(stripped)
        expected = allowed_helpers.get(rel, 0)
        if len(calls) != expected:
            violations.append(f"{rel}: found {len(calls)} bare hc(...) call(s), expected {expected}")
        if expected == 0 and imports:
            violations.append(f"{rel}: imports hc from 'herdr' outside timeout helper")
        if expected > 0 and not re.search(r"\basync\s+function\s+runHc\s*\(", stripped):
            violations.append(f"{rel}: missing async function runHc() wrapper")
    assert not violations, "Bare hc() calls must go through timeout-guarded runHc helpers:\n" + "\n".join(violations)


def test_status_js_has_no_harness_flag_reimplementation() -> None:
    status_js = (REPO_ROOT / "herdr" / "mods" / "team" / "views" / "helpers" / "status.js").read_text(encoding="utf-8")
    for forbidden in (
        "--permission-mode",
        "--allowedTools",
        "--disallowedTools",
        "--dangerously-skip-permissions",
        "--dangerously-bypass-approvals-and-sandbox",
        "--sandbox",
        "--no-builtin-tools",
        "--no-mcp",
    ):
        assert forbidden not in status_js, f"status.js should not re-implement harness flag {forbidden}"


def _attr_chain(node: ast.AST) -> tuple[str, ...] | None:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return tuple(parts)
    return None


def _scan_async_route_blocking_calls(
    stmts: list[ast.stmt],
    rel: str,
    fn_name: str,
    violations: list[str],
) -> None:
    forbidden_call_prefixes = {
        ("ctx", "store"),
        ("ctx", "bd_client"),
        ("ctx", "hc_runner"),
        ("ctx", "refresh_identity_bindings"),
    }
    forbidden_names = {"_load_hub_runbook", "_hub_team_cfg"}
    in_memory_store_methods = {
        ("events.py", "register_revision_listener"),
        ("events.py", "unregister_revision_listener"),
    }
    filename = Path(rel).name
    stack: list[ast.AST] = list(stmts)
    while stack:
        node = stack.pop()
        # Skip nested sync closures (passed to asyncio.to_thread); nested async defs are scanned separately.
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(node, ast.Call):
            fn_chain = _attr_chain(node.func)
            if fn_chain == ("asyncio", "to_thread"):
                # Inspect evaluated argument expressions while allowing the callback reference itself.
                if node.args and isinstance(node.args[0], ast.Call):
                    stack.append(node.args[0])
                stack.extend(node.args[1:])
                stack.extend(kw.value for kw in node.keywords)
                continue
            if isinstance(node.func, ast.Name) and node.func.id in forbidden_names:
                violations.append(f"{rel}:{node.lineno} {fn_name}: direct blocking call {node.func.id}()")
            elif fn_chain is not None and len(fn_chain) >= 2 and fn_chain[:2] in forbidden_call_prefixes:
                if (
                    fn_chain[:2] == ("ctx", "store")
                    and len(fn_chain) == 3
                    and (filename, fn_chain[2]) in in_memory_store_methods
                ):
                    pass
                else:
                    violations.append(f"{rel}:{node.lineno} {fn_name}: direct blocking call {'.'.join(fn_chain)}()")
        elif isinstance(node, ast.Attribute):
            chain = _attr_chain(node)
            if chain in {("ctx", "store", "db", "lock"), ("ctx", "store", "db", "conn")}:
                violations.append(f"{rel}:{node.lineno} {fn_name}: direct blocking access {'.'.join(chain)}")
        stack.extend(ast.iter_child_nodes(node))


def test_async_hub_routes_do_not_call_blocking_helpers_directly() -> None:
    """Guardrail for INV-HUB-14 (C-017/C-018): async def routes must offload sync I/O via asyncio.to_thread."""
    routes_dir = REPO_ROOT / "src" / "herdr_team" / "hub" / "routes"
    route_files = sorted(routes_dir.glob("*.py"))
    assert route_files, "Expected hub route modules to scan"
    violations: list[str] = []
    for path in route_files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                _scan_async_route_blocking_calls(node.body, rel, node.name, violations)
    assert not violations, (
        "Direct blocking calls inside async def hub route handlers (use asyncio.to_thread):\n" + "\n".join(violations)
    )
