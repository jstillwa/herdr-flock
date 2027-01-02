# Invariants

Invariant registry for `herdr-flock` (`src/herdr_team/hub/` and `herdr/mods/team/`), written per
`STD-Review-Artifacts.md`, `STD-Invariant-Driven-Fixes.md`, and
`PROC-Guardrail-Design-And-Assertion.md`.

- Base commit inspected: `3fd1dd7`
- Design spec: `docs/superpowers/specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md`
- Phase 3-4 plan: `docs/superpowers/plans/2027-01-01-bounded-snapshot-phase3-4.md`
- Confirmation state: all rows are `proposed` with empty `Owner` until a human confirms each row
  and changes `Status` to `active` with their `@handle`. Reviewers treat only `active` rows as
  binding policy.
- Encoding note: `tests/test_snapshot_boundedness_barrier.py`,
  `tests/test_mod_memory_lifecycle.mjs`, and the Phase 3 client caps/disposal in
  `herdr/mods/team/` are landed; all rows remain `proposed` with empty `Owner` until human
  confirmation and verification sign-off promote them to `active`.

## Invariant Registry

| ID | Invariant | Boundary | Choke Point (Encoded at) | Verified By | Status | Owner |
| --- | --- | --- | --- | --- | --- | --- |
| INV-S1 | Global hot snapshot payload size stays `O(active + pending)` (`<= 256,000` serialized UTF-8 bytes) regardless of historical closed beads, completed or exited runs, or archived rows. | `GET /snapshot?view=hot` response assembly, hot projection, and background SQLite history pruning. | `src/herdr_team/hub/_snapshot_hot.py::project_hot_snapshot`, `HOT_SNAPSHOT_MAX_BYTES`; `src/herdr_team/hub/routes/snapshot.py::_build_snapshot_response`, `_snapshot_etag`; `src/herdr_team/hub/store_core.py` (`agent_state_limit = 500`); `src/herdr_team/hub/_retention.py::prune_terminal_history`, `run_retention_loop` (scheduled in `src/herdr_team/hub/runtime.py`) | `tests/test_snapshot_boundedness_barrier.py::test_inv_s1_hot_snapshot_stays_under_256kb_at_10x_scale`; `tests/test_snapshot_hot_and_retention.py::test_hot_snapshot_bounded_under_large_history_scale`, `test_hot_snapshot_distinct_etag_cache_isolation_and_legacy_parity`, `test_prune_terminal_history_deletes_old_terminal_rows_preserves_active_and_no_rev_bump`, `test_healthz_advertises_snapshot_hot_feature` | proposed | |
| INV-S2 | High-frequency usage telemetry writes never bump the global snapshot revision or invalidate full or hot `/snapshot` ETags, and are served independently via `GET /usage`. | Usage persistence writes, database revision counter, snapshot cache key, and `GET /usage` endpoint. | `src/herdr_team/hub/_store_runs_usage.py::record_run_usage` (`repo.db.tx(bump_revision=False)` + `bump_usage_write_seq_locked`); `src/herdr_team/hub/db.py::HubDatabase.tx`, `usage_write_seq`, `bump_usage_write_seq_locked`; `src/herdr_team/hub/routes/snapshot.py::get_usage_endpoint`, `_build_snapshot_response` | `tests/test_usage_isolation.py::test_record_run_usage_does_not_bump_global_revision_or_snapshot_etag`, `test_get_usage_endpoint_returns_items_etag_304_and_updates_on_usage_change`, `test_healthz_advertises_usage_feature`, `test_snapshot_gzip_cache_avoids_redundant_json_dumps`; `tests/test_snapshot_boundedness_barrier.py::test_inv_s2_usage_probes_never_invalidate_hot_or_full_snapshot_etag` | proposed | |
| INV-C1 | Desktop QuickJS client entry counts stay `O(active + visible)` with a bounded closed-bead window (`<= 200`, count-bound; per-entry bytes are not capped), zero-`JSON.stringify` streaming digest, single-copy index swap, bounded LRU caches, generation-guarded background loops, and `TeamMod.close()` disposal. | `bd-serve` bead pagination/cache, client state digest, `FleetIndexes` rebuild/signatures, client and view caches, background task loop, and mod hot-reload teardown. | `herdr/mods/team/client_beads.js` (`MAX_CLOSED_BEADS`, `MAX_CLOSED_BD_PAGES`, `BD_PAGE_LIMIT`, `fetchPaginatedBdItems`, `capClosedBeadsMap`, `commitBeadFetchResult`, `recordConfirmedBeadWrite`); `herdr/mods/team/client_digest.js::computeFastClientDigest`; `herdr/mods/team/client.js` (`getFleetIndexes` single-copy swap, `_runBgLoop` `_bgRunGen`, `stopBgLoop`, `clearTransientCaches`); `herdr/mods/team/client_actions_studio.js` (`MAX_FULL_AGENT_STATES`, `setBoundedAgentState`, `_fullAgentProfiles` 64-entry LRU); `herdr/mods/team/client_refresh.js` (`resetHubScopedCaches`, `refreshAll`); `herdr/mods/team/client_usage_refresh.js::applyRefreshAllResults`; `herdr/mods/team/views/helpers/fleet_indexes.js` (`MAX_BOARD_PARTITION_CACHE`, `MAX_ATTENTION_ITEMS_CACHE`, `setBoundedMap`, `computeBlockedPromptSig`, `indexes._attentionCache`); `herdr/mods/team/views/helpers/fleet_indexes_sig.js` (`computeTerminalsSignature`, `compactSigText`); `herdr/mods/team/views/helpers/review_ownership.js::indexChildrenByParent`; `herdr/mods/team/views/timeline/index.js` (`MAX_TIMELINE_BEADS_CACHED`, `MAX_TIMELINE_EXPANDED_IDS`, `setTimelineEventsCache`); `herdr/mods/team/views/shells/data.js` (`MAX_SHELL_TAIL_ENTRIES`, `pruneShellTailStore`); `herdr/mods/team/views/helpers/window_labels.js::pruneExitedWindowLabelEntries`; `herdr/mods/team/main.js` (`TeamMod.close()`, `_cmdTask` cancellation, `timeline.loadSeq` bump, `_resetClientForTests`) | `tests/test_mod_memory_lifecycle.mjs`; `tests/test_mod_oom_containment.mjs` (compact fixed-length hex digest regression checks) | proposed | |
| INV-R1 | Local JS runtime, QuickJS OOM, and malformed-JSON parse failures never trigger transport retries, never wipe `hubEtag`, never flip `hubOnline` to `false`, and apply exponential backoff that gates periodic and SSE-triggered refetches. | Error classification, HTTP response parsing and GET retry loop, snapshot/usage refresh error handlers, and backoff gating. | `herdr/mods/team/client_errors.js::isOutOfMemoryError`, `isLocalRuntimeError`, `isRemoteHttpError`, `computeLocalErrorBackoffMs`, `LOCAL_ERROR_BACKOFF_MS`; `herdr/mods/team/client_transport.js::parseJsonSafe`, `isRetryableGetError`, `requestWithTimeout`, `fetchUsage`; `herdr/mods/team/client_refresh.js::refreshHubSnapshot`, `refreshAll`, `_recordHubFailure`, `_triggerSseSnapshotRefresh`; `herdr/mods/team/client_usage_refresh.js::_recordLocalError`, `_clearLocalError`, `applyRefreshAllResults`, `refreshUsage` | `tests/test_mod_oom_containment.mjs` (OOM in `resp.text()` and `JSON.parse()`, malformed HTTP 200 JSON, transient HTTP 500, backoff gating, force recovery, and `/usage` OOM containment) | proposed | |

### Companion Phase 3 Client Bounds Supporting INV-C1

These landed companion modules enforce auxiliary bounds and lifecycle hygiene under `INV-C1`:

- `herdr/mods/team/client_actions_studio.js` -- caps `_fullAgentStates` at
  `MAX_FULL_AGENT_STATES = 32` via `setBoundedAgentState` and caps `_fullAgentProfiles` at a
  64-entry LRU.
- `herdr/mods/team/client_refresh.js` -- clears hub-scoped caches (`_fullAgentProfiles`,
  `_fullAgentStates`, notes state, `hubFeatures`) via `resetHubScopedCaches` on hub URL switch
  inside `refreshAll` (and `refreshHubSnapshot`).
- `herdr/mods/team/client_usage_refresh.js` -- drops consumed `results[i]` references during
  `applyRefreshAllResults` so raw fetch arrays become GC-eligible before digest and render.
- `herdr/mods/team/views/helpers/fleet_indexes.js` -- caps `_boardPartitionCache` at
  `MAX_BOARD_PARTITION_CACHE = 4` and `_attentionItemsCache` at `MAX_ATTENTION_ITEMS_CACHE = 2`
  via `setBoundedMap`, builds blocked-prompt keys with `computeBlockedPromptSig`, and caches
  per-instance attention partitions in `indexes._attentionCache`.
- `herdr/mods/team/views/helpers/fleet_indexes_sig.js` -- truncates and hashes terminal status
  message text via `compactSigText` (64-char prefix + length + FNV-1a 32-bit hex hash).
- `herdr/mods/team/views/helpers/review_ownership.js` -- excludes closed beads whose parent is not
  open from `allChildrenByParent` in `indexChildrenByParent`.
- `herdr/mods/team/views/timeline/index.js` -- caps `eventsByBead` at `MAX_TIMELINE_BEADS_CACHED = 16`
  via `setTimelineEventsCache` and `expandedIds` at `MAX_TIMELINE_EXPANDED_IDS = 256` via
  `addTimelineExpandedId`.
- `herdr/mods/team/views/shells/data.js` -- caps `_shellTailByAddr` at `MAX_SHELL_TAIL_ENTRIES = 64`
  and prunes exited terminal addresses via `pruneShellTailStore`.
- `herdr/mods/team/views/helpers/window_labels.js` -- prunes exited terminal addresses from
  `byTerminal` and `lastConflictKeyByTerminal` via `pruneExitedWindowLabelEntries`.
- `herdr/mods/team/views/memory.js` -- removes redundant unconditional `_notesStale = false` in
  `maybeLoadFullNotes` so the in-flight revision guard remains intact.
- `herdr/mods/team/main.js` -- `TeamMod.close()` marks `_closed`, cancels `_mountTask` and
  `_cmdTask`, clears `timeline.eventsByBead` / `timeline.expandedIds` (bumping `timeline.loadSeq`),
  clears `composerDraftsByAddr`, and tears down active-sidebar loops/caches.

### Key Encoded Constants

- Hub (`src/herdr_team/hub/_snapshot_hot.py`): `HOT_SNAPSHOT_MAX_BYTES = 256_000`,
  `_HOT_EXITED_RUNS_LIMIT = 50`, `_HOT_FINISHED_RUNS_LIMIT = 20`, `_HOT_FAILED_MSGS_LIMIT = 30`,
  `_HOT_OTHER_MSGS_LIMIT = 30`, `_HOT_ANSWERED_QUESTIONS_LIMIT = 15`,
  `_HOT_OTHER_WEBHOOK_EVENTS_LIMIT = 15`, `_HOT_OTHER_CHAIN_RUNS_LIMIT = 15`,
  `_HOT_HANDOFFS_LIMIT = 50`, `_HOT_NOTES_LIMIT = 30`, `_HOT_OTHER_MERGE_QUEUE_LIMIT = 20`.
- Hub store (`src/herdr_team/hub/store_core.py`): `agent_state_limit = 500` (summary list cap via
  `list_agent_state_summary_locked`; `agent_state` is not projected in `_snapshot_hot.py`).
- Hub retention (`src/herdr_team/hub/_retention.py`): `max_age_days = 30`,
  `keep_recent_per_table = 500`, `interval_sec = 21600.0` (6 hours); `run_retention_loop` is
  defined in `src/herdr_team/hub/_retention.py` and scheduled in `src/herdr_team/hub/runtime.py`.
- Client errors (`herdr/mods/team/client_errors.js`):
  `LOCAL_ERROR_BACKOFF_MS = [30000, 60000, 120000, 300000]`.
- Client Phase 3 caps (`herdr/mods/team/`): `BD_PAGE_LIMIT = 1000`, `MAX_CLOSED_BEADS = 200`,
  `MAX_CLOSED_BD_PAGES = 1`, `MAX_FULL_AGENT_STATES = 32`, `_fullAgentProfiles` LRU cap = `64`,
  `MAX_BOARD_PARTITION_CACHE = 4`, `MAX_ATTENTION_ITEMS_CACHE = 2`,
  `MAX_TIMELINE_BEADS_CACHED = 16`, `MAX_TIMELINE_EXPANDED_IDS = 256`, `MAX_SHELL_TAIL_ENTRIES = 64`.

## Guardrail Classification (Barrier vs. Speed Bump)

Per `PROC-Guardrail-Design-And-Assertion.md`, each invariant is classified by whether its enforcing
control structurally blocks the defect class (**Barrier**) or merely slows/reduces accumulation
(**Speed Bump**).

### INV-S1 -- Bounded Global Hot Snapshot

- **Classification:** **Barrier** (hot projection at `project_hot_snapshot` + 10x scale CI gate).
  Note: `run_retention_loop` (defined in `src/herdr_team/hub/_retention.py` and scheduled in
  `src/herdr_team/hub/runtime.py`) is a companion **Speed Bump** for SQLite disk and query growth
  across 8 tables; `project_hot_snapshot` is the response-size barrier.
- **What it denies:** Serving unbounded historical closed beads, `exited_unreported` runs for closed
  beads, bulk `run_events`, full raw agent markdown/instructions, released leases, answered/terminal
  queue rows, approved/rejected `copilot_proposals`, and oversized message/proposal previews on
  `GET /snapshot?view=hot`. Rejects invalid or repeated `view=` query values with HTTP `400`.
- **Who/what is exempt and why:** Legacy `GET /snapshot` (and `?view=full`) remains available for
  CLI tools and older clients that do not advertise `snapshot_hot`. Active/pinned rows (`starting`,
  `running`, `launch_stalled` runs, non-closed assignments, `queued`/`delivering` messages,
  `pending` questions, `held`/`approved`/`dispatching` webhook events, `escalated`/`halted`/
  `running` chain runs, `pending` copilot proposals, and `active` leases on open beads) are retained
  by design so live fleet operations are never hidden. `HOT_AGENT_FIELDS` retains compact summary
  metadata (including `effective_permissions`) while omitting raw markdown and instruction bodies;
  `content_hash` is emitted in `src/herdr_team/hub/roster_loader.py::_agent_payload` and reused
  (with a SHA-256 fallback) in `src/herdr_team/hub/_snapshot_hot.py::_project_agents` rather than
  listed in the `HOT_AGENT_FIELDS` tuple. `agent_state` is capped at 500 summaries in
  `src/herdr_team/hub/store_core.py` (`agent_state_limit = 500`, `list_agent_state_summary_locked`)
  rather than projected in `src/herdr_team/hub/_snapshot_hot.py`.
- **Remaining escape path:** If the genuinely live working set (active runs, open assignments, agent
  summaries, and pinned active items) exceeds 256,000 bytes after `_shed_final_overflow`,
  `project_hot_snapshot` sets `budget_exceeded: true` instead of rejecting the response, and legacy
  `GET /snapshot` callers remain unbounded.
- **Guard-deletion verification:** Removing the `project_hot_snapshot(payload, beads=beads)` call in
  `src/herdr_team/hub/routes/snapshot.py::_build_snapshot_response` (or dropping the closed-bead
  filtering in `_partition_runs` / `_project_assignments` / `_apply_budget_guard`) causes
  `test_inv_s1_hot_snapshot_stays_under_256kb_at_10x_scale` to fail hard on the `<= 256,000` byte
  assertion, `closed_exited_ids.isdisjoint(runs_by_id.keys())`, `assignment_ids == set(active_bead_ids)`,
  and `data["run_events"] == []`.

### INV-S2 -- Telemetry Revision Isolation and `GET /usage`

- **Classification:** **Barrier** (write-path `bump_revision=False` + dedicated `GET /usage` ETag +
  CI revision-isolation gate).
- **What it denies:** Advancing `HubDatabase._revision`, triggering global SSE `/snapshot`
  invalidation, or changing full/hot `/snapshot` ETags when `record_run_usage()` persists session
  token/context/compaction updates. Also denies stale `/snapshot` gzip cache reuse by including
  `usage_write_seq` in `cache_key` (`(rev, activity_version, usage_version, usage_write_seq)`).
- **Who/what is exempt and why:** Rare lifecycle transitions -- `ack_protocol_refresh()` and
  `seed_resumed_run_watermarks()` in `src/herdr_team/hub/_store_runs_usage.py` -- keep default
  `bump_revision=True` because they mutate protocol-refresh watermarks and append
  `protocol.refreshed` run events that clients should observe via `/snapshot`. Fresh `GET /snapshot`
  200 responses still include `terminal_usage` and `run["usage"]` for initial hydration and backward
  compatibility.
- **Remaining escape path:** A new writer touching usage or telemetry columns with default `db.tx()`
  (`bump_revision=True`) or drifting the `/snapshot` gzip cache key bypasses isolation until caught
  by `tests/test_usage_isolation.py` and `tests/test_snapshot_boundedness_barrier.py`, and
  `usage_write_seq` is in-memory so it resets on hub restart.
- **Guard-deletion verification:** Changing `repo.db.tx(bump_revision=False)` back to default
  `repo.db.tx()` in `src/herdr_team/hub/_store_runs_usage.py::record_run_usage` causes both
  `test_inv_s2_usage_probes_never_invalidate_hot_or_full_snapshot_etag` and
  `test_record_run_usage_does_not_bump_global_revision_or_snapshot_etag` to fail on
  `assert store.revision == rev_before` and the `304 Not Modified` assertions for `/snapshot` and
  `/snapshot?view=hot`. Removing `items_hash` from `get_usage_endpoint`'s ETag fails the
  `next_etag != prev_usage_etag` check when DB-backed usage updates occur without a probe version
  bump.

### INV-C1 -- Client Heap Bounds and Hot-Reload Disposal

- **Classification:** **Count-Bound Barrier / Byte-Bound Speed Bump** (structural pagination and
  entry-count caps, streaming digest, single-copy index swap, generation guard, and
  `TeamMod.close()` disposal are landed and gated by `tests/test_mod_memory_lifecycle.mjs`). Entry
  counts in bounded maps/stores are strictly denied past their configured limits (**Barrier**),
  whereas arbitrary per-entry string and payload sizes (for example `memory_md` inside
  `_fullAgentStates`, agent markdown inside `_fullAgentProfiles`, or large bead payloads) are only
  slowed (**Speed Bump**) unless also byte-capped.
- **What it denies:** Pulling up to 50 pages / 50,000 closed beads from `bd-serve` on background
  sync, retaining more than `MAX_CLOSED_BEADS = 200` closed beads in `_beadCache.closedById` or
  committed `client.state.beads`, building intermediate bead-tuple arrays or calling
  `JSON.stringify()` in `computeClientDigest`, holding old and new `FleetIndexes` graphs
  simultaneously during rebuild, unbounded entry growth in client/view caches (`_fullAgentStates`,
  `_fullAgentProfiles`, `_boardPartitionCache`, `_attentionItemsCache`, `timeline.eventsByBead`,
  `timeline.expandedIds`, `_shellTailByAddr`, `window_labels` maps), unbounded `rep.msg` strings
  inside `termSig` and blocked-prompt signatures, concurrent duplicate `_runBgLoop` executions, and
  lingering loops/tasks/caches across `TeamMod.close()` hot reloads.
- **Who/what is exempt and why:** Active/open beads, live terminal entries, and legacy non-tiered
  `bd-serve` fallbacks (when `bd-serve` rejects `status=closed` query parameters with HTTP `400` or
  `422`) remain exempt from tiered closed-bead pagination so operators never lose active work
  visibility or compatibility with older `bd-serve` builds. Overlapping `oldSidebar.close()` calls
  when a replacement sidebar already owns `client._activeSidebar` remain exempt from tearing down
  the live sidebar's client lifecycle.
- **Remaining escape path:** Because `INV-C1` enforces entry-count caps rather than per-entry byte
  caps, arbitrarily large per-entry strings (such as `memory_md` in `_fullAgentStates`, agent
  markdown in `_fullAgentProfiles`, or oversized bead objects) can still spike heap bytes. On each
  closed-bead refresh, `fetchPaginatedBdItems` fetches `BD_PAGE_LIMIT = 1000` closed beads in a
  single HTTP page and decodes them transiently before `capClosedBeadsMap` trims the map to
  `MAX_CLOSED_BEADS = 200`. Between `commitBeadFetchResult` runs, `spliceBeadIntoState`
  (`herdr/mods/team/client_optimistic.js`) appends/updates beads directly in `client.state.beads`
  (while `recordConfirmedBeadWrite` only caps `cache.closedById`), allowing transient closed-bead
  growth above 200 until the next commit. Unbounded growth in active/open beads, a new client or
  view cache added without an eviction cap, or legacy full-mode `bd-serve` responses can also raise
  QuickJS heap usage.
- **Guard-deletion verification:** Removing `MAX_CLOSED_BEADS` / `MAX_CLOSED_BD_PAGES` capping
  (`capClosedBeadsMap`, `commitBeadFetchResult`, `recordConfirmedBeadWrite`) in
  `client_beads.js`, any LRU eviction check (`setBoundedAgentState` / `_fullAgentProfiles` 64-entry
  cap in `client_actions_studio.js`, `setBoundedMap` in `fleet_indexes.js`,
  `setTimelineEventsCache` / `addTimelineExpandedId` in `views/timeline/index.js`,
  `pruneShellTailStore` in `views/shells/data.js`, `pruneExitedWindowLabelEntries` in
  `views/helpers/window_labels.js`), `compactSigText` truncation in `fleet_indexes_sig.js`,
  `_bgRunGen` checks / `stopBgLoop` / `clearTransientCaches` in `client.js`, or teardown statements
  in `main.js::TeamMod.close` (`_cmdTask` cancellation, `timeline.loadSeq` bump, cache clears)
  causes `tests/test_mod_memory_lifecycle.mjs` to fail on the corresponding cap, key-size,
  loop-concurrency, or post-close disposal assertion. Restoring `JSON.stringify()` inside
  `client_digest.js` defeats the streaming digest guarantee (note:
  `tests/test_mod_oom_containment.mjs` checks compact fixed-length hex output and sensitivity to
  bead/usage changes rather than intercepting `JSON.stringify`).

### INV-R1 -- Local Runtime and OOM Fault Containment

- **Classification:** **Barrier** (single classification choke point in `client_errors.js` wired
  into transport retry, parse, refresh, and usage handlers, gated by
  `tests/test_mod_oom_containment.mjs`).
- **What it denies:** Immediate 250 ms GET transport retries on QuickJS OOM, runtime, or
  invalid-JSON errors; calling `raw.trim()` on multi-megabyte HTTP response text or disguising
  `InternalError`/`RangeError` inside `JSON.parse()` as `Malformed JSON response (HTTP 200)`;
  wiping `this.hubEtag` on local errors or transient network failures; calling `_recordHubFailure` or
  setting `hubOnline = false` on local runtime/parse errors; and firing unthrottled periodic or
  SSE-triggered `refreshHubSnapshot` / `refreshUsage` / `refreshAll` fetches while
  `Date.now() < this._localErrorBackoffUntilMs`.
- **Who/what is exempt and why:** Genuine remote HTTP errors (`status >= 400`, excluding
  `code === "invalid_json"`), network-flavored `TypeError` failures matching `NETWORK_TYPE_ERROR_RE`
  (e.g., `Failed to fetch`, `ECONNREFUSED`), and explicit user-initiated `force: true` retries remain
  exempt so real hub outages still transition `hubOnline = false` (after 2 failures, or immediately
  on HTTP `404`), transient `502`/`503`/`504` GETs can retry once, and operators can force immediate
  recovery.
- **Remaining escape path:** A fatal QuickJS allocation failure inside native host rendering or
  outside `refreshHubSnapshot`/`refreshAll`/`refreshUsage` catch boundaries (or a novel
  non-`RangeError`/`InternalError` runtime error message not matching `/out of memory/i`) can still
  bypass backoff containment.
- **Guard-deletion verification:** Removing `if (isLocalRuntimeError(err)) return false;` in
  `client_transport.js::isRetryableGetError`, catching non-`SyntaxError` errors in `parseJsonSafe`,
  removing the `isLocalRuntimeError(err)` branch in `client_refresh.js` / `client_usage_refresh.js`,
  clearing `hubEtag` on transient errors, or dropping the `_localErrorBackoffUntilMs` guard in
  `refreshHubSnapshot` / `refreshAll` / `refreshUsage` causes `tests/test_mod_oom_containment.mjs`
  to fail on fetch count (`=== 1`), preserved `hubEtag`, `hubOnline === true`, backoff skipping, or
  forced recovery assertions.

## Verification Commands

Run the Hub boundedness and revision-isolation barrier suites:

```bash
.venv/bin/pytest -q \
  tests/test_snapshot_boundedness_barrier.py \
  tests/test_snapshot_hot_and_retention.py \
  tests/test_usage_isolation.py
```

Run the Desktop mod OOM containment and memory-lifecycle barrier suites:

```bash
node --test \
  tests/test_mod_memory_lifecycle.mjs \
  tests/test_mod_oom_containment.mjs
```

Verify this registry file contains strictly 7-bit ASCII bytes:

```bash
python3 -c '
data = open(".agent/review/INVARIANTS.md", "rb").read()
non_ascii = [(i, b) for i, b in enumerate(data) if b >= 128]
assert not non_ascii, f"Non-ASCII bytes found: {non_ascii[:10]}"
print(f"OK: {len(data)} bytes, 0 non-ASCII")
'
```
