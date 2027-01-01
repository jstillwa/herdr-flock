# Role Context & Protocol Reinjection Design

Date: 2026-12-31
Status: Ready for approval
Scope: `herdr-flock` (`src/herdr_team/` + `herdr/mods/team/` Budget Radar UI)

## 1. Intent and Why

Long-lived, semi-durable agents in Herdr Flock — Team Leads, persistent teammates, and long-running workers — currently receive their role definition, operating protocol (`LEAD-PROTOCOL.md` or `WORKER-PROTOCOL.md`), global `=== ROLE MEMORY ===`, and Hub `context_rules` **once at process launch** (`spawn.py` -> `build_harness_argv()`).

Over multi-hour sessions:
1. **Attention decay / recency drift**: After ~250K new tokens of conversation, instructions anchored at token 0 fade in model attention even when still present in the system prompt (`claude`, `pi`, standalone `codex`).
2. **Compaction loss**: On harnesses where launch instructions live in turn 1 (`agy`, task-spawned `codex`), compaction summarizes away the role and protocol text altogether. Even on `claude`/`pi`, compaction rewrites working history and benefits from re-anchoring role invariants right after the boundary.
3. **Stale mid-session role memory & rules**: Updates to global role memory (`team state memory`) or Hub `context_rules` never reach already-running persistent agents until respawn.

This design adds centralized, cross-harness session usage & compaction tracking in `team-hub` and automatically piggybacks a fresh role/protocol reminder onto the next real hub-routed message or dispatch whenever any managed run accrues a configurable interval of **new (non-cached) tokens** (default **250,000**) or undergoes **compaction**. The same usage telemetry feeds live `tokens`, `context_pct`, and `compactions` into `/snapshot`, upgrading the Team UI's Budget Radar (`budget.js`) to display live context fill on cards and drive `warn`/`high` `/compact` suggestions.

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Apply to **all managed roles** (`is_lead=true`, `is_persistent=true`, and long-running `is_temp=true` workers) across **all 4 primary harnesses** (`pi`, `claude`, `codex`, `agy`).
- Trigger a pending refresh whenever an active run:
  1. Accrues `protocol_reinject_tokens` (default `250_000`) **new / non-cached tokens** (`input + cache_write + output`, excluding `cache_read`) since launch or last reinjection, **or**
  2. Records a new compaction event (`compactions > last_reinject_compactions`).
- Re-assemble the refresh block **fresh** from current truth at delivery time: agent profile (`role_definition`, `custom_instructions`, role body), role-appropriate protocol (`LEAD-PROTOCOL.md` vs `WORKER-PROTOCOL.md`), current global `=== ROLE MEMORY ===`, matching Hub `context_rules`, and cached repo `.agent/project/PROC-Bead-Workflow.md` when present.
- Deliver with **zero phantom turns** and **zero idle wake-ups**: piggyback on the next real message/dispatch sent via `delivery.py` (hub & remote drains), `team send`, or `team assign`.
- Clear the pending watermark **only after `hc_send` succeeds**, so failed or busy sends never silently drop a refresh.
- Surface live `total_tokens`, `new_tokens`, `context_tokens`, `context_window`, `context_pct`, and `compactions` in `/snapshot`, render `context_pct` on card budget pills (`budget.compactText`), and drive `warn`/`high` `/compact` suggestions in `budget.js`.

### Non-Goals
- Do **not** proactively wake idle terminals with standalone reminder messages.
- Do **not** mutate harness system prompts mid-session (which busts KV prompt caches).
- Do **not** add harness-specific plugins/hooks on remote machines in this phase (remains pure `herdr-team` / `team-hub`).
- Do **not** cover unmanaged/ad-hoc terminals that have no Hub `run` record or `team.agent` profile.
- Do **not** guarantee reinjection for pure direct-TUI human typing when zero hub-routed messages arrive (accepted trade-off of Option 1; an optional Pi/Claude hook can be layered later if needed).

### Anti-Goals (Failure Modes to Prevent)
- **Waking idle agents**: Never send a standalone `hc send` solely to refresh instructions.
- **Per-turn injection storms from cache reads**: Excluding `cache_read` from the 250K trigger ensures high-context tool loops (~120K cache reads per tool call) never fire a refresh on every message.
- **Double-firing on hub restart or compaction+token overlap**: Watermarks persist in SQLite (`hub.db`) and both watermarks advance together on a single successful refresh so a compaction at 255K new tokens triggers **one** refresh, not two.
- **Probe storms or slow delivery ticks**: Session usage probing is cached by `(path, mtime_ns, size)`, throttled out-of-band, and never performs remote SSH I/O inside `_delivery_lock_cm`.
- **Oversized wire payloads / Windows `WinError 206`**: Refresh block is capped at `MAX_REFRESH_BYTES = 12_000` and combined `refresh + wire_body` is guarded at `28_000` bytes (under Windows' `32_767`-char `WINDOWS_ARGV_LIMIT`); if a single outgoing message is too large to combine safely, the refresh is deferred to the next smaller message without dropping or truncating the real message.

## 3. Approaches Considered

1. **Option 1 — Hub-centralized usage/compaction probing + piggyback on next hub delivery (Chosen)**
   - *How:* `team-hub` probes local native sessions directly and remote hosts via a single throttled, batched `hc exec --on <machine>` Python probe. Watermarks persist on `runs`. When a trigger fires, `protocol_refresh_pending = 1`. On the next real delivery (`delivery.py`, `team send`, `team assign`), prepend the fresh role/protocol block to the outgoing wire message and acknowledge the watermark only after `hc_send` succeeds.
   - *Trade-offs:* Uniform across all roles and all 4 harnesses, unlocks full Budget Radar UI with live `context_pct` pills and `/compact` alerts, produces zero phantom turns, and requires zero per-harness plugin installs. Misses pure direct-TUI sessions until the next hub-routed message arrives.
2. **Option 2 — Hub-centralized proactive standalone `hc send` when idle (Rejected)**
   - *Trade-offs:* Covers direct-TUI sessions immediately, but wakes idle agents into extra LLM turns with cost/latency and autonomous-action risk.
3. **Option 3 — Harness-native hooks/extensions only (Rejected)**
   - *Trade-offs:* Requires per-harness distribution across hosts, does not cover Codex, and does not feed Budget Radar UI telemetry in `/snapshot`.

## 4. Architecture & Data Flow

```
Native session files (local disk on hub; batched Python hc exec on remote hosts)
  pi JSONL | claude JSONL | codex JSONL | agy transcript.jsonl
        │
        ▼ (cached by path + mtime_ns + size, throttled out-of-band)
session_usage.py  ──►  { new_tokens, total_tokens, context_tokens,
                         context_window, context_pct, compactions,
                         repo_proc_md (cached per machine+repo) }
        │
        ▼ (hub background runtime loop)
HubStore `runs` columns + `/snapshot` (`run.usage` & `terminal_usage` for budget.js)
        │
        │ if (new_tokens - last_reinject_tokens >= protocol_reinject_tokens)
        │    OR (compactions > last_reinject_compactions)
        ▼
runs.protocol_refresh_pending = 1, protocol_refresh_reason = "tokens:250k" | "compaction"
        │
        ▼ (next real mode="send" non-slash message via delivery.py, team send, or team assign)
prepare_protocol_refresh(run_id)  ──►  { refresh_text, target_tokens, target_compactions }
        │
        ▼ check combined byte size <= 28_000 (defer if oversize); prepend to wire_body
hc_send(target, combined_body)
        │
        ▼ ONLY on hc_send ok
ack_protocol_refresh(run_id, target_tokens, target_compactions)
        ──► advances last_reinject_* = target_*, clears pending unless a newer trigger arrived
```

## 5. Detailed Design

### 5.1 Session Usage & Compaction Parser (`src/herdr_team/session_usage.py`)

Create a focused, stdlib-only module reusing session-location primitives from `session_readers.py` / `_summary_extract.py` (keeping `session_readers.py` under the 800-line ceiling).

Return schema (`SessionUsage` dict):
```python
{
    "harness": "pi" | "claude" | "codex" | "agy",
    "session_path": str,
    "new_tokens": int,  # cumulative non-cached tokens (input + cache_write + output) -- drives 250K trigger
    "total_tokens": int,  # cumulative billed tokens including cache_read -- telemetry/display
    "context_tokens": int,  # latest turn context fill (input + cache_read + cache_write)
    "context_window": int,  # known window size if reported/mapped, else 0
    "context_pct": float | None,  # round(100 * context_tokens / context_window, 1) if window > 0 else None
    "compactions": int,  # total compaction events observed in the session
    "file_mtime_ns": int,
    "file_size": int,
}
```

Per-harness extraction rules (verified against live session files):
- **Pi (`~/.pi/agent/sessions/**/*.jsonl`)**:
  - `type == "message"` with `isinstance(message.usage, dict)`:
    - `new_tokens += input + cacheWrite + output` (plus `reasoning` if not already included in `output`).
    - `total_tokens += totalTokens` (or `input + output + cacheRead + cacheWrite`).
    - Latest assistant turn's `input + cacheRead + cacheWrite` -> `context_tokens`.
  - `type == "compaction"`: `compactions += 1`.
- **Claude (`~/.claude/projects/*/*.jsonl`)**:
  - `type == "assistant"` with `isinstance(message.usage, dict)` (deduplicating by `message.id` so streaming rows keep only the final usage snapshot per message):
    - `new_tokens += input_tokens + cache_creation_input_tokens + output_tokens`.
    - `total_tokens += input_tokens + cache_creation_input_tokens + cache_read_input_tokens + output_tokens`.
    - Latest assistant turn's `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` -> `context_tokens`.
  - `type == "system" and subtype == "compact_boundary"`: `compactions += 1` (fallback when zero `compact_boundary` rows exist in older logs: count `isCompactSummary == True` rows).
- **Codex (`~/.codex/sessions/**/*.jsonl`)**:
  - `type == "event_msg"` and `payload.type == "token_count"`:
    - From `info.total_token_usage`: `total_tokens = total_tokens`, `new_tokens = max(0, total_tokens - cached_input_tokens)` (note: `input_tokens` in Codex includes `cached_input_tokens`, so subtracting `cached_input_tokens` yields non-cached tokens cleanly!).
    - From `info.last_token_usage`: `context_tokens = input_tokens`, `context_window = info.model_context_window` (when present).
  - Compaction: count records where `payload.type` contains `"compact"` (e.g. `context_compacted`), plus fallback drop detection when `last_token_usage.input_tokens` drops by `>= 50%` from `>= 50,000` tokens between consecutive turns.
- **Agy (`~/.gemini/antigravity-cli/brain/<conv_id>/.system_generated/logs/transcript.jsonl`)**:
  - `type == "PLANNER_RESPONSE"`:
    - `inp = int(input_tokens or 0)`, `cr = int(cache_read_tokens or 0)`, `out = int(output_tokens or 0)`.
    - `new_tokens += max(0, inp - cr) + out` (since Gemini `input_tokens` includes `cache_read_tokens`; verify against live transcript values during implementation and fall back cleanly if `cr > inp`).
    - `total_tokens += inp + out`.
    - Latest response's `inp` -> `context_tokens`.
  - Compaction: count checkpoint/compaction records (plus fallback `>= 50%` drop in `inp` from `>= 50,000` tokens).

**Caching & performance:**
- Cache locally by `session_path -> (mtime_ns, file_size, SessionUsage)` so unchanged files do zero JSON parsing.
- Support incremental tail-reading from the prior byte offset when a JSONL file grows monotonically, falling back to full scan only on truncation/rewrite.

### 5.2 Multi-Machine Probing (Engineering Call)

- **Hub host (`jls-dev-01`)**: `team-hub` probes local live runs directly on disk inside its background loop (`runtime.py`), throttled to every **30s**.
- **Remote machines (`Profidia.local`, Windows desktop)**: Hub-driven **single batched `hc exec --on <machine>` Python probe** (reusing `run_remote_json_script` from `session_conv.py`), throttled to at most once per **60s per remote machine** with a **10s timeout**.
  - *Why (our call):* `team messages drain` currently exits immediately when queues are empty and `POST /reconcile` ignores foreign activity snapshots. Making hub-driven batched `hc exec` the sole remote path avoids expanding `team messages drain` into an always-on uploader, avoids foreign-POST trust/identity edge cases, and works identically across Linux, macOS, and Windows because the probe is pure stdlib Python.
- **Remote `.agent/project/PROC-Bead-Workflow.md` caching (our call)**: The same periodic probe collects `.agent/project/PROC-Bead-Workflow.md` (with mtime/hash check) for active repos and caches it on `HubContext` keyed by `(machine, repo_path)`. `prepare_protocol_refresh()` reads only from this local cache — **zero synchronous SSH inside `_delivery_lock_cm`**.

### 5.3 Persistence & Configuration

#### Hub DB Migration (`src/herdr_team/hub/migrations.py`)
Add one idempotent schema migration adding columns to `runs`:
- `session_new_tokens INTEGER NOT NULL DEFAULT 0`
- `session_total_tokens INTEGER NOT NULL DEFAULT 0`
- `session_context_tokens INTEGER NOT NULL DEFAULT 0`
- `session_context_window INTEGER NOT NULL DEFAULT 0`
- `session_compactions INTEGER NOT NULL DEFAULT 0`
- `last_reinject_tokens INTEGER NOT NULL DEFAULT 0`
- `last_reinject_compactions INTEGER NOT NULL DEFAULT 0`
- `protocol_refresh_pending INTEGER NOT NULL DEFAULT 0`
- `protocol_refresh_reason TEXT NOT NULL DEFAULT ''`
- `last_reinject_at TEXT`

#### Runtime Settings (`src/herdr_team/config.py` & `herdr/mods/team/toml.js`)
Add two runtime settings (adjustable live via `POST /settings`, `team config set`, and `config.toml`):
- `protocol_reinject_tokens`: int, default `250000`, range `0..5_000_000` (`0` disables token-interval reinjection).
- `protocol_reinject_on_compact`: bool, default `True` (`False` disables post-compaction reinjection).

Keep `herdr/mods/team/toml.js` `defaultConfig()` in exact sync with `TeamConfig` so `test_toml_js_default_config_matches_python_defaults` stays green.

### 5.4 Trigger, Seeding & Watermark Semantics

On each usage observation `(new_tokens, compactions)` for a `running` run with an `agent` profile:
1. **Baseline seeding for resumed runs (our call — harness-aware)**:
   - Fresh runs start with `last_reinject_tokens = 0`, `last_reinject_compactions = 0`.
   - On `claude`, `pi`, and `codex` `team resume` / `team move` / `team swap` (where `spawn.py` re-injects `system_prompt` at relaunch), `create_run_intent` initializes `last_reinject_tokens = -1` (sentinel: seed `last_reinject_tokens = new_tokens` and `last_reinject_compactions = compactions` on first observation so relaunching a 300K-token session does not double-inject immediately).
   - On **`agy` same-host fast-path resume** (`--conversation <id>` without `system_prompt` re-injection), `commands/move.py` carries over the prior run's `last_reinject_tokens`, `last_reinject_compactions`, and `protocol_refresh_pending` onto the new run record so the refresh schedule continues uninterrupted.
2. **Trigger check**:
   - `compacted = protocol_reinject_on_compact and compactions > last_reinject_compactions`
   - `token_crossed = protocol_reinject_tokens > 0 and (new_tokens - last_reinject_tokens) >= protocol_reinject_tokens`
   - If `compacted or token_crossed`: set `protocol_refresh_pending = 1`, `protocol_refresh_reason = "compaction+tokens"` / `"compaction"` / `f"tokens:{new_tokens}"`.
3. **Atomic acknowledgment after delivery**:
   - Before `hc_send`, caller fetches `{refresh_text, target_tokens, target_compactions}` (snapshot of the run's current `session_new_tokens` and `session_compactions`).
   - Only after `hc_send` returns `ok`, caller invokes `ack_protocol_refresh(run_id, target_tokens, target_compactions)`:
     - Sets `last_reinject_tokens = max(last_reinject_tokens, target_tokens)`
     - Sets `last_reinject_compactions = max(last_reinject_compactions, target_compactions)`
     - Sets `last_reinject_at = utc_iso()`
     - Re-evaluates `protocol_refresh_pending` against current `(session_new_tokens, session_compactions)` — clears to `0` unless a newer compaction or +250K crossing occurred while `hc_send` was in flight.

### 5.5 Refresh Payload Assembly & Wire Size Guard (`src/herdr_team/protocol_refresh.py`)

Assemble a delimited reminder block from current state:
```text
<role-context-refresh reason="tokens:250k" role="planner-neon" project="chonkie">
Role & protocol refresh (re-anchored after 250k new tokens; continue with the message below):

[Agent profile: role_definition + custom_instructions + body]
[Lead Runtime Context / Project Scope (when applicable)]
[Shipped LEAD-PROTOCOL.md or WORKER-PROTOCOL.md]
[Global === ROLE MEMORY === (when present)]
[Hub Context Rules matching project/folder/agent (when present)]
[Cached .agent/project/PROC-Bead-Workflow.md (when present)]
</role-context-refresh>

<original outgoing message body>
```

**Size, batching & safety rules (our call):**
- Skip piggybacking for `mode == "steer"` or slash commands (body starting with `/`, such as `/compact`). Leave `protocol_refresh_pending = 1` for the next normal message.
- Cap the refresh block at **`MAX_REFRESH_BYTES = 12_000`**. If the assembled block exceeds 12,000 bytes, drop/truncate optional sections in reverse priority order:
  1. Drop `.agent/project/PROC-Bead-Workflow.md` first
  2. Drop/truncate Hub `context_rules` second
  3. Truncate `=== ROLE MEMORY ===` third
  4. Always preserve core agent profile (`role_definition` + `custom_instructions`) + `LEAD/WORKER-PROTOCOL.md` (truncated only as a last resort).
- Keep `MAX_BATCH_BYTES = 16_384` for the outgoing message/report batch so `len(refresh) + len(batch)` stays under **`28_000` bytes** (safely below Windows' `32_767`-char `WINDOWS_ARGV_LIMIT`).
- If `len(refresh) + len(outgoing_message)` still exceeds `28_000` bytes (e.g., an unusually huge single dispatch), **defer** the refresh (`protocol_refresh_pending` stays `1`) and send the real message unmodified — never fail delivery or truncate the real message.
- Record a `run_events` entry (`kind="protocol.refreshed"`, payload `{reason, new_tokens, compactions, bytes}`) on every successful ack.

### 5.6 Delivery Integration (All 3 Send Choke Points)

Expose `prepare_protocol_refresh(run_id)` and `ack_protocol_refresh(run_id, target_tokens, target_compactions)` on `HubStore`, `HubClient`, and Hub HTTP routes (`POST /runs/{run_id}/protocol-refresh/prepare` and `POST /runs/{run_id}/protocol-refresh/ack`):
1. **`delivery.py` (`deliver_one` / `drain_batch`)**: covers hub-queued worker reports, bead notices, watchdog notices, queued `team send`, queued `team assign`, and remote `team messages` drains.
2. **`commands/messaging.py` (`send_message`)**: covers immediate direct `team send` when target is idle.
3. **`commands/_assign_dispatch.py` (`assign_bead`)**: covers immediate direct `team assign` when a persistent teammate is idle.

Zero overhead when not pending: callers check `bool(run.get("protocol_refresh_pending"))` from already-loaded run metadata before calling `prepare`.

### 5.7 Budget Radar UI Upgrade (`herdr/mods/team/views/helpers/budget.js` + `/snapshot`)

- Expose `usage: { tokens, new_tokens, context_tokens, context_window, context_pct, compactions }` on runs in `/snapshot` (and `terminal_usage` keyed by canonical terminal address for live terminals).
- In `herdr/mods/team/views/helpers/cards.js`: wire `run.usage || state.terminalUsage?.[canonicalAddress]` into `computeAgentBudget()`.
- In `herdr/mods/team/views/helpers/budget.js`:
  - Add `contextWarnPct: 65` and `contextHighPct: 85` to `DEFAULT_BUDGET_THRESHOLDS` (overridable via `state.config.budget.context_warn_pct` / `context_high_pct`).
  - Compute `contextLevel` (`>= contextHighPct` -> `"high"`, `>= contextWarnPct` -> `"warn"`, else `"ok"`).
  - Include `contextLevel` in overall `level`, `reasons` (e.g., `78% context (>= 65%)`), and `suggestCompact` (`contextLevel !== "ok"`).
  - When `contextLevel !== "ok"` and `hopsLevel === "ok"`, set `primarySuggestion = "compact"` so the UI offers `/compact` directly when context is filling up.
  - Render `${Math.round(contextPct)}%` in `compactParts` (`compactText`) whenever `contextPct !== null` (e.g., `12t · 42m · 74%`) and show `compactions` in the tooltip when `> 0`.

## 6. Testing & Verification Strategy

- **Unit tests (`tests/test_session_usage.py`)**:
  - Live-shaped fixtures for all 4 harnesses (`pi`, `claude`, `codex`, `agy`): `new_tokens` vs `total_tokens` (verifying `cache_read` is excluded from `new_tokens`), Claude streaming `message.id` deduplication, compaction counting across all 4 formats, incremental tail-read cache hits, and truncation/rewrite fallback.
- **Trigger, seeding & delivery tests (`tests/test_protocol_refresh.py`)**:
  - 250K `new_tokens` crossing fires once; high `cache_read` alone does NOT fire.
  - Compaction fires once and advances both watermarks so compaction + 255K does not double-fire.
  - Resumed `claude`/`pi`/`codex` runs seed baseline on first observation; `agy` fast-path resume carries over prior watermarks.
  - Failed/busy `hc_send` leaves `protocol_refresh_pending == 1`; next successful send delivers and clears.
  - Slash commands (`/compact`) and `mode="steer"` skip piggybacking and preserve pending flag.
  - Oversize `refresh + message > 28_000` defers refresh without failing or truncating the message; section priority truncation caps refresh at `<= 12_000` bytes.
  - Applies across Lead (`LEAD-PROTOCOL.md`), persistent worker (`WORKER-PROTOCOL.md`), and temp worker (`WORKER-PROTOCOL.md`), picking up updated role memory and context rules.
- **JS mod & hygiene tests (`tests/test_mod_budget_radar.mjs`, `tests/test_architecture_hygiene.py`, `tests/test_code_hygiene.py`)**:
  - `computeAgentBudget()` surfaces `contextPct` in `compactText`, triggers `warn`/`high` and `/compact` suggestion at 65%/85%, and formats `compactions` in tooltip.
  - `test_toml_js_default_config_matches_python_defaults`, `test_production_files_under_800_lines`, and `ruff check`/`ruff format --check` all pass.

## 7. Decisions Left to the Builder

- Exact module splitting to keep every production Python file under the 800-line ceiling (`test_production_files_under_800_lines`).
- Default model context-window fallback table for harnesses/models that omit `context_window` in their JSONL (e.g., Gemini 4 -> `1_048_576`, Claude 4/5 -> `200_000` or `1_000_000` by model ID).
- Optional Config UI fields for `protocol_reinject_tokens` and `protocol_reinject_on_compact` (`config.toml`, `POST /settings`, and `team config set` are required).
