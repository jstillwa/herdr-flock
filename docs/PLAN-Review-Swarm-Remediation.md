# Herdr Flock Review-Swarm Remediation Plan

- **Status:** Proposed (Plan-only -- no repository code modified)
- **Reviewed Baseline:** `b3cfb0aefec577643306be96bcc812c8b4414342` (original `review-swarm` run `herdr-rswarm-20261220-193718`, `report_gate_sha256`: `75700d58a3016a9f41d7baae1270c262f9079c526d852546cb68d5923c985035`)
- **Current Clean Trunk (`main`):** `2893ee1ceea2ffdff1411ecd8bb478b5d7bba3dd` (PR #13: `feat(voice-agent): add on-device sherpa-onnx wake-word listening`)
- **Schema Baseline:** `LATEST_SCHEMA_VERSION = 36` (`src/herdr_team/hub/migrations.py:455`, `_migration_36_snapshot_query_indexes`)
- **Methodology:** Google SRE-style blameless Root Cause Analysis (5-Whys), invariant extraction, minimal stable choke-point fixes, non-overlapping PR wave sequencing, and durable regression/hygiene guardrails.

> [!NOTE]
> **How to read this plan:** Rather than patching 260 isolated lines, every confirmed finding maps to one of **70 testable system invariants** (`INV-HUB-01..21`, `INV-CLI-01..17`, `INV-UI-01..14`, `INV-OPS-01..18`) underpinned by **12 shared architectural primitives**. Complete traceability for all **165** previously-unverified sweep candidates (`C-xxx`) and all **125** originally-verified findings (`F-001`..`F-125`) appears in Appendices A and B.

---

## 1. Executive Summary & Exact Reconciliation Ledger

### 1.1 Trunk Reconciliation (`b3cfb0a` vs. Current Clean `main` `2893ee1`)

PR #13 (`2893ee1`, 14 files under `plugins/voice-agent/` and `tests/test_*voice_agent*`) squash-merged the previously uncommitted wake-word work onto `main` after the `b3cfb0a` review snapshot. Every non-voice target file in the repository (`src/herdr_team/`, `herdr/`, `scripts/`, `agents/`, `README.md`, and non-voice `tests/`) is byte-identical between `b3cfb0a` and `2893ee1`.

All **9 voice-agent findings** remain **OPEN (unfixed)** on `2893ee1` (plus owner question `C-139`, `uncertain`, in `plugins/voice-agent/mods/voice-agent-agents/main.js:28`):

| Finding | File | `b3cfb0a` Lines | `main` (`2893ee1`) Lines | Status & Blast-Radius Change |
| :--- | :--- | :--- | :--- | :--- |
| `F-023` (MINOR) | `plugins/voice-agent/bin/say.py` | `153-169` | `152-169` | **Unfixed -- blast radius worsened.** Deadlocked `say.py` leaves `state/now.json` with `done: false` and a live PID, so PR #13's `wake.py:100,352` (`is_tts_playing()`) now **permanently pauses wake-word listening** until `kill -9`. |
| `F-024` (MINOR) | `plugins/voice-agent/mods/voice-agent/main.js` | `290-296` | `299-305` | **Unfixed** (line shift from wake imports). `readAll()` bypasses global mute. |
| `F-094` (NOTE) | `plugins/voice-agent/bin/bifrost_common.py` | `113-123` | `137-147` | **Unfixed** (line shift from extracted helpers). 6-level nesting remains (+ sibling `auth.json` block). |
| `F-095` (NOTE) | `plugins/voice-agent/mods/voice-agent/main.js` | `657-672` | `677-692` | **Unfixed** (line shift from wake UI; `banner.js` added by PR #13 provides a clean extraction target). |
| `C-113` (MAJOR) | `plugins/voice-agent/bin/bifrost_common.py` | `93-95, 138-174` | `117-119, 158-197` | **Unfixed** (+24 line shift). Workspace `.env` URL still redirects global Bifrost Bearer token. |
| `C-135` (MAJOR) | `plugins/voice-agent/mods/voice-agent/main.js` | `518-532, 563-566` | `513-527, 556-588` | **Unfixed.** `talk()`/`cancelTalk()` startup race still leaves ffmpeg recording invisibly. |
| `C-136` (MINOR) | `plugins/voice-agent/mods/voice-agent/platform.js` | `135-136` | `135-136` | **Unfixed** (file untouched). Up to 16 KiB raw scrollback passed in `read_last.py` argv. |
| `C-137` (MINOR) | `plugins/voice-agent/bin/bifrost_common.py` | `210-212` | `234-236` | **Unfixed** (+24 line shift). `_post_json` embeds raw HTTP error body into `RuntimeError`/`talk.log`. |
| `C-141` (MAJOR) | `plugins/voice-agent/install.ps1` | `17-27` (`24`) | `19-28` | **Unfixed** (only `-Wake` flag added). Unchecked `Remove-Item -Recurse -Force $DataDir`. |

---

### 1.2 Exact Candidate & Finding Reconciliation Ledger

#### A. End-to-End Pool Accounting (`pooled.json` + `swarm-gate.json` + 4 Independent Sweep Logs)

| Bucket | Count | CRITICAL | MAJOR | MINOR | NOTE | Notes |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **Original Wave 2 Pooled Candidates** (`pooled.json`) | **294** | -- | -- | -- | -- | `C-001` .. `C-294` across 21 Wave 3 batches |
| -- Verified in original Wave 3 (`F-001`..`F-125`, 14 batches) | **125** | 1 | 9 | 67 | 48 | `swarm-gate.json:findings` |
| -- Rejected / uncertain in original Wave 3 | **4** | -- | -- | -- | -- | 3 `refuted` (`C-021`, `C-067`, `C-074`) + 1 `uncertain` (`C-139`, owner question) |
| -- Unverified from 7 failed Wave 3 batches (`candidates.unverified`) | **165** | -- | -- | -- | -- | 100% independently verified in sweep (zero skips) |
| **Check: `125 + 4 + 165`** | **294** | -- | -- | -- | -- | **Exact parity (0 unaccounted, 0 overlapping)** |

#### B. 165-Candidate Independent Sweep Verdicts (`fin-u1-openai`, `fin-u2-openai-1`, `fin-u3-openai-2`, `fin-u4-openai-1`, `fin-u5-openai-1`, `fin-u5-openai-2`, `fin-u6-openai-1`)

| Sweep Log | Batches | Checked | Confirmed | CRIT | MAJ | MIN | NOTE | `duplicate_of` | Refuted | Uncertain |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `sweep-hub.json` | `fin-u1-openai` (20), `fin-u2-openai-1` (25) | 45 | 41 | 0 | 26 | 15 | 0 | 4 *(2->F, 2->C)* | 0 | 0 |
| `sweep-cli-llm.json` | `fin-u3-openai-2` (20), `fin-u4-openai-1` (25) | 45 | 40 | 0 | 17 | 22 | 1 | 5 *(4->F, 1->C)* | 0 | 0 |
| `sweep-ops-mods.json` | `fin-u5-openai-1` (25), `fin-u5-openai-2` (25) | 50 | 32 | 0 | 22 | 10 | 0 | 18 *(5->F, 13->C)* | 0 | 0 |
| `sweep-ui.json` | `fin-u6-openai-1` (25) | 25 | 22 | 0 | 10 | 12 | 0 | 3 *(1->F, 2->C)* | 0 | 0 |
| **Sweep Total** | **7 previously failed batches** | **165** | **135** | **0** | **75** | **59** | **1** | **30 *(12->F, 18->C)*** | **0** | **0** |

> **Adversarial spot-audit (`plan-verifier` Phase A on `main` `2893ee1`):** 38 candidates independently re-verified against live source (all 3 proposed CRITICALs, 20 highest-impact MAJORs, 15 borderline MINOR/NOTE/test items, plus all 30 duplicate mappings & cross-slice overlaps) -- **0 false positives found**; all 135 confirmed + 30 duplicate verdicts and severity calibrations stand.

> **Proposed-CRITICAL scrutiny (3 candidates):**
> - `C-219` (`hub/wave.py:44`): `duplicate_of` **`F-001`** (`CRITICAL`, `INV-CLI-01`).
> - `C-144` (`herdr/mods/remote-files/transfer.js:455-468`): `confirmed`, calibrated **`CRITICAL -> MAJOR`** (`INV-UI-14`; requires staged save `>~8 KiB`/empty/new + concurrent edit + stat failure or empty digest).
> - `C-220` (`scripts/deploy_hub_swap.sh:114`): `duplicate_of` **`C-155`** (note: `C-155` was already proposed `MAJOR` in `pooled.json`; only `C-144` confirmed and `C-220` duplicate were calibrated **`CRITICAL -> MAJOR`**, `INV-OPS-09`).

> **Severity calibrations across the sweep (verified vs. `pooled.json`):**
> - `sweep-hub`: 7 confirmed `MAJOR -> MINOR` (`C-007`, `C-014`, `C-040`, `C-044`, `C-050`, `C-052`, `C-053`) and 1 confirmed `MINOR -> MAJOR` (`C-011`, canonical for `C-051`).
> - `sweep-cli-llm`: 13 confirmed + 2 `duplicate_of` `MAJOR -> MINOR`, and 1 confirmed `MINOR -> NOTE` (`C-257`).
> - `sweep-ops-mods`: 1 confirmed (`C-144`) + 1 `duplicate_of` (`C-220`) `CRITICAL -> MAJOR`, and 10 confirmed + 7 `duplicate_of` `MAJOR -> MINOR`.
> - `sweep-ui`: 4 confirmed (`C-192`, `C-195`, `C-199`, `C-235`) + 1 `duplicate_of` (`C-228`) `MAJOR -> MINOR`.

#### C. Combined Unique Actionable Findings (`125 F-xxx + 135 Confirmed C-xxx = 260`)

| Domain Slice | Owner | Invariants | `F-xxx` | Confirmed `C-xxx` | Total | CRIT | MAJ | MIN | NOTE |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Hub** (`src/herdr_team/hub/**`, `ci_loop.py`, `schedules.py`) | `rca-hub` | `INV-HUB-01..21` (21) | 30 | 41 | **71** | 0 | 27 | 27 | 17 |
| **CLI / Core / Non-Voice Python Tests** (`src/herdr_team/**` excl. `hub/`) | `rca-cli` | `INV-CLI-01..17` (17) | 53 | 29 | **82** | 1 | 21 | 46 | 14 |
| **Desktop UI & Mods** (`herdr/**`, non-voice JS tests) | `rca-ui-mods` | `INV-UI-01..14` (14) | 32 | 29 *(22 u6 + 7 u5)* | **61** | 0 | 15 | 30 | 16 |
| **Ops / Deploy / Plugins / Agents / Python Test Fixtures** | `rca-ops-llm` | `INV-OPS-01..18` (18) | 10 | 36 *(25 u5 + 11 u4)* | **46** | 0 | 21 | 23 | 2 |
| **Global Total** | **4 disjoint slices** | **70 invariants** | **125** | **135** | **260** | **1** | **84** | **126** | **49** |

**Exact Duplicate Cross-Walk (30 total -- 12 pointing to `F-xxx`, 18 pointing to canonical confirmed `C-xxx`):**
- *To `F-xxx` (12):* `C-001 -> F-005`, `C-219 -> F-001` (`sweep-hub`); `C-247 -> F-049`, `C-249 -> F-008`, `C-252 -> F-031`, `C-237 -> F-031` (`sweep-cli-llm`); `C-150 -> F-025`, `C-151 -> F-027`, `C-177 -> F-026`, `C-182 -> F-077`, `C-268 -> F-077` (`sweep-ops-mods`); `C-228 -> F-037` (`sweep-ui`, normalized to `INV-CLI-01`).
- *To canonical `C-xxx` (18):* `C-251 -> C-012`, `C-051 -> C-011` (`sweep-hub`); `C-253 -> C-238` (`sweep-cli-llm`); `C-220 -> C-155`, `C-222/C-242 -> C-152`, `C-223/C-241 -> C-156`, `C-224/C-245 -> C-164`, `C-225 -> C-168`, `C-226/C-246 -> C-167`, `C-240 -> C-144`, `C-243 -> C-154`, `C-244 -> C-153` (`sweep-ops-mods`); `C-231 -> C-186`, `C-232 -> C-185` (`sweep-ui`).

*(Note on `sweep-ops-mods` duplicate distribution: 15 are in `ops-deploy-packaging`, 1 is in `ui-mods` (`C-240 -> C-144`), and 2 are Python test dupes (`C-182`, `C-268 -> F-077` in `INV-CLI-12`).)*

---

### 1.3 Cross-Slice Shared Root Causes Explicitly Reconciled

| Shared Root Cause | Findings Across Slices | Single Authoritative Fix Point |
| :--- | :--- | :--- |
| **FIFO drain & snapshot completeness** | `C-042` (`INV-HUB-16`), `C-230` & `C-250` (`INV-CLI-17`), `C-186` & `C-234` (`INV-UI-11`) | `src/herdr_team/hub/store_messages.py:77,454-469` (reject earlier `queued` rows in `claim_message(require_fifo=True)`; add `order="asc"` + `to_addr` filter on `GET /messages`) + `src/herdr_team/hub/store_core.py:286,292` (union all `queued`/`delivering` messages and `held` webhook events into `snapshot_state`). CLI and Desktop callers then consume exact server-ordered/complete sets. |
| **Unquoted-key `SECRET_KV_RE` regex gap** | `C-200` + `F-002` (`INV-UI-01`) **AND** identical Python defect in `src/herdr_team/core/diag_log.py:35` (`_SECRET_KV_RE`) | Fix **both** `herdr/mods/team/diag_log.js:14` (`SECRET_KV_RE`) and `src/herdr_team/core/diag_log.py:35` (`_SECRET_KV_RE`) with matching quote-aware key/escaped-value regexes, plus `sanitizeDiagUrl(..., { redactPath })` and `safeDiagTarget` in `client_transport.js`. |
| **Role memory `upsert_agent_state` lacks CAS** | `C-120` (`INV-CLI-15`) -> `src/herdr_team/hub/store_state.py:324-354` | Add optional `expected_memory_md: str \| None = None` CAS in `hub/store_state.py`; `_memory_upkeep_apply.py:272` passes `original_md`. |
| **Mutable in-place `memory_upkeep` payload & `doc-1..N` IDs** | `C-122` (`INV-CLI-15`) -> `src/herdr_team/hub/store_copilot.py:65-69,240-270,571-600` (note `C-043`/`C-045` also touch `store_copilot.py:521-538`) | Content-addressed doc IDs (`sha256(repo, rel_path, original_md)[:12]`) in `_memory_upkeep.py` + generation CAS / supersede-not-overwrite in `hub/store_copilot.py`. Sequence `C-043`/`C-045` (Wave 0) before `C-122` (Wave 1) on `store_copilot.py`. |
| **Missing shared untrusted-payload fence** | `F-063`, `C-007` (`INV-HUB-02`) + `C-114`, `C-115`, `C-116` (`INV-CLI-14`) | Promote `sanitize_untrusted_text` and `fence_untrusted_block` from `shepherd_copilot.py:47-74` into `src/herdr_team/core/untrusted.py` once in Wave 0; reuse across Shepherd, spawn prompts, retro, webhooks, and CI excerpts. |
| **Missing canonical `validate_bead_id()`** | `F-001`, `F-005` (`INV-CLI-01`) + `C-007` (`INV-HUB-02`) | Add `src/herdr_team/core/identifiers.py:validate_bead_id()` (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`) once in Wave 0; enforce at webhook admission, CI extraction, and `_dispatch_cmds.py`. |
| **Retargeting & destination-fenced claim** | `C-043`, `C-233` (`INV-HUB-16`) + `C-185` (`INV-UI-10`) + `team move` | Hub `claim_message` enforces `expected_to_addrs` and returns `409 target_retargeted`; Desktop `queue.js` re-checks `claimed.to_addr` post-claim; `retarget_delivery` accepts `to_run_id` passed by `team move`. |
| **Runbook launch boundary & normalization** | `C-227` (`INV-UI-04`) + `F-003`, `F-037` (`INV-CLI-01`/`02`) | `runbook_launch.js` routes via `hubDurableRequest` (normalizing `machine`); `_runbook_ops.py` validates machine + execution dependencies *before* creating beads; `hub/routes/runbooks.py` passes `ctx.team_cli_runner`-backed launcher. |
| **Three divergent hub-swap/rollback engines + 2 probes** | `C-152`..`C-166` (`INV-OPS-08..10`) + `F-077` (`INV-CLI-12`, dupes `C-182`/`C-268`) | Collapse `scripts/deploy_hub_swap.sh`, `_upgrade_server.py`, and `REMOTE_SWAP_SCRIPT` onto **one** pure-stdlib transactional engine and **one** systemd probe parser; tighten `tests/test_upgrade_command.py:941-942` to assert `rolled_back is True` against the real script. |
| **Unify `create_handoff` outcome vs. `requested_outcome`** | `F-006` (`INV-CLI-07`) -> `hub/core_repo.py:501-505` & `hub/routes/runs.py:66` | Separate effective `outcome` (passed as `contract["outcome"]`) from audit `requested_outcome` so post-merge reopening never re-promotes a reopened bead to `"done"`. |
| **Dual writers on local Studio mirror directories** | `C-235`, `F-084` (`INV-UI-06`) -> `src/herdr_team/commands/_sync.py` | Either call `team {agents,teams,runbooks} sync --json` after save (single owner) or atomically update `.herdr-team-sync-manifest.json` + delete local file on `delete*`. |
| **Deadlock-safe repo helper & interrupt bool contract** | `C-035` (`INV-HUB-14`) <-> `F-108` (`INV-HUB-10`); `C-047` (`INV-HUB-15`) <-> `F-113` (`INV-HUB-12`) | Introduce `RunsRepo.list_runs_by_terminal_suffix_conn(conn, ...)` (or two-phase read outside `db.tx()`) and `_dispatch_hc_interrupt(tick, addr) -> bool` in Wave 0; Wave 2/3 reuse them. |
| **Re-check `SHELL_AGENTS` & `core.stage_labels`** | `F-053`, `F-111` (`INV-HUB-08`) + `F-032` (`INV-CLI-07`) + `F-086` (`INV-UI-06`) | Canonical `SHELL_AGENTS` (10) in `terminals.py`, `NEEDS_HUMAN_LABELS`/`FAILED_LABELS`/`REVIEW_LABELS` in `core/stage_labels.py`, mirrored in `herdr/mods/team/constants.js`. |
| **No-worktree / `--into` / `ci_info_json` / unique indexes** | `F-037` (`INV-CLI-01`), `C-248` (`INV-CLI-04`), `F-043` (`INV-CLI-08`), `F-061` (`INV-HUB-04`), `C-036` (`INV-HUB-15`) | Single additive idempotent **migration v37** in `src/herdr_team/hub/migrations.py` (never scatter conflicting schema bumps across concurrent PRs). |

---

### 1.4 Residual Coverage Note (12 Failed Wave 2 Discovery Lanes)

Per `swarm-gate.json` (`coverage_claim: "partial"`), the original `review-swarm` Wave 2 run planned **29** discovery lanes; **17** completed and **12** failed/timed out (11 `missing_output`, 1 schema failure):
- Broad/design lanes missed: `u1-broad-a`, `u2-broad-a`, `u3-broad-a`, `u4-broad-a`, `u4-design`, `u5-broad-a`, `u5-design`, `u6-broad-a` (note: paired `u1..u6-broad-b` and `u1..u3,u6-design` *did* complete).
- Specialist lanes missed: **`spec-migrations`**, **`spec-privacy`**, **`spec-prompt-eng`**, and **`hunt-reliability`** (schema validation error: missing `cwe` on finding 0).
- Also excluded per policy: `uv.lock` (`lockfile`), static assets under `docs/images/`.

> [!IMPORTANT]
> **Recommended targeted follow-up:** After **Wave 0 (`P0`)** and **Wave 1 (`P1`)** land (especially migration v37, `core/untrusted.py`, `core/diag_log.{py,js}`, and `shepherd_copilot.py` egress redaction), run a focused 4-lane follow-up review targeting **`spec-migrations`**, **`spec-privacy`**, **`spec-prompt-eng`**, and **`hunt-reliability`** against the hardened code -- plus resolve owner question `C-139` (`plugins/voice-agent/mods/voice-agent-agents/main.js:28`).

---

## 2. Cross-Cutting Architectural Primitives (Shared Choke-Points)

Instead of 260 ad-hoc fixes, **12 compact, minimal shared primitives** eliminate entire classes of defects across the codebase without speculative frameworks or rewrites:

```mermaid
flowchart LR
  P1["core/identifiers.py\nvalidate_bead_id"] --> HUB["hub/ (routes, wave, ci_loop)"]
  P1 --> CLI["commands/ + chains.py + _dispatch_cmds.py"]
  P2["core/untrusted.py\nsanitize + fence"] --> HUB
  P2 --> CLI
  P3["core/diag_log.py & diag_log.js\nquote-aware SECRET_KV_RE + redactPath"] --> UI["herdr/mods/team/"]
  P3 --> CLI
  P4["_dispatch_cmds.py\ntyped argv + -- boundary"] --> CLI
  P4 --> HUB
  P5["_worktree_probe.py\nGIT_STATUS_PORCELAIN_ALL + qualify_ref"] --> CLI
  P6["_repo_knowledge_git.py\nresolve_contained_project_doc"] --> CLI
  P7["store_core.py / store_messages.py\nsnapshot union + FIFO + dest fence"] --> HUB
  P7 --> UI
  P7 --> CLI
  P8["_upgrade_server_scripts.py\n1 swap engine + 1 systemd probe + deploy.lock"] --> OPS["scripts/ + _upgrade_*"]
  P9["core/stage_labels.py & constants.js\nsingle vocabularies"] --> HUB
  P9 --> CLI
  P9 --> UI
  P10["tests/_herdr_loader.mjs\nfail-fast flushSpawns + totalSpawns"] --> UI
  P11["core/time.py & _bd_ops.py\nsingle time/BD adapters"] --> HUB
  P11 --> CLI
  P12["bifrost_common.py\nresolve_bifrost_credentials()"] --> OPS
```

| # | Primitive / File | Minimal Contract | Defect Classes Eliminated | Invariants Served |
| :--- | :--- | :--- | :--- | :--- |
| **1** | `src/herdr_team/core/identifiers.py` (`validate_bead_id`) | Strict `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` check rejecting leading `-`, whitespace, `..`, and control chars. | CLI option injection (CWE-88), prompt header overflow, invalid webhook `bead_id`. | `INV-CLI-01`, `INV-HUB-02` |
| **2** | `src/herdr_team/core/untrusted.py` (`sanitize_untrusted_text`, `fence_untrusted_block`) | Promoted from `shepherd_copilot.py:47-74`. Escapes triple-backtick/`</untrusted_data>` breakouts and clamps final output size. | Indirect prompt injection (CWE-1427) across webhooks, CI excerpts, retros, and spawn prompts. | `INV-HUB-02`, `INV-CLI-14` |
| **3** | `herdr/mods/team/diag_log.js` + `src/herdr_team/core/diag_log.py` | Quote-aware `SECRET_KV_RE` (handles JSON `"key":"val"` and escaped quotes) + `sanitizeDiagUrl(raw, { redactPath })` + single `safeDiagTarget` in `client_transport.js`. | Secret URL path logging & JSON credential leakage (CWE-532) across JS + Python logs. | `INV-UI-01`, `INV-UI-02` |
| **4** | `src/herdr_team/_dispatch_cmds.py` (`build_temp_spawn_cmd`, `build_team_launch_cmd`) + `herdr/mods/team/` `buildTeamSendArgs` | Flags emitted before `--`, validated positionals after `--`; parser round-trip contract tests against `cli.build_parser()`. | `--bead` mismatch (`F-001`), `.insert(2/3)` injection (`F-005`), dropped `--no-worktree` (`F-037`), `--help` fake send (`C-191`), missing `--mode steer` (`C-192`). | `INV-CLI-01`, `INV-CLI-02`, `INV-UI-04` |
| **5** | `src/herdr_team/_worktree_probe.py` (`GIT_STATUS_PORCELAIN_ALL`, `qualify_local_branch_ref`) + `herdr.py:run_target_shell_command` | Config-immune `--untracked-files=all --ignore-submodules=none`, fail-closed non-zero exit, canonical `refs/heads/<name>`, raw vs JSON runner separation, propagated `timeout_sec`. | Untracked-file destruction (`F-004`), tag collisions (`F-040`/`F-103`), `branch -f` clobbers (`F-064`), JSON-runner merge-queue crash (`F-010`), 30s verify cap (`F-008`). | `INV-CLI-03`, `INV-CLI-04` |
| **6** | `src/herdr_team/_repo_knowledge_git.py` (`resolve_contained_project_doc`) | Rejects symlink at every ancestor from `repo_dir` to target (`relative_to(real_repo / ".agent" / "project")`) + `O_NOFOLLOW` + `repo_contexts` allowlist. | Symlink read/write escapes and arbitrary-repo LLM auto-commits. | `INV-CLI-13` |
| **7** | `hub/store_core.py` + `hub/store_messages.py` + `hub/db.py` (`_tx_tid` guard) | Union active/pending rows in `snapshot_state`; transactional FIFO (checks `queued` + `delivering`), `expected_to_addrs` fence, live claim clock, cleared `claim_token` on cancel, `*_conn` helpers, `_tx_tid` re-entry assertion. | HubStore self-deadlock, stale ETag/FIFO starvation, hidden held webhooks, message resurrection, cross-target misdelivery. | `INV-HUB-14`, `INV-HUB-15`, `INV-HUB-16`, `INV-HUB-17`, `INV-CLI-17`, `INV-UI-10`, `INV-UI-11` |
| **8** | `src/herdr_team/_upgrade_server_scripts.py` (1 swap engine + 1 systemd probe + host-wide `deploy.lock`) | Pure-stdlib engine used by remote `REMOTE_SWAP_SCRIPT`, local `_upgrade_server.py`, and thin `deploy.sh` shim; acquires `~/.local/state/herdr-team/deploy.lock` before unique staging; parses `Environment`/`EnvironmentFile` + `${VAR}` + `--db` + `--token-file`; stop-before-backup; copy-verify-before-WAL-unlink; wheel-venv backup; honest `rollback_ok`. | Eliminates 15 deploy/upgrade/rollback `MAJOR`s by collapsing 3 drifted engines and 2 probes into 1. | `INV-OPS-08`, `INV-OPS-09`, `INV-OPS-10`, `INV-OPS-01` |
| **9** | `src/herdr_team/core/stage_labels.py` + `terminals.py:SHELL_AGENTS` + `herdr/mods/team/constants.js` + `views/helpers/git_refs.js` | Single authoritative registries for stage labels, lead roles, bare shells, slug regexes, and `resolveRunExecTarget`; acyclic JS DAG. | Multi-module vocabulary drift, incomplete label stripping, ESM cycles, empty-machine drift. | `INV-HUB-08`, `INV-CLI-07`, `INV-UI-06` |
| **10** | `hub/_bd_ops.py` + `core/time.py` + `hub/http.py` | No `except TypeError:` probing; single UTC ISO helper; `resolve_request_snapshot`, `save_file_then_upsert`, strict `parse_constant` + `math.isfinite` JSON boundary. | Swallowed BD `TypeError`s, nonfinite float 500 DoS, duplicated route/time/cache boilerplate. | `INV-HUB-09`, `INV-HUB-13`, `INV-HUB-17`, `INV-CLI-10` |
| **11** | `tests/_herdr_loader.mjs` + `tests/_git_fixtures.py` + `tests/_hc_fixtures.py` | Fail-fast `flushSpawns({ allowRejections })`, `env.totalSpawns`, `sanitized_git_env()`, `--`-aware `RealisticHcRunner`, AST submodule-import resolution. | Silent async throws across 867 JS test calls, git-hook repo mutation, vacuous assertions. | `INV-UI-08`, `INV-CLI-12`, `INV-OPS-18` |
| **12** | `plugins/voice-agent/bin/bifrost_common.py` (`resolve_bifrost_credentials`) + `say.py` (`_play_queued_tts`) | Atomic source-bound `(url, key)` tuple (no workspace `.env` overriding global key); redacted HTTP error body; unified `try/except/finally` + timed `stopping`-aware TTS queue coordinator. | Credential exfiltration, error-body secret leak, permanent TTS + wake-word deadlock. | `INV-OPS-14`, `INV-OPS-04`, `INV-OPS-15`, `INV-OPS-16` |

---

## 3. Phased Execution Roadmap (Waves 0-3: P0 -> P1 -> P2 -> P3)

> **File-ownership rule:** Each PR slice below owns a **disjoint file set** within its wave so slices can run in parallel without merge conflicts. Where two waves share a file (e.g., `store_messages.py`, `store_copilot.py`, `migrations.py`), the dependency DAG sequences them explicitly. **Single additive migration v37** lands in Wave 0 (`PR-W0-HUB-DB`) -- containing `uq_runs_active_bead`, `uq_merge_queue_active_branch`, `uq_merge_queue_active_bead`, `automations.no_worktree`, `webhook_events.ci_info_json`, and (if persisted) `merge_queue.require_checked_out_base` -- so no later PR conflicts on `migrations.py`.

### Wave Dependency DAG

```mermaid
flowchart TD
  subgraph W0["Wave 0 -- P0 (71 findings, 16 invariants: 1 CRIT, 48 MAJ, 21 MIN, 1 NOTE)"]
    W0CORE["W0-CORE: identifiers, untrusted,\ndiag_log.py, migration v37"]
    W0HUB1["W0-HUB-1: lock/event-loop\n(store_bead_watch, routes/runbooks, copilot)"]
    W0HUB2["W0-HUB-2: runs/leases/breaker\n(store_runs_watchdog, store_leases, _reconciler_leases)"]
    W0HUB3["W0-HUB-3: messages/FIFO/snapshot\n(store_messages*, store_core, store_copilot:521)"]
    W0CLI1["W0-CLI-1: dispatch + raw/json runners\n(_dispatch_cmds, chains, wave, merge_queue, handoffs)"]
    W0CLI2["W0-CLI-2: git safety\n(_worktree_probe/removal/merge)"]
    W0CLI3["W0-CLI-3: LLM egress + upkeep confinement\n(_memory_upkeep*, _repo_knowledge_git, shepherd_copilot)"]
    W0CLI4["W0-CLI-4: transcript provenance\n(_summary_extract, _jsonl_probes, summaries)"]
    W0UI1["W0-UI-1: secret diag + exact IDs\n(diag_log.js, client_transport, temps, queue, cockpit)"]
    W0UI2["W0-UI-2: remote-files fail-closed\n(herdr/mods/remote-files/*)"]
    W0OPS1["W0-OPS-1: unified hub-swap + probe + lock\n(_upgrade_server*, scripts/deploy*)"]
    W0OPS2["W0-OPS-2: voice credential binding\n(plugins/voice-agent/bin/bifrost_common.py)"]
  end

  subgraph W1["Wave 1 -- P1 (93 findings, 26 invariants: 36 MAJ, 54 MIN, 3 NOTE)"]
    W1UITEST["W1-UI-TEST (FIRST!): flushSpawns fail-fast,\ntransfer & 12-view perf gates"]
    W1HUB1["W1-HUB-1: obs, webhook/CI, snapshot/ETag, chains"]
    W1HUB2["W1-HUB-2: run_events, merge_queue uq, adoption"]
    W1CLI1["W1-CLI-1: runbooks, identity, 3-valued probes,\ncomplete/handoff, FIFO callers"]
    W1CLI2["W1-CLI-2: CAS & approval IDs\n(_memory_upkeep*, repo_knowledge, _copilot_triage,\nstore_state, store_copilot)"]
    W1UI1["W1-UI-1: refresh/SSE, durable contracts,\ncomposer/drawer, port-forward/shells"]
    W1OPS1["W1-OPS-1: deploy_desktop.ps1, upgrade pins,\nargv secrets, voice mic/TTS/uninstall"]
  end

  subgraph W2["Wave 2 -- P2 (58 findings, 20 invariants: 40 MIN, 18 NOTE)"]
    W2ALL["W2-HUB / W2-CLI / W2-UI / W2-OPS\n(observability, DAG/registries, fixtures, dry-run, parser, v14 test)"]
  end

  subgraph W3["Wave 3 -- P3 (38 findings, 8 invariants: 11 MIN, 27 NOTE)"]
    W3ALL["W3-HUB / W3-CLI / W3-UI / W3-OPS\n(dedup, dead code, docs, JS variant/ternary hygiene)"]
  end

  W0CORE --> W0HUB2
  W0CORE --> W0CLI1
  W0CORE --> W0CLI3
  W0CORE --> W0UI1
  W0CORE --> W1HUB1
  W0HUB3 --> W1CLI1
  W0HUB3 --> W1CLI2
  W0HUB3 --> W1UI1
  W0OPS1 --> W1OPS1
  W1UITEST --> W1UI1
  W0CLI1 --> W1CLI1
  W1HUB2 --> W1CLI1
  W0CLI3 --> W1CLI2
  W0HUB1 & W0HUB2 & W0CLI2 & W0CLI4 & W0UI2 & W0OPS2 --> W1HUB1
  W1HUB1 & W1HUB2 & W1CLI1 & W1CLI2 & W1UI1 & W1OPS1 --> W2ALL
  W2ALL --> W3ALL
```

### Wave Summary Table

| Wave | Priority | Invariants | Findings | Severity Breakdown | Focus |
| :--- | :--- | ---: | ---: | :--- | :--- |
| **Wave 0** | **P0** | **16** | **71** *(14 F + 57 C)* | 1 CRIT, 48 MAJ, 21 MIN, 1 NOTE | Breakage (`F-001`), deadlocks (`C-035`), RCE/injection/exfil (`F-005`, `F-002`, `C-113`, `C-114`, `C-117`-`119`, `C-131`), data loss (`F-004`, `C-144`-`149`, `C-152`-`166`, `C-184`-`185`, `C-187`), split-brain (`C-036`-`047`, `C-233`), remote merge queue (`F-010`, `F-008`). |
| **Wave 1** | **P1** | **26** | **93** *(37 F + 56 C)* | 0 CRIT, 36 MAJ, 54 MIN, 3 NOTE | Safety net first (`INV-UI-08`), observability (`F-009`), webhook/CI-loop & snapshot atomicity, runbook launch (`F-003`), strict identity & 3-valued probes, approval CAS (`C-120`-`122`, `C-124`, `C-128`), FIFO callers, resilient refresh/SSE, Windows deploy & voice mic/TTS/uninstall. **Zero CRIT/MAJ remain after Wave 1.** |
| **Wave 2** | **P2** | **20** | **58** *(37 F + 21 C)* | 0 CRIT, 0 MAJ, 40 MIN, 18 NOTE | Watch/wave staleness, cursor & project scoping, API contracts, JS DAG/registries & mirror sync, diff/argv codecs, dry-run & drain parity, test isolation & v14 fixture migration, `reviewer.md`. |
| **Wave 3** | **P3** | **8** | **38** *(37 F + 1 C)* | 0 CRIT, 0 MAJ, 11 MIN, 27 NOTE | Single-source consolidation, dead re-exports, doc alignment (`F-011`/`F-012`/`C-257`), UI variant/ternary & voice readability hygiene. |
| **Total** | -- | **70** | **260** *(125 F + 135 C)* | **1 CRIT, 84 MAJ, 126 MIN, 49 NOTE** | **100% parity with Sections 1.2C, Appendix A, and Appendix B.** |

*(All per-wave counts verified programmatically against Appendices A and B.)*

---

### Detailed PR Slices & Verification Gates

#### Wave 0 -- P0 Immediate Hardening & Data-Loss/Security Stop-the-Bleeding

| PR Slice | Invariants | Disjoint File Ownership | Blast Radius / Rollback |
| :--- | :--- | :--- | :--- |
| **`PR-W0-CORE`** *(lands first)* | Cross-slice foundations | `src/herdr_team/core/{identifiers,untrusted,diag_log}.py`, `src/herdr_team/hub/{db,migrations}.py` (`_tx_tid` re-entry guard + **single additive migration v37**), `src/herdr_team/shepherd_copilot.py` (re-export shim) | Low -- additive modules, idempotent v37 dedup+indexes+nullable cols. Rollback: revert commit (nullable cols ignored by old code). |
| **`PR-W0-HUB-1`** | `INV-HUB-14` | `src/herdr_team/hub/{store_bead_watch,_reconciler_exit_and_lead}.py`, `src/herdr_team/hub/routes/{runbooks,copilot}.py` | Medium -- eliminates full-hub deadlock & `/healthz` stalls. |
| **`PR-W0-HUB-2`** | `INV-HUB-15` | `src/herdr_team/hub/{store_runs_watchdog,store_leases,_reconciler_leases,_reconciler_watchdog_helpers}.py` | High -- single-owner run/lease/breaker transitions + bool `_dispatch_hc_interrupt`. |
| **`PR-W0-HUB-3`** | `INV-HUB-16` *(+ server half of `INV-UI-11`, `INV-CLI-17`)* | `src/herdr_team/hub/{store_core,store_messages,store_messages_delivery,delivery}.py`, `src/herdr_team/hub/store_copilot.py` (`:521-538` only), `src/herdr_team/hub/routes/messages.py` | High -- FIFO enforcement, destination fence, live clock, cancel clears token, `to_run_id`, snapshot unions. |
| **`PR-W0-CLI-1`** | `INV-CLI-01`, `INV-CLI-03` | `src/herdr_team/{_dispatch_cmds,chains,herdr,handoffs,merge_queue,_merge_queue_bounce,_worktree_trust}.py`, `src/herdr_team/hub/{wave,context,runtime}.py`, `src/herdr_team/hub/routes/merge_queue.py`, `src/herdr_team/commands/{_spawn_cli,_move_session}.py` *(note: `_move_session.py:468-485` `shlex.join` only)* | High -- fixes `F-001` CRITICAL wave launch, `F-005` CWE-88, `F-010` remote MQ, `F-008` verify timeout. |
| **`PR-W0-CLI-2`** | `INV-CLI-04` | `src/herdr_team/{_worktree_probe,_worktree_removal,_worktree_merge,_repo_knowledge_git,_memory_upkeep_apply}.py` *(status/ref/rollback slices)*, `src/herdr_team/commands/merge.py` (`--into` flag forwarding) *(coordinate `merge_queue.py` after `PR-W0-CLI-1`)* | High -- config-immune status, `refs/heads/`, atomic `update-ref` CAS, pre-FF check, wrapped rollback. |
| **`PR-W0-CLI-3`** | `INV-CLI-13`, `INV-CLI-14` | `src/herdr_team/{_memory_upkeep,_memory_upkeep_apply,_repo_knowledge_git,shepherd_copilot,_agent_prompts,_copilot_digest_retro}.py`, `src/herdr_team/commands/spawn.py` (`:381-387,462-466`) *(sequence `_memory_upkeep_apply`/`_repo_knowledge_git` after `PR-W0-CLI-2`)* | High -- closes symlink R/W escape, arbitrary-repo auto-commit, unredacted LLM egress. |
| **`PR-W0-CLI-4`** | `INV-CLI-16` | `src/herdr_team/{_summary_extract,summaries,_herdr_harness}.py`, `src/herdr_team/prompt_parsers/_jsonl_probes.py` | Medium -- closes `/tmp/herdr-pi` spoofing, peer transcript theft, broken Codex resume binding. |
| **`PR-W0-UI-1`** | `INV-UI-01`, `INV-UI-10` | `herdr/mods/team/{diag_log,client_transport}.js`, `herdr/mods/team/views/{temps.js,helpers/escalation.js,helpers/queue.js,overlays/review_cockpit.js}`, `src/herdr_team/commands/clean.py` (`skipped_unmerged_ids`) | High -- stops secret URL/JSON logging, dirty worktree wipe, retarget misdelivery, wrong-run retry. |
| **`PR-W0-UI-2`** | `INV-UI-14` | `herdr/mods/remote-files/{transfer,body_views,main}.js` | High -- stops fail-open remote overwrites & wrong-host/wrong-path saves. |
| **`PR-W0-OPS-1`** | `INV-OPS-08`, `INV-OPS-09`, `INV-OPS-10` | `src/herdr_team/{_upgrade_server,_upgrade_server_scripts}.py`, `scripts/{deploy.sh,deploy_hub_swap.sh}`, `tests/test_deploy_rollback.py` | High -- single transactional swap engine, single systemd probe (against real `deploy/herdr-team-hub.service`), host-wide `deploy.lock`. |
| **`PR-W0-OPS-2`** | `INV-OPS-14` | `plugins/voice-agent/bin/bifrost_common.py`, `tests/test_voice_agent_python.py` | Medium -- blocks `.env` credential redirection & redacts HTTP error bodies. |

> **Wave 0 Coordination Note:** Sequence `PR-W0-CLI-1` -> `PR-W0-CLI-2` (shared `merge_queue.py`), and `PR-W0-CLI-2` -> `PR-W0-CLI-3` (shared `_repo_knowledge_git.py` / `_memory_upkeep_apply.py`). All other Wave 0 PRs are 100% file-disjoint and parallelizable.

**Wave 0 Verification Gate (must pass 100% before starting Wave 1):**
- `uv run ruff check src/ plugins/voice-agent/bin/ tests/`
- `uv run pytest tests/test_lead_bead_notices.py tests/test_hub_settings_and_limits.py tests/test_leases_reconciler_and_breaker.py tests/test_messaging_delivery_engine.py tests/test_hub_delivery_queue.py tests/test_spawn_argv_and_trust.py tests/test_merge_queue.py tests/test_worktrees.py tests/test_deploy_rollback.py tests/test_voice_agent_python.py`
- `node --test tests/test_mod_diag_log.mjs tests/test_mod_temps_cleanup.mjs tests/test_mod_inbox_queue_delivery.mjs tests/test_mod_review_cockpit.mjs tests/test_mod_remote_files.mjs`
- Targeted pre-fix-fail confirmation on: `C-035` deadlock (<3s), `F-001` `parse_args`, `F-005` `--bypass-permissions`, `F-004` `showUntrackedFiles=no`, `F-002`/`C-200` secret regex, `C-155`/`C-161`/`C-163`/`C-166` real unit & pre-stop write rollback, `C-113` `.env` redirect, `C-131`/`C-133` transcript provenance, `C-144`-`C-149` remote-files.

---

#### Wave 1 -- P1 Correctness, Security Depth, Atomicity & Resilience

| PR Slice | Invariants | Disjoint File Ownership | Notes / Ordering |
| :--- | :--- | :--- | :--- |
| **`PR-W1-UI-TEST`** *(land FIRST in Wave 1!)* | `INV-UI-08` | `tests/{_herdr_loader,test_mod_bulk_select,test_mod_remote_files,test_mod_render_perf_indexes}.mjs` | Flip `flushSpawns()` to throw on unexpected rejections before touching UI runtime files. |
| **`PR-W1-HUB-1`** | `INV-HUB-01`, `INV-HUB-02`, `INV-HUB-17`, `INV-HUB-18`, `INV-HUB-19` | `src/herdr_team/{ci_loop,schedules}.py`, `src/herdr_team/hub/{runtime,scheduler,_bd_snapshot,webhook_catalog,store_webhooks,store_webhook_events,store_automations,_reconciler_questions,http}.py`, `src/herdr_team/hub/routes/{webhooks,snapshot,chains}.py` | Uses Wave 0 `core/untrusted.py` + `validate_bead_id()`. |
| **`PR-W1-HUB-2`** | `INV-HUB-03`, `INV-HUB-04`, `INV-HUB-05` | `src/herdr_team/hub/{core_repo,store_merge_queue,_reconciler_starting,reconciler}.py`, `src/herdr_team/hub/routes/runs.py` | Also exposes optional `requested_outcome` on `create_handoff` for `F-006`! |
| **`PR-W1-CLI-1`** | `INV-CLI-02`, `INV-CLI-05`, `INV-CLI-06`, `INV-CLI-07`, `INV-CLI-17` | `src/herdr_team/{_runbook_ops,_herdr_space_adopt,_terminals_resolve,dispatch,session_readers,_summaries_llm}.py`, `src/herdr_team/commands/{stop,complete,merge,messaging,messages,move,_move_preflight,_move_session,_spawn_rollback,_teams_batches,_teams_launch,spawn,teams}.py`, `src/herdr_team/hub/routes/runbooks.py` *(launcher cb only)* | Reuses `PR-W1-HUB-2` `requested_outcome` & Wave 0 `store_messages.py` `order="asc"`/`to_addr` & `build_team_launch_cmd`. Note: `_merge_queue_bounce.py` (`F-032`/`F-035`) + `shepherd_copilot.py` (`C-127`) touch small disjoint hunks. |
| **`PR-W1-CLI-2`** | `INV-CLI-15` | `src/herdr_team/{_memory_upkeep,_memory_upkeep_apply,repo_knowledge,_repo_knowledge_md,_copilot_triage}.py`, `src/herdr_team/hub/{store_state,store_copilot}.py` | Runs after `PR-W0-HUB-3` (shared `store_copilot.py`). CAS on `memory_md`, `base_sha256`, content-addressed IDs, promote-before-strip, `run_id`-guarded triage release. |
| **`PR-W1-UI-1`** | `INV-UI-11`, `INV-UI-05`, `INV-UI-04`, `INV-UI-12`, `INV-UI-03` | `herdr/mods/team/{client_refresh,client_transport,client_actions,client_actions_studio,sse_client,lifecycle,lifecycle_queue,main}.js`, `herdr/mods/team/views/{ui,model_picker,room/composer,room/tabs,shells/actions,overlays/runbook_launch,overlays/review_cockpit_actions,overlays/dialogs,helpers/attention_collect}.js`, `herdr/mods/port-forward/{forward.py,forward.ps1,logic.js,link.js}` | Split into **`PR-W1-UI-1a`** (runtime fixes: `C-186`/`C-234`, `C-188`/`C-189`/`C-201`/`C-202`/`F-015`, `C-227`/`F-014`/`C-191`/`C-192`/`C-180`, `C-190`/`C-194`/`C-193`, `F-013`/`C-195`/`C-196`) + **`PR-W1-UI-1b`** (mechanical ~90-site `requestHubRefresh` + 4 `DATA_VERSION` calls for `F-089`-`F-091`) to keep reviews focused! |
| **`PR-W1-OPS-1`** | `INV-OPS-01`, `INV-OPS-04`, `INV-OPS-11`, `INV-OPS-12`, `INV-OPS-15`, `INV-OPS-16` | `scripts/{deploy.sh,deploy_desktop.ps1}`, `src/herdr_team/{_upgrade_client,updates}.py`, `src/herdr_team/commands/upgrade.py`, `plugins/voice-agent/{install.ps1,uninstall.sh,bin/say.py,bin/listen.py,bin/read_last.py,mods/voice-agent/main.js,mods/voice-agent/platform.js}` | Sequences cleanly after `PR-W0-OPS-1` (shared `deploy.sh`). Fixes `F-023` TTS/wake-word wedge, `C-135` mic race, `C-141` unchecked uninstall, `C-168` pinned SHA, `C-175`/`C-176` Windows deploy. |

**Wave 1 Verification Gate:**
- Full `node --test tests/test_mod_*.mjs` (with strict fail-fast `flushSpawns()`) + `uv run pytest tests/test_mod_js.py`.
- Full `uv run pytest` covering hub, webhooks, CI loop, snapshot/ETag, chains, automations, runbooks, identity, 3-valued spawn/move probes, approval CAS, FIFO drain, `test_upgrade_command.py`, `test_port_forward.py`, `test_voice_agent_python.py`.
- AST hygiene check forbidding blocking calls in `async def` routes (`INV-HUB-14`) and raw `["spawn",` literals outside `_dispatch_cmds.py` (`INV-CLI-01`).

---

#### Wave 2 -- P2 Quality, Governance, Observability & Test-Fixture Hardening

| PR Slice | Invariants | Disjoint File Ownership |
| :--- | :--- | :--- |
| **`PR-W2-HUB`** | `INV-HUB-06`, `INV-HUB-07`, `INV-HUB-08`, `INV-HUB-09`, `INV-HUB-10`, `INV-HUB-11`, `INV-HUB-20`, `INV-HUB-21` | `src/herdr_team/hub/{_roster_watch,wave,_bd_ops,identity_repairs,_migrations_v1_v20,store_webhooks,store_webhook_events,app,_reconciler_bead_notices,_reconciler_exit_and_lead,_reconciler_post_merge}.py`, `src/herdr_team/hub/routes/{automations,merge_queue,questions,agents,messages,snapshot}.py`, `src/herdr_team/{terminals.py,core/stage_labels.py}`, `tests/{_hub_fixtures,test_identity_repairs,test_hub_migrations,test_hub_snapshot_etag,test_architecture_hygiene}.py` *(migrate `test_identity_repairs.py` to raw v14 SQL BEFORE deleting `PRAGMA table_info` / `create_webhook_event`!)* |
| **`PR-W2-CLI`** | `INV-CLI-08`, `INV-CLI-09`, `INV-CLI-12` | `src/herdr_team/{_copilot_digest_retro,ci_loop,agents,_mod_installer,session_writers}.py`, `tests/{test_architecture_hygiene,test_install_scripts,test_upgrade_command,test_ci_loop_and_chains}.py` *(includes `F-077` affirmative rollback test + dupes `C-182`/`C-268`!)* |
| **`PR-W2-UI`** | `INV-UI-02`, `INV-UI-06`, `INV-UI-13` | `herdr/mods/team/{constants,client_transport,client_actions_studio,client_optimistic}.js`, `herdr/mods/team/views/{ui,helpers/git_refs,helpers/git,helpers/git_diff,agent_editor/form,agent_editor/load}.js`, `tests/test_architecture_hygiene.py` *(JS DAG/registry checks; sequence after `PR-W2-CLI`)* |
| **`PR-W2-OPS`** | `INV-OPS-02`, `INV-OPS-03`, `INV-OPS-05`, `INV-OPS-13`, `INV-OPS-17`, `INV-OPS-18` | `scripts/{deploy.sh,install_drain_service.sh,install_drain_service.ps1}`, `src/herdr_team/{updates,_mod_installer,_upgrade_client}.py` *(sequence after `PR-W2-CLI` for `_mod_installer.py`)*, `src/herdr_team/commands/upgrade.py`, `agents/reviewer.md`, `plugins/voice-agent/mods/voice-agent/main.js`, `tests/{_git_fixtures,_hc_fixtures,test_teardown_worktree,test_post_merge_unmerged,test_activity}.py` |

**Wave 2 Verification Gate:**
- Fresh-vs-upgraded SQLite schema parity test (`tests/test_hub_migrations.py`), zero `PRAGMA table_info` in `hub/store_*.py`, zero `except TypeError:` around `bd_client`.
- Python + JS import-DAG and single-definition registry checks passing in `test_architecture_hygiene.py`.
- Cross-platform `install_drain_service.{sh,ps1}` boundary matrix + `TMPDIR` containing spaces for `test_install_scripts.py` + `GIT_DIR` canary isolation test (`C-267`) + `pwsh` checks where available.

---

#### Wave 3 -- P3 Consolidation, Dead-Code Removal & Static Hygiene

| PR Slice | Invariants | Disjoint File Ownership |
| :--- | :--- | :--- |
| **`PR-W3-HUB`** | `INV-HUB-12`, `INV-HUB-13` | `src/herdr_team/hub/{_reconciler_starting,_reconciler_exit_and_lead,_reconciler_watchdog,_reconciler_watchdog_helpers,delivery,http}.py`, `src/herdr_team/hub/routes/{messages,snapshot,teams,runbooks}.py` |
| **`PR-W3-CLI`** | `INV-CLI-10`, `INV-CLI-11` | `src/herdr_team/{_runtime_fingerprint,_delivery_helpers,core/time.py,_herdr_harness,_hub_client_ops,_hub_client_base,hub_client,session_conv,worktrees,_runbook_extract,_runbook_ops,_terminal_helpers,terminals,activity}.py`, `src/herdr_team/commands/assign.py`, `.agent/project/REF/REF-Herdr-Flock-Architecture-Invariants.md`, `CHANGELOG.md` |
| **`PR-W3-UI`** | `INV-UI-07`, `INV-UI-09` | `herdr/mods/team/{client,client_beads,client_actions_studio}.js`, `herdr/mods/team/views/{ui,agent_editor/form,automations/index,config/index,inbox/everyone_feed,helpers/timeline}.js`, `herdr/mods/remote-files/{body_views,paths,ui_parts}.js`, `tests/test_code_hygiene.py` *(JS unused import & identical ternary checks)* |
| **`PR-W3-OPS`** | `INV-OPS-06`, `INV-OPS-07` | `README.md`, `plugins/voice-agent/bin/bifrost_common.py`, `plugins/voice-agent/mods/voice-agent/{main,banner}.js`, `tests/test_code_hygiene.py` *(sequence after `PR-W3-UI`)* |

**Wave 3 Verification Gate:**
- Full `uv run pytest`, `uv run ruff check .`, `node --test tests/test_mod_*.mjs`, `test_code_hygiene.py` (including README contract alignment, `reviewer.md` protocol check, JS unused named imports, and zero identical ternary arms), and zero broken imports/aliases.

---

## 4. Domain Google-Style RCA & Invariant Catalog (70 Invariants)

### 4.1 Hub Subsystem (`INV-HUB-01` .. `INV-HUB-21` -- 71 Findings: 30 `F-xxx` + 41 `C-xxx`)

#### `INV-HUB-14` -- Non-Reentrant Lock Discipline & Non-Blocking Event Loop *(P0 / Wave 0)*
- **Statement:** No code executed while holding `HubDatabase._lock` (including callbacks passed into `db.tx()`) may re-acquire `HubDatabase._lock` or perform external I/O; no `async def` FastAPI handler may synchronously acquire `store.db.lock`, perform file I/O, or invoke `hc`/`bd` directly on the asyncio event loop.
- **Findings (3):** `C-035` (MAJOR, `store_bead_watch.py:255,302` -> `_reconciler_bead_notices.py:352-364` -> `_reconciler_exit_and_lead.py:282,337`), `C-017` (MAJOR, `routes/runbooks.py:113-114,196,205,230,246-247`), `C-018` (MINOR, `routes/copilot.py:197-200`).
- **5-Whys / Root Cause:** `HubDatabase._lock` is a plain non-reentrant `threading.Lock()` (`db.py:130`). `flush_due_bead_notice_batches` inverted control by invoking caller callback `build_message(batch)` inside `self.db.tx()`, where unobserved remote Leads call `is_lead_target_live` -> `_has_only_terminal_lead_runs` -> `with store.db.lock:` on the same thread (permanent hub-wide self-deadlock). Existing tests only covered observed Leads (short-circuiting before the lock). Separately, `async def` endpoints mixed `await request.body()` with direct sync DB/`hc`/`bd` calls without `asyncio.to_thread(...)`.
- **Stable Fix:** Split `store_bead_watch.py:flush_due_bead_notice_batches` into two phases (read due batches, evaluate `is_lead_target_live` outside `db.tx()`, then delete matching `(lead_addr, bead_id, last_event_at)` + insert atomically inside `db.tx()`) -- do **not** mask lock inversion with `RLock`! Add `_tx_tid` re-entry check in `db.py:HubDatabase.tx()` raising `RuntimeError`. Wrap `_load_hub_runbook`, `_hub_team_cfg`, and `ctx.refresh_identity_bindings()` in `routes/runbooks.py` and `ctx.bd_client.add_comment` in `routes/copilot.py` (replacing bare `except: pass` with structured `diag` logging) inside `await asyncio.to_thread(...)`.
- **Guardrails:** Daemon-thread `<3s` deadlock test for unobserved remote Lead in `tests/test_lead_bead_notices.py` (`C-035`); held-`db.lock` `<200ms` `/healthz` responsiveness tests for runbooks and copilot reject in `tests/test_hub_settings_and_limits.py` (`C-017`, `C-018`); AST scan in `tests/test_architecture_hygiene.py` banning direct `ctx.store.*`/`ctx.bd_client.*`/`ctx.hc_runner`/runbook loaders inside `async def` route handlers outside `asyncio.to_thread`.
- **Dependencies:** Coordinates with `INV-HUB-10` (`*_conn` repo helper) and `INV-HUB-01` (structured warning on `C-018`).

#### `INV-HUB-15` -- Single-Owner Fenced Run, Lease & Breaker State Machine *(P0 / Wave 0)*
- **Statement:** At most one active (`starting`/`running`) run may exist per non-empty `bead_id` (across both `create_run_intent` and `heal_exited_run`); active leases owned by live runs (even unobserved/sleeping) cannot be stolen by non-forced `acquire_bead_lease`; expiry transitions re-verify `expires_at <= now_dt` inside `db.tx()`; post-commit `bd` release passes `expected_assignee`; loop recovery clears on `not loop_notified`; breaker stage advances to `'interrupted'` only when `_dispatch_hc_interrupt` returns `True`.
- **Findings (6):** `C-036` (MAJOR, `store_runs_watchdog.py:264`), `C-037` (MAJOR, `store_leases.py:688-692`), `C-038` (MAJOR, `store_leases.py:97-98`), `C-039` (MAJOR, `_reconciler_leases.py:74-77`), `C-046` (MAJOR, `_reconciler_leases.py:178-181`), `C-047` (MAJOR, `_reconciler_leases.py:286-298`).
- **5-Whys / Root Cause:** Ownership preconditions lived only on initial happy-path inserts or outside committing transactions (scan vs release; post-commit `release_issue(..., force=True)`), with no partial unique index on active `runs(bead_id)`. Loop breaker checked `screen_sig_streak > 0` (always `>=1` post-recovery) instead of `loop_notified`, and `_send_breaker_interrupt` swallowed failures behind `-> None`.
- **Stable Fix:** Guard `heal_exited_run` with `NOT EXISTS` active run / other active lease (+ migration v37 `uq_runs_active_bead`); recheck `_is_lease_expired(expires_at, ref_dt)` inside `release_expired_or_breaker_lease`; reject non-forced `acquire_bead_lease` when existing lease belongs to a live run (`409 bead_lease_held` with `expired=True`); skip `_free_bead_in_bd` if a new active lease exists and pass `expected_assignee` (no blind `force=True`); check `term_status == "working" and bool(run.get("loop_notified"))` in `_is_still_in_breaker_condition`; return `bool` from shared `_dispatch_hc_interrupt` (`_reconciler_watchdog_helpers.py`) and gate `stage="interrupted"` on `True`.
- **Guardrails:** Six targeted unit tests in `tests/test_leases_reconciler_and_breaker.py` covering competing heal, scan-vs-renew race, unobserved live acquire, post-commit reassign protection, fresh-output loop recovery, and raising/unrouted `hc_interrupter`.
- **Dependencies:** Migration v37 (`PR-W0-CORE`); shares `_dispatch_hc_interrupt` with `INV-HUB-12` (`F-113`).

#### `INV-HUB-16` -- Strict FIFO, Destination-Fenced & Lifecycle-Safe Message Delivery *(P0 / Wave 0)*
- **Statement:** `claim_message(require_fifo=True)` atomically rejects claims when any earlier `delivering` OR `queued` row exists for recipient aliases; claiming validates `row["to_addr"]` against `expected_aliases`; `lease_expires_at` derives from live commit clock; cancelling/failing clears `claim_token`/`delivery_owner`/`lease_expires_at` and forbids `failed -> queued` resurrection; `retarget_delivery` protects `HUMAN_SENTINEL` and accepts `to_run_id`; leaseless `status='delivering'` is rejected on create/patch; lease renewal and `snapshot_state` include all active pending rows.
- **Findings (8):** `C-041` (MAJOR, `store_messages_delivery.py:315-321`), `C-042` (MAJOR, `store_messages.py:454-469`), `C-043` (MAJOR, `store_messages.py:454-456`), `C-045` (MAJOR, `store_messages.py:412-413`), `C-233` (MAJOR, `store_messages_delivery.py:101`), `C-016` (MINOR, `routes/messages.py:42-44`), `C-040` (MINOR, `_reconciler_leases.py:224-231`), `C-044` (MINOR, `store_messages.py:232-233`). *(Also closes server half of `C-230`/`C-250` in `INV-CLI-17` and `C-186`/`C-234` in `INV-UI-11`.)*
- **5-Whys / Root Cause:** FIFO, destination, and lease invariants were enforced only on client callers rather than inside the SQLite state machine; `claim_message` mutated `aliases.add(row["to_addr"])` masking concurrent retargets; `drain_batch` passed a pre-lock `now_iso`; `store_core.py:snapshot_state` used plain `LIMIT 200`/`LIMIT 100` instead of the union-active pattern already used for `runs`/`questions`.
- **Stable Fix:** Transactional earlier-queued check `(created_at, rowid) < (target)` in `claim_message` (returning `409 earlier_queued_message_exists`) + `order="asc"` & `to_addr` params on `GET /messages`; validate `expected_to_addrs` (`409 target_retargeted`) in `store_messages.py` and `store_copilot.py:538`; default claim clock to live `_utc_now()` inside `db.tx()`; clear `claim_token`/`delivery_owner`/`lease_expires_at` in `store_leases.py:760-766` and return `409 message_already_failed` on `failed -> queued`; ban `HUMAN_SENTINEL` in `expand_terminal_variants`/`_handle_retarget_messages` and add `to_run_id` relinking; reject `status='delivering'` in `POST /messages` & `PATCH /messages/{id}`; add `list_pending_dispatch_beads_for_run(run_id)`; union all `queued`/`delivering` messages and `held` webhook events in `store_core.py:snapshot_state()`.
- **Guardrails:** `tests/test_messaging_delivery_engine.py` / `tests/test_hub_delivery_queue.py` covering all 8 hub cases plus `>200` message and `>100` webhook snapshot-completeness tests.
- **Dependencies:** Coordinates with `INV-CLI-17`, `INV-UI-10` (`C-185`), `INV-UI-11` (`C-186`, `C-234`), and `team move` (`to_run_id`).

#### `INV-HUB-01` -- Structured Background Observability & Zero Swallowed Reconciler Errors *(P1 / Wave 1)*
- **Statement:** Every error caught inside a background hub loop, reconciler tick (`rec_res["errors"]`), or tracked async task MUST emit a structured `extra={"diag": {"event", "target", "error", "detail"}}` payload to `herdr_team.hub_server`.
- **Findings (2):** `F-009` (MAJOR, `runtime.py:484-507`), `F-060` (MINOR, `runtime.py:124`).
- **5-Whys / Root Cause:** Structured JSONL logging was retrofitted onto HTTP/BD paths while `runtime.py` stayed on legacy `logger.exception`, `spawn_automation:389` bypassed `_log_background_task_error`, and `_terminal_poller_loop` ignored `rec_res["errors"]`.
- **Stable Fix:** Upgrade `_log_background_task_error` to emit structured `diag` (`bg_{label}_error`, `target=item_id`); route `spawn_automation:389` and scheduler loop catches through it; add deduplicated `_emit_reconcile_errors(errors)` emitting `event="reconcile_error"` with step prefix as `target`.
- **Guardrails:** `tests/test_diag_logging.py` asserting deduplicated `reconcile_error` record and structured `bg_*_error` across all 5 `spawn_*` runners.
- **Dependencies:** None.

#### `INV-HUB-02` -- Untrusted External Payload Fencing at Agent Ingress *(P1 / Wave 1)*
- **Statement:** Every external payload field interpolated into agent prompts (default/custom webhook `{{payload}}`, CI excerpt headers and bodies) MUST pass through `core/untrusted.py` fencing/bounding; `bypass_permissions=True` webhooks MUST require `require_approval=True` unless explicitly overridden via hardened policy.
- **Findings (2):** `F-063` (MINOR, CWE-1427, `webhook_catalog.py:19,236-255`), `C-007` (MINOR, `ci_loop.py:229`).
- **5-Whys / Root Cause:** Fencing lived piecemeal in `ci_loop.py` and `shepherd_copilot.py` instead of `core/untrusted.py`; `ci_loop.py` assumed webhook `bead_id` was short and trusted, placing it unescaped above the fence and violating the 1,500-char limit.
- **Stable Fix:** Reuse Wave 0 `core/untrusted.py` in `webhook_catalog._render_webhook_prompt` (both default & custom templates); validate/sanitize `bead_id` in `ci_loop.extract_check_run_info` (`validate_bead_id` / bounded sanitize) and clamp assembled `format_ci_failure_excerpt` to `<= 1500` chars with raw fields inside the fence; reject `bypass_permissions=True, require_approval=False` with `400` in `store_webhooks.py`.
- **Guardrails:** Breakout-payload (` ``` ` / `</untrusted_data>`) tests for default/custom templates + `400` policy test + 2,000-char multiline `bead_id` test (`len <= 1500`).
- **Dependencies:** Wave 0 `core/untrusted.py` and `core/identifiers.py`.

#### `INV-HUB-03` -- Immutable Point-in-Time `run_events` Attribution *(P1 / Wave 1)*
- **Statement:** Append-only `run_events` MUST preserve the `bead_id` active when recorded; queries resolve `bead_id` payload-first (distinguishing explicit `""` from absent key), falling back to mutable `runs.bead_id` only for legacy rows lacking `"bead_id"`.
- **Findings (1):** `F-058` (MINOR, `core_repo.py:372-418`, sibling `store_runs_watchdog.py:436-445`).
- **5-Whys / Root Cause:** Persistent runs mutate `runs.bead_id` on reuse; missing `"bead_id"` keys (e.g., `run.osc_status`) led queries to join mutable `r.bead_id` first.
- **Stable Fix:** SQL `CASE WHEN json_type(e.payload, '$.bead_id') IS NOT NULL ...` + payload-first projection in `core_repo.py:list_run_events_locked`; stamp current `runs.bead_id` at write time in `db.py:append_run_event_locked` when absent.
- **Guardrails:** Reuse-run regression test (`bd-A` -> `""` -> `bd-B` + `run.osc_status` + legacy `{}` fallback).
- **Dependencies:** None.

#### `INV-HUB-04` -- Transactional Merge-Queue Active Uniqueness *(P1 / Wave 1)*
- **Statement:** At most one `merge_queue` row per `(repo_key, branch)` or non-empty `bead_id` may be in `status IN ('queued', 'processing')`, enforced on both enqueue and retry and backed by partial unique indexes.
- **Findings (1):** `F-061` (MINOR, `store_merge_queue.py:486-518`).
- **5-Whys / Root Cause:** Duplicate check lived inline in `enqueue_merge_queue_item` rather than a shared guard or DB unique index, so `retry_merge_queue_item` bypassed it.
- **Stable Fix:** Extract `_find_active_duplicate_locked` called in both `enqueue_merge_queue_item` and `retry_merge_queue_item` (`409 merge_already_queued`), backed by migration v37 partial unique indexes `uq_merge_queue_active_branch` and `uq_merge_queue_active_bead`.
- **Guardrails:** `tests/test_merge_queue.py` enqueue A -> cancel/bounce -> enqueue B -> retry A asserts `409`.
- **Dependencies:** Migration v37 (`PR-W0-CORE`).

#### `INV-HUB-05` -- Explicit Reconciler Adoption Return Contracts *(P1 / Wave 1)*
- **Statement:** Reconciler helpers return the exact adopted run row (or `None`), never forcing callers to index `tick.adopted_runs[-1]`.
- **Findings (1):** `F-059` (MINOR, `reconciler.py:214-234` + sibling `:273-290`).
- **5-Whys / Root Cause:** `try_adopt_starting_run` overloaded `bool` to mean "skip timeout", causing `tick.adopted_runs[-1]` to re-observe a prior run on mismatch/error/`None`.
- **Stable Fix:** Return `dict | None` from `adopt_starting_run_with_terminal` and `(handled, adopted_row)` from `try_adopt_starting_run`; remove both `[-1]` lookups in `reconciler.py`.
- **Guardrails:** `tests/test_hub_reconciler_core.py` tick `[run_ok, run_bad]` asserting `run_ok` gets exactly 1 observation and 1 renewal.
- **Dependencies:** None.

#### `INV-HUB-17` -- Atomic Snapshot/ETag & Strict RFC-8259 JSON *(P1 / Wave 1)*
- **Statement:** Snapshot `ETag: W/"rev-R"` MUST be captured atomically with the roster and DB state at revision `R` (without dropping `snapshot_lock`), transitioning from startup BD outage (`prev is None`) to loaded data MUST bump revision, and persisted JSON MUST reject nonfinite floats (`NaN`, `Infinity`, `1e400`).
- **Findings (3):** `C-009` (MAJOR, `ci_loop.py:59-60`), `C-012` (MAJOR, `_bd_snapshot.py:109`, dup `C-251`), `C-013` (MAJOR, `routes/snapshot.py:115-117`).
- **5-Whys / Root Cause:** Input parsing accepted Python non-standard floats while output enforced `allow_nan=False` (persistent HTTP 500 poison); `_bd_snapshot.py` skipped bump on `prev is None`; `snapshot_lock` released before `store.snapshot_state()`.
- **Stable Fix:** `parse_constant=_reject_json_constant` in `http.py:_parse_json_object` + `math.isfinite()` in `ci_loop.normalize_payload_filter` + `allow_nan=False` in `store_webhooks.py:264,312`; bump revision when `prev is None` and `(beads or ready_ids or served_empty_without_bd)`; hold `ctx.snapshot_lock` across `store.snapshot_state()` (canonical lock order `snapshot_lock -> activity_lock -> db.lock`).
- **Guardrails:** `1e400`/`NaN` -> `400` with healthy `/snapshot`; outage->recovery `If-None-Match` -> `200`; barrier test vs `PUT /agents`.
- **Dependencies:** None.

#### `INV-HUB-18` -- Atomic Webhook Admission & Exact CI-Loop State Machine *(P1 / Wave 1)*
- **Statement:** `admit_webhook_event` evaluates `enabled`, `require_approval`, and `updated_at` atomically inside `db.tx()`; CI retry resets run only when `admit_status == "created"` using matching resolved `match_key`/`branch`; `ci_loop` scopes strictly to `(project, machine, repo)` across unbounded `list_active_runs()` and dispatches only `is_ci_failure_event`; `identity_resolver()` runs inside `fail_event`'s `try/except`.
- **Findings (8):** `C-002` (MAJOR, `ci_loop.py:430-436`), `C-003` (MAJOR, `routes/webhooks.py:246-255`), `C-004` (MAJOR, `routes/webhooks.py:218-224`), `C-005` (MAJOR, `routes/webhooks.py:222`), `C-006` (MAJOR, `ci_loop.py:271`), `C-010` (MAJOR, `store_webhook_events.py:75-81`), `C-011` (MAJOR, `scheduler.py:78`, dup `C-051`), `C-008` (MINOR, `ci_loop.py:82`).
- **5-Whys / Root Cause:** Auth, reset, and admission split across 3 transactions (TOCTOU + pre-admission mutation); CI failure and reset used asymmetric keys, missed failure filtering and `machine`/`repo` scope, and scanned `list_runs(limit=200)`; `identity_resolver()` sat above the dispatch `try/except`.
- **Stable Fix:** Pass `expected_updated_at` and re-evaluate policy inside `admit_webhook_event`; move `reset_webhook_ci_state` post-admission gated on `admit_status == "created"`, matching `match_key` OR `branch` OR resolved `owning_run["bead_id"]`; filter non-failures when `ci_loop_enabled`; add `machine`/`repo` params to `resolve_ci_owning_run` querying `list_active_runs()` unioned with recent 200; wrap `identity_resolver()` inside outer `try/except -> fail_event`; fix `_scalar_matches` falsy `0` vs `None`/`""`.
- **Guardrails:** 8 tests in `tests/test_ci_loop_and_chains.py` and `tests/test_webhooks_admission_and_recovery.py` (one per finding).
- **Dependencies:** Coordinates with `INV-HUB-02` (`C-007`) and `INV-CLI-08` (`F-043`).

#### `INV-HUB-19` -- Fenced Chain Steps, Recovery Dispatch & Fault-Isolated Automations *(P1 / Wave 1)*
- **Statement:** Chain step dispatches fence updates by `(current_step_id, hops)`; crashed workers on steps with `on_fail` recovery dispatch that recovery step; `_automation_loop` isolates per-wave `bd` errors; automation `kind` normalizes lowercase on `PATCH`; long-running claims heartbeat; cron search handles 8-year Gregorian leap gaps.
- **Findings (6):** `C-015` (MAJOR, `routes/chains.py:161-162`), `C-048` (MAJOR, `_reconciler_questions.py:238-245`), `C-049` (MAJOR, `runtime.py:608-615`), `C-050` (MINOR, `store_automations.py:477-486`), `C-053` (MINOR, `schedules.py:297`), `C-056` (MINOR, `store_automations.py:316`).
- **5-Whys / Root Cause:** Async chain writes lacked optimistic fencing; crash handler reused `dispatch_next=False`; `_automation_loop` omitted per-wave `try/except`; `update_automation` dropped `merged_kind`; fixed 300s claim lacked renewal; cron searched only `range(367)`.
- **Stable Fix:** `WHERE id=? AND status='running' AND current_step_id=? AND hops=?` in chain dispatch; queue `tick.pending_chain_dispatches` for `on_fail` recovery; per-wave `try/except` logging `wave_precheck_error`; write `updates["kind"] = merged_kind`; 60s `renew_automation_claim` heartbeat; expand cron window to `366 * 8 + 1` days (covers 2096 -> 2104).
- **Guardrails:** 6 regression tests (delayed step-1 vs step-2, crashed `on_fail: fix`, failing wave vs due schedule, claim heartbeat overlap, leap-day `2026->2028` & `2096->2104`, `PATCH kind="WAVE"`).
- **Dependencies:** Uses `INV-HUB-01` diag logging.

#### `INV-HUB-06` -- Inode-Bound Filesystem Watch Handles *(P2 / Wave 2)*
- **Statement:** Every OS watch handle (`inotify`, `kqueue`, `win32`) binds to live `(st_dev, st_ino)` and drops on self-delete/move/ignore events.
- **Findings (1):** `F-057` (MINOR, `_roster_watch.py:397-413`, plus sibling `_sync_kqueue:345-360`, `_sync_win32:415-437`).
- **5-Whys / Root Cause:** Watch maps keyed by `Path` without `(st_dev, st_ino)`; `poll()` discarded `inotify` event masks; `_sync_kqueue` wrote `desired[d] = None`.
- **Stable Fix:** `_dir_identity(path) -> (st_dev, st_ino)`; unpack `struct.unpack_from("iIII", ...)` for `IN_IGNORED|IN_DELETE_SELF|IN_MOVE_SELF`; store `(st_dev, st_ino)` in `kqueue` and `win32`.
- **Guardrails:** `tests/test_hub_snapshot_etag.py` directory-replacement test + fake `os.read` `IN_IGNORED`/`IN_MOVE_SELF` test.
- **Dependencies:** None.

#### `INV-HUB-07` -- Complete Wave Memoization Keys & Policy Invalidation *(P2 / Wave 2)*
- **Statement:** `wave_seen_state` includes all decision inputs `(run_id, handoff_id, child_status, auto_merge, merge_into)` via one helper, and `PATCH`/`DELETE` evict cached state.
- **Findings (1):** `F-062` (MINOR, `wave.py:507-512`, plus sibling `wave.py:609-615`, `routes/automations.py:130-145`).
- **5-Whys / Root Cause:** Hand-built 3-tuple duplicated across 3 sites assumed immutable wave policy.
- **Stable Fix:** Shared `_wave_child_signature(...)` + `ctx.wave_seen_state.pop(aid, None)` on relevant `PATCH` and `DELETE`.
- **Guardrails:** `tests/test_wave_automations.py` flipping `auto_merge`/`merge_into` and deleting automation.
- **Dependencies:** None.

#### `INV-HUB-08` -- Single-Source Domain Classification Constants *(P2 / Wave 2)*
- **Statement:** `SHELL_AGENTS`, stage-label sets, `LEAD_ROLES`, and bead-notice field-change detection each have one canonical definition.
- **Findings (4):** `F-052` (MINOR, `_reconciler_bead_notices.py:719-741`), `F-053` (MINOR, `_reconciler_exit_and_lead.py:27`), `F-111` (NOTE, `_reconciler_questions.py:146-150`), `F-112` (NOTE, `_reconciler_starting.py:180-183`).
- **5-Whys / Root Cause:** Local copies drifted (10 vs 5 vs 4 shells; exact `"Team Lead"` vs case-insensitive set; pre-filter gate broader than emitted events).
- **Stable Fix:** Export `SHELL_AGENTS` from `terminals.py`, grouped label tuples from `core/stage_labels.py`, shared `LEAD_ROLES` / `LEAD_ROLE_LABEL_VALUES`, and compute `_build_field_change_events` once before querying `hc ls`.
- **Guardrails:** AST check forbidding local `_SHELL_AGENTS`/stage-label literals in `hub/`; unit tests for `F-052`, `F-053`, `F-112`.
- **Dependencies:** Coordinates non-hub `SHELL_AGENTS` callers (`assignments.py`, `_spawn_rollback.py`).

#### `INV-HUB-09` -- Explicit Typed `bd_client` Adapter (No `except TypeError`) *(P2 / Wave 2)*
- **Statement:** Hub code never wraps `bd_client` calls in nested `except TypeError:` fallback ladders that swallow internal errors or drop query filters.
- **Findings (2):** `F-054` (MINOR, `_reconciler_post_merge.py:51-61` + 4 sibling sites), `F-110` (NOTE, `_reconciler_leases.py:66-85`).
- **5-Whys / Root Cause:** Early minimal test fakes omitted optional kwargs, causing 5 modules to copy `except TypeError:` ladders and duplicate brief/label helpers.
- **Stable Fix:** Shared `src/herdr_team/hub/_bd_ops.py` (`get_issue_brief`, `list_issues_filtered`, `list_ready_filtered`, `filter_removable_bd_labels`); inspect signature up front if supporting legacy fakes, never catch `TypeError` around invocation.
- **Guardrails:** Regression test raising `TypeError("malformed items")` asserts propagation; static ban on `except TypeError:` around `bd_client` in `hub/`.
- **Dependencies:** Pairs with `INV-HUB-08` and `INV-HUB-15` (`C-039`).

#### `INV-HUB-10` -- Explicit State Ownership & Layer Encapsulation *(P2 / Wave 2)*
- **Statement:** Routes never read `ctx._*` privates; reconcilers never access `store.db.conn` or monkey-patch `HubStore`; hub server imports `HubError` from `core.errors`.
- **Findings (5):** `F-055` (MINOR, `_reconciler_post_merge.py:347-354`), `F-108` (NOTE, `_reconciler_exit_and_lead.py:174-183`), `F-115` (NOTE, `app.py:49`), `F-118` (NOTE, `routes/messages.py:127-152`), `F-120` (NOTE, `routes/snapshot.py:111-114`).
- **5-Whys / Root Cause:** Post-split `hub/` lacked narrow public methods and boundary checks.
- **Stable Fix:** Persist `last_post_merge_scan_at` in `hub_settings`; move raw SQL into `MessagesRepo`/`RunsRepo`/`RunsWatchdogRepo` (including `*_conn` helpers reused by `C-035`); add `HubContext.cached_terminal_index()` and tuple return from `sync_bd_snapshot_and_revision`; import `HubError` from `core.errors`.
- **Guardrails:** Boundary checks in `tests/test_architecture_hygiene.py` (zero `.db.conn`/`.db.lock` in reconcilers, zero `ctx._` in routes, zero `hub_client` imports in `hub/`).
- **Dependencies:** `*_conn` variant shared with Wave 0 `INV-HUB-14`.

#### `INV-HUB-11` -- Migrated-Schema Contract & Production/Test Separation *(P2 / Wave 2)*
- **Statement:** Production repositories assume `LATEST_SCHEMA_VERSION` with zero per-request `PRAGMA table_info` probes or test-only write duplicates; legacy tests seed raw SQL fixtures; fresh-vs-upgraded parity is test-enforced.
- **Findings (3):** `F-107` (NOTE, `_migrations_v1_v20.py:140-144`), `F-122` (NOTE, `store_webhook_events.py:201-252`), `F-123` (NOTE, `store_webhooks.py:32-39`).
- **5-Whys / Root Cause:** `tests/test_identity_repairs.py:42-135` ran current `HubStore` methods against a v14 DB, forcing production `PRAGMA` guards, `create_webhook_event`, and back-folded base columns.
- **Stable Fix:** (1) Migrate `tests/test_identity_repairs.py` to raw SQL `seed_legacy_v14_db()` in `tests/_hub_fixtures.py` and switch callers to `admit_webhook_event`; (2) replace `PRAGMA` probes with constant `_WEBHOOK_SELECT_COLS`; (3) delete `create_webhook_event`; (4) add fresh-vs-upgraded schema parity test.
- **Guardrails:** `tests/test_hub_migrations.py` fresh-vs-upgraded parity test + static ban on `PRAGMA table_info` in `hub/store_*.py`.
- **Dependencies:** Migrate `test_identity_repairs.py` *before* removing probes/methods.

#### `INV-HUB-20` -- Exact API Contract Validation, Route Precedence & Repair Integrity *(P2 / Wave 2)*
- **Statement:** Endpoints validate conflicting caller identifiers, parse booleans strictly via `_parse_bool`, avoid static sub-routes shadowing valid slugs, and detect duplicate conflicting identity-repair keys at preflight.
- **Findings (4):** `C-014` (MINOR, `routes/merge_queue.py:101-102`), `C-019` (MINOR, `routes/questions.py:82`), `C-020` (MINOR, `routes/agents.py:42-45`), `C-052` (MINOR, `identity_repairs.py:378-384`).
- **5-Whys / Root Cause:** Isolated endpoints bypassed `_parse_bool`, lacked cross-field checks against `run`, collided on `/agents/export-roomodes`, and didn't dedup target keys in `evaluate_repair_plan`.
- **Stable Fix:** Reject mismatched `run_id`/`bead_id`/`repo`/`branch` with `400 merge_identifier_mismatch`; use `_parse_bool(..., "multi", default=False)`; reserve `"export-roomodes"` in `validate_agent_slug` and `PUT /agents/export-roomodes`; flag conflicting `(entity_type, row_id, field)` keys as `status="conflict"` (`409 repair_conflict`).
- **Guardrails:** 4 unit tests covering each contract error path.
- **Dependencies:** None.

#### `INV-HUB-21` -- At-Least-Once Notice Cursor & Strict Project-Scoped Fallbacks *(P2 / Wave 2)*
- **Statement:** `bead_watch_cursor.cursor_updated_at` never advances past an issue whose comment fetch failed, and project-tagged post-merge Lead notices never route to another project sharing the same repo checkout.
- **Findings (2):** `C-054` (MINOR, `_reconciler_bead_notices.py:411-417`), `C-055` (MINOR, `_reconciler_post_merge.py:143-146`).
- **5-Whys / Root Cause:** Single global high-watermark advanced despite partial errors; `OR` matcher conflated `project` match with `norm_repo` fallback.
- **Stable Fix:** Return `failed: bool` from `_collect_new_comment_events` and cap watermark strictly below `min(failed_updated_ats)`; match `project` first and fall back to `norm_repo` only when `project == ""` or candidate `r_proj == ""`.
- **Guardrails:** Partial-fetch retry test (`C-054`) and shared-repo `project:A`/`project:B` test (`C-055`).
- **Dependencies:** None.

#### `INV-HUB-12` -- Reconciler Transport & Enrichment Choke-Points *(P3 / Wave 3)*
- **Statement:** Label enrichment, `hc interrupt` dispatch, and watchdog `[kind=report:]` framing each flow through one parameterized helper with unambiguous return types.
- **Findings (4):** `F-056` (MINOR, `_reconciler_starting.py:204-257`), `F-109` (NOTE, `_reconciler_exit_and_lead.py:269-310`), `F-113` (NOTE, `_reconciler_watchdog.py:391-396`), `F-114` (NOTE, `_reconciler_watchdog_helpers.py:403-436`).
- **5-Whys / Root Cause:** Copy-paste growth across `_reconciler_*.py` modules without factoring helpers or renaming evolved return tuples.
- **Stable Fix:** `_enrich_labels_by_queries`, shared `_dispatch_hc_interrupt -> bool` (introduced in Wave 0 for `C-047`), `_qualify_watchdog_sender`/`_build_watchdog_report_message`, rename `_has_only_terminal_lead_runs` -> `_lead_run_status_flags` returning `NamedTuple LeadRunStatusFlags`.
- **Guardrails:** Unit tests covering both merge policies, all 3 interrupt routes, identical notice framing, and `NamedTuple` unpacking.
- **Dependencies:** Reuses Wave 0 `_dispatch_hc_interrupt`.

#### `INV-HUB-13` -- Unified HTTP Route & Dispatch Transaction Primitives *(P3 / Wave 3)*
- **Statement:** Request terminal-snapshot acquisition, file-plus-DB upsert with rollback, persistent-dispatch queuing, and locked gzip caching each live in one helper.
- **Findings (4):** `F-116` (NOTE, `delivery.py:174-185`), `F-117` (NOTE, `http.py:195-213`), `F-119` (NOTE, `routes/messages.py:249-265`), `F-121` (NOTE, `routes/teams.py:61-81`).
- **5-Whys / Root Cause:** Repeated inline endpoint ceremony lacking shared `hub/http.py` helpers.
- **Stable Fix:** `resolve_request_snapshot`, `save_file_then_upsert`, `_post_queued_dispatch`/`_queued_result`, and mandatory `gz_cache_lock` when `gz_cache` is supplied.
- **Guardrails:** Parameterized strict-identity test across all 3 snapshot routes, rollback tests, and gzip lock test.
- **Dependencies:** None.

---

### 4.2 CLI, Core & Non-Voice Python Tests (`INV-CLI-01` .. `INV-CLI-17` -- 82 Findings: 53 `F-xxx` + 29 `C-xxx`)

#### `INV-CLI-01` -- Typed, Injection-Safe Internal CLI Dispatch & Command Quoting *(P0 / Wave 0)*
- **Statement:** All internal dispatches into `team spawn` or `team teams launch` build argv solely through `_dispatch_cmds.py` with `validate_bead_id()`-checked identifiers, flags before `--`, positionals after `--`, and parser round-trip verification against `cli.build_parser()`; recovery commands quote via `shlex.join()`.
- **Findings (4):** `F-001` (**CRITICAL**, `commands/_spawn_cli.py:140`; dup `C-219`), `F-005` (MAJOR, CWE-88, `chains.py:311`; dup `C-001`), `F-037` (MINOR, `_runbook_ops.py:623-636`; dup `C-228`), `C-102` (MINOR, `commands/_move_session.py:468-485`).
- **5-Whys / Root Cause:** Three modules assembled/mutated raw `list[str]` argvs independently (`hub/wave.py` invented `--bead`, `chains.py` used `.insert(2/3, bead_id)`), zero canonical `validate_bead_id()` existed (`_BEAD_BRANCH_RE` permitted leading `-`), wave tests asserted mocked string lists instead of real `argparse`, and `_move_session.py` used `" ".join()`.
- **Stable Fix:** Add `src/herdr_team/core/identifiers.py:validate_bead_id()` (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`) enforced at ingestion (`ci_loop.py`, `hub/routes/webhooks.py`) and builders; tighten `_BEAD_BRANCH_RE`; extend `_dispatch_cmds.py:build_temp_spawn_cmd` / `build_team_launch_cmd` to take `bead_id`/`mode`/`no_worktree` with flags-before-`--`; delete hand-rolled `hub/wave.py` argv assembly and `chains.py:.insert`; persist `no_worktree` on wave automations (migration v37); replace `" ".join` with `shlex.join` (+ PowerShell-safe quoting on Windows).
- **Guardrails:** `tests/test_spawn_argv_and_trust.py` parsing generated argvs through `cli.build_parser().parse_args()`; webhook option-injection tests (`--bypass-permissions`, `--profile-markdown=...`); AST ban on raw `["spawn",`/`["teams", "launch",` outside `_dispatch_cmds.py`.
- **Dependencies:** `PR-W0-CORE` (`identifiers.py`, v37); unblocks `INV-CLI-02`.

#### `INV-CLI-03` -- Raw vs. JSON Subprocess Runners & Propagated Deadlines *(P0 / Wave 0)*
- **Statement:** Raw `hc exec` commands use `CompletedProcess` runners (never JSON-only runners); caller `timeout_sec` propagates to all local and remote `hc_exec` paths; claimed merge-queue rows always release/bounce on unexpected errors; send results return typed `SendResult` (not truthy raw tuples); remote Python trust snippets guard `hasattr(os, "fchmod")` and Windows locking.
- **Findings (5):** `F-010` (MAJOR, `merge_queue.py:352-359`), `F-008` (MAJOR, `handoffs.py:296-301` + sibling `merge_queue.py:166`; dup `C-249`), `F-033` & `F-034` (MINOR, `_merge_queue_bounce.py:135-136`), `F-041` (MINOR, `_worktree_trust.py:58`).
- **5-Whys / Root Cause:** `hub/context.py` bypassed `default_json_hc_runner` only for `hc read`, leaving `merge_queue.py` sending raw Git (non-zero exit / plain text) through JSON decoding and escaping `except WorktreeError` to wedge rows in `processing`; remote verification dropped `timeout=timeout_sec`; 3-tuple return from `invoke_hc_sender_result` evaluated truthy; `_SNIPPET_FILE_LOCK` missed `core/atomic_io.py`'s `os.fchmod` guard.
- **Stable Fix:** Add `adapt_hub_hc_runner_for_raw_exec` in `herdr.py` and thread `cmd_runner=ctx.cmd_runner` in `hub/runtime.py:334` and `hub/routes/merge_queue.py:162`; wrap `process_merge_queue_item` body in catch-all claim-release/bounce; unify `handoffs.py:run_verification_command` and `merge_queue.py:_run_integ_verification` onto `run_target_shell_command(..., timeout_sec=...)`; unpack `ok, _, _ = invoke_hc_sender_result(...)` and subclass `NamedTuple SendResult` with `__bool__ -> self.ok`; guard `hasattr(os, "fchmod")` + `msvcrt.locking` in `_worktree_trust.py`.
- **Guardrails:** Remote merge-queue test with `default_json_hc_runner` + forced exception never wedging `processing`; timeout-forwarding tests for both `handoffs.py` and `merge_queue.py`; failed-bounce `status == "queued"` test; Windows-simulated trust snippet test.
- **Dependencies:** Coordinates with `PR-W0-CLI-2` on `merge_queue.py`.

#### `INV-CLI-04` -- Config-Immune, Unambiguous Git Worktree & Ref Mutation Safety *(P0 / Wave 0)*
- **Statement:** Every destructive/merge Git status probe passes `--untracked-files=all --ignore-submodules=none` and fails closed on non-zero exit; every branch ancestry/merge/update uses `refs/heads/<name>`; ref/checkout mutations use atomic CAS `git update-ref` and pre-FF `HEAD` revalidation; `write_repo_files` runs inside its rollback `try:`.
- **Findings (8):** `F-004` (MAJOR, `_worktree_probe.py:249-250` + 9 sibling sites), `F-040` (MINOR, `_worktree_removal.py:40`), `F-064` (MINOR, `merge_queue.py:252-258`), `F-065` (MINOR, `merge_queue.py:533-540` `if` branch -- TOCTOU checkout switch), `F-103` (NOTE, `_worktree_merge.py:368`), `C-248` (MINOR, `merge_queue.py:533-540` `else` branch -- distinct from `F-065`, `team merge --queue --into` semantic inversion), `C-123` (MINOR, `_memory_upkeep_apply.py:207-214`), `C-125` (MINOR, `_repo_knowledge_git.py:400-435`).
- **5-Whys / Root Cause:** Raw `["git", ...]` invocations across 4 modules inherited `status.showUntrackedFiles=no`, omitted `refs/heads/` (tag shadowing), fell back to `git branch -f`, trusted cached `into_branch` across verification, coerced non-zero `git status` to clean + substring-matched `rel_path`, and placed `write_repo_files` outside `try:`.
- **Stable Fix:** Centralize `GIT_STATUS_PORCELAIN_ALL` / `run_git_status_porcelain` in `_worktree_probe.py` across all 10 sites (`_worktree_probe`, `_worktree_removal:546,550`, `merge_queue:213,385`, `_worktree_merge:96,191`, `_repo_knowledge_git:355`, `_memory_upkeep_apply:93,206`); add `qualify_local_branch_ref`; replace `git branch -f` with CAS `git update-ref refs/heads/<branch> <new> <old>`; revalidate `HEAD` & cleanliness pre-FF; enforce `require_checked_out_base=True` for `team merge --queue --into`; fail closed on non-zero/non-empty `git status` in upkeep; move `write_repo_files` inside `try:` (unlinking newly created files on rollback).
- **Guardrails:** `showUntrackedFiles=no` cleanup preservation test; tag-collision tests (`F-040`, `F-103`); concurrent branch push & checkout-switch tests (`F-064`, `F-065`); static check ensuring every `git status --porcelain` specifies `--untracked-files=all|no`.
- **Dependencies:** Runs after `PR-W0-CLI-1` (shared `merge_queue.py`); migration v37 optional `require_checked_out_base`.

#### `INV-CLI-13` -- Repository Containment & Non-Symlink File I/O Boundary *(P0 / Wave 0)*
- **Statement:** Every automated read, write, or auto-commit under `.agent/project/**/*.md` rejects symlink components at every ancestor (comparing against `real_repo`, never resolving both sides of a child symlink), and target repos must belong to `repo_contexts`.
- **Findings (3):** `C-117` (MAJOR, `_memory_upkeep.py:176-184`), `C-118` (MAJOR, `_memory_upkeep_apply.py:185-190,223`), `C-119` (MAJOR, `_memory_upkeep.py:404-411`).
- **5-Whys / Root Cause:** Upkeep rolled its own `Path` I/O instead of `_repo_knowledge_git`; double-dereferencing `.resolve()` on both sides defeated `relative_to()`; LLM-suggested `project_promotions[].repo` was never allowlisted.
- **Stable Fix:** Add `resolve_contained_project_doc(repo_dir, rel_path)` in `_repo_knowledge_git.py` (component-by-component `is_symlink()` check + `relative_to(real_repo / ".agent" / "project")` + `O_NOFOLLOW`), use in both `_gather_repo_contexts` and `_apply_doc_rewrite`, and allowlist `repo` against `{Path(rc["repo"]).resolve() for rc in repo_contexts}` at both proposal creation and apply time.
- **Guardrails:** Symlink read (`C-117`), symlink write (`C-118`), and unrelated-git-repo promotion (`C-119`) tests.
- **Dependencies:** Runs after `PR-W0-CLI-2` (`_repo_knowledge_git.py`, `_memory_upkeep_apply.py`).

#### `INV-CLI-14` -- Secret Redaction & Prompt Trust-Boundary Separation *(P0 / Wave 0)*
- **Statement:** All outbound external LLM requests pass through `session_conv.redact()` at the egress choke point; untrusted bead comments, handoffs, and retro `text_lines` are fenced via `core/untrusted.py` with `contains_untrusted=True`.
- **Findings (3):** `C-114` (MAJOR, `shepherd_copilot.py:47-53,120-131`), `C-115` (MINOR, `_agent_prompts.py:110-113`), `C-116` (MINOR, `_copilot_digest_retro.py:330-338`).
- **5-Whys / Root Cause:** `redact()` was called by `_summaries_llm.py` instead of centrally inside `post_chat_completion`/`_try_copilot_llm_json`; no shared `core/untrusted.py` existed, so callers concatenated raw untrusted comments into system instructions and outside `<untrusted_data>`.
- **Stable Fix:** Call `session_conv.redact()` inside `_try_copilot_llm_json` and `post_chat_completion`; fence `format_bead_current_state()` comments/handoffs (move out of trusted `--append-system-prompt`) and retro `text_lines` via Wave 0 `core/untrusted.py`, setting `contains_untrusted=True`.
- **Guardrails:** Capturing `http_client` test asserting zero `sk-`/`ghp_`/`Bearer` leaks; prompt-injection placement tests for spawn and retro.
- **Dependencies:** Shares `core/untrusted.py` with `INV-HUB-02`.

#### `INV-CLI-16` -- Ownership-Verified Transcript-to-Terminal Provenance Binding *(P0 / Wave 0)*
- **Statement:** `session_verified=True` requires owner-only non-symlink JSON runtime maps (`uid == getuid()`, mode `0o700`/`0o600`, PID match) or option-skipping argv parsing matching `build_harness_argv`; shared-cwd `claimed`/`blocked_cwds` sets compute across all host terminals *before* single-terminal filtering.
- **Findings (3):** `C-131` (MAJOR, `_summary_extract.py:35-85` + sibling `prompt_parsers/_jsonl_probes.py:335-370`), `C-132` (MAJOR, `summaries.py:331-345`), `C-133` (MAJOR, `_summary_extract.py:356-365`, `_herdr_harness.py:672-690`).
- **5-Whys / Root Cause:** Python readers omitted `herdr-session-map.ts`'s uid/mode/symlink/JSON checks; `summaries.py` narrowed `pool` before batch extraction; `_ext_find_codex_argv_tid` assumed session ID sat at `argv[idx+1]` instead of skipping `--no-daemon` and value flags.
- **Stable Fix:** Hardened shared Pi map reader used by both `_summary_extract.py` and `_jsonl_probes.py`; run `extract_terminal_batch` on full host terminal pool before target filtering; option-skipping Codex `resume` parser verified round-trip against `build_harness_argv()`.
- **Guardrails:** World-writable/symlink/plain-text map rejection tests; shared-cwd peer test; `build_harness_argv` -> `_ext_find_codex_argv_tid` round-trip test.
- **Dependencies:** None.

#### `INV-CLI-02` -- Fail-Before-Mutate Launch Preflight & Bound Checkpoint Integrity *(P1 / Wave 1)*
- **Statement:** Multi-step launchers validate execution dependencies, option preconditions, and explicit `--batch-id` scope `(bead_id, project, launch_key)` *before* creating beads or reusing slots; dry-run previews reuse `resolve_capability_policy()`; unknown `--on` with `--space` returns `unknown_space_machine` (exit 2).
- **Findings (4):** `F-003` (MAJOR, `_runbook_ops.py:642-659`), `F-036` (MINOR, `_runbook_ops.py:107-114`), `F-048` (MINOR, `commands/_teams_launch.py:466`), `C-254` (MINOR, `commands/spawn.py:248-260`).
- **5-Whys / Root Cause:** `_runbook_ops.py` straddled CLI (`HubClient`) and Hub (`HubStore` + `team_cli_runner`) without pre-mutation checks; explicit `--batch-id` skipped `launch_key`; `_agent_uses_worktree` checked `isinstance(g, tuple)` instead of `resolve_capability_policy`; `resolve_observer_machine_route` ran before `verify_explicit_herdr_space`.
- **Stable Fix:** Pre-mutation dependency check in `launch_runbook` before `bd_client.create_issue`; pass `ctx.team_cli_runner`-backed launcher from `hub/routes/runbooks.py` using `build_team_launch_cmd`; check `bead_id`/`project`/`launch_key` on explicit `--batch-id`; call `resolve_capability_policy(profile.groups)`; map unknown machine + `--space` to `unknown_space_machine` (exit 2).
- **Guardrails:** `POST /runbooks/{slug}/launch` tests (`lead`/`team`/`fanout` + missing-launcher 0-bead test); cross-bead batch resume test; list-form edit-group preview test.
- **Dependencies:** Wave 0 `INV-CLI-01` (`build_team_launch_cmd`).

#### `INV-CLI-05` -- Strict Canonical Identity, Ownership & Fail-Closed Scope Resolution *(P1 / Wave 1)*
- **Statement:** Bare IDs are local-core only; labels (`team.run`, `herdr.space`) must be verified against live canonical ownership; missing `project`, runtime fields (`harness`/`model`/`thinking`/`bypass_permissions`), or cross-ID fields (`target_run.bead_id == bead_id`) fail closed; headless fanout workers don't adopt Spaces; summary throttle caches gate on ownership match.
- **Findings (9):** `F-007` (MAJOR, `commands/stop.py:72-74`), `C-256` (MAJOR, `dispatch.py:128-149,172-179`), `F-031` (MINOR, `_herdr_space_adopt.py:217-219`; dupes `C-237`, `C-252`), `F-039` (MINOR, `_terminals_resolve.py:198-201`), `F-044` (MINOR, `commands/_move_preflight.py:128-129`), `F-067` (MINOR, `session_readers.py:576`), `C-255` (MINOR, `commands/_teams_launch.py:589-596`), `C-127` (MINOR, `shepherd_copilot.py:332-343`), `C-134` (MINOR, `_summaries_llm.py:478-490`).
- **5-Whys / Root Cause:** Legacy open-by-default fallbacks (bare suffix match, `""` project wildcard, label trust without live field, `and` instead of `or` in `enrich_runtime`, newest-in-cwd guess, unguarded cache reuse) survived the Absolute Machine Identity migration.
- **Stable Fix:** Delete bare-suffix fallback in `stop.py`; check live `space` field in `_space_has_live_terminal`; probe `hc_get` / fail closed on `""` project in `_terminals_resolve.py`; verify `_run_belongs_to_terminal` in `_move_preflight.py`; track `claimed_paths` and reject ambiguous unverified cwd fallback in `session_readers.py`; enrich if *any* requested runtime field is missing and treat `None` as mismatch in `dispatch.py`; pass `adopt_space=False` for non-lead fanout members; verify `target_run["bead_id"] == clean_bead_id` in triage; gate summary throttle cache on `_cached_ownership_matches`.
- **Guardrails:** 9 targeted regression tests covering cross-core stop, stale Space label, missing project, stale `team.run`, shared-cwd move ambiguity, `bypass_permissions=None` reuse, headless fanout, triage ID mismatch, and throttle ownership reset.
- **Dependencies:** None.

#### `INV-CLI-06` -- Indeterminate-Safe 3-Valued Lifecycle State Machines *(P1 / Wave 1)*
- **Statement:** Destructive/irreversible transitions (spawn rollback, mid-turn move, replacement launch, Space verification) distinguish `CONFIRMED_PRESENT` / `CONFIRMED_ABSENT` / `UNKNOWN`: transient probe failures preserve live/pre-existing state, and cutover requires confirmed source exit.
- **Findings (5):** `F-045` (MINOR, `commands/_move_session.py:51-53`), `F-046` (MINOR, `commands/_spawn_rollback.py:182-184`), `F-047` (MINOR, `commands/_spawn_rollback.py:254-274`), `F-051` (MINOR, `commands/move.py:176-182`), `C-238` (MINOR, `_herdr_space_adopt.py:128-136,237`; dup `C-253`).
- **5-Whys / Root Cause:** Two-valued `Optional`/`bool` probes collapsed `HerdrError`/timeouts into "absent", "idle", "killed", or "not found", and rollback didn't distinguish pre-existing directories from newly created ones.
- **Stable Fix:** `ProbeOutcome("live"|"absent"|"unknown")` in `_spawn_rollback.py` (preserving worktree/claim on `"unknown"`); track `wt_preexisting_dir` before `git worktree add`; append `probe_error` to `busy` in `wait_for_terminals_idle`; require `killed_terminal is True` or confirming `hc_get` before spawning replacement in `move.py`; return `space_verification_failed` (exit 1) when probes error in `_herdr_space_adopt.py`.
- **Guardrails:** Fault-injected `HerdrError` tests for all 5 paths.
- **Dependencies:** None.

#### `INV-CLI-07` -- Authoritative Bead/Handoff State & Truthful Reporting *(P1 / Wave 1)*
- **Statement:** Effective completion outcome, verification gate, stage labels, close status, and Hub handoffs stay mutually consistent and report *confirmed* mutations only.
- **Findings (5):** `F-006` (MAJOR, `commands/complete.py:427`), `F-032` (MINOR, `_merge_queue_bounce.py:22-29`), `F-035` (MINOR, `_merge_queue_bounce.py:329-334`), `F-049` (MINOR, `commands/merge.py:415-431`; dup `C-247`), `F-050` (MINOR, `commands/messaging.py:348-352`).
- **5-Whys / Root Cause:** Hub `POST /handoffs` had one `outcome` field so passing `req.outcome="done"` overwrote post-merge `"review"` downgrade; `finalize_merged_bead` and `messaging.py` reported intent instead of confirmed `bd` results; `--queue` dropped `--require-verification`; `_merge_queue_bounce.py` hand-rolled `_STAGE_LABELS`.
- **Stable Fix:** Pass `outcome=contract["outcome"]` + audit `requested_outcome=req.outcome` (`hub/core_repo.py` + `hub/routes/runs.py` in `PR-W1-HUB-2`); set `closed=True` and release lease only when `close_issue` succeeds; enforce `--require-verification` at enqueue on `merge --queue`; report `labeled_needs_human` + `label_error` honestly in `messaging.py`; adopt `core.stage_labels.strip_stage_labels` in `_merge_queue_bounce.py`.
- **Guardrails:** Integration test for reopened bead + `"done"` chain; failing `close_issue` / `add_label` tests; `--queue --require-verification --verify-cmd none` rejection test; AST ban on local `_STAGE_LABELS`.
- **Dependencies:** Coordinates with `PR-W1-HUB-2` (`requested_outcome`).

#### `INV-CLI-15` -- Optimistic Concurrency (CAS), Content-Addressed Approval IDs & Atomic Execution *(P1 / Wave 1)*
- **Statement:** Human-approved mutations (role upkeep, doc rewrites, held `repo_knowledge`, triage retry/reassign) bind to immutable item IDs and base digests/owners, verify CAS before mutating, promote before stripping source state, and treat indentation changes in Markdown as contradictions.
- **Findings (6):** `C-120` (MAJOR, `_memory_upkeep_apply.py:272` + `hub/store_state.py:324-354`), `C-121` (MAJOR, `_memory_upkeep_apply.py:272-302`), `C-122` (MAJOR, `_memory_upkeep.py:511-515` + `hub/store_copilot.py:65-69,240-270,571-600`), `C-124` (MAJOR, `repo_knowledge.py:140-156,424`), `C-128` (MAJOR, `_copilot_triage.py:488-490,521-525`), `C-126` (MINOR, `_repo_knowledge_md.py:368-384`).
- **5-Whys / Root Cause:** Proposals captured *T0* snapshots while execution ran at *T1* with unconditional writes, resetting `doc-1..N` IDs with in-place payload overwrite, stripping role memory before confirming promotions, omitting `run_id` / using `force=True` on triage release, and stripping indentation before diffing.
- **Stable Fix:** `expected_memory_md` CAS in `store_state.py:upsert_agent_state`; run all `promote_project_knowledge` calls before overwriting role memory (hold on any non-committed promotion); content-addressed `sha256(repo, rel_path, original_md)[:12]` IDs + supersede (not in-place mutate) pending `memory_upkeep` in `store_copilot.py`; persist and check `base_sha256` on held `repo_knowledge`; pass `expected_run_id` and `expected_assignee` (`force=False`) in `_copilot_triage.py`; preserve leading indentation in `detect_contradiction`.
- **Guardrails:** 6 conflict/dirty-repo/stale-pass/indentation regression tests.
- **Dependencies:** Runs after `PR-W0-HUB-3` (`store_copilot.py`).

#### `INV-CLI-17` -- Server-Enforced Per-Recipient FIFO Message Ordering *(P1 / Wave 1)*
- **Statement:** CLI drain and direct-send pending checks query FIFO-ordered, recipient-scoped Hub endpoints backed by `INV-HUB-16`'s transactional predecessor check.
- **Findings (2):** `C-230` (MAJOR, `commands/messages.py:110`), `C-250` (MINOR, `commands/messaging.py:198`).
- **5-Whys / Root Cause:** Both CLI commands reused UI-oriented DESC-truncated `GET /messages?limit=...` before sorting/filtering locally.
- **Stable Fix:** Use `order="asc"` in `drain_local_messages_once` and `to_addr=canonical_to, limit=1` in `_recipient_has_pending_messages`, relying on Wave 0 `INV-HUB-16`'s transactional `claim_message(require_fifo=True)` guard.
- **Guardrails:** `--limit 1` oldest-first drain test (`C-230`) and 501-message backlog send test (`C-250`).
- **Dependencies:** Wave 0 `INV-HUB-16` (`store_messages.py` + `routes/messages.py`).

#### `INV-CLI-08` -- Lossless Structured Event Persistence & Window/Dedup Accuracy *(P2 / Wave 2)*
- **Statement:** Extracted CI `check_run` metadata persists structurally in `ci_info_json` (never re-parsed from truncated display previews); digest respects empty time windows; retro deduplicates on normalized body with distinct titles.
- **Findings (4):** `F-043` (MINOR, `ci_loop.py:420-425`), `F-029` (MINOR, `_copilot_digest_retro.py:111-112`), `F-030` (MINOR, `_copilot_digest_retro.py:295-303`), `F-105` (NOTE, `ci_loop.py:344-349`).
- **5-Whys / Root Cause:** Admission discarded structured `ci_info` and truncated `payload_preview` to 4KB; digest had `or recent_msgs[:15]`; retro keyed titles only on `bead_id`; dead params lingered.
- **Stable Fix:** Store/read nullable `ci_info_json` (migration v37) with preview fallback only for legacy rows; drop `or recent_msgs[:15]`; deduplicate retro bodies with distinct stable titles; remove unused `ci_info`/`max_retries` params on `_escalate_ci_failure`.
- **Guardrails:** `>8KB` GitHub `check_run` round-trip test; empty-1h digest test; 2-distinct + 1-dup retro rules test.
- **Dependencies:** Migration v37 (`PR-W0-CORE`).

#### `INV-CLI-09` -- Catalog Validation Parity & Bounded Resource Lifecycle *(P2 / Wave 2)*
- **Statement:** `list_agents` enforces `profile.slug == md_file.stem` identically to `load_agent`; tar validation streams headers before enforcing caps; `session_writers.py:create_excl` always closes `fd` in `finally:`.
- **Findings (3):** `F-042` (MINOR, `agents.py:633-656`), `F-100` (NOTE, `_mod_installer.py:102-103` + `_upgrade_server_scripts.py:225`), `C-101` (MINOR, `session_writers.py:163-174`).
- **5-Whys / Root Cause:** Validation wasn't shared in `_load_validated_agent_file`; `tf.getmembers()` materialized before cap check; `return` inside `try:` bypassed `else: os.close(fd)`.
- **Stable Fix:** Shared `_load_validated_agent_file` recording `malformed` diagnostics; incremental `enumerate(tf, 1)` pre-scan; `finally: os.close(fd)` in `create_excl`.
- **Guardrails:** Mismatched-slug shadowing test; generator >10,000-member abort test; 20x FD-count stability test.
- **Dependencies:** None.

#### `INV-CLI-12` -- Non-Vacuous, Hermetic Python Verification & AST Gates *(P2 / Wave 2)*
- **Statement:** AST layering gates resolve package-level submodule imports; shim logs preserve space-containing paths via NUL delimiters; offline tests never invoke real `hc`; rollback tests execute the real script and assert `rolled_back is True`; webhook fixtures reuse `tests/_hub_fixtures.py`.
- **Findings (5):** `F-070` (MINOR, `tests/test_architecture_hygiene.py:96-104`), `F-071` (MINOR, `tests/test_install_scripts.py:265-268`), `F-076` (MINOR, `tests/test_upgrade_command.py:446`), `F-077` (MINOR, `tests/test_upgrade_command.py:941-942`; dupes `C-182`, `C-268`), `F-125` (NOTE, `tests/test_ci_loop_and_chains.py:31-47`).
- **5-Whys / Root Cause:** Incomplete AST walking, space-splitting shell logs, missing `hc_runner` fake, broad `"healthz" in payload_text` mock match causing vacuous pass, copied fixtures.
- **Stable Fix:** Resolve `f"{base_mod}.{alias.name}"` in `test_import_direction_layering`; NUL-delimited `mv` shim logs; inject recording `hc_runner` (+ optional `conftest.py` real-`hc` trap); execute real `REMOTE_SWAP_SCRIPT` in `F-077` asserting `out["rolled_back"] is True` and `out["rollback"]["ok"] is True`; import helpers from `tests._hub_fixtures`.
- **Guardrails:** Synthetic AST meta-test; `TMPDIR` with spaces; `PATH` without `hc`.
- **Dependencies:** Pairs directly with `INV-OPS-09` verification.

#### `INV-CLI-10` -- Single-Source Shared Primitives & Canonical Facade Delegation *(P3 / Wave 3)*
- **Statement:** Model argv parsing, UTC ISO helpers, message ack payload building, TOML string encoding, `HubTransport.handle_response`, and `MessagesClient.retarget_delivery` each have exactly one definition.
- **Findings (6):** `F-038` (MINOR, `_runtime_fingerprint.py:172-185`), `F-096` (NOTE, `_delivery_helpers.py:25-44`), `F-097` (NOTE, `_delivery_helpers.py:403-419`), `F-098` (NOTE, `_herdr_harness.py:12-40`), `F-099` (NOTE, `_hub_client_ops.py:530-539`), `F-124` (NOTE, `hub_client.py:102-107`).
- **5-Whys / Root Cause:** Incremental splits copied helpers; name-specific regex hygiene checks missed renamed copies.
- **Stable Fix:** Unified `extract_model_arg`; import `core.time`; `_build_ack_payload`; import `config._toml_str`; delete `ResourcesClient.retarget_delivery`; extract `HubTransport.handle_response`.
- **Guardrails:** Expanded `tests/test_architecture_hygiene.py` checks on TOML escapers, UTC helpers, and facade owner.
- **Dependencies:** None.

#### `INV-CLI-11` -- Zero Dead Re-Exports, Vestigial Surfaces & Accurate Docs *(P3 / Wave 3)*
- **Statement:** No zero-caller aliases, private `# noqa: F401` re-exports outside `__all__`, inert constants, misleading dead helpers, nested inline lambdas, or inaccurate pagination wording.
- **Findings (7):** `F-066` (MINOR, `session_conv.py:184-186`), `F-068` (MINOR, `worktrees.py:30-33`), `F-101` (NOTE, `_runbook_extract.py:36-39`), `F-102` (NOTE, `_terminal_helpers.py:97-106`), `F-104` (NOTE, `activity.py:63-65`), `F-106` (NOTE, `commands/assign.py:312-323`), `C-257` (NOTE, **doc-only**, `beads.py:204,501-515` -- paginating past 1,000 issues is intentional/required; do NOT remove pagination).
- **5-Whys / Root Cause:** Splits kept defensive compatibility shims without a dead-code sweep.
- **Stable Fix:** Delete dead `merge()`, 4 private re-exports, `_sanitize_slug`, `infer_local_machine_for_snapshot`, 3 inert constants; extract `_format_assign_result`; **doc-only** update clarifying `"single ... page"` -> `"page size 1,000"` in `.agent/project/REF/REF-Herdr-Flock-Architecture-Invariants.md:301` and `CHANGELOG.md:67` (preserving multi-page pagination).
- **Guardrails:** Hygiene check rejecting private `# noqa: F401` absent from `__all__` + full pytest/ruff.
- **Dependencies:** None.

---

### 4.3 Desktop UI & Mods (`INV-UI-01` .. `INV-UI-14` -- 61 Findings: 32 `F-xxx` + 22 `u6` + 7 `u5`)

#### `INV-UI-01` -- Secret-Safe Transport & Diagnostic Logging Boundary *(P0 / Wave 0)*
- **Statement:** No credential-bearing URL component (userinfo, query, fragment, or secret webhook path) and no quoted or unquoted credential key-value pair (including JSON `"key":"value"`) may appear in `client.log.jsonl`, `diag_log.js` ring buffers, Python `diag_log.py` logs, or timeout `Error.message` strings.
- **Findings (2):** `F-002` (MAJOR, CWE-532, `views/helpers/escalation.js:281-286`), `C-200` (MINOR, CWE-532, `diag_log.js:14` `SECRET_KV_RE`; **same gap in `src/herdr_team/core/diag_log.py:35` `_SECRET_KV_RE`**).
- **5-Whys / Root Cause:** `requestWithTimeout` passed raw `url` into both `recordDiagEvent` and `withTimeout` labels while `sanitizeDiagUrl` kept paths; `SECRET_KV_RE` in both JS and Python failed whenever quotes separated a JSON key from `:` (e.g. `formatCliError`'s `JSON.stringify` output).
- **Stable Fix:** Add `sanitizeDiagUrl(raw, { redactPath })` + quote-aware escaped-value `SECRET_KV_RE` (preserving quote balance) + capability-webhook path scrubbing in **both** `diag_log.js` and `core/diag_log.py`; compute one `safeDiagTarget` in `client_transport.js:requestWithTimeout` used for both `recordDiagEvent` and `withTimeout` labels; pass `redactUrlPath: true` from `dispatchEscalationWebhook`.
- **Guardrails:** `tests/test_mod_diag_log.mjs` (Slack webhook 404/timeout/slow-200 + JSON-quoted/escaped secrets) + matching `core/diag_log.py` test + static check forbidding raw `${url}` in `withTimeout` labels.
- **Dependencies:** Coordinates `core/diag_log.py` with `PR-W0-CORE`.

#### `INV-UI-10` -- Exact Target-Identity Pinning Across Confirm, Claim & Action *(P0 / Wave 0)*
- **Statement:** Destructive, delivery, or merge actions pin exact immutable entity ID(s) and post-claim recipients -- never re-querying `--all --yes`, sending to pre-claim `msg.to_addr`, or preferring `mqByBead[beadId]` over exact `linkedRun.id`.
- **Findings (3):** `C-184` (MAJOR, `views/temps.js:428-505`), `C-185` (MAJOR, `views/helpers/queue.js:459-504`; dup `C-232`), `C-187` (MAJOR, `views/overlays/review_cockpit.js:327-331`).
- **5-Whys / Root Cause:** Temps stored `skippedDirtyCount` instead of run IDs; local queue resolved recipients pre-claim without verifying `claimed.to_addr`; Cockpit checked parent `mqByBead[beadId]` before child `linkedRun.id`.
- **Stable Fix:** Persist `skippedDirtyRunIds` (backed by `skipped_unmerged_ids` from `commands/clean.py`) and iterate `clean <run_id> --yes --json`; verify `claimed.to_addr` post-claim in `queue.js` (releasing back to `queued` with `consume_attempt: false` on mismatch, plus `expected_to_addr` in Hub `claim_message`); invert Cockpit lookup to match `q.run_id === linkedRun.id` first and validate inside `triggerCockpitQueueAction`.
- **Guardrails:** `tests/test_mod_temps_cleanup.mjs`, `tests/test_mod_inbox_queue_delivery.mjs`, `tests/test_mod_review_cockpit.mjs`.
- **Dependencies:** Pairs with `INV-HUB-16` (`C-043`) and `commands/clean.py`.

#### `INV-UI-14` -- Fail-Closed Remote File Save, Atomic Transfer & Target Binding *(P0 / Wave 0)*
- **Statement:** Staged remote saves abort on `!st.ok` or missing `expectedSha256`; `(machine, path, loadedText, sha256, editorState)` mutate atomically on confirmed load (never before discard confirmation or completion); `saveFile` blocks while `loading`; save completion sets `dirty = editorValue !== savedText`; download/upload re-check `isCancelled()` post-SHA-256 and use atomic no-clobber `ln` when `!overwrite`.
- **Findings (6):** `C-144` (MAJOR, `remote-files/transfer.js:455-468`; dup `C-240`, calibrated from proposed CRIT), `C-145` (MAJOR, `remote-files/body_views.js:45-53`), `C-146` (MAJOR, `remote-files/main.js:419-424`), `C-147` (MAJOR, `remote-files/main.js:390-396`), `C-148` (MINOR, `remote-files/transfer.js:679`), `C-149` (MINOR, `remote-files/transfer.js:663-680`).
- **5-Whys / Root Cause:** `if (st.ok)` turned stat errors into unconditional overwrites; loose mutable `machine`/`path` fields changed before confirmation/load; `dirty` cleared unconditionally post-save; transfer finalization ran `mv -f` without post-hash cancel check or non-clobber semantics.
- **Stable Fix:** Fail closed on `!st.ok` or existing-without-`expectedSha256` (`withHash: true` whenever `st.exists`); pass `machineOverride`/`pathOverride` into `loadRemote` committing only on confirmed success; guard `saveFile` on `!this.loading && (this.dirty || forceOverwrite)`; recompute `this.dirty = curVal !== newText` guarded by matching `(machine, path)`; re-check `isCancelled()` after SHA-256; finalize `!overwrite` via POSIX `ln -- "$tmp" "$dest" && rm -f -- "$tmp"` returning `{ ok: false, exists: true }` on `EEXIST`.
- **Guardrails:** Six regression tests in `tests/test_mod_remote_files.mjs` covering stat failure, empty baseline, cancel host switch, in-flight edit, save-while-loading, concurrent destination creation, and cancel-during-hash.
- **Dependencies:** None.

#### `INV-UI-08` -- Non-Vacuous JS Test Harnesses & 12-View Perf Gates *(P1 / Wave 1 -- FIRST)*
- **Statement:** `env.flushSpawns()` fails on unexpected rejections (opt-in `{ allowRejections: true }`) and exposes non-resetting `env.totalSpawns`; transfer boundary/corruption tests call production ops with equal-length mismatched hashes; render perf gate checks node budgets on all 12 views (+ `renderSidebar(bySpace)`).
- **Findings (5):** `F-069` (MINOR, `tests/_herdr_loader.mjs:689-693`), `F-072` (MINOR, `tests/test_mod_bulk_select.mjs:480-484`), `F-073` (MINOR, `tests/test_mod_remote_files.mjs:170-178`), `F-074` (MINOR, `tests/test_mod_remote_files.mjs:288`), `F-075` (MINOR, `tests/test_mod_render_perf_indexes.mjs:1234-1235`).
- **5-Whys / Root Cause:** Fail-open `Promise.allSettled` hid errors across 867 call sites; queue array doubled as counter; test copied chunker; size mismatch short-circuited SHA-256; `assertFfiBudget` checked `countNodes` on only 2 of 12 views.
- **Stable Fix:** Rethrow rejections in `flushSpawns` + track `env.totalSpawns`; assert `spawns.length === 0` before flush and `totalSpawns === 0` after; test `uploadLocalFile`/`downloadRemoteFile` at `[0, CHUNK_SIZE, CHUNK_SIZE + 1]` and equal-length `8388609` corrupted SHA; check `0 < countNodes <= maxNodes` across all 13 invocations.
- **Guardrails:** Full `node --test tests/test_mod_*.mjs && uv run pytest tests/test_mod_js.py` after flipping default.
- **Dependencies:** Land first in Wave 1 before touching UI runtime code.

#### `INV-UI-11` -- Complete, Un-Truncated Pending Work Sets in Hub Snapshots *(P1 / Wave 1)*
- **Statement:** Pending local queue messages (`queued`/`delivering`) and `held` webhook events are unioned unconditionally in `GET /snapshot` (matching `runs`/`questions`), and Desktop sorts queued items by `(created_at, id)` using `<`/`>`.
- **Findings (2):** `C-186` (MAJOR, `lifecycle_queue.js:233-237`; dup `C-231`), `C-234` (MAJOR, `views/helpers/attention_collect.js:171-185`).
- **5-Whys / Root Cause:** `store_core.py:snapshot_state` capped `messages` (200) and `webhook_events` (100) by descending history instead of unioning active/held rows; `claim_message` ignored earlier `queued` rows.
- **Stable Fix:** Server unions live in Wave 0 `INV-HUB-16` (`store_core.py`, `store_messages.py`, `store_webhook_events.py`); Desktop adds `(created_at, id)` plain `<`/`>` tie-breaker in `lifecycle_queue.js`.
- **Guardrails:** `>200` messages / `>100` webhooks Hub + Desktop tests.
- **Dependencies:** Wave 0 `INV-HUB-16`.

#### `INV-UI-05` -- Resilient Transport Isolation, SSE Catch-Up & Single-Authority Refresh *(P1 / Wave 1)*
- **Statement:** A hung `bd` request never marks `team-hub` offline or drops settled hub snapshots; SSE revisions arriving mid-flight latch monotonically into `_pendingSseRevision`; malformed HTTP 200 JSON throws `invalid_json`; late SSE `dial()` sockets close; timeout constants, `bumpDataVersion()`, and synchronous `requestHubRefresh(view)` are single-authority.
- **Findings (8):** `C-188` (MAJOR, `client_refresh.js:213-216`), `C-189` (MAJOR, `client_refresh.js:632-642`), `C-201` (MINOR, `client_transport.js:156-164`), `C-202` (MINOR, `sse_client.js:209-216`), `F-015` (MINOR, `client_refresh.js:562-565`), `F-089` (NOTE, `lifecycle.js:173-174`), `F-090` (NOTE, `main.js:354-358`), `F-091` (NOTE, `views/automations/index.js:225-231`).
- **5-Whys / Root Cause:** Outer `withTimeout(Promise.allSettled(...), 25000)` was shorter than one 30.25s `bd` GET+retry; `_pendingSseRevision` was never written; `data ?? {}` swallowed HTML proxy pages; `withTimeout(dial())` dropped late sockets; hardcoded `25000`/`26000` and ~90 inline refresh copies accrued.
- **Stable Fix:** (`PR-W1-UI-1a`) Latch `_pendingSseRevision = Math.max(...)` before returning `snapshotInFlight`; per-task `withTimeout` inside `Promise.allSettled` + capped retry budget; throw `invalid_json` on non-empty unparseable 200; close late-resolving `dialPromise` sockets; export `REFRESH_OVERALL_TIMEOUT_MS` / `REFRESH_EVICT_GRACE_MS` and track `inFlightTimeoutMs`. (`PR-W1-UI-1b`) Replace 4 inline `DATA_VERSION` bumps with `bumpDataVersion()` and ~90 fake-async `refreshHubAfterMutation` copies with synchronous `requestHubRefresh(view)`.
- **Guardrails:** `test_mod_connection_resilience.mjs`, `test_mod_transport.mjs`, `test_mod_sse_events.mjs`, `test_mod_request_timeouts.mjs`, plus `test_architecture_hygiene.py`.
- **Dependencies:** Runs after `PR-W1-UI-TEST`.

#### `INV-UI-04` -- Explicit, Escaped & Normalized Cross-Boundary Desktop Contracts *(P1 / Wave 1)*
- **Statement:** Durable Hub targets normalize via `hubDurableRequest`; `--on local` passes explicitly (`"default"` stays distinct); arbitrary `team send` text follows `--`; `Steer` passes `--mode steer`; Windows `browserOpenCommand` uses discovered `pwsh`/`powershell` `runtimeBin`.
- **Findings (5):** `C-227` (MAJOR, `views/overlays/runbook_launch.js:90-108`), `F-014` (MINOR, `client_actions_studio.js:331`), `C-191` (MINOR, `views/room/composer.js:185-193`), `C-192` (MINOR, `views/overlays/review_cockpit_actions.js:210-216`), `C-180` (MINOR, `herdr/mods/port-forward/logic.js:151-159`).
- **5-Whys / Root Cause:** Ad-hoc wrapper calls bypassed `hubDurableRequest`, collapsed 3-state machine semantics, omitted `--` and `--mode steer`, and hardcoded `"powershell"` instead of forwarding `findSupervisorRuntime`'s `runtime.bin`.
- **Stable Fix:** Route `previewRunbook`/`launchRunbook` through `hubDurableRequest`; pass `--on local` for explicit `"local"` and separate cache keys in `model_picker.js`; share `buildTeamSendArgs({ ..., mode })` with flags-before-`--` in both `composer.js` and `review_cockpit_actions.js` (`mode: "steer"`); thread `runtimeBin` into `browserOpenCommand` (including the reusable-forward fast path in `link.js:406-412`).
- **Guardrails:** Tests in `test_mod_runbooks.mjs`, `test_mod_models.mjs`, `test_mod_room_focus_resilience.mjs` (+ Python `parse_args` round-trip), `test_mod_review_cockpit.mjs:350`, `test_mod_port_forward.mjs`.
- **Dependencies:** Pairs with `INV-CLI-02` (`_runbook_ops.py` pre-mutation validation).

#### `INV-UI-12` -- Race-Free Optimistic/Detached UI State & Tiered Cache Coherence *(P1 / Wave 1)*
- **Statement:** Key-migrating UI locks release the *current* migrated key; detached async completions guard drawer writes on `drawerTargetBeadId === beadId`; `TeamClient.deleteBead` updates `_beadCache` directly.
- **Findings (3):** `C-190` (MAJOR, `views/room/composer.js:53-56`), `C-194` (MAJOR, `lifecycle.js:371-386`), `C-193` (MINOR, `views/overlays/dialogs.js:737-743`).
- **5-Whys / Root Cause:** Primitive string key captured across `syncComposerTargetState` migration; `done` branch omitted the `review` branch's `drawerTargetBeadId` guard; cache invalidation pushed onto overlay instead of `TeamClient.deleteBead`.
- **Stable Fix:** Mutable `{ key }` lock ref handle (`acquireComposerSendLock`) updated during migration; `isDrawerOnBead(view, beadId)` guard in `lifecycle.js:372,376,383`; call `recordConfirmedBeadDelete(this, beadId)` inside `client_actions.js:deleteBead`.
- **Guardrails:** Mid-send identity-discovery test (`C-190`), detached drawer-switch test (`C-194`), closed-bead delete + open-only poll test (`C-193`).
- **Dependencies:** Runs after `PR-W1-UI-TEST`.

#### `INV-UI-03` -- Exact Ownership Verification for Async-Spawned Local/SSH Resources *(P1 / Wave 1)*
- **Statement:** Async polling loops verify strict ownership (`ssh` child PID owns `127.0.0.1:<local_port>` + post-probe liveness; shell matches `wantMachine` AND `targetFolder`), never falling back to anonymous port probes, `|| pool[0]`, or `|| addedAll[0]`.
- **Findings (3):** `F-013` (MINOR, `port-forward/forward.py:222-225` + `forward.ps1:359-363`), `C-195` (MINOR, `views/room/tabs.js:83-91`), `C-196` (MINOR, `views/shells/actions.js:253-259`).
- **5-Whys / Root Cause:** Optimistic first-candidate fallbacks hid slow spawns by stealing unrelated concurrent listeners or terminals.
- **Stable Fix:** Platform-native listener-PID ownership (`/proc`, `lsof`, `Get-NetTCPConnection`/`netstat`) + post-probe `ssh_proc` liveness check in both `forward.py` and `forward.ps1`; delete `|| pool[0]` and `|| addedAll[0]` so polling waits for exact `(folderOk && machOk)`.
- **Guardrails:** `tests/test_port_forward.py` (competing listener + post-probe exit + PS1 parity) and `tests/test_mod_room_shells.mjs`.
- **Dependencies:** None.

#### `INV-UI-02` -- Complete & Attributed UI/Transport Error Observability *(P2 / Wave 2)*
- **Statement:** Shared async wrappers log real failure keys (`itemKey`, not slot names), `createAsyncHydrator` never silently swallows throws, and `inspectRunDiffBundle` sets `ok: false` when `git diff` fails even with partial `statusPorcelain`.
- **Findings (3):** `F-021` (MINOR, `views/ui.js:306-308`), `F-022` (MINOR, `views/ui.js:354-359`), `C-198` (MINOR, `client_transport.js:761-779`).
- **5-Whys / Root Cause:** Helpers traded typed error attribution for non-blocking/partial-output convenience.
- **Stable Fix:** Log `hydrate_error` with `target: key`; pass `diagKey: itemKey` into `runWithLock`; return `{ ok: false, rawDiff: "", statusPorcelain, error: lastError }` on `lastError && !rawDiff` (rendering error banner alongside partial status).
- **Guardrails:** Tests in `test_mod_ui_hydration_and_races.mjs`, `test_mod_diag_log.mjs`, `test_mod_review_cockpit.mjs`.
- **Dependencies:** Uses `diag_log.js` (`INV-UI-01`).

#### `INV-UI-06` -- Acyclic JS DAG, Single-Source Registries & Mirror Parity *(P2 / Wave 2)*
- **Statement:** `herdr/mods/team/**/*.js` forms a strict acyclic DAG; slug regexes, stage labels, and `resolveRunExecTarget` live in single definitions; Studio saves and deletes maintain `.herdr-team-sync-manifest.json` parity (no orphaned local files).
- **Findings (6):** `F-083` (NOTE, `client_actions_studio.js:8`), `F-084` (NOTE, `client_actions_studio.js:182-197`), `F-086` (NOTE, `client_optimistic.js:10-17`), `F-087` (NOTE, `client_transport.js:5`), `F-088` (NOTE, `client_transport.js:538-556`), `C-235` (MINOR, `client_actions_studio.js:46-70`).
- **5-Whys / Root Cause:** No JS import-DAG or registry hygiene gate existed; Studio bypassed Python `_sync.py`'s manifest with 4 copy-pasted mirror writes (`saveRunbook` dropped slug check; delete left orphans loaded by `spawn.py:158`).
- **Stable Fix:** Extract `views/helpers/git_refs.js` (`isValidBranchName`, `resolveRunExecTarget`); centralize regexes + stage labels in `constants.js`; unify `_upsertAndMirror` validating `targetSlug` and syncing via `team {agents,teams,runbooks} sync --json` (or updating the manifest atomically + deleting local file on `delete*`).
- **Guardrails:** `test_team_mod_js_import_graph_is_acyclic_and_layered()` + `test_team_mod_js_single_definition_registries()` in `test_architecture_hygiene.py`; `../escape` slug test; empty-machine parity test; save->delete orphan test (`C-235`).
- **Dependencies:** Coordinates with `src/herdr_team/commands/_sync.py`.

#### `INV-UI-13` -- Grammar-Safe, Lossless Parsing & Serialization *(P2 / Wave 2)*
- **Statement:** Unified diffs track hunk line counts before matching file headers; `extra_args` round-trips through a quote-preserving codec (leaving untouched `extra_argsOrig` verbatim).
- **Findings (2):** `C-197` (MINOR, `views/helpers/git_diff.js:110-124`), `C-199` (MINOR, `views/agent_editor/form.js:139-142`).
- **5-Whys / Root Cause:** Flat prefix matching ran inside hunks; `join(" ")`/`split(/\s+/)` corrupted quoted/multi-word arguments even on unrelated auto-saves.
- **Stable Fix:** Track `(remOld, remNew)` from `@@ ... @@` and guard `--- `/`+++ `/`rename to `/`Binary files ` on `!curHunk`; add `formatArgvText`/`parseArgvText` + `extraArgsDirty` check preserving `extraArgsOrig`.
- **Guardrails:** SQL `-- ` / `++ ` diff test (`C-197`) and quoted-whitespace `extra_args` round-trip test (`C-199`).
- **Dependencies:** None.

#### `INV-UI-07` -- Pruned, Semantically Truthful `TeamClient` APIs *(P3 / Wave 3)*
- **Statement:** Remove superseded wrappers, dead polymorphic branches, and ignored `project` parameters from `TeamClient`.
- **Findings (3):** `F-081` (NOTE, `client.js:535-542`), `F-082` (NOTE, `client.js:691-702`), `F-085` (NOTE, `client_actions_studio.js:250-256`).
- **5-Whys / Root Cause:** Migration PRs left legacy signatures behind for minimal diff.
- **Stable Fix:** Delete `_fetchPaginatedBdItems`/`fetchAllBeads`/`fetchAllBeadsCompat`; simplify `reconcileSnapshot` and `getAgentState(agent, opts = {})`; update `test_mod_bead_detail_and_gates.mjs:536` and `views/memory.js:284`.
- **Guardrails:** Updated tests + hygiene check banning reappearance.
- **Dependencies:** None.

#### `INV-UI-09` -- Explicit UI Variant Contracts & Automated JS Static Hygiene *(P3 / Wave 3)*
- **Statement:** Mutually exclusive UI variants use named options or string tone enums; multi-branch styling uses flat `if/else if`/`switch`; `herdr/mods/**/*.js` has zero unused imports and zero identical ternary arms.
- **Findings (10):** `F-016` (MINOR, `agent_editor/form.js:27-28`), `F-017` (MINOR, `automations/index.js:7`), `F-018` (MINOR, `automations/index.js:637-639`), `F-019` (MINOR, `config/index.js:71-83`), `F-020` (MINOR, `inbox/everyone_feed.js:234-245`), `F-078` (NOTE, `remote-files/body_views.js:105-118`), `F-079` (NOTE, `remote-files/paths.js:104-105`), `F-080` (NOTE, `remote-files/ui_parts.js:21`), `F-092` (NOTE, `helpers/timeline.js:173-194`), `F-093` (NOTE, `views/ui.js:34-42`).
- **5-Whys / Root Cause:** Absence of JS linting plus `MAX_FUNCTION_LINES = 150` encouraged dense nested ternaries and positional boolean wrappers.
- **Stable Fix:** Remove `edBtn`; convert `statusPill` to `tone = "neutral"`; extract flat `resolveActiveTitle`, `fileKindLabel`, `resolveBtnColors`, single `switch (subEvent)`, and hoisted `isInFlight`; drop unused `makeSleepOpts`, redundant `startsWith("/")`, and dead `active ? t.foreground : t.foreground`.
- **Guardrails:** Add zero-dependency `test_js_no_unused_named_imports()` and `test_js_no_identical_ternary_arms()` in `tests/test_code_hygiene.py`.
- **Dependencies:** None.

---

### 4.4 Ops, Deploy, Packaging, Plugins, Agents & Test Fixtures (`INV-OPS-01` .. `INV-OPS-18` -- 46 Findings: 10 `F-xxx` + 25 `u5` + 11 `u4`)

#### `INV-OPS-08` -- Single Exclusive Host-Wide `deploy.lock` *(P0 / Wave 0)*
- **Statement:** Every hub deploy/upgrade entry point acquires `~/.local/state/herdr-team/deploy.lock` (`flock`/`fcntl.flock`) **before** creating, wiping, or mutating any staging tree, backup, `live_dir`, `uv` env, or unit, and stages into unique per-run `herdr-team-src.new-<stamp>-<pid>`.
- **Findings (2):** `C-153` (MAJOR, `scripts/deploy.sh:70-72`; dup `C-244`), `C-154` (MAJOR, `_upgrade_server_scripts.py:496-497`; dup `C-243`).
- **5-Whys / Root Cause:** Locking was bolted onto the middle shell step after staging wiped shared `.new`, and both Python swap engines omitted `fcntl.flock` entirely despite docs claiming otherwise.
- **Stable Fix:** Single deterministic `~/.local/state/herdr-team/deploy.lock` acquired non-blocking (`LOCK_EX | LOCK_NB` -> `deploy_in_progress`) at the start of the canonical swap engine (`INV-OPS-09`); stage to `herdr-team-src.new-${STAMP}-$$`.
- **Guardrails:** Contention tests holding `LOCK_EX` against `deploy_hub_swap.sh`, `execute_systemd_hub_swap`, and `REMOTE_SWAP_SCRIPT`.
- **Dependencies:** Prerequisite for `INV-OPS-09`.

#### `INV-OPS-09` -- Unified Stop-First Transactional Hub Swap & Verified DB Rollback *(P0 / Wave 0)*
- **Statement:** One canonical pure-stdlib swap/rollback engine executes: lock -> preflight/stage -> snapshot prior `uv` wheel venv if packaged -> **stop unit** -> **quiesced SQLite backup + `schema_before`** -> swap/`uv --editable --force --reinstall-package herdr-team`/provenance/restart/`/healthz` **all inside one `try/except BaseException`** -> rollback copying backup to temp + fsync + verifying **before** unlinking `-wal`/`-shm` + atomic `os.replace` -> gate restart and `rollback_ok` strictly on logical AND of DB/code/uv/restart/healthz/provenance.
- **Findings (8, all MAJOR):** `C-155` (`_upgrade_server_scripts.py:496-497`; dup `C-220`), `C-156` (`_upgrade_server.py:139-154`; dupes `C-223`, `C-241`), `C-157` (`_upgrade_server.py:194-200`), `C-159` (`_upgrade_server.py:139-154`), `C-160` (`_upgrade_server_scripts.py:578-595`), `C-161` (`_upgrade_server_scripts.py:520-540`), `C-162` (`scripts/deploy_hub_swap.sh:108-117`), `C-166` (`_upgrade_server_scripts.py:527-538`).
- **5-Whys / Root Cause:** Three divergent swap/rollback engines (`deploy_hub_swap.sh`, `_upgrade_server.py`, `REMOTE_SWAP_SCRIPT`) drifted asymmetrically: pre-stop backups lost writes, local rollback skipped DB restore and hardcoded `rolled_back: True`, post-swap timeouts bypassed recovery, `-wal`/`-shm` unlinked before copy, and packaged wheel installs (`moved_live=False`) couldn't roll back.
- **Stable Fix:** Collapse all three onto `src/herdr_team/_upgrade_server_scripts.py` (add `staged_dir` input mode; reduce `deploy_hub_swap.sh` to a thin shim and invoke the same engine from local `_upgrade_server.py`). Backup packaged `uv_tool_venv` when `not live_dir.exists()`. Restore DB safely (copy -> fsync -> `0600` -> quick check -> only then unlink WAL/SHM + `os.replace`). Compute `rollback_ok` truthfully.
- **Guardrails:** Fault-injection suite covering pre-stop write preservation, `ENOSPC` copy failure (WAL untouched, no restart, `rollback_ok=False`), `TimeoutExpired`/`ValueError` post-swap recovery, local restart/uv failure honesty, and first-time wheel-venv rollback. Pairs with `F-077` (`INV-CLI-12`).
- **Dependencies:** `INV-OPS-08`, `INV-OPS-10`.

#### `INV-OPS-10` -- Single Authoritative Systemd Probe & Fail-Closed `/healthz` *(P0 / Wave 0)*
- **Statement:** One shared probe parses `LoadState`, `WorkingDirectory`, `ExecStart`, `Environment`, and `EnvironmentFile`, expands `${VAR}`/`%h`, resolves `--db`/`--host`/`--port`/`--token-file`/TOML config, rejects unresolved `${...}`, and returns `layout="unsupported"` for unrecognized binaries; `/healthz` never returns `True` when `hub_client` is `None`.
- **Findings (5, all MAJOR):** `C-152` (`scripts/deploy_hub_swap.sh:16-18`; dupes `C-222`, `C-242`), `C-158` (`_upgrade_server.py:503-511`), `C-163` (`_upgrade_server_scripts.py:328-338`), `C-164` (`_upgrade_server_scripts.py:102`; dupes `C-224`, `C-245`), `C-165` (`_upgrade_server.py:332-351`).
- **5-Whys / Root Cause:** Divergent ad-hoc unit parsing left `${HERDR_BIND_IP}` unexpanded (deterministic DNS failure on shipped `deploy/herdr-team-hub.service`), hardcoded `~/.local/state/.../hub-token` (vs documented `~/.config/.../hub-token`) and `hub.db`, defaulted unknown binaries to `systemd_uv`, and returned `True` when `hub_client is None`.
- **Stable Fix:** Shared probe parser covering `Environment` + `EnvironmentFile` + `${VAR}` + CLI/TOML flags; strict `systemd_uv` / `systemd_src` / `unsupported` classification; check `~/.config/herdr-team/hub-token` first (honoring `--token-file`/`HUB_TOKEN_FILE`); probe `/healthz` directly via unit `--token-file` when `hub_client is None` (returning `False` if unreadable/failing) and verify `git_sha`/`version` when available.
- **Guardrails:** Fixture test reading the **actual shipped** `deploy/herdr-team-hub.service` (+ `EnvironmentFile` override, custom `--db`, custom `/opt/herdr/bin/team-hub`, unresolved `${UNKNOWN_VAR}`), update `test_deploy_rollback.py` token path to `~/.config/...`, and `hub_client=None` fail-closed test.
- **Dependencies:** Foundation for `INV-OPS-09`.

#### `INV-OPS-14` -- Origin-Bound Voice API Credentials & Redacted HTTP Errors *(P0 / Wave 0)*
- **Statement:** `bifrost_common.py` binds `(url, key)` strictly from the same credential source (blocking untrusted cwd `.env` URLs from redirecting global bearer keys) and redacts upstream HTTP error bodies before raising or logging to `talk.log`.
- **Findings (2):** `C-113` (MAJOR, `bifrost_common.py:117-119,158-197` on `main`), `C-137` (MINOR, `bifrost_common.py:234-236` on `main`).
- **5-Whys / Root Cause:** `find_bifrost_base_url()` and `find_bifrost_key()` returned unattributed strings paired independently, with ancestor `.env` searched first; `_post_json` interpolated raw `e.read()[:300]`.
- **Stable Fix:** Atomic `resolve_bifrost_credentials() -> tuple[str, str] | None` evaluating env pair, installed `config.json` pair, and `~/.pi/agent/` pair (allowing workspace `.env` only if both URL and key come from that exact `.env` or explicit opt-in); sanitize `_post_json` HTTP error bodies via `_redact_error_detail` (capped 160 chars, no tokens/newlines).
- **Guardrails:** `test_workspace_dotenv_cannot_redirect_global_bifrost_key` and `test_post_json_redacts_echoed_tokens_in_http_error` in `tests/test_voice_agent_python.py`.
- **Dependencies:** None.

#### `INV-OPS-16` -- Guarded, Marker-Verified Destructive Uninstall *(P1 / Wave 1)*
- **Statement:** `install.ps1 -Uninstall` and `uninstall.sh` verify `bin/say.py` marker, reject empty/root/`$HOME`/symlinks/reparse points before recursive removal.
- **Findings (1):** `C-141` (MAJOR, `plugins/voice-agent/install.ps1:19-28` on `main`).
- **5-Whys / Root Cause:** Windows installer omitted `uninstall.sh`'s `[ -f "${DATA}/bin/say.py" ]` check, and neither checked root/`$HOME`/reparse points.
- **Stable Fix:** Canonicalize via `[IO.Path]::GetFullPath`, reject drive root, `$HOME`/`$env:USERPROFILE`, `ReparsePoint`, and require `bin\say.py` before `Remove-Item -LiteralPath ... -Recurse -Force`; mirror empty/root/`$HOME`/symlink guards in `uninstall.sh`.
- **Guardrails:** `pwsh` test pointing `HERDR_VOICE_HOME` at sentinel user dir (preserved) + marked install dir (removed).
- **Dependencies:** None.

#### `INV-OPS-01` -- No Secrets or Raw Scrollback in Process `argv` *(P1 / Wave 1)*
- **Statement:** Shell scripts and voice-agent helpers never pass bearer/GitHub tokens or raw terminal scrollback in child `argv`.
- **Findings (3, CWE-214):** `F-025` (MINOR, `scripts/deploy.sh:44,118`; dup `C-150`), `F-027` (MINOR, `scripts/deploy_hub_swap.sh:70` & `deploy.sh:156`; dup `C-151`), `C-136` (MINOR, `plugins/voice-agent/mods/voice-agent/platform.js:135-136`).
- **5-Whys / Root Cause:** Credentials interpolated into `curl -H` and double-quoted `git -c credential.helper`; `platform.js` shoved 16 KiB raw scrollback into `read_last.py` argv despite stdin support.
- **Stable Fix:** `curl -H @-` over stdin (CR/LF stripped); single-quoted env-indirect `$GIT_CRED_USER`/`$GIT_CRED_PASS` in `deploy.sh` (+ positional remote args); add `--input-file` (`0600` temp file unlinked in `finally`, or stdin if Herdr `exec` supports it) for `read_last.py`.
- **Guardrails:** Argv-inspection assertions in `test_deploy_rollback.py` and `test_mod_voice_agent.mjs`; static check in `test_code_hygiene.py` banning `-H.*Bearer.*\$` and double-quoted `password=\$`.
- **Dependencies:** Runs after `PR-W0-OPS-1`.

#### `INV-OPS-12` -- Fail-Closed Windows Desktop Fleet Deployment *(P1 / Wave 1)*
- **Statement:** `scripts/deploy_desktop.ps1` fails non-zero with diagnostics on any failed step, keeps `herdr-main.bundle` on fetch/merge failure, and propagates `install_mod.sh` exit status (restarting drain in `finally` if stopped).
- **Findings (2):** `C-175` (MAJOR, `scripts/deploy_desktop.ps1:11-15`), `C-176` (MAJOR, `scripts/deploy_desktop.ps1:58-62`).
- **5-Whys / Root Cause:** `$ErrorActionPreference = "Continue"` ignores native `$LASTEXITCODE`, lines 12-13 piped output to `Out-Null`, line 58 omitted `$LASTEXITCODE` check.
- **Stable Fix:** `Invoke-Checked` wrapper for `git fetch`, `git merge --ff-only`, `uv tool install`, provenance check, and `install_mod.sh`; remove bundle only after fetch+merge succeed; restart `HerdrTeamDrain` in `finally`.
- **Guardrails:** `pwsh` tests in `test_deploy_rollback.py` simulating diverged checkout and failing `install_mod.sh`.
- **Dependencies:** None.

#### `INV-OPS-11` -- Pinned Target & Repository Integrity Across Upgrades *(P1 / Wave 1)*
- **Statement:** Editable upgrades merge exact `target_ref` (never moving `origin/main`), enforce clean `main` branch guard across all channels/refs, verify hub `/updates` `repo` matches configured `repo`, and fail closed on invalid advertised `SHA256SUMS.txt` URLs.
- **Findings (4):** `C-168` (MAJOR, `_upgrade_client.py:571-572`; dup `C-225`), `C-167` (MINOR, `_upgrade_client.py:537-550`; dupes `C-226`, `C-246`), `C-169` (MINOR, `commands/upgrade.py:84-86`), `C-170` (MINOR, `updates.py:272-275`).
- **5-Whys / Root Cause:** `_upgrade_editable_git_source` discarded `target_ref` for `origin/main` and narrowed the branch guard; `_probe_hub_and_fetch_updates` skipped repo matching; invalid `SHA256SUMS.txt` URL collapsed to sentinel `""`.
- **Stable Fix:** Unconditional `branch != "main"` check and `merge_ref = target_ref` (fetching commit if missing); check `cand.get("repo") == repo`; reject/error releases whose advertised `SHA256SUMS.txt` fails URL validation.
- **Guardrails:** 4 tests in `tests/test_upgrade_command.py` / `test_updates.py`.
- **Dependencies:** None.

#### `INV-OPS-15` -- Serialized Microphone Lifecycle State Machine *(P1 / Wave 1)*
- **Statement:** `talk()`, `send()`, `cancelTalk()`, and `close()` coordinate via monotonic `this.micSeq` and `"starting"` state so cancelling/closing during slow `listen.py start` immediately tears down the recorder when spawn finishes.
- **Findings (1):** `C-135` (MAJOR, `plugins/voice-agent/mods/voice-agent/main.js:513-527,556-588` on `main`).
- **5-Whys / Root Cause:** Optimistic `this.mic = "recording"` before `listen.py` device discovery/PID write made early Cancel a no-op, leaving ffmpeg running invisibly.
- **Stable Fix:** Monotonic `this.micSeq` + `this.mic = "starting"`; post-start `this.micSeq !== tok` triggers immediate `listen.py cancel`; `send()` waits/guards `"starting"`; `close()` handles `"starting"`; lock/cancel marker in `listen.py:start()`.
- **Guardrails:** Delayed `listen.py start` + Cancel and Close tests in `tests/test_mod_voice_agent.mjs`.
- **Dependencies:** None.

#### `INV-OPS-04` -- Bounded, Error-Propagating, Stoppable TTS Queue *(P1 / Wave 1)*
- **Statement:** `say.py` runs Piper and Gemini synthesis through one `_play_queued_tts` coordinator catching producer exceptions, always sending a terminal sentinel in `finally`, and polling `ready.get(timeout=0.1)` against `stopping` and per-call `abort`.
- **Findings (1):** `F-023` (MINOR -- **worsened on `main` `2893ee1`**, `plugins/voice-agent/bin/say.py:152-169`; `wake.py:100,352` calls `is_tts_playing()`).
- **5-Whys / Root Cause:** Duplicated pipelines left `speak_piper` without `try/except/finally` and both without timed `get()`; PR #13's `wake.py:is_tts_playing()` now wedges wake-word listening permanently if `say.py` deadlocks with `done: false`.
- **Stable Fix:** Shared `_play_queued_tts(sentences, synth_one, *, play_speed, report)` with per-call `abort` event so fallback to `speak_system()` completes cleanly and `now.json` always transitions to `done: true`.
- **Guardrails:** Three 5s-bounded tests in `tests/test_voice_agent_python.py` (Piper error s0/s1, Gemini error, `stopping.set()` <0.5s).
- **Dependencies:** None.

#### `INV-OPS-02` -- Side-Effect-Free `--dry-run` *(P2 / Wave 2)*
- **Statement:** `--dry-run` in `scripts/deploy.sh` and `team upgrade` performs zero local or remote mutations (including deleting generated files or writing `update-cache.json`).
- **Findings (2):** `F-026` (MINOR, `scripts/deploy.sh:128`; dup `C-177`), `C-178` (MINOR, `commands/upgrade.py:332-338`).
- **5-Whys / Root Cause:** `find ... -delete` sat outside `run()`; `_probe_hub_and_fetch_updates` persisted cache before checking `dry_run`.
- **Stable Fix:** Wrap line 128 in `run`; add `persist_cache: bool = True` to `fetch_github_updates`, passing `not dry_run`, and skip fetch when `dry_run and explicit_ref`.
- **Guardrails:** Filesystem immutability tests in `test_deploy_rollback.py` and `test_upgrade_command.py`.
- **Dependencies:** None.

#### `INV-OPS-03` -- Cross-Platform Drain `--interval >= 0.5` Parity *(P2 / Wave 2)*
- **Statement:** Both `install_drain_service.sh` and `install_drain_service.ps1` enforce finite numeric `--interval >= 0.5` matching `messages.py`.
- **Findings (1):** `F-028` (MINOR, `scripts/install_drain_service.sh:38-41`).
- **5-Whys / Root Cause:** Triplicated validation without a shared boundary test matrix; Bash used syntax-only regex.
- **Stable Fix:** `LC_ALL=C awk` `n >= 0.5 && n < 1e308 && n == n` in `.sh` and `!IsInfinity` in `.ps1`.
- **Guardrails:** Parametrized matrix across CLI, `.sh`, and `.ps1` in `tests/test_messages_drain.py`.
- **Dependencies:** None.

#### `INV-OPS-05` -- Unbypassable Global Speech Mute *(P2 / Wave 2)*
- **Statement:** When `shared("voice-agent.muted") === true`, no speech path (including `Read all` and async post-extraction callbacks) spawns `say.py`.
- **Findings (1):** `F-024` (MINOR, `plugins/voice-agent/mods/voice-agent/main.js:299-305` on `main`).
- **5-Whys / Root Cause:** `force` conflated per-agent routing override with global mute; async `readLast`/`pollSelection` checked mute only before awaiting.
- **Stable Fix:** Rename param to `bypassRouting = false`, enforce global mute unconditionally inside `VoiceAgent.say()`, add `warnIfMuted(cx)` before mutating `summarized`.
- **Guardrails:** Three mute tests in `tests/test_mod_voice_agent.mjs` (incl. mid-`readLast` mute).
- **Dependencies:** None.

#### `INV-OPS-13` -- Transactional Mod Install & Serialized, Scoped Windows Upgrades *(P2 / Wave 2)*
- **Statement:** `install_mods_from_source` rolls back mods and layouts on mid-install failure; Windows detached upgrades lock via `upgrade.lock` with immutable per-run config dirs; `Stop-DrainProcesses` kills only exact Herdr drain processes.
- **Findings (3):** `C-172` (MINOR, `_mod_installer.py:340-353`), `C-173` (MINOR, `_upgrade_client.py:449-450`), `C-174` (MINOR, `_upgrade_client.py:80-97`).
- **5-Whys / Root Cause:** No rollback handler around mod+layout writes; fixed shared handoff paths without mutex; broad substring kill pattern.
- **Stable Fix:** Backup layouts + `try/except` rollback restoring all backed-up dirs/files (removing newly created); per-run `upgrade-runs/<stamp>-<pid>/upgrade-handoff.json` + mutex/`upgrade.lock`; scope `Stop-DrainProcesses` to `ExecutablePath` + `messages drain --watch` / `drain-runner.ps1`.
- **Guardrails:** Mid-install fault rollback test, concurrent handoff isolation test, and `Stop-DrainProcesses` predicate test.
- **Dependencies:** Sequence `_mod_installer.py` after `PR-W2-CLI`.

#### `INV-OPS-17` -- Starter Agent Profiles Match `WORKER-PROTOCOL.md` *(P2 / Wave 2)*
- **Statement:** `agents/*.md` profiles never contradict `src/herdr_team/protocol/WORKER-PROTOCOL.md`.
- **Findings (1):** `C-143` (MINOR, `agents/reviewer.md:35` vs `WORKER-PROTOCOL.md:41`).
- **5-Whys / Root Cause:** Protocol banned reviewer `team complete`; starter profile lagged without a cross-check test.
- **Stable Fix:** Update `agents/reviewer.md:35` to instruct `team beads comment` + `team send lead`, explicitly NOT `team complete`.
- **Guardrails:** Contract test in `tests/test_code_hygiene.py`.
- **Dependencies:** None.

#### `INV-OPS-18` -- Isolated, `--`-Exact, Non-Vacuous Python Test Fixtures *(P2 / Wave 2)*
- **Statement:** Git test templates strip inherited `GIT_*` env vars; `RealisticHcRunner` stops parsing options at `--`; ancestry/staleness/recipient assertions fail genuinely when production invariants break.
- **Findings (5):** `C-267` (MINOR, `tests/_git_fixtures.py:48-61`), `C-272` (MINOR, `tests/test_teardown_worktree.py:303-318`), `C-273` (MINOR, `tests/test_post_merge_unmerged.py:173-174,310-311`), `C-276` (MINOR, `tests/_hc_fixtures.py:215-235`), `C-278` (MINOR, `tests/test_activity.py:203-222`).
- **5-Whys / Root Cause:** Shared fixtures lacked env sanitization and `--` stop-parsing; negative tests weren't mutation-checked pre-fix.
- **Stable Fix:** `sanitized_git_env()` in `_git_fixtures.py`; `if argv[i] == "--": break` in `_hc_fixtures.py`; parse `(target, message)` after `--` in `test_post_merge_unmerged.py`; branch `unrelated-main-head` pre-merge; test `max_age_sec` on open-task JSONL (count `1 -> 0`).
- **Guardrails:** Canary `GIT_DIR` isolation test + `hc run --name outer -- pi --name inner` test + mutation check on `C-272`/`C-273`/`C-278`.
- **Dependencies:** None.

#### `INV-OPS-06` -- Operator Documentation Matches Enforced Contracts *(P3 / Wave 3)*
- **Statement:** `README.md` matches removed `agent_handoff_removed` and actual `bearer_auth_middleware` exemptions (`OPTIONS`, `POST /hooks/{slug}`).
- **Findings (2):** `F-011` (MINOR, `README.md:20`), `F-012` (MINOR, `README.md:307`).
- **5-Whys / Root Cause:** Top-level README prose lagged API/auth updates without automated checks.
- **Stable Fix:** Update `README.md:20` and `README.md:307`.
- **Guardrails:** `test_readme_contract_alignment` in `tests/test_code_hygiene.py`.
- **Dependencies:** None.

#### `INV-OPS-07` -- Voice-Agent Control-Flow Clarity *(P3 / Wave 3)*
- **Statement:** Flatten `<=3`-level nesting in `bifrost_common.py` config discovery and consolidate coupled UI chip state dispatch in `banner.js`.
- **Findings (2):** `F-094` (NOTE, `bifrost_common.py:137-147` on `main`), `F-095` (NOTE, `mods/voice-agent/main.js:677-692` on `main`).
- **5-Whys / Root Cause:** Incremental inline growth without helper extraction.
- **Stable Fix:** Extract `_first_provider_origin(...)` (covering sibling `auth.json` scan too) and `describeAgentsChip(...)` in `banner.js`.
- **Guardrails:** Unit tests covering precedence/malformed JSON and all 5 routing combinations.
- **Dependencies:** None.

---

## 5. Appendix A: Complete 165-Candidate Sweep Verdict Table

Every single one of the **165** `candidates.unverified` IDs from `/private/tmp/herdr-rswarm-20261220-193718/run/swarm-gate.json` (7 previously failed Wave 3 batches), audited against baseline `b3cfb0a` and reconciled to `main` (`2893ee1`) -- **135 `confirmed`**, **30 `duplicate_of`** (`12` to `F-xxx`, `18` to canonical `C-xxx`), **0 `refuted`**, **0 `uncertain`**. (`plan-verifier` Phase A adversarial spot-audit: 38/38 real, 0 false positives.)

| Candidate ID | Batch | Verdict | Verified Sev | Mapped `INV-*` / `duplicate_of` | File:Line | Concise Rationale |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `C-001` | `fin-u1-openai` | `duplicate_of` | MAJOR | `duplicate_of` `F-005` (`INV-CLI-01`) | `src/herdr_team/hub/routes/webhooks.py:268-268` | Webhook bead identifiers can be interpreted as launch options |
| `C-002` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-18` (P1) | `src/herdr_team/ci_loop.py:430-436` | CI routing drops configured machine and repository restrictions |
| `C-003` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-18` (P1) | `src/herdr_team/hub/routes/webhooks.py:246-255` | CI loops dispatch successful and nonfailure events as failures |
| `C-004` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-18` (P1) | `src/herdr_team/hub/routes/webhooks.py:218-224` | Duplicate and rate-limited successes still reset CI retry state |
| `C-005` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-18` (P1) | `src/herdr_team/hub/routes/webhooks.py:222-222` | Green checks fail to reset retries for ordinary branch names |
| `C-006` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-18` (P1) | `src/herdr_team/ci_loop.py:271-271` | CI owner lookup excludes active runs behind 200 newer records |
| `C-007` | `fin-u1-openai` | `confirmed` | MINOR | `INV-HUB-02` (P1) | `src/herdr_team/ci_loop.py:229-229` | Unbounded bead identifiers defeat the CI excerpt limit |
| `C-008` | `fin-u1-openai` | `confirmed` | MINOR | `INV-HUB-18` (P1) | `src/herdr_team/ci_loop.py:82-82` | Payload filters conflate numeric zero with null and empty values |
| `C-009` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-17` (P1) | `src/herdr_team/ci_loop.py:59-60` | Nonfinite webhook filter values persist and break snapshot serialization |
| `C-010` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-18` (P1) | `src/herdr_team/hub/store_webhook_events.py:75-81` | Webhook admission can apply stale approval policy to a changed target |
| `C-011` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-18` (P1) | `src/herdr_team/hub/scheduler.py:78-78` | Identity refresh errors leave automatic webhook dispatch stuck |
| `C-012` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-17` (P1) | `src/herdr_team/hub/_bd_snapshot.py:109-109` | First successful BD fetch after an outage leaves the empty snapshot ETag valid |
| `C-013` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-17` (P1) | `src/herdr_team/hub/routes/snapshot.py:115-117` | Concurrent roster writes can stamp stale snapshot data with the latest revision |
| `C-014` | `fin-u1-openai` | `confirmed` | MINOR | `INV-HUB-20` (P2) | `src/herdr_team/hub/routes/merge_queue.py:101-102` | Conflicting merge identifiers can close a bead unrelated to the merged branch |
| `C-015` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-19` (P1) | `src/herdr_team/hub/routes/chains.py:161-162` | A late chain dispatch can overwrite the next step's run identity |
| `C-016` | `fin-u1-openai` | `confirmed` | MINOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/routes/messages.py:42-44` | Retargeting can rewrite the human sentinel as a worker terminal |
| `C-017` | `fin-u1-openai` | `confirmed` | MAJOR | `INV-HUB-14` (P0) | `src/herdr_team/hub/routes/runbooks.py:113-114,196,205,230,246-247` | Runbook requests block the event loop while waiting for the store |
| `C-018` | `fin-u1-openai` | `confirmed` | MINOR | `INV-HUB-14` (P0) | `src/herdr_team/hub/routes/copilot.py:197-200` | Rejecting a knowledge proposal performs synchronous BD I/O on the event loop |
| `C-019` | `fin-u1-openai` | `confirmed` | MINOR | `INV-HUB-20` (P2) | `src/herdr_team/hub/routes/questions.py:82-82` | String false enables multiple-choice questions |
| `C-020` | `fin-u1-openai` | `confirmed` | MINOR | `INV-HUB-20` (P2) | `src/herdr_team/hub/routes/agents.py:42-45` | A valid export-roomodes agent cannot be fetched through its detail endpoint |
| `C-035` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-14` (P0) | `src/herdr_team/hub/store_bead_watch.py:255,302 (db.py:130)` | Flushing a notice for an unobserved Lead can deadlock the entire store |
| `C-036` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-15` (P0) | `src/herdr_team/hub/store_runs_watchdog.py:264-264` | Healing an exited run can produce two active owners of one bead |
| `C-037` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-15` (P0) | `src/herdr_team/hub/store_leases.py:688-692` | Expiry can release a lease renewed after the reconciler's initial scan |
| `C-038` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-15` (P0) | `src/herdr_team/hub/store_leases.py:97-98` | Non-forced acquisition takes ownership from an unobserved live run |
| `C-039` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-15` (P0) | `src/herdr_team/hub/_reconciler_leases.py:74-77` | Lease cleanup can release a bead that has already been reassigned |
| `C-040` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/_reconciler_leases.py:224-231` | Queued dispatch leases expire behind an unrelated message backlog |
| `C-041` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/store_messages_delivery.py:315-321` | A late delivery acknowledgement can resurrect a cancelled dispatch |
| `C-042` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/store_messages.py:454-469` | require_fifo permits claiming a later queued message first |
| `C-043` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/store_messages.py:454-456` | A retargeted message can be sent to its former recipient |
| `C-044` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/store_messages.py:232-233` | Message creation accepts delivering status without creating a lease |
| `C-045` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/store_messages.py:412-413` | Later deliveries in a slow tick receive already-expired claims |
| `C-046` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-15` (P0) | `src/herdr_team/hub/_reconciler_leases.py:178-181` | Loop breaker continues escalating after the worker resumes progress |
| `C-047` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-15` (P0) | `src/herdr_team/hub/_reconciler_leases.py:286-298` | Failed interrupts are recorded as successful breaker escalation |
| `C-048` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-19` (P1) | `src/herdr_team/hub/_reconciler_questions.py:238-245` | Worker crashes advance conditional chains without dispatching the recovery step |
| `C-049` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-19` (P1) | `src/herdr_team/hub/runtime.py:608-615` | One failing wave precheck prevents unrelated scheduled automations from running |
| `C-050` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-19` (P1) | `src/herdr_team/hub/store_automations.py:477-486` | Long-running automations lose their execution claim after five minutes |
| `C-051` | `fin-u2-openai-1` | `duplicate_of` | MAJOR | `duplicate_of` `C-011` (`INV-HUB-18`) | `src/herdr_team/hub/scheduler.py:78-78` | Identity discovery errors strand claimed webhook events in dispatching |
| `C-052` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-20` (P2) | `src/herdr_team/hub/identity_repairs.py:378-384` | Conflicting duplicate identity mappings both pass preflight and overwrite each other |
| `C-053` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-19` (P1) | `src/herdr_team/schedules.py:297-297` | Valid leap-day cron schedules fail outside the one-year search window |
| `C-054` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-21` (P2) | `src/herdr_team/hub/_reconciler_bead_notices.py:411-417` | Transient comment-fetch failures can permanently skip Lead notices |
| `C-055` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-21` (P2) | `src/herdr_team/hub/_reconciler_post_merge.py:143-146` | Post-merge fallback can select a Lead from a different project |
| `C-056` | `fin-u2-openai-1` | `confirmed` | MINOR | `INV-HUB-19` (P1) | `src/herdr_team/hub/store_automations.py:316-316` | Mixed-case wave updates disappear from background scheduling |
| `C-101` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-CLI-09` (P2) | `src/herdr_team/session_writers.py:163-174` | Successful session file creation leaks its file descriptor |
| `C-102` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-CLI-01` (P0) | `src/herdr_team/commands/_move_session.py:468-485` | Move recovery instructions do not preserve argument boundaries |
| `C-113` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-OPS-14` (P0) | `plugins/voice-agent/bin/bifrost_common.py:117-119,158-197 (2893ee1)` | Working-directory configuration can redirect a separately sourced Bifrost credential |
| `C-114` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-14` (P0) | `src/herdr_team/shepherd_copilot.py:47-53,120-131` | Shepherd sends unscreened credentials in copilot prompts |
| `C-115` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-CLI-14` (P0) | `src/herdr_team/_agent_prompts.py:110-113; src/herdr_team/commands/spawn.py:381-387,462-466` | Spawn concatenates bead comments and handoffs into trusted system instructions |
| `C-116` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-CLI-14` (P0) | `src/herdr_team/_copilot_digest_retro.py:330-338` | Retro comments fall outside Shepherd's untrusted-data policy |
| `C-117` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-13` (P0) | `src/herdr_team/_memory_upkeep.py:176-184` | Upkeep follows linked Markdown files outside the repository |
| `C-118` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-13` (P0) | `src/herdr_team/_memory_upkeep_apply.py:185-190,223` | The uncommitted rewrite fallback can write through a linked project root |
| `C-119` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-13` (P0) | `src/herdr_team/_memory_upkeep.py:404-411` | Model-generated promotions can select repositories outside the upkeep request |
| `C-120` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-15` (P1) | `src/herdr_team/_memory_upkeep_apply.py:272 (and src/herdr_team/hub/store_state.py:324-354)` | Approving an old upkeep proposal overwrites newer role memory |
| `C-121` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-15` (P1) | `src/herdr_team/_memory_upkeep_apply.py:272-302` | Held promotions still remove knowledge from active role memory |
| `C-122` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-15` (P1) | `src/herdr_team/_memory_upkeep.py:511-515; src/herdr_team/hub/store_copilot.py:65-69,240-270,571-600` | A refreshed upkeep proposal can apply a different document than the one reviewed |
| `C-123` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-CLI-04` (P0) | `src/herdr_team/_memory_upkeep_apply.py:207-214` | Upkeep can commit an operator's already staged document edits |
| `C-124` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-15` (P1) | `src/herdr_team/repo_knowledge.py:140-156,424` | Held knowledge approval silently replaces changes made after review |
| `C-125` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-CLI-04` (P0) | `src/herdr_team/_repo_knowledge_git.py:400-435` | Multi-file write failures bypass repository rollback |
| `C-126` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-CLI-15` (P1) | `src/herdr_team/_repo_knowledge_md.py:368-384` | Whitespace-sensitive Markdown edits bypass the contradiction hold |
| `C-127` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-CLI-05` (P1) | `src/herdr_team/shepherd_copilot.py:332-343` | Triage accepts a run and an unrelated bead as one target |
| `C-128` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-15` (P1) | `src/herdr_team/_copilot_triage.py:488-490,521-525` | Stale triage approval releases a newer worker's lease and assignment |
| `C-131` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-16` (P0) | `src/herdr_team/_summary_extract.py:35-85` | The Pi extractor trusts runtime maps without the writer's ownership checks |
| `C-132` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-16` (P0) | `src/herdr_team/summaries.py:331-345` | Single-terminal summaries lose shared-directory ambiguity protection |
| `C-133` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-CLI-16` (P0) | `src/herdr_team/_summary_extract.py:356-365 (and src/herdr_team/_herdr_harness.py:672-690)` | Codex session binding cannot parse the repository's own resume argv |
| `C-134` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-CLI-05` (P1) | `src/herdr_team/_summaries_llm.py:478-490` | Hourly throttling reuses summaries from a previous terminal owner |
| `C-135` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-OPS-15` (P1) | `plugins/voice-agent/mods/voice-agent/main.js:513-527,556-588 (2893ee1)` | Cancel or Send can race microphone startup and leave recording active |
| `C-136` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-OPS-01` (P1) | `plugins/voice-agent/mods/voice-agent/platform.js:135-136` | Voice extraction exposes raw terminal scrollback in process arguments |
| `C-137` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-OPS-14` (P0) | `plugins/voice-agent/bin/bifrost_common.py:234-236 (2893ee1)` | Voice API errors propagate arbitrary response bodies into logs |
| `C-141` | `fin-u4-openai-1` | `confirmed` | MAJOR | `INV-OPS-16` (P1) | `plugins/voice-agent/install.ps1:19-28 (2893ee1)` | Windows uninstall recursively removes an unchecked data-directory override |
| `C-143` | `fin-u4-openai-1` | `confirmed` | MINOR | `INV-OPS-17` (P2) | `agents/reviewer.md:35 (and src/herdr_team/protocol/WORKER-PROTOCOL.md:41)` | The starter reviewer contradicts the worker protocol's non-completion rule |
| `C-144` | `fin-u5-openai-1` | `confirmed` | MAJOR *(was CRITICAL)* | `INV-UI-14` (P0) | `herdr/mods/remote-files/transfer.js:455-468` | Failed conflict checks silently permit destructive remote writes |
| `C-145` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-UI-14` (P0) | `herdr/mods/remote-files/body_views.js:45-53` | Cancelling a host switch leaves the editor bound to the wrong machine |
| `C-146` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-UI-14` (P0) | `herdr/mods/remote-files/main.js:419-424` | Save completion clears edits made while the write was in flight |
| `C-147` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-UI-14` (P0) | `herdr/mods/remote-files/main.js:390-396` | Save can use the previous buffer with a newly requested path |
| `C-148` | `fin-u5-openai-1` | `confirmed` | MINOR *(was MAJOR)* | `INV-UI-14` (P0) | `herdr/mods/remote-files/transfer.js:679-679` | Transfer finalization overwrites files created after the existence check |
| `C-149` | `fin-u5-openai-1` | `confirmed` | MINOR *(was MAJOR)* | `INV-UI-14` (P0) | `herdr/mods/remote-files/transfer.js:663-680` | Cancellation during final verification still publishes the transfer |
| `C-150` | `fin-u5-openai-1` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `F-025` (`INV-OPS-01`) | `scripts/deploy.sh:42-44` | Fleet deployment exposes the GitHub credential in process arguments |
| `C-151` | `fin-u5-openai-1` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `F-027` (`INV-OPS-01`) | `scripts/deploy.sh:156-156` | Health checks expose the hub bearer token in process arguments |
| `C-152` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-10` (P0) | `scripts/deploy_hub_swap.sh:16-18` | Hub swap requires a token outside the documented installation path |
| `C-153` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-08` (P0) | `scripts/deploy.sh:70-72` | Concurrent deployments share and delete staging before acquiring the lock |
| `C-154` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-08` (P0) | `src/herdr_team/_upgrade_server_scripts.py:496-497` | Automated server upgrades do not participate in deployment exclusion |
| `C-155` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `src/herdr_team/_upgrade_server_scripts.py:496-497` | Rollback snapshots precede the final writes of the running hub |
| `C-156` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `src/herdr_team/_upgrade_server.py:139-154` | Local systemd rollback never restores the backed-up database |
| `C-157` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `src/herdr_team/_upgrade_server.py:194-200` | Local upgrades replace live source before stopping the service |
| `C-158` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-10` (P0) | `src/herdr_team/_upgrade_server.py:503-511` | Missing hub credentials make local upgrade health checks succeed unconditionally |
| `C-159` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `src/herdr_team/_upgrade_server.py:139-154` | Local rollback reports success even when recovery fails |
| `C-160` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `src/herdr_team/_upgrade_server_scripts.py:578-595` | Post-swap exceptions bypass server recovery |
| `C-161` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `src/herdr_team/_upgrade_server_scripts.py:520-540` | Remote rollback excludes database restoration from its success criteria |
| `C-162` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `scripts/deploy_hub_swap.sh:108-117` | Shell rollback continues after a failed SQLite restore |
| `C-163` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-10` (P0) | `src/herdr_team/_upgrade_server_scripts.py:328-338` | Remote health probing uses an unresolved service environment placeholder |
| `C-164` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-10` (P0) | `src/herdr_team/_upgrade_server_scripts.py:102-102` | Server upgrade backs up a hardcoded database instead of the active database |
| `C-165` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-10` (P0) | `src/herdr_team/_upgrade_server.py:332-351` | Unrecognized systemd installations are classified as supported uv installations |
| `C-166` | `fin-u5-openai-1` | `confirmed` | MAJOR | `INV-OPS-09` (P0) | `src/herdr_team/_upgrade_server_scripts.py:527-538` | First server upgrade cannot restore an existing packaged uv installation |
| `C-167` | `fin-u5-openai-1` | `confirmed` | MINOR *(was MAJOR)* | `INV-OPS-11` (P1) | `src/herdr_team/_upgrade_client.py:537-550` | Release and explicit-ref upgrades bypass the non-main branch guard |
| `C-168` | `fin-u5-openai-2` | `confirmed` | MAJOR | `INV-OPS-11` (P1) | `src/herdr_team/_upgrade_client.py:571-572` | Editable main upgrades ignore the commit selected for the server |
| `C-169` | `fin-u5-openai-2` | `confirmed` | MINOR *(was MAJOR)* | `INV-OPS-11` (P1) | `src/herdr_team/commands/upgrade.py:84-86` | Client accepts update metadata for a different configured repository |
| `C-170` | `fin-u5-openai-2` | `confirmed` | MINOR *(was MAJOR)* | `INV-OPS-11` (P1) | `src/herdr_team/updates.py:272-275` | Invalid advertised checksum URLs silently disable release verification |
| `C-172` | `fin-u5-openai-2` | `confirmed` | MINOR *(was MAJOR)* | `INV-OPS-13` (P2) | `src/herdr_team/_mod_installer.py:340-353` | Mod installation has no transaction across files, mods, or layouts |
| `C-173` | `fin-u5-openai-2` | `confirmed` | MINOR *(was MAJOR)* | `INV-OPS-13` (P2) | `src/herdr_team/_upgrade_client.py:449-450` | Concurrent Windows upgrades overwrite one another's helper configuration |
| `C-174` | `fin-u5-openai-2` | `confirmed` | MINOR *(was MAJOR)* | `INV-OPS-13` (P2) | `src/herdr_team/_upgrade_client.py:80-97` | Drain cleanup forcibly terminates unrelated Windows processes |
| `C-175` | `fin-u5-openai-2` | `confirmed` | MAJOR | `INV-OPS-12` (P1) | `scripts/deploy_desktop.ps1:11-15` | Windows deployment ignores failed fetch and fast-forward operations |
| `C-176` | `fin-u5-openai-2` | `confirmed` | MAJOR | `INV-OPS-12` (P1) | `scripts/deploy_desktop.ps1:58-62` | Windows deployment reports success after a failed mod installation |
| `C-177` | `fin-u5-openai-2` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `F-026` (`INV-OPS-02`) | `scripts/deploy.sh:126-128` | Dry-run deployment deletes files from the checkout |
| `C-178` | `fin-u5-openai-2` | `confirmed` | MINOR *(was MAJOR)* | `INV-OPS-02` (P2) | `src/herdr_team/commands/upgrade.py:332-338` | Upgrade dry-run writes the update cache when the hub is unavailable |
| `C-180` | `fin-u5-openai-2` | `confirmed` | MINOR *(was MAJOR)* | `INV-UI-04` (P1) | `herdr/mods/port-forward/logic.js:151-159` | Windows browser launch ignores the selected PowerShell fallback |
| `C-182` | `fin-u5-openai-2` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `F-077` (`INV-CLI-12`) | `tests/test_upgrade_command.py:940-942` | Remote rollback regression test passes when no rollback occurred |
| `C-184` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-10` (P0) | `herdr/mods/team/views/temps.js:428-505` | Bulk force cleanup can delete worktrees outside the confirmed set |
| `C-185` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-10` (P0) | `herdr/mods/team/views/helpers/queue.js:459-504` | Local delivery sends to the pre-claim recipient after a retarget |
| `C-186` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-11` (P1) | `herdr/mods/team/lifecycle_queue.js:233-237` | Desktop FIFO drain operates on a truncated recent-message window |
| `C-187` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-10` (P0) | `herdr/mods/team/views/overlays/review_cockpit.js:327-331` | Review cockpit can retry a different run's merge queue item |
| `C-188` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-05` (P1) | `herdr/mods/team/client_refresh.js:213-216` | An SSE revision arriving during a slow snapshot is discarded |
| `C-189` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-05` (P1) | `herdr/mods/team/client_refresh.js:632-642` | One hung service marks both backends offline |
| `C-190` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-12` (P1) | `herdr/mods/team/views/room/composer.js:53-56` | Identity discovery can leave the Room composer permanently busy |
| `C-191` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-04` (P1) | `herdr/mods/team/views/room/composer.js:185-193` | Option-shaped message text can be mistaken for a CLI option |
| `C-192` | `fin-u6-openai-1` | `confirmed` | MINOR *(was MAJOR)* | `INV-UI-04` (P1) | `herdr/mods/team/views/overlays/review_cockpit_actions.js:210-216` | Comment to Steer queues ordinary sends instead of steering active workers |
| `C-193` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-12` (P1) | `herdr/mods/team/views/overlays/dialogs.js:737-743` | Deleted closed beads reappear from the tiered cache |
| `C-194` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-12` (P1) | `herdr/mods/team/lifecycle.js:371-386` | A delayed Approve and Close result overwrites another bead's drawer |
| `C-195` | `fin-u6-openai-1` | `confirmed` | MINOR *(was MAJOR)* | `INV-UI-03` (P1) | `herdr/mods/team/views/room/tabs.js:83-91` | Companion shell polling can adopt an unrelated shell |
| `C-196` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-03` (P1) | `herdr/mods/team/views/shells/actions.js:253-259` | Shells launch polling can focus a terminal on the wrong host |
| `C-197` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-13` (P2) | `herdr/mods/team/views/helpers/git_diff.js:110-124` | Diff hunk content is misinterpreted as file headers |
| `C-198` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-02` (P2) | `herdr/mods/team/client_transport.js:761-779` | A failed git diff is reported as successful for dirty worktrees |
| `C-199` | `fin-u6-openai-1` | `confirmed` | MINOR *(was MAJOR)* | `INV-UI-13` (P2) | `herdr/mods/team/views/agent_editor/form.js:139-142` | Saving an unrelated profile edit changes argument boundaries |
| `C-200` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-01` (P0) | `herdr/mods/team/diag_log.js:14 (+ core/diag_log.py:35)` | Diagnostic redaction misses quoted JSON credential keys |
| `C-201` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-05` (P1) | `herdr/mods/team/client_transport.js:156-164` | Malformed successful responses are treated as valid empty snapshots |
| `C-202` | `fin-u6-openai-1` | `confirmed` | MINOR | `INV-UI-05` (P1) | `herdr/mods/team/sse_client.js:209-216` | Late SSE connections escape socket cleanup after timeout |
| `C-219` | `fin-u2-openai-1` | `duplicate_of` | CRITICAL | `duplicate_of` `F-001` (`INV-CLI-01`) | `src/herdr_team/hub/wave.py:44-44` | Wave dispatch passes a nonexistent spawn flag |
| `C-220` | `fin-u5-openai-1` | `duplicate_of` | MAJOR *(was CRITICAL)* | `duplicate_of` `C-155` (`INV-OPS-09`) | `scripts/deploy_hub_swap.sh:114-114` | Rollback restores a database snapshot taken while writes are still accepted |
| `C-222` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-152` (`INV-OPS-10`) | `scripts/deploy_hub_swap.sh:18-18` | Hub deployment expects the token in a different directory from the shipped service |
| `C-223` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-156` (`INV-OPS-09`) | `src/herdr_team/_upgrade_server.py:143-154` | Local hub rollback restarts old code against the migrated database |
| `C-224` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-164` (`INV-OPS-10`) | `src/herdr_team/_upgrade_server_scripts.py:102-102` | Upgrade probes ignore the running hub's configured database path |
| `C-225` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-168` (`INV-OPS-11`) | `src/herdr_team/_upgrade_client.py:571-571` | Editable client upgrades can install a different revision from the upgraded hub |
| `C-226` | `fin-u5-openai-2` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `C-167` (`INV-OPS-11`) | `src/herdr_team/_upgrade_client.py:537-537` | Release upgrades skip the documented non-main checkout guard |
| `C-227` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-04` (P1) | `herdr/mods/team/views/overlays/runbook_launch.js:90-108` | Runbook launches interpret Desktop machine names on the hub |
| `C-228` | `fin-u6-openai-1` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `F-037` (`INV-CLI-01`) | `herdr/mods/team/views/overlays/runbook_launch.js:100-100` | Wave automation drops the runbook's no-worktree selection |
| `C-230` | `fin-u3-openai-2` | `confirmed` | MAJOR | `INV-CLI-17` (P1) | `src/herdr_team/commands/messages.py:110; src/herdr_team/hub/store_messages.py:77,454-467` | The local drain takes the newest page before selecting FIFO heads |
| `C-231` | `fin-u6-openai-1` | `duplicate_of` | MAJOR | `duplicate_of` `C-186` (`INV-UI-11`) | `herdr/mods/team/lifecycle_queue.js:233-233` | Desktop drains from a bounded history feed instead of the outstanding queue |
| `C-232` | `fin-u6-openai-1` | `duplicate_of` | MAJOR | `duplicate_of` `C-185` (`INV-UI-10`) | `herdr/mods/team/views/helpers/queue.js:480-480` | Desktop uses the pre-claim recipient after a queued message is retargeted |
| `C-233` | `fin-u2-openai-1` | `confirmed` | MAJOR | `INV-HUB-16` (P0) | `src/herdr_team/hub/store_messages_delivery.py:101-101` | Retargeted assignments retain the stopped source run ID |
| `C-234` | `fin-u6-openai-1` | `confirmed` | MAJOR | `INV-UI-11` (P1) | `herdr/mods/team/views/helpers/attention_collect.js:171-185` | Pending webhook approvals disappear from Desktop after 100 newer events |
| `C-235` | `fin-u6-openai-1` | `confirmed` | MINOR *(was MAJOR)* | `INV-UI-06` (P2) | `herdr/mods/team/client_actions_studio.js:46-70` | Studio-created profiles and presets survive deletion in the local mirror |
| `C-237` | `fin-u3-openai-2` | `duplicate_of` | MINOR | `duplicate_of` `F-031` (`INV-CLI-05`) | `src/herdr_team/_herdr_space_adopt.py:217-219` | A stale space label can satisfy exact-placement preflight |
| `C-238` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-CLI-06` (P1) | `src/herdr_team/_herdr_space_adopt.py:128-136,237` | Failed space probes return the wrong documented CLI error |
| `C-240` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-144` (`INV-UI-14`) | `herdr/mods/remote-files/transfer.js:460-467` | Remote text saves proceed when the conflict check fails |
| `C-241` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-156` (`INV-OPS-09`) | `src/herdr_team/_upgrade_server.py:142-152` | Local hub rollback leaves the migrated database in place |
| `C-242` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-152` (`INV-OPS-10`) | `scripts/deploy_hub_swap.sh:18-18` | Fleet deployment requires a token location different from the installation guide |
| `C-243` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-154` (`INV-OPS-08`) | `src/herdr_team/_upgrade_server_scripts.py:496-497` | Remote server upgrades omit the promised deployment lock |
| `C-244` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-153` (`INV-OPS-08`) | `scripts/deploy.sh:70-72` | Concurrent fleet deploys can replace each other's staged source before locking |
| `C-245` | `fin-u5-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `C-164` (`INV-OPS-10`) | `src/herdr_team/_upgrade_server_scripts.py:102-102` | Upgrade probes back up the default database instead of the service database |
| `C-246` | `fin-u5-openai-2` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `C-167` (`INV-OPS-11`) | `src/herdr_team/_upgrade_client.py:537-537` | Release and explicit-ref upgrades bypass the non-main checkout guard |
| `C-247` | `fin-u3-openai-2` | `duplicate_of` | MINOR | `duplicate_of` `F-049` (`INV-CLI-07`) | `src/herdr_team/commands/merge.py:415-436` | Queued merges silently ignore --require-verification |
| `C-248` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-CLI-04` (P0) | `src/herdr_team/merge_queue.py:533-540 (and src/herdr_team/commands/merge.py:422-429,501)` | Queued --into updates a branch even when it is not checked out |
| `C-249` | `fin-u3-openai-2` | `duplicate_of` | MAJOR | `duplicate_of` `F-008` (`INV-CLI-03`) | `src/herdr_team/handoffs.py:296-301` | Remote completion verification ignores --verify-timeout |
| `C-250` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-CLI-17` (P1) | `src/herdr_team/commands/messaging.py:198 (and src/herdr_team/hub/store_messages.py:77)` | The FIFO check overlooks older messages outside a global 500-row window |
| `C-251` | `fin-u1-openai` | `duplicate_of` | MAJOR | `duplicate_of` `C-012` (`INV-HUB-17`) | `src/herdr_team/hub/_bd_snapshot.py:109-109` | First successful bead fetch after an outage can return a stale 304 |
| `C-252` | `fin-u3-openai-2` | `duplicate_of` | MINOR | `duplicate_of` `F-031` (`INV-CLI-05`) | `src/herdr_team/_herdr_space_adopt.py:217-219` | A stale Space label passes preflight despite contradictory live placement |
| `C-253` | `fin-u3-openai-2` | `duplicate_of` | MINOR | `duplicate_of` `C-238` (`INV-CLI-06`) | `src/herdr_team/_herdr_space_adopt.py:128-136` | Failed hc get probes are reported as a missing Space |
| `C-254` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-CLI-02` (P1) | `src/herdr_team/commands/spawn.py:248-260; src/herdr_team/commands/teams.py:310-315; src/herdr_team/cli.py:179,221-225` | Unknown launch machines do not produce the documented Space error |
| `C-255` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-CLI-05` (P1) | `src/herdr_team/commands/_teams_launch.py:589-596` | Ad-hoc fanout members can open their own Spaces |
| `C-256` | `fin-u3-openai-2` | `confirmed` | MAJOR | `INV-CLI-05` (P1) | `src/herdr_team/dispatch.py:128-149,172-179` | Team reuse treats missing runtime metadata as a match |
| `C-257` | `fin-u3-openai-2` | `confirmed` | NOTE | `INV-CLI-11` (P3) | `src/herdr_team/beads.py:204,501-515` | Doc-only: clarify limit=1000 is page size (do NOT remove pagination) |
| `C-267` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-OPS-18` (P2) | `tests/_git_fixtures.py:48-61 (and tests/conftest.py:138-142)` | Session Git template can modify a repository outside the test directory |
| `C-268` | `fin-u5-openai-2` | `duplicate_of` | MINOR *(was MAJOR)* | `duplicate_of` `F-077` (`INV-CLI-12`) | `tests/test_upgrade_command.py:942-942` | Remote health-check rollback test passes when no rollback occurred |
| `C-272` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-OPS-18` (P2) | `tests/test_teardown_worktree.py:303-318` | The alternate HEAD fixture has the same ancestry as main |
| `C-273` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-OPS-18` (P2) | `tests/test_post_merge_unmerged.py:173-174,310-311` | Post-merge notification test does not verify the recipient |
| `C-276` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-OPS-18` (P2) | `tests/_hc_fixtures.py:215-235` | RealisticHcRunner interprets child command flags as hc options |
| `C-278` | `fin-u3-openai-2` | `confirmed` | MINOR | `INV-OPS-18` (P2) | `tests/test_activity.py:203-222` | Stale Claude activity check ages an already resolved session |

---

## 6. Appendix B: Complete 125-Verified-Finding Traceability Table

Every single one of the **125** originally-verified findings (`F-001` .. `F-125`) from `/private/tmp/herdr-rswarm-20261220-193718/run/swarm-gate.json` (`1 CRITICAL`, `9 MAJOR`, `67 MINOR`, `48 NOTE`), mapped to its parent invariant and execution wave (`P0` .. `P3`).

| Finding ID | Severity | Domain | File:Line | Mapped `INV-*` | Wave | Title |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `F-001` | `CRITICAL` | CLI/Core | `src/herdr_team/commands/_spawn_cli.py:140` | `INV-CLI-01` | **Wave 0 (P0)** | Wave dispatch passes a bead option the spawn parser does not accept |
| `F-002` | `MAJOR` | Desktop UI/Mods | `herdr/mods/team/views/helpers/escalation.js:281-286` | `INV-UI-01` | **Wave 0 (P0)** | Escalation webhook URL with its path secret is written to client.log.jsonl on failure |
| `F-003` | `MAJOR` | CLI/Core | `src/herdr_team/_runbook_ops.py:642-659` | `INV-CLI-02` | **Wave 1 (P1)** | HTTP runbook launches pass no hub client to the team launcher |
| `F-004` | `MAJOR` | CLI/Core | `src/herdr_team/_worktree_probe.py:249-250` | `INV-CLI-04` | **Wave 0 (P0)** | Cleanup can permanently delete untracked work hidden by Git configuration |
| `F-005` | `MAJOR` | CLI/Core | `src/herdr_team/chains.py:311` | `INV-CLI-01` | **Wave 0 (P0)** | Webhook-derived bead_id is spliced into 'team spawn' argv and can inject CLI flags such as --bypass-permissions |
| `F-006` | `MAJOR` | CLI/Core | `src/herdr_team/commands/complete.py:427` | `INV-CLI-07` | **Wave 1 (P1)** | Post-merge reopening can persist a contradictory done handoff |
| `F-007` | `MAJOR` | CLI/Core | `src/herdr_team/commands/stop.py:72-74` | `INV-CLI-05` | **Wave 1 (P1)** | Stopping a bare local terminal can stop a different core's run |
| `F-008` | `MAJOR` | CLI/Core | `src/herdr_team/handoffs.py:296-301` | `INV-CLI-03` | **Wave 0 (P0)** | Remote completion verification ignores --verify-timeout |
| `F-009` | `MAJOR` | Hub | `src/herdr_team/hub/runtime.py:484-507` | `INV-HUB-01` | **Wave 1 (P1)** | Background reconcile loop discards rec_res['errors'] without logging |
| `F-010` | `MAJOR` | CLI/Core | `src/herdr_team/merge_queue.py:352-359` | `INV-CLI-03` | **Wave 0 (P0)** | Remote merge queue sends raw Git commands through a JSON-only runner |
| `F-011` | `MINOR` | Ops/Plugins/Tests | `README.md:20` | `INV-OPS-06` | **Wave 3 (P3)** | README advertises the removed agent-side handoff editor |
| `F-012` | `MINOR` | Ops/Plugins/Tests | `README.md:307` | `INV-OPS-06` | **Wave 3 (P3)** | Bearer-auth documentation incorrectly covers every hub route |
| `F-013` | `MINOR` | Desktop UI/Mods | `herdr/mods/port-forward/forward.py:222-225` | `INV-UI-03` | **Wave 1 (P1)** | A competing listener can be mistaken for the new SSH tunnel |
| `F-014` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/client_actions_studio.js:331` | `INV-UI-04` | **Wave 1 (P1)** | Selecting local model discovery falls back to the configured remote machine |
| `F-015` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/client_refresh.js:562-565` | `INV-UI-05` | **Wave 1 (P1)** | Hidden coupling between 25000/26000 ms literals and the configurable overallTimeoutMs |
| `F-016` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/views/agent_editor/form.js:27-28` | `INV-UI-09` | **Wave 3 (P3)** | Internal edBtn wrapper turns btn options back into three positional boolean flags |
| `F-017` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/views/automations/index.js:7` | `INV-UI-09` | **Wave 3 (P3)** | Unused makeSleepOpts import in automations/index.js |
| `F-018` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/views/automations/index.js:637-639` | `INV-UI-09` | **Wave 3 (P3)** | Five-level nested ternary computes activeTitle across two lines |
| `F-019` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/views/config/index.js:71-83` | `INV-UI-09` | **Wave 3 (P3)** | Two positional booleans on statusPill encode a three-state tone with a silently ignored flag |
| `F-020` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/views/inbox/everyone_feed.js:234-245` | `INV-UI-09` | **Wave 3 (P3)** | renderMessageCard repeats the same three-part in-flight predicate inside three nested ternaries |
| `F-021` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/views/ui.js:306-308` | `INV-UI-02` | **Wave 2 (P2)** | createAsyncHydrator swallows every hydration exception with an empty catch |
| `F-022` | `MINOR` | Desktop UI/Mods | `herdr/mods/team/views/ui.js:354-359` | `INV-UI-02` | **Wave 2 (P2)** | ui_action_error records the error-field name instead of the operation and entity key |
| `F-023` | `MINOR` | Ops/Plugins/Tests | `plugins/voice-agent/bin/say.py:152-169 (2893ee1)` | `INV-OPS-04` | **Wave 1 (P1)** | A Piper synthesis exception blocks the speech consumer indefinitely |
| `F-024` | `MINOR` | Ops/Plugins/Tests | `plugins/voice-agent/mods/voice-agent/main.js:299-305 (2893ee1)` | `INV-OPS-05` | **Wave 2 (P2)** | Read all bypasses global mute |
| `F-025` | `MINOR` | Ops/Plugins/Tests | `scripts/deploy.sh:44` | `INV-OPS-01` | **Wave 1 (P1)** | GitHub token passed inside a 'git -c credential.helper=...' argument is visible in the process list |
| `F-026` | `MINOR` | Ops/Plugins/Tests | `scripts/deploy.sh:128` | `INV-OPS-02` | **Wave 2 (P2)** | Deployment dry-run still deletes local files |
| `F-027` | `MINOR` | Ops/Plugins/Tests | `scripts/deploy_hub_swap.sh:70` | `INV-OPS-01` | **Wave 1 (P1)** | Hub bearer token placed in curl argv during health polling |
| `F-028` | `MINOR` | Ops/Plugins/Tests | `scripts/install_drain_service.sh:38-41` | `INV-OPS-03` | **Wave 2 (P2)** | POSIX installer accepts intervals rejected by the drain command |
| `F-029` | `MINOR` | CLI/Core | `src/herdr_team/_copilot_digest_retro.py:111-112` | `INV-CLI-08` | **Wave 2 (P2)** | An empty digest window reintroduces old messages |
| `F-030` | `MINOR` | CLI/Core | `src/herdr_team/_copilot_digest_retro.py:295-303` | `INV-CLI-08` | **Wave 2 (P2)** | Only the first deterministic rule from a bead survives retro |
| `F-031` | `MINOR` | CLI/Core | `src/herdr_team/_herdr_space_adopt.py:217-219` | `INV-CLI-05` | **Wave 1 (P1)** | Explicit Space verification accepts a stale label over contradictory live placement |
| `F-032` | `MINOR` | CLI/Core | `src/herdr_team/_merge_queue_bounce.py:22-29` | `INV-CLI-07` | **Wave 1 (P1)** | Merge-queue bounce hand-rolls stage-label stripping instead of core.stage_labels.strip_stage_labels |
| `F-033` | `MINOR` | CLI/Core | `src/herdr_team/_merge_queue_bounce.py:135-136` | `INV-CLI-03` | **Wave 0 (P0)** | Failed merge bounce sends are marked delivered |
| `F-034` | `MINOR` | CLI/Core | `src/herdr_team/_merge_queue_bounce.py:135-136` | `INV-CLI-03` | **Wave 0 (P0)** | Truthiness check on a 3-tuple marks every immediate bounce send as delivered |
| `F-035` | `MINOR` | CLI/Core | `src/herdr_team/_merge_queue_bounce.py:329-334` | `INV-CLI-07` | **Wave 1 (P1)** | Merge finalization reports a bead closed after the close operation fails |
| `F-036` | `MINOR` | CLI/Core | `src/herdr_team/_runbook_ops.py:107-114` | `INV-CLI-02` | **Wave 1 (P1)** | Runbook preview re-implements group policy and misreads list-form scoped edit groups |
| `F-037` | `MINOR` | CLI/Core | `src/herdr_team/_runbook_ops.py:623-636` | `INV-CLI-01` | **Wave 0 (P0)** | Wave runbooks discard the requested no-worktree setting |
| `F-038` | `MINOR` | CLI/Core | `src/herdr_team/_runtime_fingerprint.py:172-185` | `INV-CLI-10` | **Wave 3 (P3)** | Three diverging copies of --model/-m argv parsing |
| `F-039` | `MINOR` | CLI/Core | `src/herdr_team/_terminals_resolve.py:198-201` | `INV-CLI-05` | **Wave 1 (P1)** | Project-scoped friendly-name resolution treats missing metadata as a project match |
| `F-040` | `MINOR` | CLI/Core | `src/herdr_team/_worktree_removal.py:40` | `INV-CLI-04` | **Wave 0 (P0)** | Branch cleanup can verify ancestry against a tag instead of the recorded base branch |
| `F-041` | `MINOR` | CLI/Core | `src/herdr_team/_worktree_trust.py:58` | `INV-CLI-03` | **Wave 0 (P0)** | The shared trust script fails on targets without os.fchmod |
| `F-042` | `MINOR` | CLI/Core | `src/herdr_team/agents.py:633-656` | `INV-CLI-09` | **Wave 2 (P2)** | Agent listing accepts profiles that lookup rejects |
| `F-043` | `MINOR` | CLI/Core | `src/herdr_team/ci_loop.py:420-425` | `INV-CLI-08` | **Wave 2 (P2)** | CI dispatch re-derives check info from a 4000-char truncated preview |
| `F-044` | `MINOR` | CLI/Core | `src/herdr_team/commands/_move_preflight.py:128-129` | `INV-CLI-05` | **Wave 1 (P1)** | Move trusts a run label without checking canonical terminal ownership |
| `F-045` | `MINOR` | CLI/Core | `src/herdr_team/commands/_move_session.py:51-53` | `INV-CLI-06` | **Wave 1 (P1)** | An hc get failure is treated as evidence that a moving agent is idle |
| `F-046` | `MINOR` | CLI/Core | `src/herdr_team/commands/_spawn_rollback.py:182-184` | `INV-CLI-06` | **Wave 1 (P1)** | Failed recovery probes trigger destructive rollback of potentially live launches |
| `F-047` | `MINOR` | CLI/Core | `src/herdr_team/commands/_spawn_rollback.py:254-274` | `INV-CLI-06` | **Wave 1 (P1)** | Failed worktree creation can remove a pre-existing worker checkout |
| `F-048` | `MINOR` | CLI/Core | `src/herdr_team/commands/_teams_launch.py:466` | `INV-CLI-02` | **Wave 1 (P1)** | An explicit launch checkpoint can reuse children from another parent bead |
| `F-049` | `MINOR` | CLI/Core | `src/herdr_team/commands/merge.py:415-431` | `INV-CLI-07` | **Wave 1 (P1)** | Queued merges silently ignore --require-verification |
| `F-050` | `MINOR` | CLI/Core | `src/herdr_team/commands/messaging.py:348-352` | `INV-CLI-07` | **Wave 1 (P1)** | max_hops needs-human labeling failure is swallowed while the error claims the bead was labeled |
| `F-051` | `MINOR` | CLI/Core | `src/herdr_team/commands/move.py:176-182` | `INV-CLI-06` | **Wave 1 (P1)** | Migration starts a replacement even when the original terminal could not be killed |
| `F-052` | `MINOR` | Hub | `src/herdr_team/hub/_reconciler_bead_notices.py:719-741` | `INV-HUB-08` | **Wave 2 (P2)** | Bead change gate and event builder compare different field sets |
| `F-053` | `MINOR` | Hub | `src/herdr_team/hub/_reconciler_exit_and_lead.py:27` | `INV-HUB-08` | **Wave 2 (P2)** | Shell-agent set is redefined with different members than assignments.py |
| `F-054` | `MINOR` | Hub | `src/herdr_team/hub/_reconciler_post_merge.py:51-61` | `INV-HUB-09` | **Wave 2 (P2)** | Nested TypeError fallbacks probe the bd client signature and hide real errors |
| `F-055` | `MINOR` | Hub | `src/herdr_team/hub/_reconciler_post_merge.py:347-354` | `INV-HUB-10` | **Wave 2 (P2)** | Post-merge scan throttle is stored by monkey-patching a private attribute onto HubStore |
| `F-056` | `MINOR` | Hub | `src/herdr_team/hub/_reconciler_starting.py:204-257` | `INV-HUB-12` | **Wave 3 (P3)** | Starting-run and lead-run label enrichment copy the same query, verify and merge loop |
| `F-057` | `MINOR` | Hub | `src/herdr_team/hub/_roster_watch.py:397-413` | `INV-HUB-06` | **Wave 2 (P2)** | Replacing a watched roster directory can stop subsequent change detection |
| `F-058` | `MINOR` | Hub | `src/herdr_team/hub/core_repo.py:372-418` | `INV-HUB-03` | **Wave 1 (P1)** | Historical run events are attributed to a persistent worker's current bead |
| `F-059` | `MINOR` | Hub | `src/herdr_team/hub/reconciler.py:214-234` | `INV-HUB-05` | **Wave 1 (P1)** | Failed starting-run adoption can reuse the previous run's observation |
| `F-060` | `MINOR` | Hub | `src/herdr_team/hub/runtime.py:124` | `INV-HUB-01` | **Wave 1 (P1)** | Background task failure funnel logs an interpolated message with no diag event |
| `F-061` | `MINOR` | Hub | `src/herdr_team/hub/store_merge_queue.py:486-518` | `INV-HUB-04` | **Wave 1 (P1)** | Retry bypasses the merge queue's duplicate-work guard |
| `F-062` | `MINOR` | Hub | `src/herdr_team/hub/wave.py:507-512` | `INV-HUB-07` | **Wave 2 (P2)** | Enabling auto-merge does not reevaluate an already examined verified child |
| `F-063` | `MINOR` | Hub | `src/herdr_team/hub/webhook_catalog.py:19` | `INV-HUB-02` | **Wave 1 (P1)** | Default webhook prompt template passes raw external payload to agents without an untrusted-data fence |
| `F-064` | `MINOR` | CLI/Core | `src/herdr_team/merge_queue.py:252-258` | `INV-CLI-04` | **Wave 0 (P0)** | Merge queue overwrites newer commits on a worker branch without a checkout |
| `F-065` | `MINOR` | CLI/Core | `src/herdr_team/merge_queue.py:533-534` | `INV-CLI-04` | **Wave 0 (P0)** | A checkout switch during verification redirects the fast-forward |
| `F-066` | `MINOR` | CLI/Core | `src/herdr_team/session_conv.py:184-186` | `INV-CLI-11` | **Wave 3 (P3)** | Unused merge() alias forwards to merge_consecutive_roles() with zero callers |
| `F-067` | `MINOR` | CLI/Core | `src/herdr_team/session_readers.py:576` | `INV-CLI-05` | **Wave 1 (P1)** | Migration can copy another agent's conversation from a shared working directory |
| `F-068` | `MINOR` | CLI/Core | `src/herdr_team/worktrees.py:30-33` | `INV-CLI-11` | **Wave 3 (P3)** | Four private # noqa: F401 re-exports in worktrees.py have zero callers |
| `F-069` | `MINOR` | Desktop UI/Mods | `tests/_herdr_loader.mjs:689-693` | `INV-UI-08` | **Wave 1 (P1)** | The shared spawn drain silently discards rejected UI tasks |
| `F-070` | `MINOR` | CLI/Core | `tests/test_architecture_hygiene.py:96-104` | `INV-CLI-12` | **Wave 2 (P2)** | Layering gate misses package-level submodule imports |
| `F-071` | `MINOR` | CLI/Core | `tests/test_install_scripts.py:265-268` | `INV-CLI-12` | **Wave 2 (P2)** | Atomic-install test loses argument boundaries in paths containing spaces |
| `F-072` | `MINOR` | Desktop UI/Mods | `tests/test_mod_bulk_select.mjs:480-484` | `INV-UI-08` | **Wave 1 (P1)** | Checking-mode no-op assertion examines an already drained queue |
| `F-073` | `MINOR` | Desktop UI/Mods | `tests/test_mod_remote_files.mjs:170-178` | `INV-UI-08` | **Wave 1 (P1)** | Binary transfer boundary test duplicates the production chunk planner |
| `F-074` | `MINOR` | Desktop UI/Mods | `tests/test_mod_remote_files.mjs:288` | `INV-UI-08` | **Wave 1 (P1)** | Download corruption fixture never exercises the checksum comparison |
| `F-075` | `MINOR` | Desktop UI/Mods | `tests/test_mod_render_perf_indexes.mjs:1234-1235` | `INV-UI-08` | **Wave 1 (P1)** | The all-view render test enforces node budgets on only two renderers |
| `F-076` | `MINOR` | CLI/Core | `tests/test_upgrade_command.py:446` | `INV-CLI-12` | **Wave 2 (P2)** | Offline upgrade test can invoke the real remote hc runner |
| `F-077` | `MINOR` | CLI/Core | `tests/test_upgrade_command.py:941-942` | `INV-CLI-12` | **Wave 2 (P2)** | Remote rollback test passes when no rollback occurred |
| `F-078` | `NOTE` | Desktop UI/Mods | `herdr/mods/remote-files/body_views.js:105-118` | `INV-UI-09` | **Wave 3 (P3)** | Six-level nested ternary maps view.fileKind to kindLabel |
| `F-079` | `NOTE` | Desktop UI/Mods | `herdr/mods/remote-files/paths.js:104-105` | `INV-UI-09` | **Wave 3 (P3)** | Redundant startsWith("/") branch in joinPosix returns the same call as the fallthrough |
| `F-080` | `NOTE` | Desktop UI/Mods | `herdr/mods/remote-files/ui_parts.js:21` | `INV-UI-09` | **Wave 3 (P3)** | actionBtn repeats a three-level ternary across three colors with an identical active ? t.foreground : t.foreground arm |
| `F-081` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client.js:535-542` | `INV-UI-07` | **Wave 3 (P3)** | Superseded bead-fetch wrappers are kept only for tests |
| `F-082` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client.js:691-702` | `INV-UI-07` | **Wave 3 (P3)** | reconcileSnapshot's polymorphic third parameter has no string caller |
| `F-083` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client_actions_studio.js:8` | `INV-UI-06` | **Wave 2 (P2)** | Slug regex is redefined in many modules even though form.js already exports one |
| `F-084` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client_actions_studio.js:182-197` | `INV-UI-06` | **Wave 2 (P2)** | Mirror-write and list-upsert block is copied four times and the copies have already drifted |
| `F-085` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client_actions_studio.js:250-256` | `INV-UI-07` | **Wave 3 (P3)** | getAgentState accepts a project argument it never uses |
| `F-086` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client_optimistic.js:10-17` | `INV-UI-06` | **Wave 2 (P2)** | Stage-label vocabulary is defined separately in the mutation and projection layers |
| `F-087` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client_transport.js:5` | `INV-UI-06` | **Wave 2 (P2)** | Transport layer imports a views helper, which creates import cycles |
| `F-088` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/client_transport.js:538-556` | `INV-UI-06` | **Wave 2 (P2)** | resolveDiffExecTarget duplicates resolveRunExecTarget and already handles an empty machine differently |
| `F-089` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/lifecycle.js:173-174` | `INV-UI-05` | **Wave 1 (P1)** | DATA_VERSION bump is reimplemented inline instead of using bumpDataVersion |
| `F-090` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/main.js:354-358` | `INV-UI-05` | **Wave 1 (P1)** | refreshHubAfterMutation ignores its argument and resolves at once, but callers await it with sleepOpts |
| `F-091` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/views/automations/index.js:225-231` | `INV-UI-05` | **Wave 1 (P1)** | Refresh-after-mutation fallback is written inline about 90 times while a helper stays private |
| `F-092` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/views/helpers/timeline.js:173-194` | `INV-UI-09` | **Wave 3 (P3)** | formatRunEventThreadEntry switches on subEvent once for badge and repeats it as a four-level ternary for summary |
| `F-093` | `NOTE` | Desktop UI/Mods | `herdr/mods/team/views/ui.js:34-42` | `INV-UI-09` | **Wave 3 (P3)** | Three stacked nested ternaries in btn repeat danger and primary variant precedence |
| `F-094` | `NOTE` | Ops/Plugins/Tests | `plugins/voice-agent/bin/bifrost_common.py:137-147 (2893ee1)` | `INV-OPS-07` | **Wave 3 (P3)** | Six levels of nesting in find_bifrost_base_url hide the models.json scan |
| `F-095` | `NOTE` | Ops/Plugins/Tests | `plugins/voice-agent/mods/voice-agent/main.js:677-692 (2893ee1)` | `INV-OPS-07` | **Wave 3 (P3)** | Back-to-back five-level and four-level nested ternaries duplicate scope dispatch for agentsLabel and agentsTip |
| `F-096` | `NOTE` | CLI/Core | `src/herdr_team/_delivery_helpers.py:25-44` | `INV-CLI-10` | **Wave 3 (P3)** | Delivery helpers re-implement core.time UTC helpers under new names |
| `F-097` | `NOTE` | CLI/Core | `src/herdr_team/_delivery_helpers.py:403-419` | `INV-CLI-10` | **Wave 3 (P3)** | Ack field list is hand-copied in four places |
| `F-098` | `NOTE` | CLI/Core | `src/herdr_team/_herdr_harness.py:12-40` | `INV-CLI-10` | **Wave 3 (P3)** | _toml_basic_str is a verbatim copy of config._toml_str |
| `F-099` | `NOTE` | CLI/Core | `src/herdr_team/_hub_client_ops.py:530-539` | `INV-CLI-10` | **Wave 3 (P3)** | retarget_delivery duplicated on ResourcesClient for a /messages endpoint |
| `F-100` | `NOTE` | CLI/Core | `src/herdr_team/_mod_installer.py:102-103` | `INV-CLI-09` | **Wave 2 (P2)** | Tar member limits are checked only after all metadata has been collected |
| `F-101` | `NOTE` | CLI/Core | `src/herdr_team/_runbook_extract.py:36-39` | `INV-CLI-11` | **Wave 3 (P3)** | _sanitize_slug is dead code but is re-exported through _runbook_ops.__all__ |
| `F-102` | `NOTE` | CLI/Core | `src/herdr_team/_terminal_helpers.py:97-106` | `INV-CLI-11` | **Wave 3 (P3)** | infer_local_machine_for_snapshot has no callers and discards two of its parameters |
| `F-103` | `NOTE` | CLI/Core | `src/herdr_team/_worktree_merge.py:368` | `INV-CLI-04` | **Wave 0 (P0)** | The merge executes a different ref from the one inspected in preflight |
| `F-104` | `NOTE` | CLI/Core | `src/herdr_team/activity.py:63-65` | `INV-CLI-11` | **Wave 3 (P3)** | Dead duplicate detector constants left in activity.py after the split |
| `F-105` | `NOTE` | CLI/Core | `src/herdr_team/ci_loop.py:344-349` | `INV-CLI-08` | **Wave 2 (P2)** | _escalate_ci_failure takes ci_info and max_retries but never reads them |
| `F-106` | `NOTE` | CLI/Core | `src/herdr_team/commands/assign.py:312-323` | `INV-CLI-11` | **Wave 3 (P3)** | Four-level nested conditional inside inline lambda formats assignment output |
| `F-107` | `NOTE` | Hub | `src/herdr_team/hub/_migrations_v1_v20.py:140-144` | `INV-HUB-11` | **Wave 2 (P2)** | Migration 1 base schema already contains columns that later migrations add |
| `F-108` | `NOTE` | Hub | `src/herdr_team/hub/_reconciler_exit_and_lead.py:174-183` | `INV-HUB-10` | **Wave 2 (P2)** | Reconciler helpers run raw SQL through store.db.conn instead of the repository layer |
| `F-109` | `NOTE` | Hub | `src/herdr_team/hub/_reconciler_exit_and_lead.py:269-310` | `INV-HUB-12` | **Wave 3 (P3)** | _has_only_terminal_lead_runs is named as a predicate but returns two flags |
| `F-110` | `NOTE` | Hub | `src/herdr_team/hub/_reconciler_leases.py:66-85` | `INV-HUB-09` | **Wave 2 (P2)** | _free_bead_in_bd re-implements the brief-issue fetch and label filter from _reconciler_questions |
| `F-111` | `NOTE` | Hub | `src/herdr_team/hub/_reconciler_questions.py:146-150` | `INV-HUB-08` | **Wave 2 (P2)** | Reconciler removes stage labels by string literal instead of the stage_labels constants |
| `F-112` | `NOTE` | Hub | `src/herdr_team/hub/_reconciler_starting.py:180-183` | `INV-HUB-08` | **Wave 2 (P2)** | Lead enrichment queries re-declare lead roles differently from _LEAD_ROLES |
| `F-113` | `NOTE` | Hub | `src/herdr_team/hub/_reconciler_watchdog.py:391-396` | `INV-HUB-12` | **Wave 3 (P3)** | Interrupt dispatch selection is copied from the lease breaker |
| `F-114` | `NOTE` | Hub | `src/herdr_team/hub/_reconciler_watchdog_helpers.py:403-436` | `INV-HUB-12` | **Wave 3 (P3)** | Human and Lead watchdog notice builders copy the sender qualification and payload |
| `F-115` | `NOTE` | Hub | `src/herdr_team/hub/app.py:49` | `INV-HUB-10` | **Wave 2 (P2)** | Server imports HubError from the client facade instead of core.errors |
| `F-116` | `NOTE` | Hub | `src/herdr_team/hub/delivery.py:174-185` | `INV-HUB-13` | **Wave 3 (P3)** | Persistent dispatch posts the same queued message from two copies of the call |
| `F-117` | `NOTE` | Hub | `src/herdr_team/hub/http.py:195-213` | `INV-HUB-13` | **Wave 3 (P3)** | gzip cache has locked and unlocked copies but its only caller always passes a lock |
| `F-118` | `NOTE` | Hub | `src/herdr_team/hub/routes/messages.py:127-152` | `INV-HUB-10` | **Wave 2 (P2)** | Ack route rebuilds a synthetic snapshot from HubContext private cache |
| `F-119` | `NOTE` | Hub | `src/herdr_team/hub/routes/messages.py:249-265` | `INV-HUB-13` | **Wave 3 (P3)** | Request-snapshot acquisition and identity enrichment repeated in three routes |
| `F-120` | `NOTE` | Hub | `src/herdr_team/hub/routes/snapshot.py:111-114` | `INV-HUB-10` | **Wave 2 (P2)** | Snapshot route reaches into bd sync privates to repeat the generation check |
| `F-121` | `NOTE` | Hub | `src/herdr_team/hub/routes/teams.py:61-81` | `INV-HUB-13` | **Wave 3 (P3)** | File-backup/DB-upsert rollback block copied between teams and runbooks routes |
| `F-122` | `NOTE` | Hub | `src/herdr_team/hub/store_webhook_events.py:201-252` | `INV-HUB-11` | **Wave 2 (P2)** | Test-only create_webhook_event duplicates the admission INSERT |
| `F-123` | `NOTE` | Hub | `src/herdr_team/hub/store_webhooks.py:32-39` | `INV-HUB-11` | **Wave 2 (P2)** | Per-request PRAGMA probes guard webhook columns that migrations always create |
| `F-124` | `NOTE` | CLI/Core | `src/herdr_team/hub_client.py:102-107` | `INV-CLI-10` | **Wave 3 (P3)** | HubClient._request re-implements HubTransport.request |
| `F-125` | `NOTE` | CLI/Core | `tests/test_ci_loop_and_chains.py:31-47` | `INV-CLI-12` | **Wave 2 (P2)** | Test module redefines helpers already shared in tests/_hub_fixtures.py |
