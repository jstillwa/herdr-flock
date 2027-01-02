# Phase 2 Implementation Plan: `O(active + pending)` Hot Snapshot, Lazy Detail & DB Retention (`INV-S1`)

> **Execution method:** bifrost `creating-agent-team` (TDD RED -> Test Review Gate -> Freeze Tests -> Parallel non-overlapping Implementers -> 4 Parallel Reviewers -> Fix -> Final Verifier `pass_threshold: none`).

**Goal:** Guarantee that `GET /snapshot?view=hot` is strictly `O(active + pending)` (`<= 256 KB` serialized under 10x historical growth: 10,000 closed beads + 2,000 historical runs + 1,000 messages/events), wire the Desktop mod to consume `view=hot` with lazy full-detail hydration (`GET /agents/{slug}`, `GET /notes`, `ack_watermarks`), and add periodic background SQLite retention for terminal history.

**Spec:** [docs/superpowers/specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md](../specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md)

## Global Constraints
- Legacy `GET /snapshot` (without `view=hot`) MUST remain 100% backward compatible for CLI and existing tests (`tests/test_hub_snapshot_etag.py`, `tests/test_hub_snapshot_and_transport_perf.py`).
- `GET /snapshot?view=hot` MUST use its own ETag (`W/"hot-rev-{rev}"`) and its own dedicated gzip cache dict + lock (`_hot_snapshot_gz_cache`) so full and hot snapshots never collide or thrash!
- Every production `.py` and `.js` file MUST stay `<= 800` lines and every function `<= 150` lines; strictly 7-bit ASCII; `ruff check`, `ruff format --check`, `test_code_hygiene.py`, `test_architecture_hygiene.py`, and `node --test tests/test_mod_*.mjs` MUST all pass.

---

## File Ownership Map (Parallel Team Slices — Zero Overlap)

| Slice | Owned Files |
| --- | --- |
| **Test Python (`test-p2-py`)** | Create `tests/test_snapshot_hot_and_retention.py` |
| **Test JS (`test-p2-js`)** | Create `tests/test_mod_hot_snapshot.mjs` |
| **Impl Hub Hot + Retention (`impl-p2-hub`)** | Create `src/herdr_team/hub/_snapshot_hot.py`, `src/herdr_team/hub/_retention.py`; Modify `src/herdr_team/hub/routes/snapshot.py`, `src/herdr_team/hub/context.py`, `src/herdr_team/hub/runtime.py`, `src/herdr_team/hub/store_core.py` |
| **Impl Client Hot + Lazy (`impl-p2-ui`)** | Modify `herdr/mods/team/client.js`, `herdr/mods/team/client_refresh.js`, `herdr/mods/team/client_actions.js`, `herdr/mods/team/client_actions_studio.js`, `herdr/mods/team/views/helpers/timeline.js`, `herdr/mods/team/views/helpers/fleet_indexes.js`, `herdr/mods/team/views/agent_editor/load.js`, `herdr/mods/team/views/memory.js` |

---

## Pinned Contracts

### 1. Hub Hot Snapshot (`src/herdr_team/hub/_snapshot_hot.py` + `routes/snapshot.py` + `context.py`)
- Add `"snapshot_hot"` to `DEFAULT_HUB_FEATURES` in `hub/context.py` (`<= 800` lines).
- In `hub/context.py`: add `_hot_snapshot_gz_cache: dict[str, Any]` + `_hot_snapshot_gz_lock: threading.Lock` (or hold them cleanly inside `_snapshot_hot.py` / `HubContext` while keeping `context.py <= 800` lines!).
- In `hub/routes/snapshot.py`:
  - Read `view = (request.query_params.get("view") or "").strip().lower()`.
  - When `view == "hot"`:
    - Use ETag `f'W/"hot-rev-{rev}"'` (never colliding with full `W/"rev-{rev}"`).
    - Project full snapshot payload through `project_hot_snapshot(payload, *, beads=beads, max_bytes=256_000)` in `src/herdr_team/hub/_snapshot_hot.py`!
    - Use dedicated `_hot_snapshot_gz_cache` with `cache_key=(rev, activity_version, usage_version, usage_write_seq)`.
  - Projection rules in `project_hot_snapshot(...)` (single choke point for `INV-S1` & `INV-S4`):
    - `snapshot_mode`: `"hot"`
    - `runs`: keep ALL `starting` / `running` / `launch_stalled` runs + up to 50 `exited_unreported` runs whose bead is NOT closed + up to 20 most recent finished runs (`completed`/`aborted`/`stopped_by_lead`). Keep `effective_permissions` on these active/recent runs so drawer permission badges remain 100% accurate.
    - `assignments`: keep ONLY non-closed beads (`bead_status != "closed"`), projected to the 18 UI-consumed fields (`bead_id`, `column`, `state`, `owner`, `machine`, `lead_addr`, `identity_state`, `run_id`, `run_agent`, `terminal`, `terminal_agent`, `terminal_live`, `terminal_status`, `project`, `drift`, `lease_status`, `escalation_stage`, `breaker_reason`).
    - `agents`: brief summaries keeping `slug`, `name`, `display_name`, `role`, `folder`, `harness`, `model`, `thinking`, `default_machine`, `keep_worktree`, `bypass_permissions`, `enforce_groups`, `groups`, `max_hops`, `description`, `when_to_use`, `effective_permissions`, `source_path`, `updated_at`, `content_hash` (sha256[:16] of raw markdown/profile), and `summarized: True`; OMIT heavy `markdown`, `body`, `role_definition`, `custom_instructions`, `extra_args`.
    - `leases`: `status == "active"` only (excluding leases whose bead is closed).
    - `messages`: ALL `queued`/`delivering` + up to 30 recent `failed` + up to 30 recent other messages (truncating body preview to 1000 chars on non-queued delivered messages).
    - `questions`: ALL `pending` + up to 15 recent answered.
    - `webhook_events`: ALL `held` + up to 15 recent.
    - `chain_runs`: ALL `escalated`/`halted`/`running` + up to 15 recent.
    - `copilot_proposals`: `status == "pending"` only (capping `payload_json`/`log_excerpt` previews to 1000 chars).
    - `handoffs`: up to 50 most recent.
    - `run_events`: `[]` (bulk feed omitted; Timeline already calls `GET /run-events`!), replaced by compact `ack_watermarks: {"working_osc_by_term": {canonical_addr: iso_ts}, "posted_by_from": {raw_from_addr: iso_ts}}` computed from the `run_events` snapshot!
    - `notes`: up to 30 most recent with body preview capped at 400 chars + `summarized: True` (full list loaded lazily via `GET /notes`).
    - `merge_queue`: ALL `queued`/`processing` + up to 20 recent.
    - `truncated`: dict recording `{runs, assignments, messages, leases, handoffs, run_events, notes, copilot_proposals, questions, webhook_events, chain_runs, merge_queue}` boolean flags / counts so truncation is always explicit (`INV-S4`).
- In `src/herdr_team/hub/store_core.py`: cap unbounded `exited_unreported` alert query (`LIMIT 50`) even on default `snapshot_state()` so legacy `/snapshot` stops growing unboundedly on old crashes too.

### 2. Hub DB Retention (`src/herdr_team/hub/_retention.py` + `hub/runtime.py`)
- Create `src/herdr_team/hub/_retention.py` exporting `prune_terminal_history(store: HubStore, *, now: datetime | None = None, max_age_days: int = 30, keep_recent_per_table: int = 500) -> dict[str, int]`:
  - Uses `store.db.tx(bump_revision=False)` so pruning old historical rows never triggers SSE churn!
  - Safely prunes oldest terminal rows beyond BOTH `max_age_days` AND `keep_recent_per_table` (never deleting active/pending/queued/held/running rows!) across `run_events`, `messages` (`status IN ('delivered','failed','cancelled','expired')`), `webhook_events` (`status != 'held'`), `automation_runs` (terminal), `chain_runs` (terminal), `copilot_proposals` (`status != 'pending'`), `bead_leases` (`status != 'active'`), `merge_queue` (`status NOT IN ('queued','processing')`).
  - Returns `{table: deleted_count}` summary.
- Wire a lightweight periodic runner (`run_retention_loop` defined in `_retention.py`, invoked as 1-2 lines in `hub/runtime.py` keeping `runtime.py <= 800` lines!) running every 6 hours with a 60s initial delay.

### 3. Client Hot Snapshot & Lazy Hydration (`herdr/mods/team/`)
- **`client.js`**:
  - Initialize `this.state.snapshotMode = "full"`, `this.state.ackWatermarks = null`, `this.state.snapshotTruncated = null`, `this._fullAgentProfiles = new Map()`, `this._notesLoadedFull = false`.
  - In `fetchSnapshot(options = {})`: when `Array.isArray(this.state.hubFeatures) && this.hasFeature("snapshot_hot")`, request `this.hubUrl("/snapshot?view=hot")` instead of `this.hubUrl("/snapshot")`!
- **`client_refresh.js`**:
  - In `applyHubSnapshot`: hydrate `snapshotMode` (`snap.snapshot_mode === "hot" ? "hot" : "full"`), `ackWatermarks` (sanitized `{ working_osc_by_term, posted_by_from }` or `null`), and `snapshotTruncated` (`snap.truncated || null`).
  - Merge cached full agent profiles from `this._fullAgentProfiles` when `agent.summarized === true` and `cached.content_hash === agent.content_hash` (mirroring `_fullAgentStates`!).
- **`client_actions_studio.js` & `client_actions.js`**:
  - Add `getAgent(slug)` calling `GET /agents/${encodeURIComponent(slug)}` and caching in `this._fullAgentProfiles` keyed by `slug`.
  - Add `getNotes(params = {})` calling `GET /notes` and updating `this.state.notes`.
- **`views/helpers/timeline.js` & `views/helpers/fleet_indexes.js`**:
  - In `buildHandoffInFlightIndex`: seed `maxWorkingOscMsByTerm` and `maxPostedMsByRawFrom` from `state?.ackWatermarks` (`working_osc_by_term`, `posted_by_from`) and merge with `Math.max` against any `state.runEvents`.
  - Track `ackWatermarks` in `captureFleetStateRefs` / `sameFleetStateRefs` in `fleet_indexes.js`.
- **`views/agent_editor/load.js`**:
  - When loading a summarized profile (`source.summarized === true && !source.markdown`) and `view.client?.getAgent` exists, kick off an async `getAgent(slug)` fetch (without overwriting unsaved edits) to hydrate `markdown`, `body`, `role_definition`, `custom_instructions`, and `extra_args`.
- **`views/memory.js`**:
  - When `state.snapshotMode === "hot"` and `!view.client._notesLoadedFull` (and `view.client?.getNotes` exists), trigger a one-shot lazy `getNotes({ limit: 200 })` fetch when Memory renders so full notes load on demand without bloating `/snapshot?view=hot`.

---

## Verification Gate (Phase 2)
- `ruff check --no-cache . && ruff format --no-cache --check .`
- `.venv/bin/pytest tests/test_snapshot_hot_and_retention.py tests/test_usage_isolation.py tests/test_hub_snapshot_etag.py tests/test_hub_snapshot_and_transport_perf.py tests/test_code_hygiene.py tests/test_architecture_hygiene.py -q`
- `node --test tests/test_mod_*.mjs` (including new `tests/test_mod_hot_snapshot.mjs`)
