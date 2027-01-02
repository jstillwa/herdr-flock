# Phase 1 Implementation Plan: Usage Revision Isolation, `GET /usage`, OOM Fault Containment & O(1) Digest

> **Execution method:** bifrost `creating-agent-team` (TDD RED -> Test Review Gate -> Freeze Tests -> Parallel non-overlapping Implementers -> 4 Parallel Reviewers -> Fix + Lint Fixer -> Final Verifier `pass_threshold: none`).

**Goal:** Immediately eliminate the 30s 3.2 MB `/snapshot` SSE re-download storm (`INV-S2`), eliminate the QuickJS OOM -> false-offline -> 2.5s retry storm (`INV-R1`), and remove the 3.2 MB `raw.trim()` double-allocation + giant `JSON.stringify` client digest so `Herdr.app` stabilizes immediately on `jls-dev-01` and `Profidia.local`.

**Spec:** [docs/superpowers/specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md](../specs/2027-01-01-bounded-snapshot-quickjs-oom-design.md)

## Global Constraints
- Every production `.py` and `.js` file MUST stay `<= 800` lines and every function `<= 150` lines (allowlisted existing functions are shrink-only).
- Note current line counts: `herdr/mods/team/client_refresh.js` is **800 lines** (0 headroom!), `client_transport.js` is **777**, `client_beads.js` is **750**, `hub/context.py` is **792**. Put new JS helpers into new sibling modules (`client_errors.js`, `client_digest.js`) and extract/delegate cleanly so `client_refresh.js <= 795`!
- Strictly 7-bit ASCII across all `.py`, `.js`, and `.md` files.
- `ruff check --no-cache .`, `ruff format --no-cache --check .`, `tests/test_code_hygiene.py`, `tests/test_architecture_hygiene.py`, and `node --test tests/test_mod_*.mjs` MUST all pass.

---

## File Ownership Map (Parallel Team Slices — Zero Overlap)

| Slice | Owned Files |
| --- | --- |
| **Test Python (`test-p1-py`)** | Create `tests/test_usage_isolation.py` |
| **Test JS (`test-p1-js`)** | Create `tests/test_mod_oom_containment.mjs` |
| **Impl Hub (`impl-p1-hub`)** | Modify `src/herdr_team/hub/_store_runs_usage.py`, `src/herdr_team/hub/routes/snapshot.py`, `src/herdr_team/hub/context.py`, `src/herdr_team/hub/http.py` |
| **Impl Client Errors & Digest (`impl-p1-helpers`)** | Create `herdr/mods/team/client_errors.js`, `herdr/mods/team/client_digest.js`; Modify `herdr/mods/team/client_transport.js`, `herdr/mods/team/client_beads.js` |
| **Impl Client Refresh (`impl-p1-refresh`)** | Modify `herdr/mods/team/client.js`, `herdr/mods/team/client_refresh.js`, `herdr/mods/team/lifecycle.js` |

---

## Task Contracts

### Task 1 (Hub): Usage Revision Isolation, `GET /usage` & Snapshot Gzip Pre-Dump Cache
- **`src/herdr_team/hub/_store_runs_usage.py`**:
  - `record_run_usage()` uses `repo.db.tx(bump_revision=False)` so 30s/60s usage observations NEVER bump `store.revision` or trigger SSE `/snapshot` invalidation!
  - `ack_protocol_refresh()` continues using `repo.db.tx(bump_revision=True)`.
- **`src/herdr_team/hub/context.py`** (`<= 800` lines):
  - Add `"usage"` to `ctx.features()`.
- **`src/herdr_team/hub/routes/snapshot.py`**:
  - Add `GET /usage` mirroring `GET /activity`:
    - Reads `version, items = ctx.usage_probe.snapshot_with_version()` merged with formatted usage of active (`starting`/`running`) runs (popping stale entries where an active run has `format_run_usage(run) is None`).
    - Computes deterministic ETag `f'"usage-{version}-{hash_or_count}"'` (or `f'"usage-{version}"'` when probe version advances on usage change — ensure direct `record_run_usage()` calls also produce a changed ETag even if `UsageProbeManager.refresh()` was not invoked, e.g., incorporating a lightweight hash/version of `items` so `If-None-Match` returns `304` when unchanged and `200` when any active run's usage changes!).
    - Returns `304 Not Modified` on matching `If-None-Match`; `200 OK` with `{"version": version, "items": items, "hub_machine": ctx.hub_machine}` and `ETag` + `Cache-Control: no-cache` headers.
- **`src/herdr_team/hub/http.py`**:
  - In `json_response_maybe_gzip` (or `json_snapshot_response`): cache serialized uncompressed/gzipped bytes keyed by `cache_key` BEFORE re-running `json.dumps()` when `cache_key` hits, avoiding redundant 3.2 MB JSON serialization!

### Task 2 (Client Helpers): Error Classification, Safe JSON Parse, `fetchUsage` & O(1) Digest
- **`herdr/mods/team/client_errors.js`**:
  - `LOCAL_ERROR_BACKOFF_MS = [30000, 60000, 120000, 300000]`
  - `isOutOfMemoryError(err) -> boolean` (matches QuickJS `InternalError` / `RangeError` or `/out of memory/i`)
  - `isLocalRuntimeError(err) -> boolean` (`isOutOfMemoryError(err)` or `SyntaxError` / `TypeError` / `ReferenceError` / `err?.code === "invalid_json"`)
  - `computeLocalErrorBackoffMs(streak) -> number`
- **`herdr/mods/team/client_transport.js`** (`<= 800` lines):
  - `parseJsonSafe(raw)`: remove `raw.trim()` copy (call `JSON.parse(raw)` directly); catch ONLY `SyntaxError` -> return `null`; **re-throw** all non-`SyntaxError` exceptions (especially QuickJS `out of memory`!) so OOM is never disguised as `Malformed JSON response (HTTP 200)`.
  - `isRetryableGetError(err)`: return `false` whenever `isLocalRuntimeError(err)` is true.
  - Export `fetchUsage(url, token, etag, options = {}, activeSleep = null)` mirroring `fetchSnapshot` with `If-None-Match`.
- **`herdr/mods/team/client_digest.js`**:
  - Export `computeFastClientDigest(client) -> string`: streaming FNV-1a (two independent 32-bit hashes -> 16-char hex string) over hub connectivity/revision/localError, config basics, beads (`id`, `status`, `updated_at`, `assignee`, `priority`, `labels` length), `readyIds`, memories (`id`, `updated_at` — NOT full memory body text!), `terminalUsage` summary, `bdContext` length/keys, and local mutation/overlay sequence — zero intermediate tuple arrays, zero `JSON.stringify()` over large arrays, and NO heavy un-etag'd `assignments`/`messages`/`mergeQueue` fallback branch!
- **`herdr/mods/team/client_beads.js`** (`<= 800` lines):
  - Delegate `computeClientDigest(client)` to `computeFastClientDigest(client)` and drop dead heavy tuple-building helpers.

### Task 3 (Client Refresh): ETag Preservation, Local-Error Backoff, SSE Gate & `refreshUsage`
- **`herdr/mods/team/client.js`** (`<= 800` lines):
  - Initialize `this.usageEtag = null`, `this.usageEtagHubUrl = null`, `this._lastUsageRefreshMs = 0`, `this._localErrorStreak = 0`, `this._localErrorBackoffUntilMs = 0`, `this.state.localError = ""`.
  - Add `fetchUsage(options = {})` delegating to `transportFetchUsage`.
  - In `pollIntervalMs()`: when `this._localErrorStreak > 0`, return `computeLocalErrorBackoffMs(this._localErrorStreak)` (do NOT drop to `POLL_INTERVAL_DEGRADED_MS = 5000`).
- **`herdr/mods/team/client_refresh.js`** (`<= 800` lines — extract helpers cleanly if needed so it stays `<= 795`!):
  - In `refreshHubSnapshot` and `refreshAll`:
    - When `Date.now() < this._localErrorBackoffUntilMs` and `opts?.force !== true`, skip fetching `/snapshot` cleanly (including SSE-triggered refreshes!).
    - When `opts?.force === true`, reset `_localErrorBackoffUntilMs = 0`.
    - When `catch (err)` receives `isLocalRuntimeError(err)`: call `this._recordLocalError(err)` — MUST NOT call `_recordHubFailure`, MUST NOT clear `this.hubEtag`, MUST NOT set `this.state.hubOnline = false`!
    - On successful snapshot sync: clear `this._localErrorStreak = 0`, `this._localErrorBackoffUntilMs = 0`, `this.state.localError = ""`.
    - Preserve `this.hubEtag` across transient `_recordHubFailure` (do NOT wipe `this.hubEtag = null` inside `_recordHubFailure` or when `!this.state.hubOnline` — wipe `this.hubEtag` ONLY when `hubEtagHubUrl !== currentHubUrl` or on `404`!).
  - Add `refreshUsage(opts = {})`: fetches `GET /usage` with `If-None-Match: this.usageEtag` when `this.hasFeature("usage") && this.state.hubOnline`; on `304` returns `{ changed: false }`; on `200` applies prototype-safe `items` into `this.state.terminalUsage`, updates `this.usageEtag`, and bumps `_stateSyncSeq` if changed; on local/OOM error records backoff without flipping `hubOnline`.
- **`herdr/mods/team/lifecycle.js`** (`<= 800` lines):
  - Poll `client.refreshUsage()` on a 30s interval inside the maintenance tick when `hubOnline` and not in local-error backoff, bumping `DATA_VERSION` if `res.changed`.

---

## Verification Gate (Phase 1)
- `ruff check --no-cache . && ruff format --no-cache --check .`
- `.venv/bin/pytest tests/test_usage_isolation.py tests/test_protocol_refresh.py tests/test_session_usage.py tests/test_hub_snapshot_etag.py tests/test_code_hygiene.py tests/test_architecture_hygiene.py -q`
- `node --test tests/test_mod_*.mjs` (including new `tests/test_mod_oom_containment.mjs`)
