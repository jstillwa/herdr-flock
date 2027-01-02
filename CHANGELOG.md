# Changelog

This file lists changes to `herdr-flock`.

The format uses [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
This project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.0] - 2027-01-01

### Added

- Add `GET /snapshot?view=hot` (`snapshot_hot` feature, `W/"hot-rev-{rev}"` ETag, `Cache-Control: private, no-cache`, isolated gzip cache, progressive overflow shedding) projecting only active/pending fleet state (`ack_watermarks` replacing bulk `run_events`, non-closed 18-field `assignments`, summarized roster profiles with `content_hash`), plus lazy client hydration for full agent profiles (`GET /agents/{slug}`) and notes (`GET /notes`) and periodic `bump_revision=False` SQLite retention in `HubSupervisor` (PRs #20, #22).
- Add `GET /usage` (`usage` feature, narrow SQL + `blake2b` ETag + `304`) and isolate `record_run_usage()` from global `/snapshot` revisions (`bump_revision=False`) so 30s token telemetry never triggers full snapshot re-downloads (PR #19).
- Add role-context and protocol reinjection (every 250K tokens and after compaction) across injected agent roles, paired with Budget Radar live context-remaining pills in the Desktop UI (PR #18).
- Add permanent CI invariant barriers for bounded snapshots, revision isolation, and client memory/lifecycle caps (`.agent/review/INVARIANTS.md`, `tests/test_snapshot_boundedness_barrier.py`, `tests/test_mod_memory_lifecycle.mjs`, PR #21).
- Add on-device `sherpa-onnx` hands-free wake-word listening for `plugins/voice-agent/` (`wake.py`, `wake_setup.py`, `wake.js`, `voice-agent-voices/main.js`, PR #13) with echo pausing, barge-in mode, `ok herdr` preset support, and bounded `0600` diagnostics (`state/wake.log`, `state/wake-stderr.log`).
- Add stable per-agent spoken callsigns (`Alpha`, `Bravo`, `Delta`, ..., editable to custom codes such as `TLC`), outbound callsign speech prefixes (`Announce callsign` toggle), clickable banner `To: <CODE>` target indicator/highlight, wake-hit target locking, and single-call Gemini roster-aware speech routing (`voice_routing.py`, `callsigns.js`, `bifrost_common.py`, `listen.py`, `banner.js`, `voice-agent-agents/main.js`) with safe low-confidence refusal (`"I couldn't find the window you wanted"`).
- Add `docs/superpowers/specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md`, `docs/PLAN-Review-Swarm-Remediation.md`, and `.project/Reports/REPORT-2026-12-21-Voice-Agent-Wake-AGC-Callsigns-And-Playback-Lock.md`.

### Changed

- Bound QuickJS client heap and lifecycle across `herdr/mods/team/`: cap closed beads to 1 newest-first page (200), enforce single-copy `FleetIndexes` swaps, isolate per-generation background loops and SSE cancellation, apply LRU/FIFO caps on client caches, use streaming FNV-1a digesting (`client_digest.js`), request `/snapshot?view=hot` optimistically on cold start with 400/422 fallback, and dispose all transient caches on `TeamMod.close()` (PRs #19, #21, #22).
- Remediate 260 verified `review-swarm` findings across 70 system invariants across CLI, Hub, mods, ops, and voice-agent (Waves 0-3, PR #14), including gating ancestor `.env` credential walks in `plugins/voice-agent/bin/bifrost_common.py` behind `HERDR_VOICE_ALLOW_DOTENV`.
- Update `.agent/project/REF/REF-Herdr-Flock-Architecture-Invariants.md` with Voice Agent AGC/KWS, OS playback lock, roster routing, and `.env` isolation lessons learned.

### Fixed

- Fix QuickJS `out of memory` cascades and false "hub unreachable" retry storms by separating local runtime/OOM faults from remote HTTP errors (`client_errors.js`), dropping `raw.trim()` full-string copies in `parseJsonSafe`, preserving `hubEtag` on local faults, and applying 30s–300s local-error backoff (PR #19).
- Fix completed temp subagents sticking in `Working` / `Subagents (N)` after their turn ends (PR #16).
- Fix default hub and Beads token path resolution to fall back cleanly to `~/.local/state/` when `~/.config/` tokens are absent (PR #17).
- Fix missed live macOS wake-word detections by adding noise-gated `StreamingAGC` with windowed stationary-floor adaptation (`estimate_stationary_floor` in `wake_setup.py`), synchronizing JS and Python default KWS thresholds to `0.15` (`Strict 0.25`, `Balanced 0.15`, `Sensitive 0.10`), pruning high-FP aliases (`"header"`, `"harder"`, `"herd her"`), and isolating `--test-wav` from live `state/wake-keywords.txt`.
- Fix simultaneous overlapping voice playback by enforcing an OS-level exclusive playback mutex (`state/say.lock`) in `plugins/voice-agent/bin/say.py`, claiming `now.json` before TTS synthesis, adding `state/say-canceled.json`, unique `--preview` job IDs, tracked `player_pid` / Windows tree cleanup, and `stopGate` + external preemption recovery in `plugins/voice-agent/mods/voice-agent/main.js`.

## [0.5.0] - 2026-12-18

### Added

- Add `--space [MACHINE/]SPACE_ID` to `team spawn` and `team teams launch` to attach a Lead or standalone agent to one open Herdr Space. The CLI verifies the Space live through `hc ls` and `hc get` before any mutation, exits with code `2` on invalid, unknown, missing, mismatched, or subordinate targets, and reports `space_attachment_verified` (with `space_warning` when Herdr does not confirm placement) after launch.
- Add the Sidebar **Spaces** quick-launcher (`#team-btn-spaces-launcher`, `team.spaces-launcher`) to resume any open Herdr Space or start an unmanaged shell or last used agent tab in it through `tab.new`.
- Add the `space-menu` popup (right-click a **By space** header) with **Resume active tab**, **Quick tab (unmanaged)** shell and `knownAgents` launches, and **Managed Flock** Spawn Agent, Load Team, and Create Temp actions prefilled for the Space.
- Add a collapsed, 15-row paged **Other open spaces (N)** footer in **By space** mode for open Spaces without live agents.
- Add an Open Spaces (**Spaces**) dropdown to Spawn Agent, Load Team Preset, and Create Temp Agent that fills machine and repo, binds the launch with `--space`, and shows a visible notice whenever the binding drops.
- Add the Omnibar `tab [shell|HARNESS] [SPACE]` verb and lower-ranked fuzzy `SPACE` rows that resume a Space's active tab.
- Add a **`+ Agent`** button to the Shells header that opens the shell's Space actions or a prefilled Spawn Agent dialog.

### Fixed

- Thread `hc_runner` into watchdog screen-tail capture (`_capture_raw_screen_tail`, `_capture_screen_tail`) and route plain-text `hc read` in `adapt_hc_runner` to `default_hc_runner` when wrapping `default_json_hc_runner` so tests never escape to live host terminals while production loop detection stays intact.
- Fix Python 3.13 Windows handoff test (`shutil.which` stub under `sys.platform == "win32"`), Linux `EMFILE` inotify-saturation 304 test coverage, and pre-existing `ruff` lint/format issues across `scripts/migrate_stage_labels.py`, `shepherd_copilot.py`, `updates.py`, `test_updates.py`, and `test_upgrade_command.py`.

## [0.4.6] - 2026-12-17

### Changed

- Scope default Desktop Inbox, Sidebar/dock red badge, floating attention counter, notifications, escalations, and Board `Asks me` filter strictly to **Needs Human** (`audience: "human"`) operator-actionable items (`prompt`, `question`, `webhook`, `chain_escalation`, `launch_failure`, operator-targeted Shepherd proposals, beads explicitly labeled `stage:needs-human` or assigned to `human` / `lead_addr === "human"`, and failed messages involving `human`), and move orphaned agent `stage:review` / `stage:failed` beads, agent `stalled_run` / `stalled_agent_queue`, agent-to-agent `failed_message`, and orphaned waiting parents to an opt-in **`Fleet`** filter pill excluded from badges and alerts (`herdr/mods/team/views/helpers/{attention_collect,attention,beads,fleet_indexes}.js`, `views/inbox/{index,attention_queue,attention_evidence,bead_alerts}.js`, `views/overlays/attention_counter.js`).
- Bump `LEAD-PROTOCOL.md` to Version 2 (`src/herdr_team/protocol/LEAD-PROTOCOL.md`, `src/herdr_team/protocol/__init__.py`) instructing newly started Team Leads to inspect and adopt orphaned `stage:review` and `stage:failed` beads in `TEAM_PROJECT` on onboarding and to reserve `stage:needs-human` / `team ask` for true operator decisions.

### Fixed

- Fix pending Shepherd Copilot `context_rule`, `memory_upkeep`, and `repo_knowledge` proposals being silently hidden whenever their source `bead_id` is closed (such as retro rules generated at bead close) by restricting closed-bead suppression to `triage` proposals only, and stop swallowing operator-targeted `copilot_triage` proposals into Fleet-scoped `stalled_run` cards (`herdr/mods/team/views/helpers/attention_collect.js`).
- Fix `review_ownership.js` marking a project's `stage:review` / `stage:failed` beads as orphaned when a previous direct Lead terminal exited even though a live replacement Lead is running on the same project (`live_project_lead_handoff`).

## [0.4.5] - 2026-12-17

### Fixed

- Fix Inbox Question, Prompt, and Request-Changes inline inputs losing focus immediately on click and Question/Structured option highlights not visibly switching (`herdr/mods/team/views/inbox/{ask_me,prompt_card,prompt_structured,review_card,index}.js`): stop `mouse_down:left` propagation on inline input wrappers, option rows, and action buttons so the parent `inbox-queue-item` focus handler does not steal focus to `queueHandle`, move Question context buttons (`Peek`, `Open Room`, `Detail`) to their own row so the custom answer input gets full width, wire Enter-to-submit on `replyInput`, reserve the accent outline exclusively for the selected option (rendering a `Recommended` pill instead of a blue border on unselected recommended options), and guard hover styling so it never masks the selected highlight.

## [0.4.4] - 2026-12-17

### Added

- Add terminal origin context (`<agent> @ <machine> (<status>)` with live-Lead fallback or `exited` badge), bead title and project chips, and `Peek`, `Open Room`, `Detail`, and inline `Tail` actions to Inbox `QUESTION` (`team ask`) cards, plus queue-header `Peek` and `Tail` for live-terminal `needs_you_bead`, `review_bead`, and `failed_message` items (`herdr/mods/team/views/inbox/{ask_me,attention_evidence,attention_queue,queue_keys,index}.js`).

### Fixed

- Fix `team ask` caller attribution when a Team Lead or live terminal asks a question on a bead whose latest run belongs to another or completed worker (`src/herdr_team/commands/_messaging_questions.py`): resolve the calling terminal's own agent, terminal, and run instead of inheriting the completed worker's agent.

## [0.4.3] - 2026-12-17

### Changed

- Split shipped runtime spawn protocol by role into `LEAD-PROTOCOL.md` (v1, injected for `--as-lead` Team Leads with explicit git integration, `team merge`, pushing/PR, `team beads close`, and `team clean` ownership) and `WORKER-PROTOCOL.md` (v2, injected for non-lead workers with positive, structured XML prompt framing, explicit rationale, and Lead/operator override support for rebasing/pushing/branch ops) (`src/herdr_team/protocol/`, `commands/spawn.py`, `commands/_spawn_prompt.py`, `_memory_upkeep.py`).

## [0.4.2] - 2026-12-16

### Added

- Add tiered Desktop `bd serve` bead fetching and delta caching (`herdr/mods/team/client_beads.js`, `client.js`, `client_refresh.js`, `client_optimistic.js`, `views/board/toolbar.js`): steady-state polls fetch only open beads, targeted detail reads resolve 1-3 disappeared open beads, cold loads parallelize open full + closed brief pages, `Show archived` triggers an on-demand closed refresh, and unchanged polls preserve `state.beads`/`readyIds` references for `FleetIndexes`.
- Add scoped gzip compression (`Content-Encoding: gzip`, `Vary: Accept-Encoding`) with deterministic single-entry caching and RFC 9110 weak ETags (`W/"rev-..."`) on `GET /snapshot` (`src/herdr_team/hub/http.py`, `hub/routes/snapshot.py`, `hub/app.py`, `herdr/mods/team/client_transport.js`), leaving SSE `/events` uncompressed.
- Add brief `bd serve` snapshot polling with page size 1,000 (`all_issues=True, limit=1000, brief=True` with `400`/`422` fallback, still paginating past 1,000 issues) and `fetch_gen`-ordered atomic cache/revision publication in `team-hub` (`src/herdr_team/hub/_bd_snapshot.py`, `hub/context.py`, `beads.py`).
- Add structured rotating `drain.log.jsonl` (`2 MiB x 2` backups, `0600` perms) alongside UTC-timestamped, error-coalesced `drain.log` text output and duplicate-free `team logs --source drain` parsing (`src/herdr_team/commands/messages.py`, `core/diag_log.py`).

### Fixed

- Fix `team messages drain --watch` idle keep-alive disconnects (`RemoteProtocolError`/`ReadError`/`WriteError`), unbounded tick memory growth, and hot-loop error spam (`src/herdr_team/_hub_client_base.py`, `beads.py`, `commands/messages.py`): configure `httpx.Limits(keepalive_expiry=55.0)` with a single-shot stale-socket retry for idempotent `GET` requests, cache idle `IdentityContext` for 60s while forcing fresh discovery before claiming local work or flushing pending acks, stop retaining ticks in infinite watch mode (`collect_ticks=False`), and add clamped exponential backoff with jitter and chunked stop waits.
- Fix `team logs` Windows drain-log path detection (`sys.platform == "win32"`) and preserve pre-cutover `drain.log` history and raw traceback continuation lines (`src/herdr_team/core/diag_log.py`).
- Harden Hub deploy and `team upgrade --server` rollback scripts (`scripts/deploy.sh`, `scripts/deploy_hub_swap.sh`, `src/herdr_team/_upgrade_server_scripts.py`): enforce `flock` single-deploy exclusion, stop-before-swap, transactional `EXIT`-trap rollback with SQLite backup restore on schema bumps, `--reinstall-package herdr-team` + `importlib.metadata` version verification, `LICENSE` packaging, and bounded `.prev`/`.failed` directory pruning.

## [0.4.1] - 2026-12-16

### Added

- Add Herdr Space sorting (`A-Z` and `Activity`) via per-machine `space.move` batches (`views/sidebar/space_groups.js`, `views/sidebar/index.js`, `lifecycle.js`, `mod.json`): adds a compact **A-Z** button next to **By space** and Command Palette commands (`team.sort-spaces-az`, `team.sort-spaces-activity`) that reorder spaces in Herdr Desktop so both `team` and `main` layouts reflect the sorted order.
- Add **Collapse teams** / **Expand teams** pill (`#team-collapse-all-leads`) and Command Palette command (`team.toggle-collapse-teams`) to fold all nested team workers in the Sidebar and skip rendering collapsed worker cards (`views/sidebar/{index,nav}.js`, `views/helpers/focus.js`, `lifecycle.js`, `mod.json`).
- Add inline actions (**Open Room** when live, **Move to Ready**, and two-click **Close**) to Inbox `Needs You` bead cards (`views/inbox/{bead_alerts,attention_queue}.js`).
- Add throttled `render_slow` (`>= 35 ms`) QuickJS frame telemetry in `herdr/mods/team/main.js` and an FFI-call-count (`<= 1` per view) plus GPUI node-budget regression gate across all 12 views (`tests/test_mod_render_perf_indexes.mjs`).

### Fixed

- Fix Inbox QuickJS render-budget `interrupted` errors (including `everyone_feed.js`) and Sidebar `40-61 ms` tick spikes (`views/inbox/**`, `views/helpers/{fleet_indexes,beads,cards}.js`, `views/room/composer.js`, `views/sidebar/{index,nav}.js`): eliminate per-card `terminals()` FFI calls in Inbox (`21 -> 1`) and Room composer (`2 -> 1`), cache `spacesList`, `latestHandoffsByBead`, `latestMqByBead`, `reviewCtx`, and `getAttentionItems` on `staticIdx` across `turn++`/`working` ticks, replace 600-key `addrProject`/`addrInfo` clones with `Object.create`, skip closed Inbox `To:` dropdown item builds, and paginate Sidebar (`40`), Inbox Ask Me (`15`), and Inbox Everyone (`20`).
- Fix Inbox surfacing project-scoped `stage:review` beads without runs/assignees and Lead-owned `stage:failed` subtasks when a live Lead already owns that project (`views/helpers/review_ownership.js`, `views/helpers/attention_collect.js`), while continuing to surface explicit `human`-owned items, `stage:needs-human`, and beads with dead or absent Leads.

## [0.4.0] - 2026-12-16

### Added

- Add local structured JSONL diagnostic logging across the Desktop mod (`~/.local/state/herdr-team/client.log.jsonl`), `team-hub` (`hub.log.jsonl` + formatted stderr with `--log-file`, `--log-level`, and `--slow-request-ms`), and `team` CLI (`cli.log.jsonl`), plus `team logs` (`--source`, `--level`, `--since`, `--event`, `--grep`, `--summary`, `--paths`, `--clear`, `--json`) with `0600` file permissions and automatic credential/URL/payload redaction.

### Fixed

- Fix QuickJS per-frame render-budget `interrupted` errors on large fleets (`compareRoomShells` in `views/shells/data.js` and panel renders across Room, Sidebar, Board, Temps, and Overview): add O(1) `Map` terminal routing in `routeForCanonicalTerminal`, cache `spaceIndex` and `termsByCanonical` on `FleetIndexes`, eliminate duplicate FFI reads and add a `matchingOnly` fast path plus O(N) `mergeSortedShells` in `collectRoomShells`, cache Board bead partitioning and Done sorting across terminal-only ticks, fast-path `collectOrphanedLeadCards` without sorting runs, and paginate Overview at 30 agents (`DEFAULT_OVERVIEW_LIMIT`).
- Fix SSE `/events` failing to reconnect after layout switches (`main.js`, `client_refresh.js`): guard `sidebar.close()` by active sidebar ownership so an outgoing sidebar cannot set `_sseStopped = true` or stop a replacement sidebar's event stream, guard stale SSE cleanup by active signal, self-heal overdue `sseReconnectTimer` callbacks in `ensureEventStream`, flush client diagnostic logs earlier in the maintenance tick, and use a single completion timestamp for poll gating.
- Fix `team logs` on Windows reporting `drain.log` as missing by falling back to `%LOCALAPPDATA%\herdr-team\drain.log` when the default state directory has no `drain.log` (`src/herdr_team/core/diag_log.py`).
- Fix hygiene and type checks across `tests/test_architecture_hygiene.py`, `tests/_herdr_loader.mjs`, `scripts/migrate_stage_labels.py`, and `src/herdr_team/shepherd_copilot.py`.

## [0.3.0] - 2026-12-14

### Added

- Add universal `hc` agent-done auto-read (`working -> done` / `working -> blocked` status watcher with local-hook and flicker deduplication) and full Windows + macOS + Linux support (`winsound`/`System.Speech`, DirectShow mic, PowerShell clipboard, and `install.ps1`) to `plugins/voice-agent/`.
- Add GitHub update checking with 6-hour ETag caching in `team-hub` (`GET /updates`, `POST /updates/check`, `/snapshot` `updates` feature) and `team upgrade check`.
- Add Sidebar `Upgrade` pill, **Config -> Updates** card (`Releases` and `main` channels, skip controls), and **Upgrade** dialog (`team.upgrade`) with changelogs and live progress.
- Add `team upgrade` (`--client`, `--server`, `--all`, `status`) with Server-first ordering, Linux systemd `/healthz` rollback, dirty-checkout guards, and Windows detached handoff.
- Add automatic Herdr Space adoption at spawn time (`src/herdr_team/_herdr_space_adopt.py`, `src/herdr_team/commands/spawn.py`, `src/herdr_team/commands/_spawn_prompt.py`): newly spawned Team Leads and standalone single agents automatically receive `--label herdr.space=<id> --label herdr.tab=<id>`, reusing an existing live Space on the target machine when a terminal shares the same repo/workspace path (or creating a fresh local `sp...` / `tb...` ID), while subordinate team workers remain headless under their Lead's Space.
- Add **Group by Space** (`By space` pill next to `Attention first`, `team.group-by-space` Command Palette command, and Saved Views persistence) in the Sidebar (`herdr/mods/team/views/sidebar/space_groups.js`, `index.js`, `filter_helpers.js`, `views/helpers/saved_views.js`, `lifecycle.js`, `mod.json`): groups each Team (Lead + nested workers) under its Lead's Herdr Space, places unspaced/headless sessions under `No space`, adds collapsible space headers with agent counts, remote host badges, and collapsed urgency badges, and aligns `setAgentOrder` with expanded space order.

### Fixed

- Fix Inbox and Board `stage:review` cards for human-owned and branchless beads (`herdr/mods/team/views/helpers/beads.js`, `views/board/kanban.js`, `views/inbox/review_card.js`): show `waits on: you` instead of `waits on: lead` when `lead_addr` is empty or `"human"`, show `READY FOR REVIEW` instead of `AWAITING MERGE` when no git branch is linked, hide disabled `Merge Branch` / `Queue Merge` buttons on branchless reviews, and omit worker-steering wording from `Request changes` tooltips when no terminal is linked.
- Fix QuickJS per-frame render-budget timeouts (`"This view could not be rendered"`) on large fleets (`client.js`, `views/helpers/fleet_indexes.js`, `views/overlays/omnibar.js`, `views/helpers/omnibar_commands.js`, `views/overlays/load_team.js`, `views/temps.js`, `views/memory.js`): split `FleetIndexes` into a static Hub/BD tier (`_staticFleetCache` surviving live terminal ticks) and lazy `reviewCtx` getter, remove per-terminal array allocations and sorting from `computeTerminalsSignature`, reuse cached `fleetIndexes` in Omnibar and Load Team, and add 40-item pagination to Temps, Memory, and Load Team's open-bead picker.
- Fix multi-agent team launches (`team teams launch`, `runbooks run`, `move`, `resume`, `swap`) timing out at 60s and falling back to bare `exec("team", ...)` with a misleading `cannot run team: program not found` error (`herdr/mods/team/client_transport.js`, `views/overlays/launch_probe.js`, `views/overlays/load_team.js`): raise the default timeout for multi-agent CLI operations to 240s, forward `timeoutMs` and `asyncCx.sleep` through `runLaunchAndFocus`, and restrict the PATH fallback strictly to not-found (`ENOENT`) errors.

## [0.2.0] - 2026-12-11

### Added

- Add launch-time **Project** selection and creation (`PROJECT (OPTIONAL)` text input plus `Pick` dropdown and `^[a-z0-9-]{1,64}$` preflight check) in the **Load Team Preset** dialog (`herdr/mods/team/views/overlays/load_team.js`, `shell.js`), supporting `--project ""` when clearing a preset's default project.
- Add default 50-lane pagination (`Show +50 more` / `Top 50`) in Flock Timeline Swimlanes (`herdr/mods/team/views/timeline/swimlanes.js`, `index.js`).
- Add **Shells** tab to the Room drawer listing that agent's shells and other live shells, with an inline output peek, **Open**, and a two-click **Stop** (`herdr/mods/team/views/room/drawer_shell.js`).
- Add `team beads import-jira <KEY|JQL>` via `twg` (local, or over `hc exec` to a machine that has it): dry-run by default, `--apply` to create, deduplicated by a `jira:<KEY>` label.
- Add **Import from Jira** to the Board toolbar: preview what a key or JQL would create, then import with one click (`herdr/mods/team/views/overlays/import_jira.js`).
- Add the **port-forward** mod: Cmd/Ctrl-click a `localhost` link in a remote terminal to forward that port over SSH and open it locally, torn down when the terminal ends or the server stops answering (`herdr/mods/port-forward/`).
- Add the **remote-files** mod: Cmd/Ctrl-click a remote file path to view it (Markdown rendered, other text as source), edit and save it back, download it, or upload to the remote machine, in verified chunks with no partial files (`herdr/mods/remote-files/`).
- Add `team inbox` for a grouped operator inbox overview from the terminal, with `--json` (`src/herdr_team/commands/inbox.py`).
- Add `team stop <run|terminal> --reason` to end a run deliberately so it is recorded as `stopped_by_lead` instead of an unreported exit.
- Add a project picker to the **New Task** dialog, defaulting to the Board's project filter, with new-slug entry and an optimistic project badge on the created card.
- Add **Edit** to the Runbook launch overlay, reusing the save form against a new `PUT /runbooks/{slug}` (slug immutable).
- Add type-to-filter search to every pick list with more than 8 items, including the folder picker.
- Add two-way sync between Herdr tab/space names and agent card titles (`views/helpers/window_labels.js`).
- Add lead notices when a project bead gets a comment or change, batched per bead and routed to the lead first.
- Add a 4-hour continuous-work watchdog ceiling for lead runs (`lead_working_watchdog_sec`), keeping 30 minutes for workers.
- Add warnings when commits are pushed to a bead branch after it merged, reopening the bead and notifying the lead.
- Add explicit timeouts to every `hc()` call in the mods, with a hygiene test that bans bare calls.
- Add a per-test timeout to both suites (20s per test and a 60s per-file watchdog in node, 120s per test in pytest) that names the open handle on expiry.
- Add the dedicated master-detail **Shells** room (`shells-stage`) with deterministic sort, next-visible-row selection advance on stop, `team.parent`-only `Agent:` owner chips, and remove the Room drawer Shells tab (`herdr/mods/team/views/shells/`, `herdr/layouts/team.json`).
- Add extensible right-click **Clone agent** and **Clone team to preset** actions to sidebar and Room menus (`herdr/mods/team/views/overlays/agent_menu_registry.js`).
- Add shared `Cancel` / two-click `Discard?` confirmation (`cancelBtn` in `views/ui.js`) across inline create forms in Studio and Automations.
- Add `ORPHANED` sidebar status and **Restart lead** recovery with auto re-parenting (`PATCH /runs/{id}` `lead_addr` + `hc label`) and opt-in `lead_loop_watchdog_count` (`herdr-t7i.60`).
- Add 40-item **Everyone** feed pagination (`Show +40 more` / `Latest 40`) in **Inbox** (`herdr/mods/team/views/inbox/everyone_feed.js`).
- Add `hc_exec_python_script()` (`src/herdr_team/herdr.py`) to frame large generated Python programs and stdin payloads over stdin, keeping command lines well below Windows' 32,767-character limit (`WinError 206`).
- Add cross-host and cross-harness session adapters (`src/herdr_team/session_conv.py`, `session_readers.py`, `session_writers.py`) porting `jstillwa/agent-swap` native session extraction and materialization for `claude`, `pi`, `codex`, `agy` (context-file fallback), and read-only `opencode`, with `resume_session` / `resume_prompt` launcher support (`_herdr_harness.py`, `commands/spawn.py`).
- Add atomic `POST /messages/retarget` (`src/herdr_team/hub/routes/messages.py`, `store_messages.py`, `store_questions.py`, `_hub_client_core.py`, `_hub_client_ops.py`) to migrate queued messages and pending questions when an agent moves or resumes.
- Add `team move`, `team resume`, and `team swap` CLI commands (`src/herdr_team/commands/move.py`, `_move_*.py`, `cli.py`) for single-agent and `--team` cross-host migrations, same-host fast-path resumes (including exited/orphaned agents), and harness switches.
- Add right-click **Switch harness...**, **Restart & resume...**, **Move to host...**, and **Move team to host...** actions plus the unified `move-agent` dialog (`herdr/mods/team/views/overlays/move_agent.js`, `move_agent_helpers.js`, `agent_menu_registry.js`, `agent_menu_actions.js`, `registry.js`) and a **Resume prior conversation** checkbox in **Restart lead** (`restart_lead.js`).
- Add Sidebar status (`All` / `Attention` / `Working` / `Idle`) and scope (`All` / `Managed` / `Leads` / `Unmanaged`) filter pills, 1-click **Clear filters**, auto-hidden unused machine/project controls, and inline **Saved Views** quick-save/active-indicator/reset (`herdr/mods/team/views/sidebar/filters.js`, `filter_helpers.js`, `helpers/saved_views.js`).
- Add Fleet Overview summary card (`Task`, `Done`, `Now`, mode/cache badges, relative age, inline **Refresh** / **Force**, and shared `client._overviewSummaries` sync across Overview and Room Drawer) to the Room drawer (`herdr/mods/team/views/room/drawer_summary.js`, `views/overview/state.js`) plus `team summary --terminal <ADDR>` single-agent extraction (`src/herdr_team/summaries.py`, `_summaries_llm.py`, `commands/summary.py`, `herdr-dot8`).
- Add a unified background **Session Journal** (`herdr-ckai`): extends `team summary` with a single redacted/fenced `Step:` milestone line, local `0600` `journal[-20:]` persistence, verified-only `--background` ticks (`summary.background_journal = true` default, 60s hidden / 20s visible), atomic `120/hr` rolling LLM call cap (including retry-slot reservation), `--clear-journal` with epoch reconciliation, `hc_exec_python_script` tempdir cleanup, dedicated 3-tab Room Drawer (`[ Bead | Overview | Agent ]`) with newest-first `HH:MM` 2-line entries, and compact `Journal N` Overview jump chips (`src/herdr_team/summaries.py`, `_summaries_llm.py`, `herdr.py`, `session_conv.py`, `herdr/mods/team/views/room/drawer_summary.js`, `index.js`, `views/overview/state.js`, `card.js`, `main.js`).
- Add **Room** companion shell tab bar (`#room-tabs-bar`: `#room-tab-agent`, companion shell tabs matched by `team.parent`, same-machine Herdr space, or workspace/worktree folder, per-tab close button, and **+ Shell** spawning in-place via `SHARED_KEYS.ROOM_ACTIVE_TERMINAL`) while keeping Room Header, Composer, Drawer, and Sidebar anchored to the owning agent (`herdr/mods/team/views/room/tabs.js`, `header.js`, `context.js`, `views/shells/data.js`, `views/helpers/focus.js`).
- Add frameless `window_drag: true` header bars (`sidebar-top`, `room-header`, `shells-header`, `panel-header`) and native-style **Minimize** / **Maximize-Restore** / **Close** caption controls (`window()?.buttons`) across all Team views (`herdr/layouts/team.json`, `herdr/mods/team/views/window_controls.js`, `icons/win-*.svg`).
- Compact all Sidebar agent cards (Lead, orphaned Lead, standalone, and nested worker) to a 2-line layout with urgency-tinted collapsed Lead `[> N]` toggle chips and full breakdown hover tooltips (`herdr/mods/team/views/sidebar/agent_card.js`, `herdr-n9gg`).
- Add one-click clipboard copy buttons (`icons/copy.svg`, `views/ui.js`, `failed_cards.js`) with check-mark `"Copied"` feedback across every Inbox message, attention card, evidence preview, and error banner/strip (`herdr/mods/team/views/ui.js`, `views/inbox/**`, `herdr-s1ve`).

### Changed

- Rewrite `README.md`, `docs/USER-GUIDE.md`, and `docs/CLI-REFERENCE.md` in ASD-STE100 Simplified Technical English (0 passive sentences, Flesch Reading Ease 71.9-72.4, FK grade 6.1-6.3, Fog 7.4-8.0) and refresh all 11 Retina `docs/images/*.png` screenshots to cover Room companion shell tabs, frameless chrome, Inbox copy controls, compact 2-line Sidebar cards, and Automations chains (`scripts/screenshots/**`).
- Break the 3-way circular import cycle across `focus.js`, `cards.js`, and `shells/data.js` by extracting `views/helpers/terminal_kind.js`, unify `buildTerminalCard` + `resolveFocusedContext` (graduating `collectAgentCards`, `resolveFocusedContext`, `buildBaseState`, and `buildDemoTerminalsAndAgents` out of `FUNCTION_SIZE_ALLOWLIST`), collapse depth-0/depth-1 Sidebar card rendering (`agent_card.js` 726 -> 427 lines), move `renderCopyBtn`/`renderCopyableErrorBanner` into `views/ui.js` (deleting `views/inbox/copy_btn.js`), extract & parallelize `views/overlays/terminal_send.js` (`terminal_dialogs.js` 778 -> 529 lines), and extract `src/herdr_team/hub/_reconciler_questions.py` (`reconciler.py` 796 -> 577 lines).
- Optimize connection speed and UI responsiveness: add <1ms `GET /snapshot` `ETag` `304` fast-path with a 5s `bd serve` TTL cache and fallback (`hub/routes/snapshot.py`, `hub/context.py`), lock-free `HubDatabase.revision` for SSE (`hub/db.py`), `uvicorn` `timeout_keep_alive=65` (`hub_server.py`), SQLite migration `v36` snapshot query indexes (`hub/migrations.py`), 60s Hub identity-bindings cache and per-machine `is_windows_target()` cache (`herdr.py`), concurrent JS `_bgQueue` (concurrency 6), O(1) `FleetIndexes` direct-reference caching, SSE `onRevision` 150ms burst coalescing, and pre-filtered local queue draining (`lifecycle_queue.js`).

- Scope `team` mode persistent terminal reuse in `TerminalIndex.collect_persistent_terminals()`, `claim_persistent_member()`, and `_launch_floor_team()` by normalized `repo` path (`src/herdr_team/terminals.py`, `dispatch.py`, `commands/teams.py`) so launches without a `project` do not hijack persistent teams in other repositories.
- Update `docs/USER-GUIDE.md` to document repo-scoped `team` mode reuse and launch-time Project selection in **Load Team Preset**.
- Make Board, Inbox, Room and review actions respond instantly through one optimistic-update layer: the change shows at once, the call runs in the background, and a failure rolls back with a visible error. Long actions show stepped progress instead of a frozen dialog, and per-item busy state replaces pane-wide locks.
- Sort the Room drawer's shell list deterministically by folder path, then label, then address.
- Show worker cards with their bead context, so spawned workers on a team are distinguishable at a glance.
- Give Config proper loading, offline and overflow states.
- Compute agent permissions once in Python and serve them to the UI; a missing value now shows `bypass: ?` instead of a false `bypass: off`.
- Route Shepherd triage proposals to the lead first, escalating to the operator only after `triage_escalate_after_sec` (default 30 minutes) without an answer.
- Unify message delivery on one engine for the hub, the CLI drain, persistent assignment and the JS queue, so a fix lands in one place.
- Replace the `HubStore` and `HubClient` mixins with composed repositories and sub-clients, and the hub's ad-hoc startup with a supervisor.
- Load hub settings in one query from a declarative schema, and cache derived fleet indexes per hub revision so the Room, Inbox and sidebar do not recompute every frame.
- Enforce a 150-line function cap and a one-directional import layering rule with tests, and split every test file over 1,000 lines without removing a test.
- Remove the Timeline swimlanes lane graph (`views/timeline/swimlanes.js`, `views/helpers/timeline_swimlanes.js`) while retaining per-bead Timeline threads and moving `payloadOf`/`mergeRunEvents` into `views/helpers/run_events.js`.
- Deduplicate `move_agent_helpers.js`, `saved_views.js` / `filter_helpers.js`, `_hub_client_core.py` / `_hub_client_ops.py`, `_common.py` / `beads.py` / `complete.py`, `_reconciler_watchdog_silence.py`, `_move_preflight.py`, and remove the unreachable Codex ordinal branch in `session_writers.py` (`herdr-14at`).
- Optimize QuickJS frame rendering in **Inbox** and **Timeline**: bounded prefix scan and `indexOf` fence count in `truncateMarkdownPreview` (`views/ui.js`), per-frame party-name `Map` cache (`views/inbox/index.js`), `mergeRunEvents` sorted-unique fast-path (`views/helpers/run_events.js`), `isCanonicalTerminal` fast-path (`views/helpers/timeline.js`), and closed-dropdown skipping in `renderTimeline` (`views/timeline/index.js`).
- Remove the redundant **Approve & Close** button and `confirmApprove` confirmation state from the Board **Task Detail** overlay (`herdr/mods/team/views/overlays/bead_detail.js`, `bead_detail_actions.js`), using the existing **Done** transition above and retaining review approval in Inbox and Room.

### Fixed

- Fix Room focus stealing and chat/agent-card detachment (`views/helpers/focus.js`, `views/helpers/terminal_kind.js`, `views/room/context.js`, `views/room/tabs.js`, `views/room/composer.js`, `views/shells/data.js`, `views/shells/actions.js`, `lifecycle.js`): `maybeRecoverExitedRoomShell` and `restoreRoomTerminalFocus` now check live terminal state (`state !== "finished"`, with a 2-tick grace window for missing terminals) instead of `program.shell === true`, guard background recovery and 40ms focus retries against `SHARED_KEYS.COMPOSER_FOCUSED` and `ROOM_ACTIVE_TERMINAL`, anchor `SELECTED_TERMINAL` before shell focus with `{ preferSelected: true }` in Room, tag spawned companion shells with `team.shell=1` and `team.parent=<owner>`, preserve composer drafts across `canonical <-> bare` key transitions, and fix Windows Close caption button SVG hover contrast (`views/window_controls.js`) and `card.isManaged` tooltips (`views/sidebar/agent_card.js`).
- Fix spurious `"lost connection"`, `"Hub unreachable"`, and `"Identity unavailable"` flashes (`client_transport.js`, `client_refresh.js`, `client.js`, `sse_client.js`): raise default GET timeout to 15s with 1 fast retry on transient network/502-504 errors, require 2 consecutive failures after initial sync before flipping `hubOnline`/`bdOnline = false` (preserving `hubEtag` on blip #1), drop degraded poll cadence to 5s even while SSE stays connected, preserve valid `identityContext` across transient `hc` timeouts (120s TTL), and raise SSE `readTimeoutMs` to 60s against a 15s server heartbeat.

- Pre-index handoff-in-flight state once per frame via `buildHandoffInFlightIndex(state)` (`views/helpers/timeline.js`, `views/sidebar/`, `views/timeline/swimlanes.js`), cache identity validation and address normalization (`views/helpers/identity.js`), memoize `parseTsMs`, batch `PathBuilder` arrow overlays, and optimize card/budget/escalation helpers to prevent QuickJS render timeouts (`herdr-t7i.24`).
- Pass valid string IDs (`tl-refresh`, `tl-offline-banner`) to `refreshIconBtn` and `offlineBanner` in `herdr/mods/team/views/timeline/index.js`.
- Guard `unref()` on sub-500ms `setTimeout` and mock `cx.sleep()` timers in `herdr/mods/team/client_transport.js` and `tests/_herdr_loader.mjs` so `node --test` under Node v22+ waits for short test timeouts instead of exiting early.
- Fix the Room failing to render when the hub advertised the merge-queue feature: a `null` child is now filtered, and the strict test harness rejects `null` children the way real GPUI does.
- Fix a live Room break where the Send button's idle border passed `transparent`, which GPUI rejects as a color; the strict harness now rejects invalid colors for `bg`, `border_color` and `text_color` so it cannot recur.
- Fix `scripts/install_mod.sh` silently skipping the personal-layout `link_handlers` update on systems where `bash` is Apple's 3.2: a one-line Python dict literal inside a heredoc was mangled, so the embedded script failed and the script still exited 0.
- Fix answers to a worker's question not reaching the lead, a second answer silently overwriting the first, and `--chosen` counting options from 0 instead of 1.
- Fix an undeliverable message (recipient exited) being lost instead of returned to its sender.
- Fix a worker exiting without reporting marking or commenting on an already-closed bead.
- Fix `team send lead` and `team ask` routing to unrelated Leads when `TEAM_RUN_ID` is unset (`src/herdr_team/commands/messaging.py`, `_messaging_questions.py`, `_common.py`, `_terminals_resolve.py`) by resolving the caller terminal's active run, `team.parent` label, and `cwd` and raising `TargetAmbiguousError` on ambiguous unscoped Leads.
- Fix Leads missing idle/silent workers (`src/herdr_team/hub/_reconciler_watchdog.py`, `_reconciler_watchdog_silence.py`, `migrations.py` v35, `store_runs_watchdog.py`): enable `min_turn = 0` idle checks on bead-bound runs and alert Leads once per unanswered delivered `request` message even on persistent teammates without a bead.
- Fix **Runbook Launch** nested dual-scrolling (`herdr/mods/team/views/overlays/runbook_launch.js`, `runbook_preview.js`) by pinning the selector outside `ov-rb-body`, and detach `bead_menu.js` / `bead_detail.js` busy mutations (`views/ui.js`) onto the host background loop with error toasts.
- Fix Windows `argv` overflow (`WinError 206`) in `_repo_knowledge_git.py` and `_worktree_trust.py` by streaming JSON payloads via `hc_exec_python_script()` over stdin, and run verification commands via PowerShell on Windows targets (`src/herdr_team/herdr.py`, `handoffs.py`, `merge_queue.py`).
- Extend `_resolve_caller_terminal_context()` fallback (`HC_TERMINAL_ID`, `team.parent`, `cwd`) to `commands/_complete_notify.py` and `commands/_assign_dispatch.py`.
- Fix **Load Team Preset** modal dual-scrolling (`herdr/mods/team/views/overlays/load_team.js`, `load_team_members.js`): pin the preset list outside `ov-team-body` so there are zero nested scrollbars, add `flex_none()`, and show preset search above 4 presets.
- Fix two-way Herdr label sync (`herdr/mods/team/views/helpers/window_labels.js`, `window_labels_targets.js`, `lifecycle.js`): promote explicit agent renames in multi-tab spaces to `tab.rename` instead of renaming the shared space, prevent shared space/tab names from bleeding onto sibling cards (`isTargetOwner`), preserve sync state across layout switches, and prefer named Herdr tabs over stale `team.title` values.
- Fix cross-project bead and completion notifications leaking to unrelated Leads (`commands/spawn.py`, `_spawn_prompt.py`, `_complete_notify.py`, `beads.py`, `hub/_reconciler_bead_notices.py`) by stopping `--as-lead` spawns from inheriting `HC_TERMINAL_ID`, skipping Lead senders on `team beads close/move/update`, and enforcing project matching.
- Fix `[WinError 206]` remote summary extraction failures on Windows by routing `summaries._remote_extractor_script()` and `prompt_parsers/jsonl.py` remote probes through `hc_exec_python_script()` instead of `python3 -c <script>` argv, and fix Windows `C:\` path encoding in `encode_claude_project_dir()` and `pi_dir_candidates()`.
- Fix **Shells** room `+ New` and local `openAgentShell` / `openCustomShellTarget` launching on a remote focused space (`space.new` in Herdr 0.1.20+ inherits the focused space's machine unless `machine: ""` is passed), and default `+ New` to `local` with machine-named tooltips when no Room agent is focused or the target is offline.
- Fix `handoff: acked` falsely appearing on runs without a recent handoff record (`herdr/mods/team/views/helpers/timeline.js`).
- Fix the Config view not opening when the hub advertised the merge-queue feature.
- Fix `/exit` shutdown and exited-Lead Watchdog `FAILED DELIVERY` Inbox errors: treat dead-terminal `/exit` sends as satisfied and call `POST /runs/{id}/stop` (`client_actions.js`, `terminal_dialogs.js`, `bulk_exit.js`), classify authorized `/exit`-stopped runs as `stopped_by_lead` in `reconcile_once`, suppress Lead-targeted Watchdog/bead/triage notices across dead/exited/shell-reverted Leads (falling back to `human` on `provider_error` stalls), and filter dead-recipient `/exit` and Watchdog failures in Attention Queue while preserving bounce reports and live transport errors (`src/herdr_team/hub/_reconciler_exit_and_lead.py`, `reconciler.py`, `_reconciler_watchdog*.py`, `attention_collect.js`).
- Fix Windows NTFS `0700`/`0600` mode-bit checks in `HubStore` (`src/herdr_team/hub/db.py`) and Pi session-map directory creation (`scripts/pi-extensions/herdr-session-map.ts`), local worktree creation/cleanup path handling on Windows (`worktrees.py`, `_worktree_probe.py`, `_worktree_removal.py`, `commands/_clean_liveness.py`), and `ZoneInfo` `tzdata` dependency on Windows (`pyproject.toml`).

## [0.1.3] - 2026-11-30

### Added

- Add the standalone `plugins/voice-agent/` plugin (`voice-agent`, `voice-agent-agents`, and `voice-agent-voices` Herdr mods plus stdlib Python helpers, `install.sh`, `uninstall.sh`, and `README.md`).
- Add Bifrost Google Gemini TTS (`gemini-3.8-flash-lite-tts` default, `3.8 Flash`, `3.1 Flash`, `2.5 Flash`, `2.5 Pro`), Bifrost `gemini-3.5-transcribe` STT via `ffmpeg`, and API summarization (`claude-haiku-4-5-20251001`) with macOS `afplay`/`say`/`pbpaste` and Linux fallbacks.
- Add **Read last** (`read_last.py` + `hc read` capture) to extract and read the focused or target agent's latest response across Pi, Claude Code, Codex, OpenCode, and remote `hc` hosts without hooks, populating **Read all**.
- Add the searchable, machine-grouped **Agent Speech Routing** popup (`voice-agent-agents`) and 1-click **Follow focused** toggle, with all agents starting OFF by default (`Selected` mode).
- Add unit tests in `tests/test_mod_voice_agent.mjs` and `tests/test_voice_agent_python.py`.

### Changed

- Replace wrapped per-agent target pills in **Voices** (`voice-agent-voices`) with a scrollable `Popup` target dropdown (`Everyone (default)` or per-agent overrides).
- Extend `tests/_herdr_loader.mjs` with `spaces`, `panes`, `watchFolder`, and `image` mocks, and include `plugins/voice-agent` in `tests/test_code_hygiene.py`.

## [0.1.2] - 2026-11-30

### Added

- Add `team clean --all` in `commands/clean.py` for bulk worktree cleanup. Supports `--dry-run`, `--yes`, `--keep-branches`, `--machine`, and `--project`.
- Add `is_branch_merged` and `teardown_worktree_preserve_branch`. It commits dirty work, drops the folder, and keeps the branch.
- Add `--teardown` and `--keep-worktree` to `team complete`. Clean or merged temp worktrees now delete on exit.
- Add **Clean finished** and two-step **Force clean** buttons in **Temps**.
- Add a two-click **Stop** button (`hc kill`) on each **Overview** card.
- Add `team models list` and `src/herdr_team/models.py`. It finds harness models and caches them for 10 minutes.
- Add searchable `Popup` **Model** and **Thinking / Effort** dropdowns (`views/model_picker.js`). They work in Agent Editor, Create Temp, Config, and Team Member setup.
- Add the clickable **Customize Member** modal (`views/overlays/team_member.js`). Open it from Studio -> Teams or Load Team Preset.
- Add `team teams launch --member-overrides-json` for one-off launch edits. Saved files stay untouched.
- Add `ensure_pi_trust` to pre-seed `~/.pi/agent/trust.json` alongside `claude`, `codex`, and `agy` on spawn and Shepherd launch.

### Changed

- Open **Temps** on the **Actionable** filter (`Actionable`, `Active`, `Worktrees`, `Failed`, `History`).
- Lay out **Overview** cards in a 2-column grid and add hover tooltips to `LLM`, `Heuristic`, and `Cached` badges.
- Replace label-echo hover tips with clear action tooltips across all views, drawers, dropdowns, and modals.

### Fixed

- Detect immediate launch crashes (`hc get` + `hc read`) in `runLaunchAndFocus` and show the error inside the dialog instead of closing silently.
- Keep an explicit `props().machine` selection on initial **Load Team Preset** open instead of overwriting it with `preset.default_machine`.
- Hide closed sessions and Shepherd from **Overview** at once.
- Rotate queue sends across targets and keep FIFO order by name and address. New messages wait for the next tick.
- Bind delivered tasks only when the persistent run matches the target and the bead has no owner.
- Reuse parsed roster files on snapshot polls and skip bad presets. Keep revision order across edits and hub restarts.
- Sort cron runs by real time on clock rollbacks. Skip wildcard rules on plain days.
- Add a 15-second startup grace for new workers in the hub loop.
- Self-heal live agents in `reconcile_once` when a run shows false `exited_unreported`.
- Hide stale `exited_unreported` state on live terminals and closed beads in Sidebar, Lead rollups, Overview, and Room.

## [0.1.1] - 2026-11-28

### Added

- Add the **Fleet Overview** panel (`Overview`) with `Task`, `Done`, and `Now` cards. It loads cached data first, then runs live updates and filters.
- Add `team summary`, `[summary]` config keys, and the **Fleet Summary** Config card. Blank `summary.model` uses Shepherd's model (`inception/mercury-3`).
- Add log readers for `pi`, `claude`, `codex`, `agy`, and `opencode` with hash caching.
- Add `scripts/pi-extensions/herdr-session-map.ts` to map `$HC_TERMINAL_ID` and PID to Pi logs.
- Add **Browse** path pickers next to all 9 path fields. Use native dialogs on `local` and POSIX popups on remote hosts.
- Add hover tooltips to all buttons and controls across views, with UI tests.
- Add `agy` folder pre-trust (`settings.json` and `trustedFolders.json`) plus realpath checks for `agy`, `claude`, and `codex`.
- Add six agent states (`Needs you`, `Working`, `Subagents (N)`, `Waiting`, `Done`, `Idle`).
- Add `GET /activity` probes and Lead Flock rollup across harnesses.
- Add Automations Studio for recurring **Schedules** (`Interval`, `Daily`, `Weekdays`, `Weekly`, `Cron` with IANA timezones).
- Add spawn **Context Rules** (`global`, `project`, `folder`, `agent`) and **Webhooks** with an **Inbox** approval queue.
- Add the **Shepherd** assistant (`pi / inception/mercury-3`) with `/grill-me` flows, Config fields, and `team agents save`.
- Add live prompt reads and one-shot replies in Inbox for Claude Code, Pi, Codex, and text menus.
- Add inline `Type something...` custom replies for multi-question Inbox prompts.
- Add a hub FIFO message queue with local drain, a Room queued bar (`Deliver now`, `Cancel`), `team assign`, and Lead watchdogs (`idle_watchdog_sec`).
- Add agent folders, grouped `Popup` dropdowns, thinking levels, bypass flags, and the **Add temp...** modal.
- Add `GET /snapshot` with `ETag` and `304`, direct local saves, and `POST /agents/convert`.
- Add Board `Archive done`, child bead links, card menus, and right-click **Collapse/Expand team** on Leads.
- Add the Config panel, `agy` support, scoped `handoff.md` and `memory.md`, roster import, and 11 Retina screenshots.
- Add hygiene tests (`tests/test_code_hygiene.py`) and 50 Node UI tests (`tests/test_mod_ui.mjs`).

### Changed

- Replace inline project pills in Sidebar, Board, and Memory with one shared `Popup` project dropdown.
- Enable auto-save for linked Room drawer form and handoff edits.
- Split Python files (`hub/`, `commands/`, `prompt_parsers/`, `terminals.py`, `dispatch.py`) under 1,000 lines each.
- Add `StoreCoreMixin._tx()`, table-driven `reconcile_once`, linear `spawn_worker`, and split helpers in `commands/teams.py`.
- Split JS views (`views/sidebar/`, `views/overlays/`, `views/automations/`, `views/helpers/queue.js`) under 1,000 lines each.
- Move panel state into `view.{board,inbox,memory,temps}`. Unify fetch calls through `requestWithTimeout`.
- Update `scripts/install_mod.sh` to sync `views/**` and `icons/**`, drop stale `.js` files, copy `mod.json` first, and copy `main.js` last.
- Set starter profiles (`agents/*.md`), team presets (`teams/*.yaml`), and test data to `local` defaults.

### Removed

- Drop the **Save Team** tab from Load Team. Add a **Manage Teams in Studio** button instead.
- Drop `get_cli_attr` and `gethostname` lookups in `commands/_common.py`. Drop dead overlay code, unused exports, and personal slug checks.

### Fixed

- Stop render-time `.set_value()`, `InputState.new()`, and `initOverlayState` side effects in all views.
- Isolate `ov.agentEd` in `create-temp` and `opts.ed` in `agent_editor` from `view.agentEd`.
- Stop `ShellFetch` hangs with `asyncCx.sleep` timeouts, `setTimeout` guards, safe refresh locks, and `{ sleep }` forwarding.
- Send local queued messages in Room through `hc send` via `views/helpers/queue.js`.
- Block name matches in `TerminalIndex.find_for_run` and isolate `machine_hint` and slash queries in `TerminalIndex`.
- Enforce explicit `target_mode` checks on `/automations` and `/webhooks`.
- Fix Shepherd lookup (`--label team.shepherd=1`), busy send queues, project target lookup, Room focus order (`layout.select` before `agent.focus`), and orphan worker order.

### Security

- Check Bearer and webhook secrets with `hmac.compare_digest` and enforce `0600` file mode.
- Cap webhook bodies at 256 KiB and show new webhook secrets one time only.
- Remove personal hosts, VPN IPs, and user paths from code, starter files, and docs.

## [0.1.0] - 2026-11-22

### Added

- Release `herdr-flock` (`herdr-team`) with the `team` CLI, `team-hub` server, and `bd serve` Beads board.
- Add git worktrees, starter agent profiles, team presets, the Herdr `team` mod, Room drawer, and Studio.
