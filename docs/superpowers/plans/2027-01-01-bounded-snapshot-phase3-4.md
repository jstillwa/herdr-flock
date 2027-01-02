# Phase 3 & Phase 4 Implementation Plan: Client Heap/Lifecycle Bounds (`INV-C1`) & Permanent CI Guardrail Barriers

> **Execution method:** bifrost `creating-agent-team` (TDD RED -> Test Review Gate -> Freeze Tests -> Parallel non-overlapping Implementers -> 4 Parallel Reviewers -> Fix -> Final Verifier `pass_threshold: none`).

**Goal:**
- **Phase 3 (`INV-C1`):** Bound Desktop client memory to `O(active + visible)` across long uptimes, large bead boards, and repeated hot reloads: cap closed-bead fetching/caching, single-copy `FleetIndexes` swap, bounded LRU caches, compact terminal signature keys, exited-terminal pruning, `_runBgLoop` generation guard, and complete `TeamMod.close()` disposal.
- **Phase 4 (`PROC-Guardrail-Design-And-Assertion.md` + `STD-Review-Artifacts.md`):** Register `INV-S1`, `INV-S2`, `INV-C1`, and `INV-R1` in `.agent/review/INVARIANTS.md` with barrier-vs-speed-bump classification and add permanent 10x seeded-scale and multi-reload CI barrier tests.

**Spec:** [docs/superpowers/specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md](../specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md)

## Global Constraints
- Every production `.py` and `.js` file MUST stay `<= 800` lines and every function `<= 150` lines (allowlisted functions are shrink-only).
- Strictly 7-bit ASCII across all `.py`, `.js`, and `.md` files.
- Preserve ALL existing test contracts (`tests/test_mod_beads_tiered.mjs`, `tests/test_mod_sse_events.mjs`, `tests/test_mod_render_perf_indexes.mjs`, `tests/test_mod_hot_snapshot.mjs`, `tests/test_mod_oom_containment.mjs`, `tests/test_mod_architecture_hygiene.mjs`).

---

## File Ownership Map (Parallel Team Slices -- Zero Overlap)

| Slice | Owned Files |
| --- | --- |
| **Test Python (`test-p34-py`)** | Create `tests/test_snapshot_boundedness_barrier.py` |
| **Test JS (`test-p34-js`)** | Create `tests/test_mod_memory_lifecycle.mjs` |
| **Impl Client Core (`impl-p3-core`)** | Modify `herdr/mods/team/client_beads.js`, `herdr/mods/team/client.js`, `herdr/mods/team/client_refresh.js`, `herdr/mods/team/client_usage_refresh.js`, `herdr/mods/team/client_actions_studio.js`, `herdr/mods/team/main.js` |
| **Impl Indexes & Views (`impl-p3-views`)** | Modify `herdr/mods/team/views/helpers/fleet_indexes.js`, `herdr/mods/team/views/helpers/fleet_indexes_sig.js`, `herdr/mods/team/views/helpers/review_ownership.js`, `herdr/mods/team/views/timeline/index.js`, `herdr/mods/team/views/shells/data.js`, `herdr/mods/team/views/helpers/window_labels.js`, `herdr/mods/team/views/memory.js` |
| **Impl Invariants Doc (`impl-p4-docs`)** | Create `.agent/review/INVARIANTS.md` |

---

## Pinned Contracts

### 1. Client Core Heap & Lifecycle (`impl-p3-core`)
- **`herdr/mods/team/client_beads.js`**:
  - Export `MAX_CLOSED_BEADS = 200` and `MAX_CLOSED_BD_PAGES = 1`.
  - Add optional `maxPages = MAX_BD_PAGES` parameter to `fetchPaginatedBdItems`; pass `maxPages: MAX_CLOSED_BD_PAGES` for `status=closed` fetches so QuickJS never pulls 50,000 closed beads.
  - Cap `nextClosed` newest-first (by `updated_at || closed_at || created_at`, descending) to `MAX_CLOSED_BEADS` inside `commitBeadFetchResult` (and keep `hasClosedSnapshot = true` when intentionally capped so steady-state polls never re-fetch `status=closed` on every tick!).
  - Also respect `MAX_CLOSED_BEADS` when `recordConfirmedBeadWrite` inserts closed beads.
- **`herdr/mods/team/client.js`**:
  - In `getFleetIndexes`: null out `this._fleetIndexesCache = null` and `this._staticFleetCache = null` BEFORE constructing replacements when `stateKey` changes (single-copy swap).
  - In `_runBgLoop(asyncCx)`: track monotonic `this._bgRunGen = (this._bgRunGen || 0) + 1`, capture `const myGen = this._bgRunGen`, exit loop if `this._bgStopped || this._bgRunGen !== myGen`, and clear `this._bgQueue.length = 0` inside `stopBgLoop()`!
  - Add `clearTransientCaches()` method on `TeamClient` clearing `_fleetIndexesCache = null`, `_staticFleetCache = null`, `_fullAgentStates.clear()`, `_fullAgentProfiles.clear()`, `_shellTailByAddr = {}`, `_windowLabelSync = null`, `_overviewSummaries = createOverviewSummariesStore()`, `lastDigest = ""`.
- **`herdr/mods/team/client_actions_studio.js`**:
  - Export/enforce `MAX_FULL_AGENT_STATES = 32` cap (FIFO/LRU eviction) on `this._fullAgentStates`.
- **`herdr/mods/team/client_refresh.js` & `client_usage_refresh.js`**:
  - In `refreshAll`: set `results = null` right after `applyRefreshAllResults(...)` and null consumed `results[i] = null` inside `applyRefreshAllResults` so raw fetch arrays become GC-eligible before digest/render.
  - In `resetHubScopedCaches`: also clear `_fullAgentStates.clear()` and `_notesRetryAfterMs = 0`.
- **`herdr/mods/team/main.js`**:
  - Initialize `this._closed = false` on `TeamMod`; in `init()`'s `nextCommand()` loop, check `if (this._closed) break;` before and after `await nextCommand()`.
  - In `TeamMod.close()`: set `this._closed = true`, cancel `this._mountTask`; on panel/non-sidebar `close()`, clear `this.timeline.eventsByBead = {}`, `this.timeline.expandedIds?.clear?.()`, `this.composerDraftsByAddr = {}`; on active sidebar `close()` (preserving the overlapping `oldSidebar.close()` guard for `test_mod_sse_events.mjs`!), also call `this.client.clearTransientCaches()` and clear `_resetClientForTests()` caches cleanly (including `_staticFleetCache`, `_fullAgentStates`, `_fullAgentProfiles`, `_shellTailByAddr`, `_notesLoadedFull`, `_notesStale`).

### 2. Indexes & View Caches (`impl-p3-views`)
- **`herdr/mods/team/views/helpers/fleet_indexes.js`**:
  - Cap `_boardPartitionCache` at `MAX_BOARD_PARTITION_CACHE = 4` (evict oldest entry on insert).
  - Cap `_attentionItemsCache` at `MAX_ATTENTION_ITEMS_CACHE = 2` (evict oldest entry instead of holding 16 full copies).
  - Compact `rep.msg` in `computeBlockedPromptSig` (max 64 chars + length + lightweight hash, no unbounded prompt text in cache keys!).
- **`herdr/mods/team/views/helpers/fleet_indexes_sig.js`**:
  - Compact `rep.msg` at line 67 using the same compact bounded representation (`<= 64` chars + length + hash) so unbounded prompt messages never bloat `termSig`!
- **`herdr/mods/team/views/helpers/review_ownership.js`**:
  - In `allChildrenByParent`: skip indexing closed beads whose parent is not an open bead (avoiding indexing thousands of closed ancestor trees while keeping open-parent child rollup 100% accurate!).
- **`herdr/mods/team/views/timeline/index.js`**:
  - Cap `tl.eventsByBead` at `MAX_TIMELINE_BEADS_CACHED = 16` (evicting oldest key) and `tl.expandedIds` at `MAX_TIMELINE_EXPANDED_IDS = 256`.
- **`herdr/mods/team/views/shells/data.js`**:
  - Export `MAX_SHELL_TAIL_ENTRIES = 64` and `pruneShellTailStore(store, liveAddrs)` -- cap `_shellTailByAddr` at 64 entries (evicting oldest) and prune exited terminal addresses.
- **`herdr/mods/team/views/helpers/window_labels.js`**:
  - Prune exited terminal addresses from `byTerminal` and `lastConflictKeyByTerminal` whenever syncing against the current live terminal set (keeping both Maps bounded to `O(live_terminals)`!).
- **`herdr/mods/team/views/memory.js`**:
  - Remove redundant `client._notesStale = false;` after `await req;` at line ~700 so `client_actions.js:503`'s in-flight revision guard (`this._notesStale = (this.hubRevision ?? null) !== startRev`) is preserved!

### 3. Permanent CI Guardrail Barriers & Invariants Registry (`test-p34-py`, `test-p34-js`, `impl-p4-docs`)
- **`.agent/review/INVARIANTS.md`**:
  - Register `INV-S1`, `INV-S2`, `INV-C1`, and `INV-R1` per `STD-Review-Artifacts.md` (`Invariant`, `Boundary`, `Verified by`, `Encoded at`, `Status`, `Owner`) plus Barrier vs. Speed Bump analysis per `PROC-Guardrail-Design-And-Assertion.md`.
- **`tests/test_snapshot_boundedness_barrier.py`** (10x Scale Barrier):
  - Seeds **10,000 closed beads** + 10 open beads, **2,000 historical runs** (500 `exited_unreported` on closed beads + 1,500 `completed` + 5 `running`), **1,000 delivered messages**, **1,000 `run_events`**, **200 approved `copilot_proposals`**, **200 released `bead_leases`** -> asserts `GET /snapshot?view=hot` serialized UTF-8 payload `<= 256_000` bytes and all active items preserved (`INV-S1`).
  - Also asserts `record_run_usage()` does NOT bump `/snapshot` ETag while `GET /usage` updates (`INV-S2`).
- **`tests/test_mod_memory_lifecycle.mjs`** (Client Cache Cap + Single-Copy Swap + Reload Disposal Barrier):
  - Verifies `MAX_CLOSED_BEADS = 200` cap when `bd-serve` returns >200 closed beads while `hasClosedSnapshot === true` (no repeated closed fetch).
  - Verifies `_fullAgentStates` capped `<= 32`, `_boardPartitionCache <= 4`, `_attentionItemsCache <= 2`, `timeline.eventsByBead <= 16`, `_shellTailByAddr <= 64`, `window_labels` exited-terminal pruning, and compact bounded `termSig` for 50 KB `rep.msg`.
  - Verifies `_runBgLoop` generation guard prevents duplicate concurrent loops and `stopBgLoop()` clears `_bgQueue`.
  - Verifies `TeamMod.close()` sets `_closed = true`, clears panel caches, clears active sidebar client transient caches, and preserves overlapping `oldSidebar.close()` safety.
