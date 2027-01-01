# Role Context & Protocol Reinjection Implementation Plan

> **For agentic workers:** Execution method supplied by operator: **bifrost `creating-agent-team`** (parallel TDD team with non-overlapping file slices, read-only reviewers, Haiku lint fixer, and final verifier). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Automatically re-anchor every managed agent's role definition, protocol (`LEAD-PROTOCOL.md` / `WORKER-PROTOCOL.md`), global role memory, and Hub `context_rules` via piggyback delivery after 250K new (non-cached) tokens or session compaction across `pi`, `claude`, `codex`, and `agy`, while surfacing live `context_pct` pills and `/compact` suggestions in Budget Radar.

**Architecture:** `team-hub` probes native session files locally (30s throttle) and on remote hosts via a single batched stdlib Python `hc exec --on <machine>` call (60s throttle, 10s timeout), caching per-file usage incrementally and collecting `.agent/project/PROC-Bead-Workflow.md` out-of-band. Watermarks and `protocol_refresh_pending` persist on `runs` in SQLite; the next normal (`mode="send"`, non-slash) delivery through `delivery.py`, `team send`, or `team assign` prepends the freshly assembled `<role-context-refresh>` block (capped at 12 KB, deferred if combined > 28 KB) and clears the watermark only after `hc_send` succeeds. `/snapshot` exposes `run.usage` and `terminal_usage` for `budget.js`.

**Tech Stack:** Python 3.11+ (FastAPI, SQLite, stdlib `json`/`pathlib`), Node.js ESM (`herdr/mods/team/`), `pytest`, `node --test`, `ruff`.

**Spec:** [docs/superpowers/specs/2026-12-31-role-context-reinjection-design.md](../specs/2026-12-31-role-context-reinjection-design.md)

## Global Constraints

- Every production Python file under `src/herdr_team/` MUST stay `<= 800` lines (`tests/test_code_hygiene.py::test_production_files_under_800_lines`). Existing files `context.py` (799), `move.py` (796), `_assign_dispatch.py` (792), `runtime.py` (780), `config.py` (775), `store_runs.py` (752) MUST receive only minimal delegation hooks; put new logic in new sibling modules.
- `herdr/mods/team/toml.js` `defaultConfig()` MUST match `config_to_dict(TeamConfig(), include_token_status=False)` key-for-key (`tests/test_architecture_hygiene.py::test_toml_js_default_config_matches_python_defaults`).
- Trigger metric MUST use **new (non-cached) tokens** (`input + cache_write + output`, excluding `cache_read`); default `protocol_reinject_tokens = 250_000`, `protocol_reinject_on_compact = True`.
- Never wake an idle agent with a standalone `hc send` and never perform synchronous SSH (`hc exec`) inside `_delivery_lock_cm`.
- Cap refresh payload at `MAX_REFRESH_BYTES = 12_000`; keep `MAX_BATCH_BYTES = 16_384` for report batching; defer refresh if `len(refresh) + len(wire_body) > 28_000` bytes (under Windows `WINDOWS_ARGV_LIMIT = 32_767`).
- `ruff check --no-cache .`, `ruff format --no-cache --check .`, `tests/test_architecture_hygiene.py`, `tests/test_code_hygiene.py`, and `node --test tests/test_mod_*.mjs` MUST all pass.

## Review Focus

1. **Claude streaming chunk double-counting:** Claude JSONL writes multiple `assistant` lines sharing the same `message.id` with growing/final `usage`; summing raw lines over-counts by 3–10x. (Pinned in Task 1: deduplicate by `message.id`, taking the last entry per id.)
2. **Agy/Codex `cache_read > input` or truncated/rewritten JSONL:** Negative subtraction or stale byte offsets would corrupt `new_tokens` or crash the probe. (Pinned in Task 1: clamp `max(0, inp - cr)` and reset incremental offset to `0` when `file_size < prev_offset` or `mtime` regresses.)
3. **Resumed 300K-token run double-firing vs `agy` fast-path resume losing schedule:** Freshly relaunched `claude`/`pi`/`codex` already got a new `system_prompt` and must seed on first observation (`-1` sentinel), whereas `agy` fast-path resume (`--conversation`) did NOT re-inject `system_prompt` and must carry over prior watermarks. (Pinned in Task 2 & Task 5.)
4. **In-flight `hc_send` race / failure:** Clearing `protocol_refresh_pending` before `hc_send` loses the refresh if the terminal is busy or send errors; clearing unconditionally after `hc_send` drops a compaction that happened mid-send. (Pinned in Task 2, Task 3 & Task 5: ack only after `hc_send` ok with `(target_tokens, target_compactions)` watermark re-evaluation.)
5. **Control messages & oversize dispatches:** Prepending a 10 KB block to `/compact`, a `mode="steer"` interrupt, or a 24 KB dispatch on Windows would break the command or trigger `WinError 206`. (Pinned in Task 3 & Task 5: skip `steer` and leading `/`, defer when combined > 28,000 bytes while keeping `protocol_refresh_pending = 1`.)

---

## File Ownership Map (Parallel Team Slices)

| Slice | Owning Files (non-overlapping) |
| --- | --- |
| **Task 1 (Session Usage)** | Create `src/herdr_team/session_usage.py`, `tests/test_session_usage.py` |
| **Task 2 (Schema, Config & Store)** | Create `src/herdr_team/hub/_store_runs_usage.py`; Modify `src/herdr_team/hub/migrations.py`, `src/herdr_team/hub/store_runs.py`, `src/herdr_team/config.py`, `src/herdr_team/commands/config.py`, `herdr/mods/team/toml.js` |
| **Task 3 (Refresh Assembly)** | Create `src/herdr_team/protocol_refresh.py` |
| **Task 4 (Hub Probe, Routes & Client)** | Create `src/herdr_team/hub/_usage_probe.py`; Modify `src/herdr_team/hub/context.py`, `src/herdr_team/hub/runtime.py`, `src/herdr_team/hub/routes/runs.py`, `src/herdr_team/hub/routes/snapshot.py`, `src/herdr_team/hub_client.py` |
| **Task 5 (Delivery & Resume Hooks)** | Modify `src/herdr_team/delivery.py`, `src/herdr_team/commands/messaging.py`, `src/herdr_team/commands/_assign_dispatch.py`, `src/herdr_team/commands/spawn.py`, `src/herdr_team/commands/move.py`; Create `tests/test_protocol_refresh.py` |
| **Task 6 (Budget Radar UI)** | Modify `herdr/mods/team/client.js`, `herdr/mods/team/client_refresh.js`, `herdr/mods/team/views/helpers/fleet_indexes.js`, `herdr/mods/team/views/helpers/cards.js`, `herdr/mods/team/views/helpers/budget.js`, `tests/test_mod_budget_radar.mjs` |

---

### Task 1: Cross-Harness Session Usage & Compaction Parser

**Files:**
- Create: `src/herdr_team/session_usage.py`
- Test: `tests/test_session_usage.py`

**Interfaces:**
- Consumes: `find_session_path`, `run_remote_json_script`, `home_dir` from `herdr_team.session_conv`; `_ext_find_*` from `herdr_team._summary_extract`.
- Produces:
  - `parse_session_usage(harness: str, path: Path, *, cache: dict[str, Any] | None = None, model: str = "") -> dict[str, Any]`
  - `infer_context_window(harness: str, model: str, reported: int = 0) -> int`
  - `probe_local_runs_usage(runs: Sequence[Mapping[str, Any]], *, terminals_by_addr: Mapping[str, Mapping[str, Any]] | None = None, cache: dict[str, Any] | None = None, home: Path | None = None) -> tuple[dict[str, dict[str, Any]], dict[str, str]]` (returns `(usage_by_run_id, repo_proc_by_repo)`)
  - `probe_remote_runs_usage(machine: str, runs: Sequence[Mapping[str, Any]], *, runner: HcRunner | None = None, timeout: float = 10.0) -> tuple[dict[str, dict[str, Any]], dict[str, str]]`

- [ ] **Step 1: Write failing unit tests in `tests/test_session_usage.py`**
  - `test_parse_pi_usage_and_compaction`: verifies `new_tokens` excludes `cacheRead`, `total_tokens` includes `cacheRead`, `context_tokens` reflects latest assistant turn, `compactions` increments on `type == "compaction"`.
  - `test_parse_claude_dedups_streaming_message_ids_and_counts_compact_boundary`: two `assistant` rows with same `message.id` count once (final row); `system`/`compact_boundary` increments `compactions`; legacy fallback counts `isCompactSummary == True` only when zero `compact_boundary` rows exist; `new_tokens == input + cache_creation + output` (excludes `cache_read`).
  - `test_parse_codex_token_count_and_drop_fallback`: reads `info.total_token_usage`, computes `new_tokens = max(0, total_tokens - cached_input_tokens)`, reads `model_context_window`, counts both explicit `context_compacted` and >=50% drop from >=50K `last_token_usage.input_tokens`.
  - `test_parse_agy_transcript_clamps_cache_read_and_detects_compaction`: handles `PLANNER_RESPONSE` string/int token fields, clamps `max(0, inp - cr)` when `cr > inp`, counts checkpoint/compaction and drop fallback.
  - `test_incremental_cache_hit_append_and_truncation_reset`: unchanged `(mtime_ns, size)` returns cached result; appending a turn incrementally updates counts; truncating/rewriting file resets offset to `0` and recomputes cleanly.
  - `test_probe_local_and_remote_collect_repo_proc_md`: collects `.agent/project/PROC-Bead-Workflow.md` alongside usage for local and mocked remote `hc exec` runs.
- [ ] **Step 2: Run `tests/test_session_usage.py` to confirm RED**
  - Run: `.venv/bin/pytest tests/test_session_usage.py -q`
  - Expected: FAIL (`ModuleNotFoundError: No module named 'herdr_team.session_usage'`).
- [ ] **Step 3: Implement `src/herdr_team/session_usage.py`**
  - Pure stdlib Python parsers for `pi`, `claude`, `codex`, `agy` returning the exact `SessionUsage` dict schema from Spec §5.1.
  - Model context-window lookup fallback (`infer_context_window`) when session logs omit window size (e.g., Gemini 4 -> `1_048_576`, Claude Sonnet/Opus/Haiku -> `200_000`, Codex/GPT-5 -> `272_000`).
  - Incremental byte-offset cache keyed by `str(path)` storing `(mtime_ns, size, state_dict)`.
  - Self-contained remote probe snippet executed via `run_remote_json_script` (cross-platform stdlib Python, 10s timeout) returning `{"usage": {run_id: SessionUsage}, "repo_proc": {repo: text}}`.
- [ ] **Step 4: Run `tests/test_session_usage.py` and verify GREEN**
  - Run: `.venv/bin/pytest tests/test_session_usage.py -q && ruff check src/herdr_team/session_usage.py tests/test_session_usage.py`
  - Expected: All tests PASS, `ruff` clean, file `<= 450` lines.

---

### Task 2: Hub DB Migration, Runtime Settings, JS Config Parity & Run Watermark Store

**Files:**
- Create: `src/herdr_team/hub/_store_runs_usage.py`
- Modify: `src/herdr_team/hub/migrations.py`
- Modify: `src/herdr_team/hub/store_runs.py` (thin delegation methods only, stay `<= 780` lines)
- Modify: `src/herdr_team/config.py` (add 2 `RUNTIME_SETTINGS_SCHEMA` specs + `TeamConfig` fields, stay `<= 785` lines)
- Modify: `src/herdr_team/commands/config.py` (add `--protocol-reinject-tokens` and `--protocol-reinject-on-compact` CLI flags)
- Modify: `herdr/mods/team/toml.js` (add `protocol_reinject_tokens: 250000` and `protocol_reinject_on_compact: true` to `defaultConfig()` and TOML parser)

**Interfaces:**
- Consumes: `HubStore` connection/lock helpers from `herdr_team.hub.store_core`; `utc_iso` from `herdr_team.core.time`.
- Produces:
  - `HubStore.record_run_usage(run_id: str, usage: Mapping[str, Any], *, reinject_tokens: int, reinject_on_compact: bool) -> dict[str, Any] | None`
  - `HubStore.seed_resumed_run_watermarks(run_id: str, *, sentinel: bool = True, prior_run: Mapping[str, Any] | None = None) -> dict[str, Any] | None`
  - `HubStore.ack_protocol_refresh(run_id: str, *, target_tokens: int, target_compactions: int, reason: str = "", refresh_bytes: int = 0, reinject_tokens: int = 250000, reinject_on_compact: bool = True) -> dict[str, Any] | None`
  - `RuntimeSettings.protocol_reinject_tokens: int` (default `250000`, range `0..5_000_000`, `allow_zero=True`)
  - `RuntimeSettings.protocol_reinject_on_compact: bool` (default `True`)
  - `run["usage"]` dict helper `format_run_usage(run: Mapping[str, Any]) -> dict[str, Any] | None`

- [ ] **Step 1: Write failing tests in `tests/test_protocol_refresh.py` (watermark & config subset)**
  - `test_schema_migration_and_runtime_settings_parity`: verifies new `runs` columns exist after migration, defaults `protocol_reinject_tokens == 250000` and `protocol_reinject_on_compact is True`, `POST /settings` updates both, and `0` disables token trigger.
  - `test_record_run_usage_triggers_at_250k_new_tokens_and_on_compaction`: 200K `new_tokens` with 900K `total_tokens` (high cache reads) does NOT trigger; 250K `new_tokens` sets `protocol_refresh_pending = True`; compaction sets `protocol_refresh_pending = True`; ack advances both watermarks so compaction at 255K does not double-fire.
  - `test_ack_preserves_pending_if_newer_compaction_arrived_mid_send`: acking `(target_tokens=260_000, target_compactions=1)` when `session_compactions` has already moved to `2` keeps `protocol_refresh_pending = True`.
  - `test_resumed_run_sentinel_seeds_on_first_observation_and_agy_carryover`: `sentinel=True` (`last_reinject_tokens = -1`) seeds baseline on first 300K observation without triggering; `prior_run=...` copies `last_reinject_tokens`, `last_reinject_compactions`, and `protocol_refresh_pending` verbatim.
- [ ] **Step 2: Run targeted tests to confirm RED**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py -k "migration or record_run_usage or ack_preserves or resumed_run" -q`
  - Expected: FAIL.
- [ ] **Step 3: Implement migration, `_store_runs_usage.py`, config settings, and `toml.js` parity**
  - Add idempotent migration `vN` in `migrations.py` adding the 9 `runs` columns (Spec §5.3).
  - Implement `_store_runs_usage.py` with `record_run_usage`, `seed_resumed_run_watermarks`, `ack_protocol_refresh` (also appending `run_events` `kind="protocol.refreshed"`), and `format_run_usage`.
  - Wire thin delegation methods in `store_runs.py` and expose the 2 settings in `config.py`, `commands/config.py`, and `herdr/mods/team/toml.js`.
- [ ] **Step 4: Run tests + architecture parity test to verify GREEN**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py tests/test_architecture_hygiene.py::test_toml_js_default_config_matches_python_defaults tests/test_code_hygiene.py::test_production_files_under_800_lines -q`
  - Expected: All PASS.

---

### Task 3: Role/Protocol Refresh Payload Assembler & Safe Send Wrapper

**Files:**
- Create: `src/herdr_team/protocol_refresh.py`

**Interfaces:**
- Consumes: `build_context_rules_prompt_section` (`herdr_team.agents`), `_format_lead_instructions` / `_format_project_beads_protocol` (`herdr_team.commands._spawn_prompt`), `load_protocol` (`herdr_team.protocol`).
- Produces:
  - `MAX_REFRESH_BYTES = 12_000`
  - `MAX_COMBINED_WIRE_BYTES = 28_000`
  - `should_skip_refresh(mode: str, body: str) -> bool`
  - `build_protocol_refresh_text(*, profile: AgentProfile | None, run: Mapping[str, Any], is_lead: bool, reason: str, role_memory_md: str = "", context_rules_section: str = "", repo_proc_md: str = "", max_bytes: int = MAX_REFRESH_BYTES) -> str`
  - `combine_with_refresh(refresh_text: str, wire_body: str, *, max_combined_bytes: int = MAX_COMBINED_WIRE_BYTES) -> tuple[str, bool]` (returns `(final_body, included_refresh)`)
  - `apply_refresh_to_send(run: Mapping[str, Any] | None, *, mode: str, wire_body: str, prepare_fn: Callable[[str], dict[str, Any] | None], ack_fn: Callable[[str, int, int, str, int], Any], send_fn: Callable[[str], tuple[bool, Any]]) -> tuple[bool, Any, bool]`

- [ ] **Step 1: Add failing unit tests in `tests/test_protocol_refresh.py`**
  - `test_build_refresh_text_for_lead_and_worker_includes_fresh_memory_and_rules`: Lead gets `LEAD-PROTOCOL.md` + Lead Runtime Context; persistent/temp worker gets `WORKER-PROTOCOL.md`; updated role memory and context rules appear in output; wrapped in `<role-context-refresh ...>...</role-context-refresh>`.
  - `test_build_refresh_text_enforces_12kb_budget_with_priority_drop`: huge `repo_proc_md`, `context_rules`, and `role_memory_md` are dropped/truncated in strict reverse priority order (`PROC` -> `context_rules` -> `role_memory`) while preserving core profile + protocol within `<= 12_000` bytes.
  - `test_should_skip_refresh_and_defer_oversize_message`: skips `mode="steer"` and bodies starting with `/` (e.g. `"/compact"`); `combine_with_refresh` returns `(wire_body, False)` when `len(refresh) + len(wire_body) > 28_000`.
  - `test_apply_refresh_to_send_acks_only_on_send_ok`: when `send_fn` returns `(False, err)`, `ack_fn` is NOT called; when `send_fn` returns `(True, res)`, `ack_fn` IS called with `(run_id, target_tokens, target_compactions, reason, len(refresh_bytes))`.
- [ ] **Step 2: Run targeted tests to confirm RED**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py -k "build_refresh or should_skip or apply_refresh" -q`
  - Expected: FAIL.
- [ ] **Step 3: Implement `src/herdr_team/protocol_refresh.py`**
  - Clean stdlib/existing-helper assembly with UTF-8 byte-safe truncation helper and exact reverse-priority section drop logic from Spec §5.5.
- [ ] **Step 4: Verify GREEN**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py -k "build_refresh or should_skip or apply_refresh" -q && ruff check src/herdr_team/protocol_refresh.py`
  - Expected: All PASS.

---

### Task 4: Hub Background Usage Probe, HTTP Routes, Snapshot & HubClient

**Files:**
- Create: `src/herdr_team/hub/_usage_probe.py`
- Modify: `src/herdr_team/hub/context.py` (add `usage_probe` attribute + 2-line delegation only; MUST stay `<= 800` lines!)
- Modify: `src/herdr_team/hub/runtime.py` (invoke `ctx.refresh_usage_cache(snapshot)` alongside `refresh_activity_cache`; stay `<= 790` lines)
- Modify: `src/herdr_team/hub/routes/runs.py` (add `POST /runs/{run_id}/protocol-refresh/prepare` and `POST /runs/{run_id}/protocol-refresh/ack`)
- Modify: `src/herdr_team/hub/routes/snapshot.py` (attach `usage` on runs and `terminal_usage` map in `/snapshot`)
- Modify: `src/herdr_team/hub_client.py` (add `prepare_protocol_refresh` and `ack_protocol_refresh` methods)

**Interfaces:**
- Consumes: `probe_local_runs_usage`, `probe_remote_runs_usage` (Task 1); `HubStore.record_run_usage`, `HubStore.ack_protocol_refresh`, `format_run_usage` (Task 2); `build_protocol_refresh_text` (Task 3).
- Produces:
  - `UsageProbeManager` in `hub/_usage_probe.py`: `refresh(snapshot, active_runs)` (30s local throttle, 60s per-remote throttle), `usage_snapshot() -> dict[str, dict[str, Any]]`, `get_cached_repo_proc(machine: str, repo: str) -> str`, `prepare_refresh_for_run(run_id: str) -> dict[str, Any] | None`.
  - HTTP `POST /runs/{run_id}/protocol-refresh/prepare` -> `{"pending": bool, "refresh_text": str, "target_tokens": int, "target_compactions": int, "reason": str}`
  - HTTP `POST /runs/{run_id}/protocol-refresh/ack` -> `{"ok": True, "run": dict}`
  - `HubClient.prepare_protocol_refresh(run_id: str) -> dict[str, Any] | None` and `HubClient.ack_protocol_refresh(run_id: str, *, target_tokens: int, target_compactions: int, reason: str = "", refresh_bytes: int = 0) -> dict[str, Any]`
  - `/snapshot` payload includes `terminal_usage: {canonical_addr: SessionUsage}` and `run["usage"]`.

- [ ] **Step 1: Add failing ASGI route & snapshot tests in `tests/test_protocol_refresh.py`**
  - `test_hub_routes_prepare_and_ack_protocol_refresh_and_snapshot_usage`: populates run usage past 250K, verifies `/snapshot` includes `run["usage"]` and `terminal_usage`, calls `HubClient.prepare_protocol_refresh(run_id)` -> receives `<role-context-refresh ...>`, calls `HubClient.ack_protocol_refresh(...)` -> clears `protocol_refresh_pending` and writes `run_events` `kind="protocol.refreshed"`.
  - `test_usage_probe_manager_throttles_local_and_remote_and_caches_repo_proc`: confirms local 30s / remote 60s throttling and that `prepare_refresh_for_run` reads cached `repo_proc` without calling `hc exec`.
- [ ] **Step 2: Run targeted tests to confirm RED**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py -k "hub_routes or usage_probe_manager" -q`
  - Expected: FAIL.
- [ ] **Step 3: Implement `hub/_usage_probe.py` and wire `context.py`, `runtime.py`, `routes/runs.py`, `routes/snapshot.py`, `hub_client.py`**
  - Keep `context.py` strictly `<= 800` lines (instantiate `UsageProbeManager` in `__init__` and delegate cleanly; trim any redundant blank line if needed).
- [ ] **Step 4: Run tests + 800-line hygiene check to verify GREEN**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py tests/test_code_hygiene.py::test_production_files_under_800_lines -q`
  - Expected: All PASS.

---

### Task 5: Delivery Choke Points & Harness-Aware Resume Seeding

**Files:**
- Modify: `src/herdr_team/delivery.py` (hook `apply_refresh_to_send` in `_deliver_claimed_target` / `deliver_one` when target run has `protocol_refresh_pending`)
- Modify: `src/herdr_team/commands/messaging.py` (hook `apply_refresh_to_send` around direct `hc_send` in `send_message`)
- Modify: `src/herdr_team/commands/_assign_dispatch.py` (hook `apply_refresh_to_send` around direct `_attempt_hc_send` in `assign_bead`; stay `<= 800` lines!)
- Modify: `src/herdr_team/commands/spawn.py` (seed `-1` sentinel when `resume_session` is set for `claude`/`pi`/`codex`)
- Modify: `src/herdr_team/commands/move.py` (carry over prior run's `last_reinject_*` + `protocol_refresh_pending` on `agy` same-host fast-path resume; stay `<= 800` lines!)
- Test: `tests/test_protocol_refresh.py`

**Interfaces:**
- Consumes: `apply_refresh_to_send` (Task 3); `HubStore` / `HubClient` `prepare_protocol_refresh` & `ack_protocol_refresh` + `seed_resumed_run_watermarks` (Tasks 2 & 4).
- Produces: End-to-end piggybacked delivery across queued hub/drain messages, direct `team send`, direct `team assign`, and harness-aware resume seeding.

- [ ] **Step 1: Add failing end-to-end delivery & resume tests in `tests/test_protocol_refresh.py`**
  - `test_delivery_drain_batch_piggybacks_refresh_and_retries_on_busy`: queued report delivered via `drain_batch` prepends `<role-context-refresh>`; busy `hc_send` preserves `protocol_refresh_pending = True`; next tick succeeds and clears it.
  - `test_direct_team_send_and_assign_piggyback_and_skip_steer_and_slash`: direct idle `team send` and `team assign` prepend refresh; `team send --steer` and `team send "/compact"` skip refresh and leave it pending.
  - `test_spawn_resume_seeds_sentinel_and_agy_fast_resume_carries_watermarks`: verifies `claude`/`pi`/`codex` resume sets `-1` sentinel while `agy` fast-path resume carries over prior watermarks.
- [ ] **Step 2: Run targeted tests to confirm RED**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py -k "drain_batch or direct_team_send or spawn_resume" -q`
  - Expected: FAIL.
- [ ] **Step 3: Wire hooks in `delivery.py`, `messaging.py`, `_assign_dispatch.py`, `spawn.py`, `move.py`**
  - Keep `move.py` (`<= 800` lines) and `_assign_dispatch.py` (`<= 800` lines) strictly under the line ceiling by delegating logic to `protocol_refresh.py` / `_store_runs_usage.py`.
- [ ] **Step 4: Run full Python protocol-refresh, delivery, move, assign, and hygiene tests**
  - Run: `.venv/bin/pytest tests/test_protocol_refresh.py tests/test_messages_drain.py tests/test_move_agent.py tests/test_assignments.py tests/test_code_hygiene.py -q`
  - Expected: All PASS.

---

### Task 6: Budget Radar UI Upgrade (Live `context_pct` Pills & `/compact` Suggestions)

**Files:**
- Modify: `herdr/mods/team/client.js` (initialize `terminalUsage: {}` in default state)
- Modify: `herdr/mods/team/client_refresh.js` (hydrate `this.state.terminalUsage` from `snap.terminal_usage`)
- Modify: `herdr/mods/team/views/helpers/fleet_indexes.js` (track `terminalUsage` in `FleetIndexes` shallow-equality cache)
- Modify: `herdr/mods/team/views/helpers/cards.js` (pass `usage: run?.usage || state?.terminalUsage?.[canonicalAddress] || null` into `computeAgentBudget`)
- Modify: `herdr/mods/team/views/helpers/budget.js` (add `contextWarnPct: 65`, `contextHighPct: 85`, `contextLevel`, append `${Math.round(contextPct)}%` to `compactText`, drive `warn`/`high` and `"compact"` `primarySuggestion` from `contextLevel`, include `compactions` in tooltip)
- Test: `tests/test_mod_budget_radar.mjs`

**Interfaces:**
- Consumes: `/snapshot` `run.usage` and `terminal_usage` (Task 4).
- Produces: Live `contextPct` card pills (`e.g. "12t · 42m · 74%"`), `warn`/`high` badge coloring at 65%/85% context fill, `/compact` suggestion trigger, and compaction counts in tooltip.

- [ ] **Step 1: Add failing JS tests in `tests/test_mod_budget_radar.mjs`**
  - `computeAgentBudget` with `usage: { tokens: 420000, new_tokens: 180000, context_pct: 72.4, compactions: 1 }` produces `contextLevel: "warn"`, `level: "warn"`, `primarySuggestion: "compact"`, `compactText` containing `"72%"`, and tooltip mentioning `"72% ctx"` and `"1 compaction"`.
  - `context_pct: 88.2` produces `contextLevel: "high"`, `level: "high"`, `primarySuggestion: "compact"` (when `hopsLevel === "ok"`).
  - Sidebar / Overview card renders `"72%"` chip when `state.terminalUsage` or `run.usage` is populated from `/snapshot`, and re-renders cleanly when `terminalUsage` updates (FleetIndexes invalidation).
- [ ] **Step 2: Run `tests/test_mod_budget_radar.mjs` to confirm RED**
  - Run: `node --test tests/test_mod_budget_radar.mjs`
  - Expected: FAIL.
- [ ] **Step 3: Implement JS changes in `client.js`, `client_refresh.js`, `fleet_indexes.js`, `cards.js`, `budget.js`**
- [ ] **Step 4: Run ALL JS mod tests and architecture hygiene checks**
  - Run: `node --test tests/test_mod_*.mjs`
  - Expected: All PASS (0 failures).

---

## Final Verification Gate (Phase 5 of `creating-agent-team`)

- `ruff check --no-cache .` and `ruff format --no-cache --check .` -> 0 errors.
- `.venv/bin/pytest tests/test_session_usage.py tests/test_protocol_refresh.py tests/test_code_hygiene.py tests/test_architecture_hygiene.py tests/test_messages_drain.py tests/test_move_agent.py tests/test_assignments.py -q` -> all pass.
- `node --test tests/test_mod_*.mjs` -> all pass.
- Full `pytest` regression run (reporting any pre-existing unrelated `main` failure separately).
