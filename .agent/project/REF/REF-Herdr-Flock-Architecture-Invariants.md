# Herdr Flock Architecture Invariants

Engineering invariants, platform constraints, and design rules for the Herdr Flock extension (`herdr/mods/team/`) and Python package (`src/herdr_team/`). Consult before modifying the Herdr GPUI mod, `hc` integrations, `team-hub` HTTP routes, or `team` CLI orchestration.

## Table of Contents

- [Platform and Runtime Contracts](#platform-and-runtime-contracts)
- [GPUI Mod Rendering Rules](#gpui-mod-rendering-rules)
- [Network, Polling, and Persistence Boundaries](#network-polling-and-persistence-boundaries)
- [Canonical Module Ownership](#canonical-module-ownership)
- [Messaging and Delivery Reliability](#messaging-and-delivery-reliability)
- [UI Component and Scale Rules](#ui-component-and-scale-rules)
- [File Size, Privacy, and Packaging Hygiene](#file-size-privacy-and-packaging-hygiene)
- [Harness Integration](#harness-integration)
- [Cross-Host Session Migration](#cross-host-session-migration)
- [Git Safety](#git-safety)
- [Launch Target Precedence](#launch-target-precedence)
- [UI Testing Rules](#ui-testing-rules)
- [Voice Agent Plugin (`plugins/voice-agent/`)](#voice-agent-plugin-pluginsvoice-agent)
- [Lessons Learned](#lessons-learned)

---

## Platform and Runtime Contracts

1. **`hc ls --all --json` omits terminal `labels` and `local_machine`.**
   - Query labeled terminals server-side with `--label [KEY]=[VALUE]` (for example `hc ls --all --label team.shepherd=1 --json`), and enrich label metadata via `hc get [ADDR] --json` when needed.
   - Match local machine-prefixed addresses against bare local terminal IDs by checking `snapshot["machines"]` and local hostname hints rather than assuming `snapshot["local_machine"]` exists.
   - Unit test fixtures for `hc` MUST mirror real `hc` JSON shapes (omitting `labels` and `local_machine` from `hc ls`, rejecting duplicate live `--name` spawns, and returning full `labels` only from `hc get`).

2. **Herdr `ShellFetch` has no built-in timeout or `AbortSignal`.**
   - Every `fetch()` and `resp.text()` call in `herdr/mods/team/client_transport.js` (`requestWithTimeout`) MUST race against an explicit timeout (`withTimeout` using GPUI `asyncCx.sleep`, with `setTimeout` fallback only when defined and non-throwing).
   - Never share a background poll's `asyncCx.sleep` function with unrelated foreground mutations; each async flow supplies its own `asyncCx` timer or uses an independent timeout budget.
   - Single-flight locks (`client.inFlight`, `view.refreshing`, `view.drawerLoading`) MUST carry monotonic generation counters (`refreshEpoch`, `refreshSeq`, `drawerSeq`) and stale-lock eviction so explicit Refresh recovers from hung sockets.

3. **Only the Room and Shells stages host a live PTY terminal.**
   - Custom panel views (`panel-stage`) cannot embed a PTY. Any interactive agent session (including Shepherd) MUST focus inside `room-stage` through `focusAgentInRoom(address, cx)` (`layout.select` strictly before `agent.focus`), while Room companion shell tabs focus via `focusRoomShellTab(shell, cx, { ownerAddress })` using `SHARED_KEYS.ROOM_ACTIVE_TERMINAL` while anchoring `SHARED_KEYS.SELECTED_TERMINAL` to the owning agent so Room (`preferSelected: true`) and Sidebar never detach.
   - Room shell liveness recovery (`maybeRecoverExitedRoomShell`, `restoreRoomTerminalFocus`) MUST check terminal liveness (`state !== "finished"`, with a 2-tick missing-terminal grace window) rather than `program.shell === true`, tag spawned companion shells (`team.shell=1`, `team.parent=<owner>`), and NEVER steal focus when `SHARED_KEYS.COMPOSER_FOCUSED` is true. Pure shell-kind classification lives in the leaf module `views/helpers/terminal_kind.js` to keep `cards.js`, `focus.js`, and `shells/data.js` acyclic.
   - `herdr/layouts/team.json` runs frameless (`titlebar: "none"`) with `window_drag: true` header blocks at the top of `sidebar`, `room-stage`, `shells-stage`, and `panel-stage`. Interactive controls inside `window_drag` headers MUST stop `mouse_down:left` propagation, and Windows/Linux caption controls (`views/window_controls.js`) render only on the right-hand stage headers when `window()?.buttons === true` and `!checking()`.

4. **Pass `machine: ""` for local `space.new` calls in mods and `hc_exec_python_script` for large remote Python scripts.**
   - In Herdr 0.1.20+, omitting `machine` in `run("space.new", ...)` from clicks/mods inherits the focused space's machine instead of this computer. Local shell launches (`openAgentShell`, `openCustomShellTarget` in `views/helpers/focus.js`) MUST pass `machine: ""` and `focus: false`.
   - Windows rejects command lines above `WINDOWS_ARGV_LIMIT` (`32767` chars) with `[WinError 206]`. Remote Python scripts (`summaries.py`, `prompt_parsers/jsonl.py`) MUST run through `hc_exec_python_script()` (`src/herdr_team/herdr.py`), which keeps a small bootstrap in argv and frames the script plus stdin payload over stdin.

---

## GPUI Mod Rendering Rules

1. **Zero synchronous `.set_value(...)` calls during `render()`.**
   - Retain every `InputState`, `TextareaState`, and `EditorState` inside `init()`.
   - Schedule value hydrations triggered from `render()` through a shared deferred hydrator (`cx.spawn` guarded by a pending key) so GPUI never hits a synchronous render-timeout interrupt.

2. **Never capture non-async `cx` across `await` or close overlays early.**
   - Inside `cx.spawn(async (asyncCx) => ...)`, use only `asyncCx` after any `await`.
   - Call `closeOverlay(...)` strictly after spawned async mutations settle; on failure, keep the overlay open and display the error inline.

3. **Explicit non-zero height inside floating `Popup` and `kind: "popup"` scroll areas.**
   - In GPUI's Taffy Flexbox engine, `flex_1().min_h(0).overflow_y_scrollbar()` inside an auto-height `max_h(...)` popup (both `Popup.new(...)` dropdowns and `openOverlay({ kind: "popup" })` overlays) collapses to `0px`.
   - Dropdown menus MUST use `Popup.new(id, triggerEl).anchor("bottom_left")` with a direct `triggerEl.on_click(...)`, `menuEl.on_mouse_down_out(...)` dismissal, and an explicit computed pixel `.h(listHeight)` on the scroll container. Similarly, `kind: "popup"` mod views MUST avoid `size_full()` + `flex_1().min_h(0)` around scrollable lists and instead size the outer container width and give the scroll container an explicit computed `.h(listHeight)`.
   - Visually verify every new GPUI primitive with `herdr-app shot` before rolling it out across views.

4. **Guard every side effect with `if (checking()) return;`.**
   - `herdr-app check` executes `init()` and `render()` for real. Timers, `exec`, `hc`, `fetch`, and `writeTextFile` MUST no-op while `checking()` is true.

5. **Keep every frame inside the QuickJS render budget.**
   - Herdr Desktop runs mod `render()` in QuickJS without a JIT and aborts slow frames with `interrupted`. Live fleets reach hundreds of terminals, messages, handoffs, run events and beads, so per-card or per-lane scans fail.
   - Build frame-wide indexes once outside card and thread loops (`buildHandoffInFlightIndex` in `views/helpers/timeline.js`, `resolveFleetIndexes` in `views/helpers/fleet_indexes.js`), and cap **Inbox** Everyone feed rendering to `DEFAULT_FEED_LIMIT = 40` with an incremental pager (`views/inbox/everyone_feed.js`).
   - Use ASCII char-code checks with bounded `Map`/`WeakMap` caches for hot validators, party-name resolution, and timestamp parsing (`views/helpers/identity.js`, `parseTsMs`, `views/inbox/index.js`), and bound `truncateMarkdownPreview` prefix scans (`views/ui.js`).

6. **Call `views/ui.js` helpers with their exact signatures and string IDs.**
   - `refreshIconBtn(view, t, id, opts)` and `offlineBanner(t, id, message, onRetry)`. GPUI `.id(...)` requires a string, while `tests/_herdr_loader.mjs` accepts any value, so tests must assert that `.id` lookups receive strings.

---

## Network, Polling, and Persistence Boundaries

1. **Prefer one versioned snapshot over N-way poll fan-out.**
   - Polling individual hub tables in parallel saturates remote WireGuard links and causes non-atomic UI frames. Serve unified hub state from a single `GET /snapshot` route with monotonic revision `ETag` / `304 Not Modified` support, a 5s `bd serve` snapshot TTL cache (with stale-cache fallback on error) so 304s return without blocking on `bd serve`, lock-free `HubDatabase.revision` reads on SSE `/events`, and `uvicorn` `timeout_keep_alive=65`.
   - On the client (`client_transport.js`, `client_refresh.js`, `client.js`), use a 15s GET timeout with 1 fast retry on transient network/502-504 errors, 2-strike consecutive-failure debounce before flipping `hubOnline`/`bdOnline` offline (preserving `hubEtag` on blip #1), 5s degraded recovery polling regardless of `sseConnected`, and preservation of already-ready `identityContext` across transient `hc` timeouts.

2. **Avoid redundant full-roster subprocess syncs on single-item saves.**
   - When `PUT /agents/{slug}` or `POST /teams` returns the canonical saved file content, write the single local mirror file directly via `writeTextFile` instead of spawning a Python CLI process to re-download the entire roster. Reserve `team agents sync` and `team teams sync` for full host reconciliation.

3. **Degrade gracefully during rolling upgrades.**
   - Always deploy backend updates (`team-hub`) before installing frontend mod changes that depend on new routes.
   - Treat HTTP `404` on optional hub endpoints as empty data without flipping `hubOnline = false`.

4. **Version SQLite schema changes explicitly.**
   - Track database schema versions in a `schema_version` table with ordered, idempotent migrations rather than ad-hoc `PRAGMA table_info` blocks in `HubStore.__init__`.

---

## Canonical Module Ownership

| Concept | Canonical Owner | Rule |
| --- | --- | --- |
| Terminal lookup, name/slug resolution, address normalization | `src/herdr_team/terminals.py` | Single `TerminalIndex` shared by `commands/*.py`, `hub/*.py`, and `shepherd.py` |
| Agent profile YAML parsing and serialization | `src/herdr_team/agents.py` | Python owns the YAML schema; JS views convert via `POST /agents/convert` and do not maintain a parallel YAML parser |
| Automation and webhook target dispatch | `src/herdr_team/dispatch.py` | Shared target engine for schedules, webhooks, and CLI assignment |
| Cross-harness session extraction, materialization, and canonical Turn log | `src/herdr_team/session_conv.py`, `src/herdr_team/session_readers.py`, `src/herdr_team/session_writers.py` | Pure Python port of `agent-swap` adapters; executed locally or remotely over stdin via `hc_exec_python_script()` |
| Cross-host move, resume, and harness swap orchestration | `src/herdr_team/commands/move.py` (with `_move_*.py` helpers) | Single orchestrator for `team move`, `team resume`, and `team swap` |
| Move / resume / switch-harness overlay and agent context menu actions | `herdr/mods/team/views/overlays/move_agent.js`, `herdr/mods/team/views/overlays/agent_menu_actions.js` (with `agent_menu_registry.js`) | Unified `move-agent` dialog (`move`, `move-team`, `switch`, `resume`) and clone/menu actions |
| Two-way Herdr space/tab <-> `team.title` label sync | `herdr/mods/team/views/helpers/window_labels.js`, `window_labels_targets.js` | Multi-tab explicit renames promote to `tab.rename`, shared targets guard `isTargetOwner`, and `syncState` persists on `TeamClient` |
| Idle turn-0, `/exit` clean-stop recognition, and unanswered Lead request silence watchdog | `src/herdr_team/hub/_reconciler_watchdog.py`, `_reconciler_watchdog_silence.py` | Recognizes explicit `/exit` stops without false `exited_unreported` alerts, suppresses notifications to exited Leads, and fires once per `notified_request_msg_id` (schema v35) for idle/done non-Lead runs |
| Local queued message target matching and delivery | `herdr/mods/team/views/helpers/queue.js` | Shared `resolveLocalQueuedTarget` and `deliverQueuedMessage` across `lifecycle.js`, Inbox, and Room |
| GPUI buttons, pills, inputs, banners, async hydration | `herdr/mods/team/views/ui.js` | One primitive library across all views and overlays |
| Anchored dropdowns | `herdr/mods/team/views/dropdown.js` | Single `Popup`-based dropdown component (`renderDropdown`, `renderProjectDropdown`) |
| Cross-view `shared()` keys and sentinels | `herdr/mods/team/constants.js` | Typed key registry instead of raw string literals |
| Per-frame Herdr Space entries and native Space quick-launch | `herdr/mods/team/views/helpers/space_index.js`, `herdr/mods/team/views/helpers/place_launch.js` | `space_index.js` is a pure acyclic leaf (`buildSpaceEntryIndex`, machine-scoped `resolveSpaceEntry`) shared by the Spaces launcher, `space-menu`, `Other open spaces`, and launch-dialog pickers. `place_launch.js` owns the per-machine `knownAgents` cache, `tab.new` launches (never `space.new`) with single-flight post-launch polling, `resumeSpace`, Managed Flock prefill, and the `team spawn --help` `--space` probe |
| Space actions popup | `herdr/mods/team/views/overlays/space_menu.js` | Single fixed-height `space-menu` pointer popup (`openSpaceMenu`) for space headers, the Spaces launcher, `Other open spaces` rows, and the Shells `+ Agent` button |
| Launch-dialog Open Spaces picker and `--space` binding | `herdr/mods/team/views/space_picker.js` | Single owner of the `boundSpace` -> `--space` decision (`evaluateSpaceBinding`, `spaceBindingArgs`) and visible drop-reason notices for Spawn Agent, Load Team, and Create Temp; binds only explicit Space folders, never cwd fallbacks |

---

## Messaging and Delivery Reliability

1. **Never drop messages when a target is `blocked`, `working`, or mid-draft.**
   - Treat `status_mismatch`, `blocked`, `busy`, and unfinished-draft errors as queueable in `team send` (unless `--no-queue` is passed) while excluding `not_found`, `exited`, and `finished`.
   - `team complete` MUST fall back to posting a `status="queued"` report directly to `team-hub` if immediate delivery raises an error.

2. **Match queued targets by both address and terminal name.**
   - Hub delivery loops and status checks MUST match live terminals by `address` and `name` (preferring `state == "live"` over `finished`) and collapse aliases onto one canonical per-target fairness key.

3. **Enforce strict project scoping on friendly target resolution.**
   - Resolving agent slugs or name prefixes in `team send` MUST restrict matches to the active `project` (or unscoped runs) and never route messages across unrelated projects.

4. **Delete superseded client guards when hub capabilities replace them.**
   - When a hub queue or Studio replaces an older modal or client-side restriction, remove the obsolete guard or overlay in the same change.

---

## UI Component and Scale Rules

1. **Reserve inline pills strictly for fixed small enums.**
   - Use pills only for bounded enums of 7 or fewer values (harnesses, thinking levels, launch modes, worktree modes, tool groups, priorities).
   - User-grown collections (agent profiles, team presets, folders, assignees, projects, worktree roots) MUST use folder-grouped `Popup` dropdowns or searchable scrollable lists.

2. **Keep every overlay and panel self-contained.**
   - Each overlay kind owns its own `init(props, cx)` state and `render(view, cx, t, state)` view through `views/overlays/registry.js` (rendering a passive placeholder on kind mismatch rather than initializing during `render()`), and each panel isolates its state under `view.{board,inbox,memory,temps}` initialized in `lifecycle.js`.

3. **Isolate Sidebar status/scope filters and Saved Views state.**
   - Sidebar status (`All`/`Attention`/`Working`/`Idle`) and scope (`All`/`Managed`/`Leads`/`Unmanaged`) filters plus `sidebarSearch` live under dedicated `SHARED_KEYS` (`SIDEBAR_STATUS_FILTER`, `SIDEBAR_SCOPE_FILTER`, `SIDEBAR_SEARCH`) and are captured and applied independently in `views/helpers/saved_views.js` via `PENDING_VIEW_FILTERS` and `cx.spawn` deferred hydration without overwriting panel search inputs or mutating during `render()`.

---

## File Size, Privacy, and Packaging Hygiene

1. **Keep production `.py` and `.js` files under 800 lines and functions under ~150 lines.**
   - `tests/test_code_hygiene.py` enforces the 800-line ceiling. Decompose views, overlays, hub stores/routes, and CLI command groups into focused submodules before crossing it.

2. **Install scripts MUST sync recursively, prune removed modules, and replace files atomically.**
   - `scripts/install_mod.sh` MUST copy `mod.json` first, sync nested `views/**` and `icons/**` recursively while pruning stale `.js` files (preserving generated `gpui-kit.d.ts` and `jsconfig.json`), and copy `main.js` last for atomic hot-reload.
   - Replace every live mod file through a temp file plus `mv -f` (`atomic_copy`); an in-place `cp -f` lets Herdr's file watcher load a partially written module.
   - Embedded Python in a shell script MUST avoid one-line dict literals with quoted keys inside a heredoc nested in a process substitution. Bash 3.2 (Apple's `/bin/bash`) mangles them, Python receives invalid syntax, and the block is silently skipped while the script still exits 0. Build such maps one key per line, and make every shell script portable to bash 3.2 because `bash` resolves to `/bin/bash` whenever Homebrew is absent from `PATH`.

3. **Keep production code strictly 7-bit ASCII and free of personal defaults.**
   - Never hardcode personal hostnames, WireGuard IPs, user home paths, or employer names in `src/`, `herdr/`, `docs/`, or `tests/`.
   - Default all configuration to `local` / `127.0.0.1` and discover remote machines and `[worktree_roots]` dynamically from `config.toml` and `machines()`.
   - Seal all Bearer and webhook secrets: verify with `hmac.compare_digest`, enforce `0600` file permissions, cap inbound bodies (`256 KiB`), and reveal generated webhook secrets once only.

---

## Harness Integration

1. **Pre-trust every launch path for each harness.**
   - Call `ensure_harness_trust` (`src/herdr_team/worktrees.py`) with `[repo_path, worktree_root, worktree_path]` before launching any terminal or Shepherd. Each harness checks exact path membership and does not inherit trust from parent directories, so an untrusted new worktree stops at an interactive trust prompt.
   - `agy`: `~/.gemini/antigravity-cli/settings.json` `"trustedWorkspaces"` plus `~/.gemini/trustedFolders.json` (include the symlink realpath; never downgrade `"TRUST_PARENT"`). Pi: `~/.pi/agent/trust.json` via `ensure_pi_trust`. Claude and Codex have their own writers. Preserve `0600` permissions.

2. **Surface immediate launch crashes.**
   - `hc run --bg` returns before a fast CLI exit (for example an invalid `--model` crashing in under a second). Launch overlays probe `hc get`/`hc read` through `checkImmediateLaunchCrash` (`views/overlays/shell.js`) and show the non-zero exit inline.

3. **Locate Pi sessions with Pi's own encoding.**
   - Pi stores sessions under `~/.pi/agent/sessions/--<encoded-cwd>--/`, replacing only `/`, `\` and `:` with `-` and preserving `.` and spaces (Claude Code also replaces `.` and spaces). Use `pi_dir_candidates` (`prompt_parsers/jsonl.py`): dot-preserving first, dot-replaced fallback second.
   - Check `/run/user/<uid>/herdr-pi` alongside `XDG_RUNTIME_DIR`, because non-login `hc exec` on Linux may not inherit it, and search both `foreground.cwd` and `terminal.cwd`.

4. **End remote POSIX `sh -c` scripts with an explicit `exit 0`.**
   - A trailing `[ cond ] && break` leaves status `1` and makes `exec(..., { on })` treat valid output as failure. Use `if ...; then break; fi`, end with `exit 0` (see `views/path_picker.js`), and run the real script under `/bin/sh` in unit tests.

---

## Cross-Host Session Migration

1. **Extract canonical turns and materialize destination-`cwd` native sessions over stdin.**
   - Never copy raw host-specific JSONL files across OSes (`macOS` `/Users/...`, `Linux` `/home/...`, `Windows` `C:\Users\...`), because path slugs (`encode_claude_project_dir`, `pi_dir_candidates`) and recorded `cwd` metadata are host-specific.
   - Extract normalized `Turn(origin, role, text)` records on the source host through `session_readers.py` and materialize a fresh destination-`cwd` native session (`claude`, `pi`, `codex`) or Markdown `context-<ts>.md` fallback (`agy` or write failure) through `session_writers.py`, running both scripts remotely over stdin via `hc_exec_python_script()` (`WINDOWS_ARGV_LIMIT` safe).
   - Same-host, same-harness, same-`cwd` moves or resumes with a verified native session bypass rewrite and use `fast_path` (`--resume` / `--session`).

2. **Stop the source run before spawning on the destination, then retarget continuity.**
   - Extract and materialize sessions before mutating live state. Then stop the active source run/terminal (`stop_run_or_terminal`) before calling `spawn_agent()` on the destination so SQLite `bead_id` uniqueness on `runs` (`409 bead_already_bound`) is released cleanly. (Skip `stop` on `team resume`/`team swap` when the source terminal/run has already exited.)
   - Immediately after destination spawn succeeds, retarget in-flight queued messages (reclaiming expired `delivering` leases and resetting `next_retry_at`/`bounced_to`) and unanswered pending human questions (`terminal` and `lead_addr`) via `POST /messages/retarget`.
   - For `--team` migrations, extract all members before stopping any terminal, move the Lead first, and bind every live child to the new Lead terminal. Single-Lead moves and resumes re-parent live children (`team.parent` label and `PATCH /runs/{id}`). Source worktrees and uncommitted files stay on the origin host.

3. **Pass harness-specific resume CLI flags in `_herdr_harness.py`.**
   - `claude`: `--resume <session_id>` alongside `--model`, `--effort`, capability flags, and `--append-system-prompt`.
   - `pi`: `--session <session_path>` alongside `--provider`, `--model`, `--thinking`, capability flags, and `--append-system-prompt`.
   - `codex`: `codex resume --no-daemon -m <model> ... <session_id>` (with `resume` subcommand before `--no-daemon`).
   - `agy`: `--conversation <conv_id>` when a native ID is passed, or `--prompt-interactive` referencing the generated `context-<ts>.md` fallback file.

---

## Git Safety

1. **Guard merge checks against pseudorefs, flags, and empty bases.**
   - Reject `HEAD`-style pseudorefs and any ref starting with `-` before calling `git merge-base --is-ancestor`, and verify `refs/heads/<branch>` with `git show-ref --verify --quiet` (`_worktree_removal.py`). Otherwise an unmerged detached worktree can appear merged.
   - Check `git diff --cached --quiet` before auto-committing, and treat an empty `base_commit` on an unmerged branch as unmerged work.

---

## Launch Target Precedence

1. **Explicit choices beat defaults.**
   - On the first Load Team sync, an explicit `props().machine` wins over the preset's `default_machine` (`views/overlays/load_team.js`); later preset switches fall back to the preset default unless the user changed the machine.
   - Per-member `machine` overrides resolve ahead of team-level `--on` during persistent claim and spawn, and per-member `bypass_permissions` takes precedence over team-level bypass (`commands/_teams_launch.py`).

---

## UI Testing Rules

1. **Use real command keys and roles.**
   - `terminal.peek` takes `{ terminal: addr }`. `main.js` defines separate `room-header`, `room-composer` and `room-drawer` roles (no `room` role); instantiate the real `ROLES` in UI tests.
2. **Make tree-walk gates non-vacuous.** Assert `visitedClickables > 0` so an uninitialized fallback stub cannot pass.
3. **Avoid `flushSpawns()` deadlocks.** Tick microtasks and resolve slow mocked promises before `await env.flushSpawns()` in request-sequence race tests.
4. **Tint SVG icons directly.** Parent `.text_color(...)` colors text children only; chain `.text_color(...)` on every tinted `svg(...)` and verify contrast with a 1:1 `herdr-app shot` crop.

---

## Voice Agent Plugin (`plugins/voice-agent/`)

1. **Normalize Gemini TTS payloads.** On Bifrost's `/genai/v1beta/models/<model>:generateContent` with `responseModalities: ["AUDIO"]`, `gemini-3.8-flash-tts` and `gemini-3.8-flash-lite-tts` return `RIFF` WAV, while `gemini-2.5-*-tts` and `gemini-3.1-flash-tts-preview` return raw 24 kHz 16-bit mono PCM labeled `audio/mp3`. Wrap non-`RIFF` payloads in a 24 kHz mono WAV header (`bifrost_common.py`).
2. **Send a verbatim-TTS `systemInstruction`.** Short inputs such as `"Hello."` fail with HTTP 400 on `gemini-2.5-flash-preview-tts` without it. Wrap agent text in `<agent_reply>` before passing it to LLM summarizers or extractors.
3. **Resolve macOS audio input explicitly.** Linux tools (`setsid`, `pw-record`, `pw-play`, `spd-say`, GTK3 `gi`) are absent on macOS, and `ffmpeg -f avfoundation` index `0` is often a virtual device. Pick the physical microphone from `system_profiler SPAudioDataType -json`, skipping virtual devices (`listen.py`).

---

## Lessons Learned

### Use Map-indexed terminal lookups and single-pass FFI reads inside `render()`

`routeForCanonicalTerminal(canonical, idCtx, allTerms)` performs an O(N) linear scan when given an array. Calling it per shell in `collectRoomShells`, per dead parent in `collectOrphanedLeadCards`, or per bead in `renderBoard`/`renderTemps` reaches ~9,000+ iterations on a 157-terminal / 59-shell fleet and triggers QuickJS `interrupted` aborts (for example inside `compareRoomShells`). Sorting ISO-8601 UTC timestamps with `localeCompare()`, re-sorting already-sorted arrays, and calling `terminals()`, `agents()`, `spaces()`, and `panes()` multiple times across one frame compound the budget burn (Observed 2026-12-16).

Rule: Read FFI snapshots once per frame, pass `fleetIndexes.termsByCanonical` (`Map`) to `routeForCanonicalTerminal`, pass `matchingOnly: true` to `collectRoomShells` when only companion tabs render, compare ISO-8601 timestamps with plain `<`/`>`, cache static board partitioning on `FleetIndexes`, and paginate large views (Overview at 30 items).

### Guard shared `TeamClient` teardown in `sidebar.close()` by active owner

All roles in `herdr/mods/team/main.js` share one `TeamClient` singleton. During a layout switch or hot-reload, a replacement `sidebar.init()` can run before the outgoing `sidebar.close()`. An unguarded `stopEventStream()` in `close()` sets `_sseStopped = true` on the shared client and strands the live sidebar in fallback polling; an `sseReconnectTimer` scheduled on a dropped `streamCx` also blocks `ensureEventStream()` permanently unless overdue timers are evicted (Observed 2026-12-16).

Rule: Record `client._activeSidebar = this` in `sidebar.init()`, tear down SSE and `_runBgLoop` in `close()` only when `client._activeSidebar === this`, scope SSE cleanup to the active `_sseSignal`, and evict `sseReconnectTimer` entries overdue by more than 5s in `ensureEventStream()`.

### Install mods on Windows via `herdr_team._mod_installer`, not `scripts/install_mod.sh`

`scripts/install_mod.sh` spawns ~5 MSYS processes (`dirname`, `mkdir`, `mktemp`, `cp`, `mv`) per file. Under Windows endpoint AV scanning, syncing ~150 mod files takes ~2s per file and times out past 240s; `tests/test_install_scripts.py` hits the same Windows timeout (Observed 2026-12-16).

Rule: On Windows, install mods from a local checkout with `herdr_team._mod_installer.install_mods_from_source(".", run_check=True)`, which runs `herdr-app check`, creates a backup, and atomically writes the tree in seconds.

### Resolve Windows `drain.log` from `%LOCALAPPDATA%\herdr-team\drain.log` via `sys.platform`

`scripts/install_drain_service.ps1` writes drain logs to `%LOCALAPPDATA%\herdr-team\drain.log`, whereas POSIX installs write `~/.local/state/herdr-team/drain.log`. Checking `os.name == "nt"` breaks Python 3.13 unit tests on POSIX (`UnsupportedOperation: cannot instantiate 'WindowsPath'` when `os.name` is monkeypatched), and `drain --watch` now emits both structured `drain.log.jsonl` and UTC-timestamped `drain.log` (Observed 2026-12-16).

Rule: Gate Windows `%LOCALAPPDATA%` fallback on `sys.platform == "win32"` (never `os.name == "nt"`) when neither an explicit `state_dir` / `HERDR_TEAM_STATE_DIR` override nor `~/.local/state/herdr-team/drain.log(.jsonl)` exists, and merge `drain.log.jsonl` with pre-cutover `drain.log` lines and folded traceback continuations without duplicates.

### Refresh editable `.venv` metadata after Hatchling version bumps

`pyproject.toml` reads dynamic `__version__` from `src/herdr_team/__init__.py` via Hatchling. Plain `uv sync` skips rebuilding an already-installed editable wheel, leaving `importlib.metadata.version("herdr-team")` at the prior version and failing `tests/test_hub_routes_and_runs.py::test_auth_and_cors_preflight` (Observed 2026-12-16; upstream candidate for `STD-Language-Tooling.md`).

Rule: Run `uv sync --reinstall-package herdr-team` after bumping `src/herdr_team/__init__.py`.

### Guard QuickJS FFI call counts and GPUI node budgets in tests and live telemetry

Node.js tests run under V8 JIT with zero-cost mock FFI, and `herdr-app check` renders only an empty sidebar (`0` terminals, beads, runs, or messages). As a result, `renderInbox` passed all 416 JS tests while invoking `terminals()` 21 times per frame (~3,297 QuickJS struct serializations) and building 1,348 GPUI nodes, aborting with `interrupted` in live Herdr Desktop (Observed 2026-12-16).

Rule: Keep `tests/test_mod_render_perf_indexes.mjs` Test 16 enforcing `<= 1` call per FFI primitive (`terminals`, `agents`, `spaces`, `panes`, `machines`, `focused`) and GPUI node caps across all views, and check `team logs --event render_slow` after live mod installs to verify real QuickJS frame times.

### Key static-tier caches by the minimal terminal fields they actually read

`buildReviewOwnershipContext` reads only terminal `address`, `state`, `machine`, and `team.{lead,agent,project,parent}` labels (never `turn`, `status`, `cwd`, `space`, or `focused`). Rebuilding `reviewCtx` and `getAttentionItems` on every `turn++` tick kept live Sidebar frames at 41-61 ms in QuickJS; keying `staticIdx._reviewCtxCache` and `_attentionItemsCache` on `reviewTermSig` and `blockedPromptSig` dropped live ticks below 35 ms (Observed 2026-12-16).

Rule: Cache expensive derived indexes on `staticIdx` keyed by the minimal field subset they consume so high-frequency `turn` and `working` ticks hit cache.

### Apply live project-Lead ownership consistently across runless reviews and failed subtasks

Nesting the `liveLeadsByProject` check inside `if (!latestRun && ownerSlug ...)` in `views/helpers/review_ownership.js` leaked runless unassigned `stage:review` beads into the human Inbox while a live Lead owned that project; omitting `operatorMustActOnReview` on non-`stage:needs-human` `Needs You` beads (`stage:failed`) leaked worker failures owned by a live Lead too (Observed 2026-12-16).

Rule: Check `liveLeadsByProject` whenever `!latestRun && ownerSlug !== "human"`, and gate non-`stage:needs-human` `Needs You` beads on `operatorMustActOnReview` while always surfacing explicit `human` assignments and `stage:needs-human`.

### Reorder Herdr spaces within contiguous per-machine blocks using simulated indexes

Herdr Desktop's `space.move { id, index }` takes a 1-based global position in `spaces()`, stays inside its machine's contiguous block, and fails on machines whose `layout !== "ready"` (Observed 2026-12-16 in Herdr Desktop's `sheet-side/spaces.js`).

Rule: Compute space reorder batches per ready machine block while simulating `order.splice(i, 0, order.splice(from, 1)[0])` so subsequent `index` values reflect prior moves in the batch.

### Scope gzip compression to `GET /snapshot` with weak ETags (never global `GZipMiddleware`)

Global Starlette `GZipMiddleware` buffers streaming SSE responses on `/events`, breaking live event delivery. Meanwhile, serving uncompressed `2.53 MB` `/snapshot` JSON over VPN saturates bandwidth, and `tests/_asgi.py`'s `SyncASGITransport` broke on gzipped responses when `await resp.aread()` decompressed bytes while preserving the `Content-Encoding: gzip` header (Observed 2026-12-16).

Rule: Compress `GET /snapshot` directly via `json_response_maybe_gzip` (`src/herdr_team/hub/http.py`) with RFC 9110 weak ETags (`W/"rev-..."`), `Vary: Accept-Encoding` on both 200 and 304 responses, and a deterministic `mtime=0` byte-verified cache; leave `/events` uncompressed, and stream raw wire bytes in `SyncASGITransport` via `resp.aiter_raw()` + `httpx.ByteStream`.

### Tier `bd serve` fetches, gate Hub commits by `fetch_gen`, and preserve `state.beads` identity

Fetching all ~868 open and closed beads in serial `limit=100` pages took ~3.5s per poll over VPN. Replacing `state.beads` / `readyIds` with fresh allocations on unchanged polls also invalidates `v0.4.1` `FleetIndexes` static caches, and unguarded concurrent Hub BD polls can overwrite newer snapshots with slower older responses (Observed 2026-12-16).

Rule: On Desktop (`client_beads.js`), parallelize cold open-full + closed-brief fetches, poll open beads only in steady state, resolve 1-3 disappeared open IDs via `getBeadDetail`, and reuse `state.beads`/`readyIds` array/Set references when digests match. On Hub (`_bd_snapshot.py`), fetch `all_issues=True, limit=1000, brief=True` (page size 1,000, still paginating past 1,000 issues, with `400`/`422` fallback) and commit cache/revision updates atomically under `activity_lock` gated by monotonic `fetch_gen`.

### Keep `httpx.Client` keep-alive below server idle timeout and bound `drain --watch` memory

Long-lived `httpx.Client` pools reuse sockets that `uvicorn` (`timeout_keep_alive=65`) has just closed, raising `RemoteProtocolError`/`ReadError`/`WriteError`; `watch_local_messages` also retained every tick dict indefinitely in infinite `--watch` mode and ran redundant `hc` identity probes on idle polls (Observed 2026-12-16).

Rule: Set `httpx.Limits(keepalive_expiry=55.0)` with a 1-shot stale-socket retry strictly for idempotent `GET` calls inside `HubError`/`BeadsError` normalization (`_hub_client_base.py`, `beads.py`), set `collect_ticks=False` in infinite `--watch`, cache idle `IdentityContext` for 60s while forcing fresh discovery before claiming local messages or flushing `pending_acks`, and apply clamped exponential backoff with coalesced error logging.

### Stop-before-swap, verify dist-info, and rollback SQLite on schema bumps in Hub deploys

Swapping `herdr-team-src` while `herdr-team-hub.service` is still running risks partial imports; `uv tool install --editable --force` without `--reinstall-package herdr-team` leaves stale `importlib.metadata` versions; omitting `LICENSE` from `git archive` breaks Hatchling builds; and rolling back code after a forward SQLite migration leaves an incompatible `hub.db` (Observed 2026-12-16).

Rule: In `scripts/deploy.sh`, `scripts/deploy_hub_swap.sh`, and `_upgrade_server_scripts.py`, guard with `flock`, include `LICENSE` and atomic `install-meta.json`, stop `herdr-team-hub.service` before swapping directories, pass `--reinstall-package herdr-team` and assert `importlib.metadata.version("herdr-team") == herdr_team.__version__`, and restore the pre-deploy SQLite backup inside the transactional rollback trap whenever `schema_after != schema_before`.

### Separate Needs Human from Fleet alerts, keep closed-bead Shepherd proposals, and guard inline Inbox inputs

Dumping orphaned agent `stage:review` / `stage:failed` beads, agent `stalled_run` / `stalled_agent_queue`, and agent-to-agent `failed_message` rows into the default Inbox drowned out operator items; skipping all `copilotProposals` when `closedBeadIds.has(p.bead_id)` silently hid retro `context_rule`, `memory_upkeep`, and `repo_knowledge` proposals created at bead close; and attaching `queueHandle.focus()` to `inbox-queue-item`'s `mouse_down:left` handler stole focus immediately when clicking inline text inputs or option rows (Observed 2026-12-17).

Rule: Tag every collected attention item with `audience: "human" | "fleet"` (`attention_collect.js`), partition once on `FleetIndexes`, keep default `collectAttentionItems()` / `counts.askMe` / badges / escalations strictly `audience: "human"`, expose `audience: "fleet"` only via the opt-in `Fleet` pill (`notifiable: false`), apply `closedBeadIds` suppression only to `p.kind === "triage"`, check `liveLeadsByProject` on dead `directLead` (`live_project_lead_handoff`), and stop `mouse_down:left` propagation on every inline input wrapper, option row, and action button inside selectable queue items.

### Normalize raw mic PCM with adaptive-floor AGC before `sherpa-onnx` KWS and align JS/Python thresholds

Raw `ffmpeg -f avfoundation` capture from MacBook Pro Microphone sits around ~110 RMS noise floor and ~450-760 RMS normal speech (`gain=0.15` vs studio TTS), dropping `sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` recall on `"hey herdr"` to `0/15` across 5 voices even at `threshold=0.15`. Updating `noise_rms` only below `speech_gate` also latched `gain=10x` and hung `capture_until_silence` for 30s when stationary ambient noise exceeded ~228 RMS or jumped 100 -> 210 RMS on fan spin-up; leaving JS `DEFAULT_WAKE_THRESHOLD = 0.25` overrode Python's `0.15` default (dropping recall from 76.0% to 62.7%); adding common English aliases (`"header"`, `"harder"`, `"herd her"`) caused 100% false triggers; and attaching daemon `stderr` to `state/wake.log` lost output once atomic `os.replace()` swapped the inode (Observed 2026-12-21).

Rule: Feed `sherpa-onnx` through noise-gated `StreamingAGC` with windowed stationary-floor adaptation (`estimate_stationary_floor` in `plugins/voice-agent/bin/wake_setup.py`), keep default KWS thresholds aligned across `wake.py`, `wake.js`, and `voice-agent-voices/main.js` (`0.15` Balanced), restrict phonetic aliases to non-colliding forms (`("herder", "herdr")`), isolate `--test-wav` keywords in a temp directory, and direct daemon `stderr` to a dedicated `state/wake-stderr.log` file that is never replaced via `os.replace()`.

### Enforce single-voice playback at the OS level in `say.py`, claim `now.json` before synthesis, and reap child players

Queuing only inside JS `VoiceAgent.jobs` let two `say.py` processes speak simultaneously on mod hot-reload, `stop()` -> `say()` transitions (`readAll`, `pollSelection`), **Voices** `--preview` clicks, and multiple windows. Delaying `now.json` writes until after the 2-4s Gemini TTS call hid in-flight jobs from `--stop` and `wake.py`; blocking in unbounded `player.wait()` caused `SIGKILL` escalation to release `say.lock` while leaving `afplay` orphaned; hardcoding `"job": "preview"` caused `--stop preview` to permanently block future previews via `say-canceled.json`; and external preview preemption wedged `main.js` `progress()` when `now.json` switched job IDs (Observed 2026-12-21).

Rule: Serialize every `say.py --job` and `--preview` behind an exclusive OS lock (`state/say.lock`), write `now.json` immediately on lock acquisition before synthesis, use unique `--preview` job IDs and sanitized PID filenames, poll `player.wait(timeout=0.05)` while tracking `player_pid` (with Windows `taskkill /T /F` and POSIX zombie/`PermissionError` handling), chain `stop()` -> `next()` through `this.stopGate` in `main.js`, and recover from external preemption in `progress()`.

### Deterministically verify roster-aware voice routing without false-refusing developer prompts

Overriding Gemini's structured `target_attempted: false` JSON whenever a fallback cue regex matched generic words (`"Window resize is laggy"`, `"Agent loop hangs"`, `"Select distinct users"`, `"Focus ring is missing"`) or common dev acronyms (`MCP`, `LLM`, `JWT`, `SDK`, `DOM`) caused 100% false refusals (`route_status: "unmatched"`); resurrecting `raw_text` when Gemini returned explicit `"command": ""` sent wake-only utterances to agents; and inconsistent JS vs Python callsign key normalization allowed `"TLC"` and `"T L C"` to collide (Observed 2026-12-21).

Rule: Pass active `state/roster.json` callsigns in a single Gemini STT call (`gemini_transcribe_routed`), deterministically validate `target_address` against the live roster and `>= 0.72` confidence in both Python and JS (refusing `unmatched` without falling back to default), honor explicit empty `"command": ""`, only override Gemini `target_attempted: false` on exact active matches or spaced acronyms, and normalize collision keys identically (`[\s.-]+` stripped, lowercased) across JS and Python.

### Gate ancestor `.env` credential walks in plugin helpers behind explicit opt-in

Walking parent directories from `os.getcwd()` to load `.env` API keys (`find_google_direct_key`, `resolve_bifrost_credentials` in `plugins/voice-agent/bin/bifrost_common.py`) caused unit tests to hit live Gemini APIs when run under a developer checkout with an ancestor `.env`, and allowed untrusted workspace `.env` files to redirect or supply credentials unexpectedly (Observed 2026-12-21).

Rule: Gate ancestor `.env` discovery behind `HERDR_VOICE_ALLOW_DOTENV=1` (`_allow_dotenv()`) and isolate `cwd` + env vars in hermetic plugin tests.
