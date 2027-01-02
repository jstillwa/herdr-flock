# Bounded Snapshot, Client Heap & Fault-Containment Architecture (4 Phases)

Date: 2027-01-01
Status: Approved for phased execution
Scope: `herdr-flock` (`src/herdr_team/hub/` + `herdr/mods/team/` + `.agent/review/INVARIANTS.md`)
Baseline Standards Applied: `STD-Invariant-Driven-Fixes.md`, `PROC-Guardrail-Design-And-Assertion.md`, `docs/SSDP-v0.1.md`, `STD-Review-Artifacts.md`, `STD-Plans.md`, SWEBOK v4 (`KA01`, `KA02`, `KA03`, `KA04`, `KA15`, `KA16`, `KA18`).

## 1. Problem Statement & Conjunctive Fault Tree

Live incident forensics on `Profidia.local` (`Herdr.app` QuickJS `?v=16`) + `jls-dev-01` (`team-hub` `60ee6a9`) established that `Herdr.app` crashed with `out of memory` at `views/sidebar/index.js:405` (`terminals()`) and falsely reported `team-hub` as offline while `jls-dev-01` remained completely healthy (`healthz: ok`, 207 MB RAM, 0 5xx, 0 tracebacks).

Per SWEBOK `KA18-T09` (Fault Tree Analysis) and `STD-Invariant-Driven-Fixes.md`, the outage is caused by **four compounding structural defects**, not a single constant-factor payload spike:

1. **Unbounded `O(history)` Monolithic Snapshot (`GET /snapshot` = 3.20 MB)**:
   - `store_core.py:268-270` fetches `LIMIT`-less `exited_unreported` and `launch_stalled` runs forever (406 runs = 1.07 MB, incl. 248 KB `effective_permissions` read by only 2 drawer cards).
   - `assignments.py:201-394` joins all `bd-serve` issues including 1,422 closed beads (1,453 rows = 948 KB), duplicating `client_beads.js`.
   - 52 `agents` (247 KB) ship full raw `markdown` + parsed fields + `effective_permissions` (~3x duplication); 300 `run_events` (216 KB) double-serialize `payload` + `payload_data`; ~25 existing per-domain GET endpoints are ignored while all tables ride on `/snapshot`; 13+ SQLite tables have zero retention/pruning.
2. **Global-Revision Telemetry Storm**:
   - `_store_runs_usage.py` calls `db.tx()` (default `bump_revision=True`), so every 30s local / 60s remote usage probe bumps the single global revision, pushes SSE `{"revision": r}`, and forces the Desktop client to re-download the entire 3.2 MB `/snapshot`.
3. **6-10x QuickJS Peak Allocation Multiplier + Unbounded Caches & Hot-Reload Retention**:
   - `parseJsonSafe` calls `raw.trim()` (duplicating 3.2 MB while `resp.text()` is live); `refreshAll` pulls up to 50,000 open + 50,000 closed beads from `bd-serve` in parallel and keeps `results` live through `applyHubSnapshot` + `computeClientDigest`; `computeClientDigest` builds full bead 9-tuples + full memory bodies and calls `JSON.stringify()` (and serializes even more when `hubEtag === null`); old + new `FleetIndexes` coexist during rebuild; 9 client/view caches have no eviction cap; `TeamMod.close()` leaves `sharedClient`, caches, and `nextCommand()` retained across hot reloads (`?v=16`).
4. **OOM -> False Offline -> 2.5s Retry Storm**:
   - QuickJS `InternalError: out of memory` in `resp.text()` lacks `err.status`, so `isRetryableGetError` returns `true` and immediately fires a second 3.2 MB `GET /snapshot` 250 ms later.
   - OOM inside `JSON.parse()` is caught by `parseJsonSafe` and disguised as `Malformed JSON response (HTTP 200)`.
   - Both flow into `_recordHubFailure`, which wipes `this.hubEtag = null`, sets `hubOnline = false`, drops poll cadence to `5000ms`, leaves SSE running, and enters the heavier un-etag'd digest branch, pinning QuickJS at 100% heap until `terminals()` throws `out of memory`.

## 2. Non-Compensatory System Invariants

Per `STD-Invariant-Driven-Fixes.md`, `SSDP-v0.1.md` (sections 12, 14, 15), and SWEBOK `KA15-T06` (non-compensatory satisficing gates), the permanent fix establishes **four class-level invariants** enforced at single choke points:

| ID | Invariant Statement | Single Choke Point | Permanent Barrier |
| --- | --- | --- | --- |
| **INV-S1** | Global hot snapshot payload size and row counts stay `O(active + pending)` (`<= 256 KB` serialized) regardless of historical closed beads, completed/exited runs, or archived rows. | `routes/snapshot.py` hot projection + `store_core.py` bounded queries | Seeded-scale CI test (10,000 closed beads + 2,000 historical runs -> hot snapshot `<= 256 KB`). |
| **INV-S2** | High-frequency telemetry writes (`record_run_usage`, activity ticks) never advance the global snapshot revision/ETag; clients poll or receive domain-scoped updates (`GET /usage`, domain-tagged SSE). | `_store_runs_usage.py` (`tx(bump_revision=False)`) + `routes/snapshot.py` (`GET /usage`) + `routes/events.py` | Revision-isolation CI test asserting usage updates preserve `/snapshot` `ETag` while updating `/usage` `ETag`. |
| **INV-C1** | Desktop client memory stays `O(active + visible)` across repeated syncs and hot reloads: zero full-history closed-bead fetch by default, `O(1)` incremental digest, single-copy index swap, bounded LRU caches, and complete teardown in `TeamMod.close()`. | `client_digest.js`, `client_beads.js`, `client.js`, `fleet_indexes.js`, `main.js` | Multi-sync + multi-reload Node test verifying cache caps, O(1) digest without giant `JSON.stringify`, and full `close()` disposal. |
| **INV-R1** | Local JS runtime, OOM, and parse failures never trigger transport retries, never wipe `hubEtag`, never flip `hubOnline = false`, and back off exponentially while pausing SSE-driven snapshot refetches. | `client_errors.js` + `client_transport.js` + `client_refresh.js` | Fault-injection test suite (OOM in `resp.text()`, OOM in `JSON.parse()`, malformed JSON, HTTP 500) proving zero 250ms retries, intact `hubEtag`, intact `hubOnline`, and bounded request count. |

## 3. Architectural Strategy (Phased Delivery)

Why **Bounded Working-Set Projection + Lazy Existing Endpoints + Domain-Tagged SSE** (instead of a full client-side cursor/delta merge engine):
- SWEBOK `KA15-T06` & `KA04-T01`: Only a bounded working-set projection structurally enforces `O(working_set)` memory inside QuickJS. Pure delta streams can still OOM on replay/accumulation and introduce high tombstone/gap-recovery complexity for a fleet with <100 concurrent active runs.
- ~25 per-domain GET endpoints already exist on `team-hub` (`GET /agents/{slug}`, `/notes`, `/messages`, `/handoffs`, `/run-events`, `/automations`, `/webhooks`, `/chains`, `/runbooks`, `/leases`, `/copilot/proposals`, `/merge-queue`, `/activity`), and `agent_state` already proved the summary-plus-lazy-detail pattern in `client_refresh.js`.

---

## 4. Detailed 4-Phase Specification

### Phase 1: Stop the Bleeding, Isolate Telemetry Revisions & Fix Fault Containment (`INV-S2` + `INV-R1`)

**Goal:** Immediately eliminate the 30s 3.2 MB SSE re-download storm, eliminate the OOM -> false-offline -> 2.5s retry death loop, and cut per-refresh QuickJS string/digest peak allocations with zero breaking API changes. Deploy to `jls-dev-01` and `Profidia.local` right after merge.

1. **Hub — Usage Revision Isolation & `GET /usage` Endpoint (`src/herdr_team/hub/`)**:
   - In `hub/_store_runs_usage.py`:
     - `record_run_usage()` MUST use `repo.db.tx(bump_revision=False)` so 30s/60s usage telemetry never advances `HubDatabase._revision` or triggers global SSE `/snapshot` invalidation!
     - `ack_protocol_refresh()` continues to use `bump_revision=True` (rare event, updates `run_events`).
   - In `hub/routes/snapshot.py`:
     - Add `GET /usage` mirroring `GET /activity` (`routes/snapshot.py:232`):
       - Reads `version, items = ctx.usage_probe.snapshot_with_version()` merged with formatted active-run usage from `ctx.store.list_active_runs()` (popping stale entries for active runs with `None` usage).
       - Computes `etag = f'"usage-{version}"'`, supports `If-None-Match` -> `304 Not Modified`, returns `200 OK` with `{"version": version, "items": items, "hub_machine": ctx.hub_machine}`.
     - Add `"usage"` to `ctx.features()` (in `hub/context.py` or wherever features are listed) so clients detect `GET /usage` cleanly.
     - Keep `terminal_usage` and `run["usage"]` in `GET /snapshot` for full initial hydration and backward compatibility; `/snapshot` gzip cache key continues to include `usage_version` so fresh `/snapshot` fetches always carry current usage while unchanged `ETag` (`W/"rev-..."`) returns `304` cleanly.
     - In `hub/http.py` (`json_response_maybe_gzip`): check `gz_cache` by `cache_key` *before* calling `json.dumps()` when `cache_key` is provided (storing both raw and gzipped bytes or skipping re-serialization on cache hit) to avoid redundant 3.2 MB server serialization.

2. **Client — Error Classification & OOM Containment (`herdr/mods/team/client_errors.js`, `client_transport.js`, `client_refresh.js`, `client.js`)**:
   - Create `herdr/mods/team/client_errors.js` (single choke point, keeping `client_refresh.js` and `client_transport.js` `<= 800` lines):
     - `isOutOfMemoryError(err)`: detects QuickJS `InternalError` / `RangeError` or `/out of memory/i` message.
     - `isLocalRuntimeError(err)`: `isOutOfMemoryError(err)` or `SyntaxError` / `TypeError` / `ReferenceError` / `err.code === "invalid_json"`.
     - `computeLocalErrorBackoffMs(streak)`: exponential backoff `[30000, 60000, 120000, 300000]` ms (capped at 5 min).
   - In `client_transport.js`:
     - `parseJsonSafe(raw)`: do NOT call `raw.trim()` (avoids duplicating 3.2 MB string; `JSON.parse()` ignores leading/trailing whitespace natively). Catch ONLY `SyntaxError` (return `null`); **re-throw** `InternalError` / OOM / all other runtime errors so OOM is NEVER disguised as `Malformed JSON response (HTTP 200)`!
     - `isRetryableGetError(err)`: MUST return `false` whenever `isLocalRuntimeError(err)` is `true` (eliminating immediate 250 ms retry storms on OOM/parse errors!).
     - Add `fetchUsage(url, token, etag, options, activeSleep)` mirroring `fetchSnapshot` against `GET /usage` with `If-None-Match`.
   - In `client_refresh.js` & `client.js`:
     - Add `this.usageEtag = null`, `this.state.localError = ""`, `this._localErrorStreak = 0`, `this._localErrorBackoffUntilMs = 0`.
     - In `refreshHubSnapshot` and `refreshAll`: when `catch (err)` receives `isLocalRuntimeError(err)`:
       - Do **NOT** call `_recordHubFailure`, do **NOT** clear `this.hubEtag`, and do **NOT** flip `this.state.hubOnline = false`!
       - Record `this._localErrorStreak += 1`, set `this._localErrorBackoffUntilMs = Date.now() + computeLocalErrorBackoffMs(this._localErrorStreak)`, set `this.state.localError` with clear actionable text, and drop any partial raw references.
       - While `Date.now() < this._localErrorBackoffUntilMs`, gate SSE-triggered and periodic `refreshHubSnapshot` calls (skipping fetch cleanly until backoff expires or explicit user retry resets `_localErrorBackoffUntilMs = 0`).
     - Preserve `this.hubEtag` across transient network failures too — clear `this.hubEtag` ONLY when `hubEtagHubUrl !== currentHubUrl` or on explicit `404`/reset (never on temporary `hubOnline === false`).
     - Add `refreshUsage(opts)` calling `GET /usage` with `If-None-Match: this.usageEtag` when `this.hasFeature("usage") && this.state.hubOnline`, updating `this.state.terminalUsage` in-place via the prototype-safe copier and bumping `_stateSyncSeq` ONLY when usage values actually changed! Poll `refreshUsage` on a 30s throttle inside the background maintenance loop.

3. **Client — O(1) Incremental Digest (`herdr/mods/team/client_digest.js`, `client_beads.js`)**:
   - Create `herdr/mods/team/client_digest.js` implementing a zero-allocation streaming FNV-1a 64-bit (pair of 32-bit hashes) digest over `(hubRevision, hubOnline, bdOnline, localError, config, bead count + per-bead id/status/updated_at/assignee, readyIds count/ids, memory id/updated_at, terminalUsage summary)` — NO intermediate tuple arrays, NO copying full memory body text, NO giant `JSON.stringify()`, and NO heavy un-etag'd `assignments`/`messages`/`mergeQueue` fallback branch!
   - Replace `computeClientDigest` in `client_beads.js` to delegate to `client_digest.js` (keeping `client_beads.js` well under 800 lines).

---

### Phase 2: Bound Hot State to `O(active + pending)` + Lazy View Endpoints + Domain-Tagged SSE (`INV-S1`)

**Goal:** Shrink the global hot snapshot permanently from **3.2 MB -> <= 256 KB** (invariant under 10x historical growth) and eliminate unneeded cross-domain refreshes.

1. **Hub Hot Snapshot Projection (`GET /snapshot?view=hot`, feature `"snapshot_hot"`)**:
   - Legacy `GET /snapshot` remains supported for CLI and older clients, while adding bounded caps to unbounded queries (`exited_unreported` capped + excluding closed beads; `active` leases excluding closed beads).
   - `GET /snapshot?view=hot` enforces strict `O(active + pending)` projection:
     - `runs`: `starting`, `running`, `launch_stalled`, and `exited_unreported` whose bead is NOT closed, plus at most 20 recent finished runs; omit 20-field `effective_permissions` on list rows (served on `GET /runs/{id}` or computed lazily in drawer).
     - `assignments`: non-closed beads ONLY (drops 1,422 closed rows -> ~31 rows, saving ~930 KB), projected to the 18 fields actually consumed by UI views.
     - `agents`: brief summary (`slug`, `name`, `display_name`, `role`, `folder`, `harness`, `model`, `thinking`, `default_machine`, `keep_worktree`, `bypass_permissions`, `enforce_groups`, `groups`, `max_hops`, `description`, `when_to_use`, `content_hash`) — omit raw `markdown`, `body`, `role_definition`, `custom_instructions`, `extra_args`, and `effective_permissions`.
     - `leases`: `status = 'active'` only (excluding closed beads).
     - `messages`: `status IN ('queued', 'delivering')` + up to 30 recent `failed` (body truncated to preview).
     - `questions`: `status = 'pending'` only.
     - `webhook_events`: `status = 'held'` only (+ minimal `{id, project}` webhook summary map).
     - `chain_runs`: `status IN ('escalated', 'halted', 'running')` only.
     - `copilot_proposals`: `status = 'pending' AND target_audience != 'lead'` only (summary preview, omitting giant `payload_json`/`log_excerpt` until expanded).
     - `handoffs`: latest per active bead / recent 30m (capped at 50).
     - `run_events`: omit bulk 300-row array from hot snapshot; fix `core_repo.py` double-serialization (`payload` vs `payload_data`); replace the ack-chip need with tiny `ack_watermarks: {canonical_addr: iso_ts}` (`O(live_terminals)`).
     - Omit non-global domains (`notes`, `automations`, `automation_runs`, `context_rules`, full `webhooks`, `chains`, `runbooks`, `runbook_runs`, `updates`, historical `merge_queue`) from `view=hot` — expose explicit `snapshot_mode: "hot"` and `truncated` / counts metadata (`INV-S4`).

2. **Client Lazy View Loading & Domain-Tagged SSE**:
   - `GET /events` emits `{"revision": r, "domains": [...]}` (backward-compatible with `.revision`-only readers) using lightweight per-domain revision counters (`runs`, `messages`, `attention`, `roster`, `config`, `bd`, `usage`).
   - Desktop mod requests `GET /snapshot?view=hot` when `hasFeature("snapshot_hot")` and lazily fetches view-local data from existing Hub GET endpoints (`GET /agents/{slug}` in Agent Editor, `GET /notes` in Memory, `GET /messages` in Inbox Everyone/Timeline, `GET /automations`, `/automation-runs`, `/context-rules`, `/webhooks`, `/webhook-events`, `/chains`, `/chain-runs` in Automations, `GET /runbooks`, `/runbook-runs` when epics exist, `GET /merge-queue` in Merge Queue, `GET /updates` in Config/Updates, `GET /handoffs?bead_id=...` in Bead Detail/Review Cockpit).
   - Add background SQLite retention/pruning job in `hub/runtime.py` (configurable TTL, e.g., prune terminal `run_events`/`messages`/`webhook_events`/`automation_runs`/`chain_runs`/`copilot_proposals` beyond retention window and auto-release stale leases on closed beads).

---

### Phase 3: Bound Client Heap & Hot-Reload Lifecycle (`INV-C1`)

**Goal:** Guarantee `O(active + visible)` resident QuickJS memory across long uptimes, large bead boards, and repeated hot reloads.

1. **On-Demand Closed Beads (`client_beads.js`)**:
   - Do NOT fetch up to 50,000 closed beads from `bd-serve` on background sync by default. Fetch open/in-progress/blocked beads for the active working set; fetch closed beads only on demand when `showArchived` is toggled or capped to a small recent window (e.g., 100 most recently updated).
   - Eliminate duplicate `_beadCache.closedById` retention alongside `state.beads`.
2. **Single-Copy Swap & Reference Dropping (`client_refresh.js`, `client.js`, `fleet_indexes.js`, `review_ownership.js`)**:
   - Drop raw `results[i]` references immediately after applying each slice in `_applyRefreshAllResults`.
   - In `getFleetIndexes` (`client.js`), null `_fleetIndexesCache` and `_staticFleetCache` *before* constructing replacements so old and new graphs never coexist at peak.
   - Remove permanent `staticIdx._beadsByIdObj` duplication; read from `beadById` Map.
   - Restrict `review_ownership.js` `allChildrenByParent` to open / actively-referenced beads.
   - Hash or truncate `rep.msg` in `computeTerminalsSignature` (`fleet_indexes_sig.js`).
   - Pass already-fetched `terminals()`/`agents()` snapshot through render/maintenance calls instead of re-marshaling across Rust->QuickJS repeatedly.
3. **Bounded LRU Caches & Complete Hot-Reload Disposal (`main.js`, `client.js`, `views/`)**:
   - Enforce explicit count caps / LRU eviction on `_fullAgentStates` (cap 32), `_boardPartitionCache` (cap 4), `_attentionItemsCache` (cap 2), `_shellTailByAddr` (cap 64 + prune exited), `view.timeline.eventsByBead` (cap 16), `composerDraftsByAddr` (prune exited), `_windowLabelSync` (prune exited), `_overviewSummaries` (prune exited).
   - In `TeamMod.close()` (`main.js`): cancel `nextCommand()` loop via cancellation token, clear all caches/maps/state on `sharedClient` and panel views, null `sharedClient` when sidebar closes, and guard `_runBgLoop` against duplicate concurrent starts.

---

### Phase 4: Permanent Guardrail Barriers & Invariant Registry (`PROC-Guardrail-Design-And-Assertion.md`)

**Goal:** Make regression back to `O(history)` payloads, revision storms, OOM retry loops, or cache leaks fail CI hard (barriers, not speed bumps).

1. **Invariant Registry (`.agent/review/INVARIANTS.md`)**:
   - Create `.agent/review/INVARIANTS.md` per `STD-Review-Artifacts.md` registering `INV-S1`, `INV-S2`, `INV-C1`, `INV-R1` with `Boundary`, `Verified by`, `Encoded at`, `Status`, `Owner`, plus barrier-vs-speed-bump classification (`PROC-Guardrail-Design-And-Assertion.md`).
2. **Scripted CI Barrier Tests**:
   - **Seeded-Scale Hot Snapshot Gate (`tests/test_snapshot_boundedness.py`)**: seeds 10,000 closed beads, 2,000 historical runs (incl. 500 `exited_unreported`), 1,000 messages, 1,000 run_events, 200 closed copilot proposals, 200 released leases -> asserts `GET /snapshot?view=hot` serialized UTF-8 byte length `<= 256_000` and row bounds hold.
   - **Telemetry Revision Isolation Gate**: asserts `record_run_usage()` does NOT change `/snapshot` `ETag` or `store.revision`, while `GET /usage` updates its `ETag` and serves `304` when unchanged.
   - **Client OOM & Fault-Containment Gate (`tests/test_mod_oom_containment.mjs`)**: injects `InternalError("out of memory")` in `resp.text()` and `JSON.parse()`, malformed JSON, and HTTP 500 -> asserts 0 immediate retries, `hubEtag` preserved, `hubOnline === true` on local errors, exponential backoff engaged, SSE gated during backoff, and recovery clears fault state (`STD-Invariant-Driven-Fixes.md` recovery invariant).
   - **Client Cache Cap & Reload Disposal Gate (`tests/test_mod_memory_lifecycle.mjs`)**: exercises 20 consecutive sync + view switches + `TeamMod.close()` cycles -> asserts every bounded cache stays `<= cap` and `close()` releases all client/panel references and cancels background loops.
   - **Guard-deletion verification**: each Phase 4 test must be verified RED when its enforcing guard is temporarily removed (`STD-Invariant-Driven-Fixes.md`).
