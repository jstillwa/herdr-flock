"""Tests for team-hub FastAPI server core routes, auth, CRUD, settings, and HubClient parity."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from herdr_team.agents import agent_from_dict, save_agent
from herdr_team.hub_client import HubClient, HubError
from herdr_team.hub_server import (
    create_app,
)
from tests._asgi import SyncASGITransport
from tests._hub_fixtures import (
    HUB_TOKEN,
    _asgi_client,
    _auth_headers,
)


def test_agents_crud_and_roomodes_routes_and_hub_client(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    save_agent(
        agent_from_dict(
            {
                "slug": "zeta",
                "display_name": "Zeta Agent",
                "harness": "claude",
                "model": "sonnet",
                "role": "Tester",
                "body": "Initial zeta body.",
            }
        ),
        agents_dir,
    )
    save_agent(
        agent_from_dict(
            {
                "slug": "alpha",
                "display_name": "Alpha Agent",
                "harness": "codex",
                "model": "gpt-5.3-codex",
                "role": "Reviewer",
                "groups": ["read", ["edit", {"fileRegex": "\\.md$", "description": "Docs only"}]],
                "body": "Initial alpha body.",
            }
        ),
        agents_dir,
    )

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        agents_dir=agents_dir,
        start_scheduler=False,
    )

    transport = SyncASGITransport(app)
    try:
        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # GET /agents sorted by slug with markdown & source_path
            items = hub.list_agents()
            assert [a["slug"] for a in items] == ["alpha", "zeta"]
            assert "Initial alpha body." in items[0]["markdown"]
            assert items[0]["source_path"].endswith("alpha.md")

            # GET /agents/{slug}
            alpha = hub.get_agent("alpha")
            assert alpha["display_name"] == "Alpha Agent"
            assert "Initial alpha body." in alpha["markdown"]

            # Missing agent returns 404
            with pytest.raises(HubError) as not_found:
                hub.get_agent("missing-agent")
            assert not_found.value.status_code == 404

            # PUT /agents/{slug} with raw markdown
            raw_md = """---
slug: beta
name: Beta Builder
harness: pi
model: opus
role: Builder
keep_worktree: always
max_hops: 8
---

Build carefully.
"""
            saved_raw = hub.save_agent("beta", markdown=raw_md)
            assert saved_raw["agent"]["slug"] == "beta"
            assert saved_raw["agent"]["harness"] == "pi"
            assert saved_raw["agent"]["keep_worktree"] == "always"
            assert saved_raw["agent"]["max_hops"] == 8
            assert (agents_dir / "beta.md").read_text(encoding="utf-8") == raw_md

            # PUT /agents/{slug} with structured JSON
            saved_json = hub.save_agent(
                "gamma",
                data={
                    "display_name": "Gamma Planner",
                    "harness": "claude",
                    "model": "opus",
                    "role": "Lead",
                    "description": "Plans tasks",
                    "groups": ["read", ["edit", {"fileRegex": ".*\\.py$"}]],
                    "extra_args": ["--verbose"],
                    "body": "Plan first.",
                },
            )
            assert saved_json["agent"]["slug"] == "gamma"
            assert saved_json["agent"]["extra_args"] == ["--verbose"]
            assert "Plan first." in saved_json["agent"]["markdown"]
            assert (agents_dir / "gamma.md").is_file()

            # GET /agents/export-roomodes (static route registered before /agents/{slug})
            with httpx.Client(base_url="http://testserver", transport=transport) as raw_client:
                exp_resp = raw_client.get("/agents/export-roomodes", headers=_auth_headers())
                assert exp_resp.status_code == 200
                exported_yaml = exp_resp.json()["yaml"]
                assert "customModes:" in exported_yaml
                assert "slug: alpha" in exported_yaml
                assert "slug: gamma" in exported_yaml

                # POST /agents/import-roomodes
                imp_yaml = """customModes:
  - slug: docs-writer
    name: Docs Writer
    roleDefinition: Write clean ASCII docs.
    whenToUse: Documentation tasks.
    groups:
      - read
      - - edit
        - fileRegex: "\\\\.md$"
          description: Markdown only
"""
                imp_resp = raw_client.post(
                    "/agents/import-roomodes",
                    json={"yaml": imp_yaml, "default_harness": "claude", "default_model": "sonnet"},
                    headers=_auth_headers(),
                )
                assert imp_resp.status_code == 200
                imp_res = imp_resp.json()
            assert imp_res["imported"] == ["docs-writer"]
            assert len(imp_res["items"]) == 1
            assert (agents_dir / "docs-writer.md").is_file()
            assert hub.get_agent("docs-writer")["display_name"] == "Docs Writer"

            # DELETE /agents/{slug}
            del_res = hub.delete_agent("zeta")
            assert del_res == {"deleted": True, "slug": "zeta"}
            assert not (agents_dir / "zeta.md").exists()

            with pytest.raises(HubError) as del_404:
                hub.delete_agent("zeta")
            assert del_404.value.status_code == 404

        # Validation / 400 error cases directly via HTTP
        with httpx.Client(base_url="http://testserver", transport=transport) as raw_client:
            # Invalid slug -> 400 across GET/PUT/DELETE
            for bad_slug in ("BadSlug", "bad_slug", "bad.slug", "coder%0A", "a" * 33):
                assert raw_client.get(f"/agents/{bad_slug}", headers=_auth_headers()).status_code == 400
                assert (
                    raw_client.put(
                        f"/agents/{bad_slug}",
                        json={"harness": "claude", "model": "sonnet", "role": "X"},
                        headers=_auth_headers(),
                    ).status_code
                    == 400
                )
                assert raw_client.delete(f"/agents/{bad_slug}", headers=_auth_headers()).status_code == 400

            # PUT slug mismatch in markdown frontmatter -> 400
            mismatch_resp = raw_client.put(
                "/agents/alpha",
                json={"markdown": "---\nslug: wrong-slug\nname: Wrong\nharness: claude\nmodel: sonnet\nrole: X\n---\n"},
                headers=_auth_headers(),
            )
            assert mismatch_resp.status_code == 400

            # PUT invalid regex in structured JSON -> 400
            bad_regex_resp = raw_client.put(
                "/agents/alpha",
                json={
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "X",
                    "groups": [["edit", {"fileRegex": "[unclosed"}]],
                },
                headers=_auth_headers(),
            )
            assert bad_regex_resp.status_code == 400

            # PUT invalid markdown YAML syntax -> 400
            bad_md_resp = raw_client.put(
                "/agents/alpha",
                json={"markdown": "---\n: [broken\n---\n"},
                headers=_auth_headers(),
            )
            assert bad_md_resp.status_code == 400

            # POST /agents/import-roomodes invalid YAML / invalid regex -> 400
            assert (
                raw_client.post(
                    "/agents/import-roomodes",
                    json={"yaml": "customModes:\n  - [broken"},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw_client.post(
                    "/agents/import-roomodes",
                    json={
                        "yaml": "customModes:\n  - slug: ok\n    name: Ok\n    groups:\n      - [edit, {fileRegex: '[bad'}]\n"
                    },
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
    finally:
        app.state.store.close()


def test_agents_convert_stateless_roundtrip_auth_and_validation(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        agents_dir=agents_dir,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with httpx.Client(base_url="http://testserver", transport=transport) as raw_client:
            # 1. Requires Bearer auth
            assert (
                raw_client.post(
                    "/agents/convert",
                    json={"mode": "to_markdown", "data": {}},
                ).status_code
                == 401
            )
            assert (
                raw_client.post(
                    "/agents/convert",
                    json={"mode": "to_markdown", "data": {}},
                    headers=_auth_headers("wrong-token"),
                ).status_code
                == 401
            )

            snap_before = raw_client.get("/snapshot", headers=_auth_headers())
            assert snap_before.status_code == 200
            etag_before = snap_before.headers.get("ETag")
            assert list(agents_dir.iterdir()) == []

            # 2. mode="to_markdown" with structured dict (snake_case + camelCase)
            input_data = {
                "slug": "stateless-qa",
                "display_name": "Stateless QA",
                "harness": "claude",
                "model": "sonnet",
                "thinking": "high",
                "role": "QA Engineer",
                "folder": "Engineering/QA",
                "description": "Validates builds cleanly.",
                "roleDefinition": "You are a thorough QA engineer.",
                "whenToUse": "Run before release.",
                "groups": ["read", ["edit", {"fileRegex": "^tests/.*\\.py$", "description": "Tests only"}]],
                "customInstructions": "Keep tests deterministic.",
                "defaultMachine": "local",
                "keep_worktree": "always",
                "max_hops": 12,
                "policy": "strict",
                "bypassPermissions": True,
                "extra_args": ["--verbose"],
                "body": "Verify every edge case.",
            }
            conv_to = raw_client.post(
                "/agents/convert",
                json={"mode": "to_markdown", "data": input_data},
                headers=_auth_headers(),
            )
            assert conv_to.status_code == 200
            to_payload = conv_to.json()
            rendered_md = to_payload["markdown"]
            prof = to_payload["profile"]
            assert isinstance(rendered_md, str) and rendered_md.startswith("---\n")
            assert prof["slug"] == "stateless-qa"
            assert prof["display_name"] == "Stateless QA"
            assert prof["thinking"] == "high"
            assert prof["folder"] == "Engineering/QA"
            assert prof["role_definition"] == "You are a thorough QA engineer."
            assert prof["when_to_use"] == "Run before release."
            assert prof["custom_instructions"] == "Keep tests deterministic."
            assert prof["default_machine"] == "local"
            assert prof["keep_worktree"] == "always"
            assert prof["max_hops"] == 12
            assert prof["policy"] == "strict"
            assert prof["bypass_permissions"] is True
            assert prof["extra_args"] == ["--verbose"]
            assert prof["body"] == "Verify every edge case."
            assert prof["markdown"] == rendered_md
            assert prof["source_path"] is None

            # Did NOT write to disk and did NOT bump /snapshot ETag
            assert list(agents_dir.iterdir()) == []
            snap_after_to = raw_client.get(
                "/snapshot",
                headers={**_auth_headers(), "If-None-Match": etag_before or ""},
            )
            assert snap_after_to.status_code == 304

            # 3. mode="from_markdown" parses non-canonical frontmatter and round-trips cleanly
            non_canonical_md = (
                "---\n"
                "slug: stateless-qa\n"
                "name: Stateless QA\n"
                "harness: claude\n"
                "model: sonnet\n"
                "effort: HIGH\n"
                "role: QA Engineer\n"
                "folder: Engineering/QA\n"
                "description: Validates builds cleanly.\n"
                "roleDefinition: You are a thorough QA engineer.\n"
                "whenToUse: Run before release.\n"
                "groups:\n"
                "  - read\n"
                "  - - edit\n"
                "    - fileRegex: '^tests/.*\\.py$'\n"
                "      description: Tests only\n"
                "customInstructions: Keep tests deterministic.\n"
                "defaultMachine: local\n"
                "keep_worktree: always\n"
                "max_hops: 12\n"
                "policy: strict\n"
                "bypassPermissions: true\n"
                "extra_args:\n"
                "  - --verbose\n"
                "---\n\n"
                "Verify every edge case.\n"
            )
            conv_from = raw_client.post(
                "/agents/convert",
                json={"mode": "from_markdown", "markdown": non_canonical_md},
                headers=_auth_headers(),
            )
            assert conv_from.status_code == 200
            from_payload = conv_from.json()
            assert from_payload["markdown"] == rendered_md
            assert from_payload["profile"] == prof

            # Still no disk writes and no ETag bump
            assert list(agents_dir.iterdir()) == []
            snap_after_from = raw_client.get(
                "/snapshot",
                headers={**_auth_headers(), "If-None-Match": etag_before or ""},
            )
            assert snap_after_from.status_code == 304

            # 4. Parity with PUT /agents/{slug} (both wrapped {"data": ...} and flat)
            put_wrapped = raw_client.put(
                "/agents/stateless-qa",
                json={"data": input_data},
                headers=_auth_headers(),
            )
            assert put_wrapped.status_code == 200
            put_agent = put_wrapped.json()["agent"]
            assert put_agent["markdown"] == rendered_md
            for key, val in prof.items():
                if key == "source_path":
                    assert str(put_agent["source_path"]).endswith("stateless-qa.md")
                else:
                    assert put_agent[key] == val

            # Wrapped slug mismatch on PUT -> 400
            put_mismatch = raw_client.put(
                "/agents/stateless-qa",
                json={"data": {**input_data, "slug": "other-slug"}},
                headers=_auth_headers(),
            )
            assert put_mismatch.status_code == 400

            # 5. Validation / 400 error cases with informative detail
            bad_cases = [
                {"mode": "unknown", "data": input_data},
                {"data": input_data},
                {"mode": "to_markdown", "data": "not-a-dict"},
                {"mode": "to_markdown"},
                {"mode": "from_markdown", "markdown": 123},
                {"mode": "from_markdown"},
                {"mode": "from_markdown", "markdown": "missing frontmatter"},
                {"mode": "from_markdown", "markdown": "---\n: [broken\n---\n"},
                {
                    "mode": "from_markdown",
                    "markdown": "---\nslug: BadSlug\nname: Bad\nharness: claude\nmodel: sonnet\nrole: QA\n---\n",
                },
                {
                    "mode": "to_markdown",
                    "data": {"slug": "BadSlug", "harness": "claude", "model": "sonnet", "role": "QA"},
                },
                {
                    "mode": "to_markdown",
                    "data": {
                        "slug": "ok-slug",
                        "harness": "claude",
                        "model": "sonnet",
                        "role": "QA",
                        "groups": [["edit", {"fileRegex": "[unclosed"}]],
                    },
                },
            ]
            for bad_body in bad_cases:
                bad_resp = raw_client.post(
                    "/agents/convert",
                    json=bad_body,
                    headers=_auth_headers(),
                )
                assert bad_resp.status_code == 400, f"Expected 400 for {bad_body}, got {bad_resp.status_code}"
                detail = bad_resp.json().get("detail")
                assert isinstance(detail, str) and detail.strip()

        # 6. /agents/convert parity for both modes and error path via HTTP
        with httpx.Client(base_url="http://testserver", transport=transport) as raw_client:
            r_to = raw_client.post(
                "/agents/convert",
                json={
                    "mode": "to_markdown",
                    "data": {
                        "slug": "client-qa",
                        "display_name": "Client QA",
                        "harness": "codex",
                        "model": "gpt-5.3-codex",
                        "role": "QA",
                        "body": "Run checks.",
                    },
                },
                headers=_auth_headers(),
            )
            assert r_to.status_code == 200
            res_to = r_to.json()
            assert res_to["profile"]["slug"] == "client-qa"
            assert res_to["profile"]["source_path"] is None
            assert "Run checks." in res_to["markdown"]

            r_from = raw_client.post(
                "/agents/convert",
                json={"mode": "from_markdown", "markdown": res_to["markdown"]},
                headers=_auth_headers(),
            )
            assert r_from.status_code == 200
            res_from = r_from.json()
            assert res_from["markdown"] == res_to["markdown"]
            assert res_from["profile"] == res_to["profile"]

            r_bad = raw_client.post(
                "/agents/convert",
                json={"mode": "to_markdown", "data": {"slug": "BadSlug"}},
                headers=_auth_headers(),
            )
            assert r_bad.status_code == 400
            assert "BadSlug" in r_bad.json()["detail"]
    finally:
        app.state.store.close()


def test_agents_convert_works_without_agents_dir(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        agents_dir=None,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        with httpx.Client(base_url="http://testserver", transport=transport) as raw_client:
            resp = raw_client.post(
                "/agents/convert",
                json={
                    "mode": "to_markdown",
                    "data": {"slug": "no-dir", "harness": "claude", "model": "sonnet", "role": "Worker"},
                },
                headers=_auth_headers(),
            )
            assert resp.status_code == 200
            res = resp.json()
            assert res["profile"]["slug"] == "no-dir"
            assert res["profile"]["source_path"] is None
            assert "slug: no-dir" in res["markdown"]
    finally:
        app.state.store.close()


def test_global_role_memory_crud_budget_and_scope_enforcement(tmp_path: Path) -> None:
    from herdr_team.agents import ROLE_MEMORY_CHAR_LIMIT

    app = create_app(
        db_path=tmp_path / "hub.db",
        hub_token=HUB_TOKEN,
        start_scheduler=False,
    )
    transport = SyncASGITransport(app)
    try:
        # Seed a legacy project-scoped row directly to verify reads/listings ignore non-global rows and handoff_md
        with app.state.store._tx() as conn:
            conn.execute(
                "INSERT INTO agent_state (scope, agent, handoff_md, memory_md, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("legacy-proj", "greta", "legacy handoff", "legacy proj memory", "2026-01-01T00:00:00Z"),
            )

        with HubClient("http://testserver", HUB_TOKEN, transport=transport) as hub:
            # Missing state returns 200 with global scope and no handoff_md
            empty = hub.get_agent_state("greta", project="global")
            assert empty == {
                "scope": "global",
                "agent": "greta",
                "memory_md": "",
                "updated_at": "",
            }
            assert "handoff_md" not in empty

            # Rewrite global role memory cleanly
            mem1 = hub.update_agent_state(
                "greta",
                memory_md="- Check contrast in both themes.",
            )
            assert mem1["scope"] == "global"
            assert mem1["memory_md"] == "- Check contrast in both themes."
            assert "handoff_md" not in mem1

            # Rewriting replaces the whole document
            mem2 = hub.update_agent_state(
                "greta",
                memory_md="- Verify dark and light theme contrast before review.",
            )
            assert mem2["memory_md"] == "- Verify dark and light theme contrast before review."
            assert "Check contrast in both themes." not in mem2["memory_md"]

            # Exact budget limit (4000 chars) succeeds
            at_limit = "x" * ROLE_MEMORY_CHAR_LIMIT
            saved_limit = hub.update_agent_state("coder", memory_md=at_limit)
            assert len(saved_limit["memory_md"]) == ROLE_MEMORY_CHAR_LIMIT

            # Exceeding budget (4001 chars) is rejected with 400
            with pytest.raises(HubError) as exc_big:
                hub.update_agent_state("coder", memory_md="x" * (ROLE_MEMORY_CHAR_LIMIT + 1))
            assert exc_big.value.status_code == 400
            assert "role_memory_too_large" in exc_big.value.detail

            # Listing ignores legacy project-scoped rows and only returns global rows
            items = hub.list_agent_state()
            assert [(i["scope"], i["agent"]) for i in items] == [
                ("global", "coder"),
                ("global", "greta"),
            ]
            assert all("handoff_md" not in i for i in items)
            assert len(hub.list_agent_state(agent="coder")) == 1

        with httpx.Client(base_url="http://testserver", transport=transport) as raw:
            assert raw.get("/agent-state/BadSlug", headers=_auth_headers()).status_code == 400
            assert raw.get("/agent-state?project=cloaks-in-the-dark", headers=_auth_headers()).status_code == 400
            assert raw.get("/agent-state/coder?project=cloaks-in-the-dark", headers=_auth_headers()).status_code == 400
            assert (
                raw.put(
                    "/agent-state/coder",
                    json={"project": "cloaks-in-the-dark", "memory_md": "x"},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw.put(
                    "/agent-state/coder",
                    json={"memory_md": 123},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw.put(
                    "/agent-state/coder",
                    json={"handoff_md": "## X\nState: ok"},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw.put(
                    "/agent-state/coder",
                    json={"append_handoff": "## X\nState: ok"},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
            assert (
                raw.put(
                    "/agent-state/coder",
                    json={"append_memory": "- fact"},
                    headers=_auth_headers(),
                ).status_code
                == 400
            )
    finally:
        app.state.store.close()


def test_post_teams_disk_before_db_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import herdr_team.hub.routes.teams as teams_route

    teams_dir = tmp_path / "teams"
    teams_dir.mkdir()
    app = create_app(
        db_path=tmp_path / "teams_atomic.db",
        hub_token=HUB_TOKEN,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        store = app.state.store
        rev0 = store.revision

        # 1. Disk write failure happens before SQLite upsert -> DB untouched & revision unchanged
        def _boom_save(*_args: Any, **_kwargs: Any) -> Path:
            raise OSError("disk full")

        monkeypatch.setattr(teams_route, "save_team_file", _boom_save)
        with pytest.raises(OSError, match="disk full"):
            client.post(
                "/teams",
                json={"slug": "disk-fail", "name": "Disk Fail", "members": [{"agent": "coder"}]},
                headers=_auth_headers(),
            )
        assert store.get_team("disk-fail") is None
        assert not (teams_dir / "disk-fail.yaml").exists()
        assert store.revision == rev0
        monkeypatch.undo()

        # Seed existing team file + DB row
        ok_resp = client.post(
            "/teams",
            json={"slug": "alpha", "name": "Alpha Original", "members": [{"agent": "coder"}]},
            headers=_auth_headers(),
        )
        assert ok_resp.status_code == 200
        orig_yaml_bytes = (teams_dir / "alpha.yaml").read_bytes()
        rev1 = store.revision
        assert rev1 == rev0 + 1

        # 2. DB failure after disk write restores existing YAML and unlinks new YAML
        store._conn.execute(
            """
            CREATE TRIGGER fail_team_rev
            BEFORE UPDATE ON hub_settings
            WHEN NEW.key = 'snapshot_boot_revision'
            BEGIN
                SELECT RAISE(ABORT, 'team_rev_abort');
            END
            """
        )
        store._persisted_boot_revision = store._revision - 499

        with pytest.raises(Exception, match="team_rev_abort"):
            client.post(
                "/teams",
                json={"slug": "alpha", "name": "Alpha Mutated", "members": [{"agent": "coder"}]},
                headers=_auth_headers(),
            )
        assert (teams_dir / "alpha.yaml").read_bytes() == orig_yaml_bytes
        alpha_db = store.get_team("alpha")
        assert alpha_db is not None and alpha_db["name"] == "Alpha Original"
        assert store.revision == rev1

        with pytest.raises(Exception, match="team_rev_abort"):
            client.post(
                "/teams",
                json={"slug": "beta", "name": "Beta New", "members": [{"agent": "coder"}]},
                headers=_auth_headers(),
            )
        assert not (teams_dir / "beta.yaml").exists()
        assert store.get_team("beta") is None
        assert store.revision == rev1


def test_agent_and_team_writes_bump_revision_exactly_once(tmp_path: Path) -> None:
    agents_dir = tmp_path / "agents"
    teams_dir = tmp_path / "teams"
    agents_dir.mkdir()
    teams_dir.mkdir()
    app = create_app(
        db_path=tmp_path / "single_bump.db",
        hub_token=HUB_TOKEN,
        agents_dir=agents_dir,
        teams_dir=teams_dir,
        start_scheduler=False,
    )
    with _asgi_client(app) as client:
        store = app.state.store
        s0 = client.get("/snapshot", headers=_auth_headers())
        assert s0.status_code == 200
        rev = s0.json()["revision"]
        assert store.revision == rev

        # 1. PUT /agents/coder (structured JSON) -> +1, and GET /snapshot stays at +1
        assert (
            client.put(
                "/agents/coder",
                json={
                    "name": "Coder",
                    "harness": "claude",
                    "model": "sonnet",
                    "role": "Implementer",
                    "system_prompt": "Write clean code.",
                },
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        assert store.revision == rev + 1
        s1 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s0.headers["etag"]})
        assert s1.status_code == 200
        assert s1.json()["revision"] == rev + 1

        # 2. PUT /agents/coder (raw markdown) -> +2, and GET /snapshot stays at +2
        assert (
            client.put(
                "/agents/coder",
                json={
                    "markdown": (
                        "---\n"
                        "slug: coder\n"
                        "name: Coder Updated\n"
                        "harness: claude\n"
                        "model: sonnet\n"
                        "role: Implementer\n"
                        "---\nUpdated body.\n"
                    )
                },
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        assert store.revision == rev + 2
        s2 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s1.headers["etag"]})
        assert s2.status_code == 200
        assert s2.json()["revision"] == rev + 2

        # 3. POST /agents/import-roomodes -> +3, and GET /snapshot stays at +3
        assert (
            client.post(
                "/agents/import-roomodes",
                json={
                    "yaml": ("customModes:\n  - slug: auditor\n    name: Auditor\n    roleDefinition: Audit changes\n")
                },
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        assert store.revision == rev + 3
        s3 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s2.headers["etag"]})
        assert s3.status_code == 200
        assert s3.json()["revision"] == rev + 3

        # 4. DELETE /agents/auditor -> +4, and GET /snapshot stays at +4
        assert client.delete("/agents/auditor", headers=_auth_headers()).status_code == 200
        assert store.revision == rev + 4
        s4 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s3.headers["etag"]})
        assert s4.status_code == 200
        assert s4.json()["revision"] == rev + 4

        # 5. POST /teams -> +5, and GET /snapshot stays at +5
        assert (
            client.post(
                "/teams",
                json={
                    "slug": "core-team",
                    "name": "Core Team",
                    "members": [{"agent": "coder", "role": "Builder", "count": 1}],
                },
                headers=_auth_headers(),
            ).status_code
            == 200
        )
        assert store.revision == rev + 5
        s5 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s4.headers["etag"]})
        assert s5.status_code == 200
        assert s5.json()["revision"] == rev + 5

        # 6. DELETE /teams/core-team -> +6, and GET /snapshot stays at +6
        assert client.delete("/teams/core-team", headers=_auth_headers()).status_code == 200
        assert store.revision == rev + 6
        s6 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s5.headers["etag"]})
        assert s6.status_code == 200
        assert s6.json()["revision"] == rev + 6

        # 7. Out-of-band external file edit still bumps revision once on GET /snapshot
        (teams_dir / "external.yaml").write_text("slug: external\nname: External\nmembers: [{agent: coder}]\n")
        s7 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s6.headers["etag"]})
        assert s7.status_code == 200
        assert s7.json()["revision"] == rev + 7
        s7_304 = client.get("/snapshot", headers={**_auth_headers(), "If-None-Match": s7.headers["etag"]})
        assert s7_304.status_code == 304
