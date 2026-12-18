# Herdr Flock Documentation Maintenance Reference

Inventory of all living documentation, screenshots, and starter templates in `herdr-flock`, with change-to-doc triggers and regeneration checks. Consult before concluding any feature, refactor, CLI/API change, or UI update.

## Table of Contents

- [Living Documentation Inventory](#living-documentation-inventory)
- [Screenshot Catalog and Regeneration](#screenshot-catalog-and-regeneration)
- [Change-to-Doc Trigger Matrix](#change-to-doc-trigger-matrix)
- [Historical Archive (Do Not Maintain)](#historical-archive-do-not-maintain)
- [Verification Gates](#verification-gates)

---

## Living Documentation Inventory

| Path | Role | Owner / Source of Truth | Update When |
| --- | --- | --- | --- |
| `CHANGELOG.md` | Release history (Keep a Changelog v1.1.0 + SemVer 2.0.0) | `pyproject.toml` version + `main` commits | Every user-facing feature, fix, breaking refactor, or security change (`[Unreleased]`; promote on version bump). The lead writes it at merge; bead branches put a one-line entry in the `team complete --note` instead (`PROC-Bead-Workflow.md`) |
| `README.md` | Project landing page, architecture diagram, setup, quickstart, harness table, security model, testing commands | `src/herdr_team/`, `deploy/`, `scripts/`, `docs/images/` | Install/deploy flow, harness flags, security model, testing commands, or headline capabilities change |
| `docs/USER-GUIDE.md` | End-to-end Herdr Desktop `team` layout workflow guide and troubleshooting | `herdr/mods/team/**`, `herdr/layouts/team.json` | Any view, sidebar control, overlay, dropdown, drawer behavior, badge state, or troubleshooting flow changes |
| `docs/CLI-REFERENCE.md` | Complete `team` CLI reference, `team-hub` flags, file schemas, and HTTP API table | `src/herdr_team/cli.py`, `commands/*.py`, `hub/routes/*.py`, `config.py`, `agents.py`, `teams.py` | Any CLI subcommand/flag, `team-hub` flag, schema field/default, or HTTP route is added, changed, or removed |
| `docs/images/*.png` | 12 sanitized 2x Retina screenshots embedded in `README.md` and `docs/USER-GUIDE.md` | `scripts/render_doc_screenshots.mjs` + `herdr/mods/team/**` | Any visual change to Sidebar, Room, Overview, Drawers, Board, Inbox, Agents Studio, Load Team, Config, Create Temp, Shepherd, Automations, or Space Quick-Launch |
| `.agent/project/REF/REF-Herdr-Flock-Architecture-Invariants.md` | Platform contracts, GPUI rendering rules, polling/persistence boundaries, canonical module ownership, hygiene rules | `src/herdr_team/`, `herdr/mods/team/`, `scripts/install_mod.sh` | Canonical module ownership, GPUI rendering rules, transport/polling contracts, or hygiene invariants change |
| `.agent/project/REF/REF-Herdr-Flock-Documentation-Maintenance.md` | This maintenance catalog and regeneration guide | Repo doc layout + `scripts/render_doc_screenshots.mjs` | A new doc file, screenshot, or verification gate is added or renamed |
| `PROJECT_AGENTS.md` | Repo overview and index of all `.agent/project/{REF,PROC,STD}/` files | `.agent/project/` | Any document is added, renamed, or removed under `.agent/project/` (update in the same commit) |
| `agents/*.md`, `teams/*.yaml` | Starter agent profiles and team presets shipped with the repo | `src/herdr_team/agents.py`, `src/herdr_team/teams.py` | Schema defaults, starter roles, or neutral `default_machine: local` conventions change |
| `deploy/herdr-*.service` | `systemd --user` service unit templates (`dolt`, `bd serve`, `team-hub`) | `src/herdr_team/hub/app.py` / `hub_server.py` | Service startup flags, port conventions, or runtime dependencies change |

---

## Screenshot Catalog and Regeneration

All 12 documentation screenshots are generated deterministically by `scripts/render_doc_screenshots.mjs` using real mod renderers (`herdr/mods/team/**`) and headless Google Chrome at `1440x900` (`--force-device-scale-factor=2`, 2880x1800 px). Every rendered HTML payload passes `assertSanitized(...)` before capture so personal hostnames, IPs, paths, or private identifiers cannot leak into PNGs.

| Screenshot (`docs/images/`) | Builder in `scripts/render_doc_screenshots.mjs` | Embedded In | Visual Scope Covered |
| --- | --- | --- | --- |
| `room-bead-drawer.png` | `buildShot1RoomBeadDrawer` | `README.md`, `docs/USER-GUIDE.md` | Full-width Room header with companion shell tabs (`+ Shell`), 2-line sidebar tree with `Shells` badge, `Project` dropdown, 6-state status badges, live terminal, queued message strip, `Bead` drawer with Git Diff Summary |
| `room-agent-drawer.png` | `buildShot2RoomAgentDrawer` | `docs/USER-GUIDE.md` | Room `Agent` drawer tab (linked auto-save state, folders dropdown) and Lead right-click menu |
| `board.png` | `buildShot3Board` | `README.md`, `docs/USER-GUIDE.md` | 6-column Kanban Board, `Project` and `Assignee` dropdowns, `Archive done`, card context menu (`MOVE TO`, `PRIORITY`) |
| `inbox.png` | `buildShot4Inbox` | `README.md`, `docs/USER-GUIDE.md` | Two-pane Inbox: **Outside / Held Webhooks**, multi-question prompt card with custom answer, waiting parent bead, `Everyone` feed (`Deliver now` / `Cancel`), 1-click clipboard copy buttons |
| `agents-studio.png` | `buildShot5AgentsStudio` | `docs/USER-GUIDE.md` | Agents & Teams Studio: `Folder:` dropdown, collapsible folder tree with `+`, Form editor, thinking/bypass controls, `Save & Sync` |
| `load-team.png` | `buildShot6LoadTeam` | `docs/USER-GUIDE.md` | **Load Team Preset** overlay: preset list, member roster, launch modes, machine picker, bypass override, target bead picker, **Manage Teams in Studio** button |
| `config.png` | `buildShot7Config` | `docs/USER-GUIDE.md` | Config view: Endpoints & Worktree Roots, Shepherd Assistant section, Maintenance & Roster Import |
| `create-temp.png` | `buildShot8CreateTemp` | `docs/USER-GUIDE.md` | **Create Temp Agent** overlay: Lead-bound Launch Target (`Machine`, `Repo`, `Worktree`, `Target Bead`, `Initial Task`) and ephemeral Agent Definition (`Form \| Raw Markdown`) |
| `shepherd.png` | `buildShot9Shepherd` | `README.md`, `docs/USER-GUIDE.md` | Shepherd focused in Room: Flock Assistant header, `/grill-me` interview output, starter chips, Shepherd right drawer |
| `automations.png` | `buildShot10Automations` | `README.md`, `docs/USER-GUIDE.md` | Master-Detail Automations Studio: Schedules, Chains, Context Rules, Webhooks list, and inline Schedule editor with unified target section |
| `overview.png` | `buildShot11Overview` | `README.md`, `docs/USER-GUIDE.md` | Fleet Overview panel: `Task`, `Done`, and `Now` summaries across `Needs you`, `Working`, `Done`, and `Idle` agents spanning `local` and `dev-box-01` |
| `spaces-quick-launch.png` | `buildShot12SpacesQuickLaunch` | `README.md`, `docs/USER-GUIDE.md` | `By space` sidebar with joined `+ Add agent` / `Spaces` split trigger, expanded `Other open spaces (2)` footer for shell-only Spaces, and open **Spaces** quick-launcher popup (`+ Pi`, `+ Claude`, `+ Shell`, `...`) |

### Regeneration Procedure

1. If view state shapes changed (for example panel state sub-objects, overlay state fields, or dropdown props), update the corresponding builder in `scripts/render_doc_screenshots.mjs` first.
2. Regenerate all 12 PNGs:
   ```bash
   node scripts/render_doc_screenshots.mjs
   ```
3. Visually inspect every changed PNG (read the image files directly) to confirm clean layout, non-collapsed popups, readable text, and zero broken labels or personal data.
4. For any new GPUI primitive or live layout change, also install the mod and visually verify a live desktop frame in the `team` layout:
   ```bash
   ./scripts/install_mod.sh
   herdr-app check ~/.config/herdr-app/mods/team
   herdr-app do layout.switch --name team && sleep 2 && herdr-app status && herdr-app shot /tmp/herdr-verify.png
   herdr-app do layout.switch --name main
   ```

---

## Change-to-Doc Trigger Matrix

| If You Changed... | Update These Files |
| --- | --- |
| Any `team` CLI subcommand or flag (`src/herdr_team/cli.py`, `commands/*.py`) | `docs/CLI-REFERENCE.md`, `CHANGELOG.md` |
| Any `team-hub` HTTP route (`src/herdr_team/hub/routes/*.py`) or server flag | `docs/CLI-REFERENCE.md`, `CHANGELOG.md` |
| Config, Agent Profile, or Team Preset schema (`config.py`, `agents.py`, `teams.py`) | `docs/CLI-REFERENCE.md`, `README.md` (if config/harnesses changed), `agents/*.md` / `teams/*.yaml` (if starter defaults changed), `CHANGELOG.md` |
| Harness binary flags, thinking mapping, or bypass flags (`harnesses.py`) | `README.md` (Supported Harnesses table), `docs/USER-GUIDE.md`, `docs/CLI-REFERENCE.md`, `CHANGELOG.md` |
| Any Herdr mod view, overlay, dropdown, status state, or drawer UX (`herdr/mods/team/**`) | `docs/USER-GUIDE.md`, `scripts/render_doc_screenshots.mjs` + `docs/images/*.png`, `README.md` (if headline capability or showcase shot changed), `CHANGELOG.md` |
| Canonical module ownership, GPUI invariant, transport/polling rule, or installer behavior | `.agent/project/REF/REF-Herdr-Flock-Architecture-Invariants.md`, `README.md` (if install/test command changed), `CHANGELOG.md` |
| Auth, secret handling, payload limits, or privacy rules | `README.md` (Security Model), `docs/CLI-REFERENCE.md`, `.agent/project/REF/REF-Herdr-Flock-Architecture-Invariants.md`, `tests/test_code_hygiene.py`, `CHANGELOG.md` |
| Project docs under `.agent/project/` | `PROJECT_AGENTS.md` (in the same commit) |

---

## Historical Archive (Do Not Maintain)

- `SPEC.md`: The original design specification. It does not describe current module paths, routes, or host defaults; do not update it or rely on it.

---

## Verification Gates

Run these checks after updating documentation or screenshots:

1. **Hygiene, Privacy, and 7-bit ASCII:**
   ```bash
   uv run pytest -q tests/test_code_hygiene.py
   LC_ALL=C grep -rn --exclude-dir=__pycache__ '[^ -~]' CHANGELOG.md README.md PROJECT_AGENTS.md .agent/project/ docs/*.md scripts/render_doc_screenshots.mjs
   ```
   Must return zero non-ASCII matches. Never introduce personal hostnames, WireGuard IPs, user home paths, or employer names into living docs, starter templates, or screenshots.
2. **CLI and HTTP Route Parity:**
   ```bash
   uv run team --help
   rg -n '@router\.(get|post|put|patch|delete)\(' src/herdr_team/hub/routes/ | sort
   ```
   Confirm every public route and CLI subcommand appears accurately in `docs/CLI-REFERENCE.md`.
3. **Prose Style:**
   - Keep `README.md`, `docs/USER-GUIDE.md`, and `docs/CLI-REFERENCE.md` concise, active-voice, and plain-language (ASD-STE100 style).
   - Keep `CHANGELOG.md` curated for humans (no raw commit dumps) with ISO 8601 (`YYYY-MM-DD`) dates.
4. **Screenshot Freshness:**
   - Whenever UI changes touch a view covered by `SHOTS`, re-run `node scripts/render_doc_screenshots.mjs` and inspect each modified PNG visually.
