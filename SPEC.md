# Herdr Team Manager v1 Specification (`SPEC.md`)

Date: 2026-11-22 (Revised after multi-model adversarial review + remote `hc` requirement)
Target repo: `<repo-path>`
Target runtime: Herdr Desktop (`herdr-app` on laptop) + remote/local `herdr-core` (`hc`) machines over NetBird (`<hub-host>` at `<hub-ip>`)

---

## 1. Summary and Design Constraints

Build a Munder Difflin PRO-inspired team-management interface inside `herdr-app` that launches, monitors, and coordinates coding-agent workers across the operator's laptop and remote `herdr-core` (`hc`) servers (starting with `<hub-host>`).

- **No Munder Difflin code or assets.** Reproduce UX workflows only (reference: `https://munderdiffl.in/pro/`).
- **Remote-first, single source of truth:**
  - `herdr-core` (`hc`) owns live terminal processes, OSC 7501 status, `hc ls --json`, `hc send`, and SSH machine links (`--on <machine>`).
  - `bd serve` on `<hub-host>` (NetBird `wt0` `<hub-ip>:8420`) owns beads, comments, labels, and `bd memories`.
  - `team-hub` on `<hub-host>` (NetBird `wt0` `<hub-ip>:8421`, FastAPI + SQLite WAL) owns cross-machine run intents/history (`runs`), routed message history (`messages`), scheduled automations (`automations`, `automation_runs`), and non-bead notes (`notes`).
- **One Herdr mod (`team`), not five.** Internal view router (`Room`, `Board`, `Inbox`, `Automations`, `Memory`, `Temps`) backed by `~/.config/herdr-app/layouts/team.json`.
- **Deferred to v2:** OpenBao token minting (`policy` field kept optional/unused in v1), `Outside` webhooks/Slack, UI-side send queues, `1:1` / `Deliveries paused` toggles, and session JSONL context%/spend parsing.

---

## 2. Verified Platform Facts

Checked directly on `<laptop-host>` (laptop) and `<hub-host>` (remote Linux host):

| Component | Verified Fact | Evidence |
|---|---|---|
| Herdr mods (`<laptop-host>`) | `exec(..., { cwd, on })`, `hc(args)`, `readTextFile(p, { on })`, `fetch()`, `openOverlay`, `setAgentOrder` exist natively. `watchFolder` is local-only (poll/fetch remotes). | `~/.config/herdr-app/herdr.d.ts`, `AGENTS.md` |
| Remote `hc` mesh | `<hub-host>` is connected (`state: "connected"`, `keeps_running_after_logout: true`, `version: 0.1.21`). `hc run --on <m>`, `hc send`, `hc exec --on <m>` work natively. | `hc machine ls`, `hc --skill` |
| Harnesses & OSC 7501 | `claude` (`--model`, `--append-system-prompt`), `pi` (`--model`, `--append-system-prompt`), `codex` (`--no-daemon -m`) verified; all 3 emit OSC 7501 (`working`/`done`/`idle`). | `hc ls --json`, CLI `--help` |
| `Send` vs `Steer` | `hc send --if idle` delivers only when idle; `hc send` delivers on next/active turn (honoring `draft_wait`). | `hc send --help` |
| `bd` (`1.3.4`) | Installed on both `<laptop-host>` (`~/.local/bin/bd`) and `<hub-host>` (`~/.local/bin/bd`). Has `bd serve` (`/v0` OpenAPI), `bd init --server` (`dolt sql-server`), `bd worktree` (auto-shares repo `.beads/`), `bd remember`/`memories`, `bd list --all --limit 0`. Note: `bd connect` is post-`1.3.4`; remote HTTP clients call `bd serve` `/v0` directly while `<hub-host>` worktrees share local `dolt sql-server`. | `bd --help`, `bd serve --help`, `bd worktree --help` |
| NetBird on `<hub-host>` | Interface `wt0` (`<hub-ip>`, `Linux x86_64`) is reachable from `<laptop-host>` (`0%` loss); ports `8420`/`8421` are free; `uv`, `python3`, `hc`, `claude`, `codex`, `pi`, `git`, `systemctl` exist (`dolt` binary to be installed in `~/.local/bin/dolt` for `--server` mode). | `ping`, `hc exec --on <hub-host>` |

---

## 3. Architecture Overview

```
Laptop (`<laptop-host>`, Herdr Desktop, layout: team.json)
  |
  +-- Unified `team` mod (~/.config/herdr-app/mods/team/)
  |     |-- Left rail: view router (Room | Board | Inbox | Automations | Memory | Temps),
  |     |              machine filter (All | local | <hub-host>), agent cards
  |     |-- Room view: live terminal block + direct Send/Steer composer + bead drawer
  |     |-- Board view: 5-col Kanban / List + Task Detail modal (fetches bd serve)
  |     |-- Inbox view: Ask-Me queue + Everyone log (fetches team-hub + hc agents)
  |     |-- Automations / Memory / Temps views (fetches team-hub + bd memories)
  |
  +-- `team` CLI (`uv` Python package, callable by Lead, operator, or mod via `exec`)
        |-- `team spawn <agent> <bead_id> [--on <machine>] [--repo <path>]`
        |-- `team send <target> <msg> [--mode send|steer] [--kind request|report|note]`
        |-- `team ask <bead_id> <question> [--option <opt>...] [--recommended <idx>]`
        |-- `team answer <question_id> <answer>`
        |-- `team complete <bead_id> [--outcome review|done|failed|needs-human]`
        |-- `team clean <run_id|bead_id> [--yes]`
        |-- `team reconcile`

NetBird Mesh (`wt0`: <hub-ip> -- WireGuard encrypted, unreachable outside NetBird)
  |
  +-- `<hub-host>` (`systemd --user` services)
        |-- `dolt sql-server` (`127.0.0.1:3307`) -> concurrent local multi-writer backend
        |-- `bd serve` (`<hub-ip>:8420`, `--allow-non-loopback`, `--auth-token-file`,
        |               `--allowed-host <hub-host>`) -> `/v0` HTTP API over NetBird
        |-- `team-hub` (`<hub-ip>:8421`, FastAPI + SQLite WAL, Bearer token auth)
              |-- SQLite tables: `runs`, `messages`, `questions`, `automations`, `automation_runs`, `notes`, `team_presets`
              |-- Background scheduler loop (every 30s) -> spawns due missions via `hc run`
              |-- Reconciler -> checks `hc ls --json` against `runs` to catch exited workers
```

### Why `dolt sql-server` + `bd serve` + `team-hub` on `<hub-host>`?
- **`dolt sql-server` (`127.0.0.1:3307`) + `bd serve` (`<hub-ip>:8420`):** In `bd 1.3.4`, git worktrees on `<hub-host>` automatically discover the main repo's `.beads/` (`bd worktree --help`) and talk concurrently to local `dolt sql-server` with zero embedded lock collisions, while laptop clients (`herdr-app` mod + laptop `team` CLI) call `bd serve`'s authenticated `/v0` HTTP API over WireGuard (`wt0`).
- **`team-hub` (`<hub-ip>:8421`):** Stores operational datasets `bd` does not own (`runs` with `base_commit`/`worktree`/`machine`, `messages`, structured `questions`, `automations` + `automation_runs`, `notes`) in one transactional SQLite WAL DB, plus enforces `max_concurrent_runs` (default `4`) and blocks recursive temp spawns.

---

## 4. File Layout

### 4.1 Repository (`<repo-path>`)

```
<repo-path>/
  SPEC.md
  pyproject.toml                  # uv project exposing `team` and `team-hub` scripts
  src/herdr_team/
    __init__.py
    config.py                     # ~/.config/herdr-team/config.toml + token loading
    cli.py                        # `team` CLI (spawn, send, complete, clean, reconcile, teams, agents)
    agents.py                     # parse agents/*.md frontmatter + Roo Code .roomodes interop
    teams.py                      # parse/save teams/*.yaml presets + Lead roster formatter
    beads.py                      # `bd` CLI / HTTP client + single-partition classifier
    herdr.py                      # `hc` wrapper supporting local and `--on <machine>`
    worktrees.py                  # remote/local git worktree + complete diff inspection
    hub_client.py                 # HTTP client to `team-hub` (<hub-ip>:8421)
    hub_server.py                 # `team-hub` FastAPI + SQLite WAL + scheduler + reconciler
  tests/
    test_classifier.py
    test_agents.py
    test_teams.py
    test_hub.py
    test_spawn_rollback.py
  agents/                         # example catalog (installed to ~/.config/herdr-team/agents/)
    planner.md
    coder.md
    reviewer.md
  teams/                          # starter team presets (installed to ~/.config/herdr-team/teams/)
    coding.yaml
    review.yaml
  deploy/
    herdr-dolt.service            # systemd --user unit for dolt sql-server on `<hub-host>`
    herdr-bd-serve.service        # systemd --user unit for `<hub-host>`
    herdr-team-hub.service        # systemd --user unit for `<hub-host>`
```

### 4.2 Herdr Desktop Config (`~/.config/herdr-app/` on laptop)

```
~/.config/herdr-app/
  layouts/
    team.json                     # cloned/adapted from `main`, hosts unified `team` mod
    team.svg
  mods/
    team/
      mod.json                    # { "place": "none", "focusable": true }
      main.js                     # view router + reactive Herdr + debounced HTTP polling
      views/                      # board.js, inbox.js, room.js, panels.js, sidebar.js
      icons/*.svg
```

### 4.3 Per-Host Config & State

- **Laptop & any client machine (`~/.config/herdr-team/`):**
  - `config.toml`: `bd_url = "http://<hub-ip>:8420"`, `hub_url = "http://<hub-ip>:8421"`, `token_file`, `default_machine = "<hub-host>"`, `worktree_root`, `repos` map.
  - `agents/*.md`: agent definitions (copied/synced or read from repo).
  - Token file (`mode 0600`): `BEADS_HTTP_TOKEN` / `TEAM_HUB_TOKEN` (never committed).
- **`<hub-host>` (`~/.local/state/herdr-team/`):**
  - `hub.db` (SQLite WAL)
  - `bd-token` (`mode 0600`, read by `bd serve --auth-token-file`)
  - `hub-token` (`mode 0600`, read by `team-hub`)

---

## 5. Agent Definition Schema (`agents/<slug>.md`)

Supports both the minimal Herdr frontmatter format (`name` as identifier) and Roo Code custom-mode union fields (`slug` as identifier, `name` as display name, plus `camelCase` aliases `roleDefinition`, `whenToUse`, `customInstructions`):

```yaml
---
slug: coder                       # optional if `name` is the slug, [a-z0-9-]{1,32}
name: Implementer Coder           # required: slug (legacy) or UI display name (when `slug` is set)
harness: claude                   # required: claude | codex | pi
model: sonnet                     # required: harness-specific model id/alias
role: Implementer                 # required: short UI pill
description: Implements well-scoped engineering beads.   # optional Roo Code summary
role_definition: >-               # optional (`roleDefinition` alias): prepended persona prompt
  You are a focused software engineer working on a single bead.
when_to_use: >-                   # optional (`whenToUse` alias): delegation guidance in rosters
  Delegate implementation tasks, bug fixes, and unit tests to this agent.
groups:                           # optional: Roo Code tool groups (`read`, `edit`, `command`, `mcp`)
  - read
  - - edit
    - fileRegex: "\\.(py|md)$"
      description: Python and Markdown files only
  - command
custom_instructions: >-           # optional (`customInstructions` alias): appended rules
  Always run relevant tests before reporting completion.
default_machine: <hub-host>       # optional: machine name from `hc machine ls` (null = local)
keep_worktree: on_dirty           # optional: on_dirty (default) | always
max_hops: 20                      # optional: advisory routing limit (0 disables)
policy: none                      # optional: reserved for v2 OpenBao integration
extra_args: []                    # optional: extra CLI flags
---

You work on a single bead in an isolated git worktree.
- Read the bead with `bd show $TEAM_BEAD_ID` before editing files.
- Record decisions and blockers with `bd comments add $TEAM_BEAD_ID "..."`.
- Report completion or blockers to your lead with `team send $TEAM_LEAD_ADDR "..."`.
```

- **Precedence:** Project profiles in `./agents/<slug>.md` override global profiles in `~/.config/herdr-team/agents/<slug>.md` in both `load_agent` and `list_agents`.
- **Prompt assembly (`build_system_prompt`):** Joins `role_definition`, markdown body, `custom_instructions`, formatted `groups` restrictions, extra sections (such as team rosters), and runtime `env_header`.
- **Roo Code `.roomodes` interop:** `team agents list|show|export-roomodes|import-roomodes` converts bidirectionally between `agents/*.md` and `.roomodes` YAML/JSON (`customModes`).

### 5.1 Direct `hc run` Launch (No `.sh` Wrapper)

Do **not** wrap harnesses inside a `.sh` script (which hides the binary from `hc` readiness/`draft_wait`/Codex detection and leaves secret files on disk):

| Harness | Direct `hc run` Argv | System Prompt | First Task |
|---|---|---|---|
| `claude` | `claude --model <model> [--extra_args...]` | `--append-system-prompt "<body_and_env_header>"` | Task arg to `hc run` |
| `pi` | `pi --model <model> [--extra_args...]` | `--append-system-prompt "<body_and_env_header>"` | Task arg to `hc run` |
| `codex` | `codex --no-daemon -m <model> [--extra_args...]` | Prepended to task arg | Task arg to `hc run` |

Environment context (`TEAM_RUN_ID`, `TEAM_BEAD_ID`, `TEAM_AGENT_NAME`, `TEAM_LEAD_ADDR`, `TEAM_MACHINE`, `BEADS_HTTP_TOKEN` if non-loopback) is passed cleanly without leaking in `ps`:
- `BEADS_HTTP_TOKEN_COMMAND` or pre-configured `~/.config/beads/` / `bd connect` on the target host avoids putting tokens in argv.
- Non-secret identifiers (`TEAM_RUN_ID`, `TEAM_BEAD_ID`, `TEAM_AGENT_NAME`, `TEAM_LEAD_ADDR`) go in `hc` `--label` flags and the initial task header.
- **Claude trust pre-seeding:** Before `hc run` for `claude`, `team spawn` ensures `<worktree_root>` (or `<worktree>`) is listed as trusted in `~/.claude.json` on the target machine via `hc exec [--on <machine>]` so workers never hang on Claude's interactive folder-trust prompt.

---

## 6. Beads (`bd`) Conventions & Single-Partition Classification

### 6.1 Queries and Labels
- Always fetch **all** issues with explicit unbounded flags: `bd list --all --limit 0 --json` and `bd ready --limit 0 --json` (or `bd serve` `/v0/beads/...` endpoints). Default `bd list` omits closed issues and truncates at 50!
- Allowed human/workflow labels on beads: `needs-human`, `review`, `failed`, `agent:<name>`.
- **Do NOT store ephemeral `hc:<addr>` or `wt:<branch>` labels in `bd`.** Runtime bindings live in `hc` labels (`team.run`, `team.bead`, `team.agent`) and `team-hub` (`runs` table).

### 6.2 Deterministic Board Columns (Every Bead Appears Once)

Evaluated in strict priority order on each issue `b`:

1. **Done:** `b.status == "closed"` (capped to recent 50 in UI, ignoring stale `failed`/`review` labels).
2. **Needs You:** `b.status == "blocked"` OR label in `{needs-human, failed}` OR active `run.status in {launch_stalled, exited_unreported}`.
3. **Review:** `review` in `b.labels`.
4. **In Progress:** `b.status == "in_progress"`.
5. **Ready:** `b.id in ready_ids`.
6. **Waiting (Deps):** `b.status == "open"` and `b.id not in ready_ids` (blocked by dependency beads, NOT needing human intervention).

### 6.3 Inbox (`Ask me` + `Everyone`)
- **Ask me:**
  1. Live agents with OSC 7501 `status === "blocked"` (or `error` from `terminals()`).
  2. Runs with `launch_stalled` (`first_message.sent == false`) or `exited_unreported` (worker exited while bead stayed `in_progress`).
  3. Beads in `Needs You` (`failed`, `needs-human`, `blocked`).
  4. Beads in `Review` (`review` label) showing full change summary (`git diff <base_commit>...HEAD` + `git status --porcelain`), with separate **`Merge Branch`** and **`Approve & Close`** actions.
- **Everyone:** Paginated query against `team-hub` `GET /messages?limit=200&q=...` + quick composer (`To: <target>` -> `team send`).

---

## 7. Wrapper CLI (`team`) & `team-hub` API

### 7.1 `team spawn <agent> <bead_id> [--on <machine>] [--repo <path>] [--json]`

Atomic intent-first workflow with full rollback:
1. Validate `agents/<agent>.md` and resolve target `machine` (`--on` -> `agent.default_machine` -> local) and `repo` path on that machine.
2. Check bead exists via `bd show <bead_id> --json`.
3. Create run intent in `team-hub` (`POST /runs/intent` with `{ bead_id, agent, machine, repo }`). Server enforces **at most 1 active run per bead** (`409 Conflict` if already `starting`/`running`).
4. On target machine (`hc exec --on <machine>` or local):
   - Capture `base_commit = git rev-parse HEAD` and `base_branch = git rev-parse --abbrev-ref HEAD`.
   - Create worktree `<worktree_root>/<repo_name>/<bead_id>--<run_id[:6]>` on branch `bead/<bead_id>--<run_id[:6]>` (using unique suffix per run avoids retry branch collisions!).
   - If `harness == "claude"`, ensure worktree path is trusted in `~/.claude.json`.
5. Claim bead: `bd update <bead_id> --claim --add-label agent:<agent>`.
6. Launch directly: `hc run --bg --json [--on <machine>] --name <agent>-<bead_id> --cwd <worktree> --label team.run=<run_id> --label team.bead=<bead_id> --label team.agent=<agent> -- <harness> ... <task>`.
7. **Rollback on failure at steps 4-6:** If any step fails, un-claim bead (`bd update <bead_id> -s open --no-assignee`), remove newly created worktree/branch, and mark `run_id` `aborted` in `team-hub`.
8. Check `first_message.sent`: update `team-hub` (`PATCH /runs/<run_id>`) with `{ terminal: "<machine/tN>", status: sent ? "running" : "launch_stalled" }`. If `launch_stalled`, label bead `needs-human`.

### 7.2 `team send`, `team ask`, and `team answer`

```
team send <target> <message> [--mode send|steer] [--kind request|report|note] [--bead <id>] [--json]
team ask <bead_id> <question> [--option <label>...] [--recommended <idx>] [--multi] [--json]
team answer <question_id> <answer> [--chosen <idx>...] [--json]
```

- **Terminal vs non-terminal message kinds (`--kind`):**
  - `request` (default from Lead/human): expects a reply; increments peer `hops`.
  - `report` / `note` (default for worker status updates): prefixed with `[kind=report: terminal, do not reply with ack]` so two agents do not enter thank-you/ack loops.
- **Send (`--mode send`):** Calls `hc send --if idle <target> <message>`. If target is busy (`status_mismatch`), exits non-zero with `{"error": "busy", "hint": "retry or use --mode steer"}` -- no hidden UI queue.
- **Steer (`--mode steer`):** Calls `hc send <target> <message>` immediately.
- **Structured human questions (`team ask` / `team answer`):**
  - `team ask` stores a concise question (<700 chars) + optional choices in `team-hub` (`POST /questions`), posts a comment to `bd`, and adds label `needs-human`.
  - `team answer` records the operator's answer in `team-hub` + `bd comments add`, removes `needs-human`, resets `hops` to `0`, and delivers the reply via `hc send` directly to the asking agent's live terminal (falling back to the Lead terminal if the worker has exited).
- **Advisory hop limit & temp spawn guardrails:**
  - `team spawn` sets `team.temp=1` label on worker runs; workers with `team.temp=1` cannot call `team spawn` recursively, and `team-hub` caps concurrent `running` temps (`max_concurrent_runs = 4` default).
  - On peer `request` sends (`from != "human"` and `from != lead`), `team-hub` increments `hops` (resets on `team answer` or human send). Over `max_hops`, `team send` refuses and labels bead `needs-human`.

### 7.3 `team complete <bead_id> [--outcome review|done|failed|needs-human] [--note <text>]`

- Updates `bd` (`review`/`failed`/`needs-human` label or `bd close` for `done`) + adds comment if `--note` given.
- Updates active run in `team-hub` (`ended_at`, `outcome`). Does **not** auto-delete dirty or unmerged worktrees.

### 7.4 `team clean <run_id|bead_id> [--yes]`

- Verifies no live `hc` terminal is still running for `run_id`.
- Checks `git status --porcelain` and unmerged commits vs `base_commit` on target machine; refuses without `--yes` if unmerged work exists.
- Removes worktree + branch via `hc exec --on <machine>` and sets `worktree_kept = 0` in `team-hub`.

### 7.5 `team reconcile` (and `team-hub` Background Reconciler)

Runs inside `team-hub` every 30s (and on demand via `team reconcile` or UI refresh):
- Queries `hc ls --all --json` (covers local + all connected remote machines!) and matches `team.run=<run_id>` labels against `runs` where `status in ('starting', 'running')`.
- If terminal `state == "finished"` (or missing from `hc ls --all`) while `run.status == "running"`:
  - Sets `run.status = "exited_unreported"`, `ended_at = now`, `exit_code = terminal.exit_code`.
  - Labels bead `failed` and adds comment `"Worker terminal <addr> exited (code <n>) without calling team complete."`.
- Never infers completion from OSC 7501 `done` or `idle` alone (Herdr `done` only means "unread turn").

### 7.6 Saved Team Presets (`teams/<slug>.yaml`) & `team-hub` `/teams` API

Reusable team presets live in `./teams/<slug>.yaml` (project) and `~/.config/herdr-team/teams/<slug>.yaml` (global, with project-over-global precedence) or in the `team_presets` SQLite table on `team-hub`:

```yaml
slug: coding                      # required, [a-z0-9-]{1,32}
name: Coding Team                 # required display name
description: Full delivery team   # optional
when_to_use: End-to-end beads     # optional (`whenToUse` alias)
default_machine: <hub-host>       # optional
launch_mode: lead                 # lead | fanout
lead: planner                     # optional lead agent slug
members:                          # non-empty list
  - agent: planner
    role: Lead
    count: 1                      # integer >= 1
    auto_spawn: true
    machine: <hub-host>           # optional override
    prompt: Break down the bead.  # optional member prompt
tags: [engineering]
```

- **CLI (`team teams`):**
  - `team teams list [--json]` and `team teams show <slug> [--json]` read merged presets with project-over-global precedence.
  - `team teams save <slug> --name <name> --members <agent[:role[:count[:auto]]],...> [--mode lead|fanout]` validates and writes `<slug>.yaml`.
  - `team teams launch <slug> <bead_id> [--on <machine>] [--repo <path>] [--mode lead|fanout] [--json]`:
    - `lead` mode injects a formatted team roster (including member `when_to_use` and `groups` restrictions) into the Lead agent's system prompt and spawns it on `<bead_id>`.
    - `fanout` mode creates child beads with `parent_id=<bead_id>` for `auto_spawn` members (or all members if none are flagged `auto_spawn`) and spawns `count` workers per member.
- **`team-hub` `/teams` endpoints:**
  - `GET /teams` and `GET /teams/{slug}` merge read-only presets from `--teams-dir` (`source: "file"`) with mutable SQLite `team_presets` rows (`source: "db"`, overriding matching file slugs).
  - `POST /teams` validates and upserts a preset into `team_presets`; `DELETE /teams/{slug}` deletes a DB preset (falling back to any matching file preset).

---

## 8. Unified `team` Mod UI (`~/.config/herdr-app/mods/team/`)

- **Single `mod.json` (`place: "none"`, `focusable: true`)**; `init()` guarded with `if (checking()) return;`.
- **Single-flight debounced refresh:** All `fetch()` calls to `bd serve` (`8420`) and `team-hub` (`8421`) use a single-flight lock + 1000 ms debounce + stale/offline banner if `<hub-host>` is unreachable over NetBird.
- **Left Sidebar (`team`):**
  - View router (`Room`, `Board`, `Inbox`, `Automations`, `Memory`, `Temps`) + `+ Add agent` + `Load Team` + `Search agents`.
  - **Load Team workflow:** Opens the saved team preset picker (backed by `team-hub` `GET /teams`), previews members/roles/launch mode (`lead` | `fanout`), and launches the team against a selected or newly created bead via `team teams launch`.
  - Machine filter pills (`All | local | <hub-host>`).
  - Agent cards sorted by urgency (`Needs you` > `Done (unread)` > `Working` > `Idle`), showing machine badge (`<hub-host>`), role pill, `model / harness`, OSC 7501 status word, assigned bead ID + title (never labeled "Finished bead" from OSC `done`), and `turn` count.
- **Room View:**
  - Live `{ agent: "focused" }` terminal block + machine badge + `Stop` (`hc interrupt`) + `IDE` button.
  - Bottom composer with `Send | Steer` toggle (`delivers when idle` vs `next turn`); shows inline busy error if `Send` hits a working agent.
  - Collapsible right drawer showing active bead description, `bd comments`, full git diff stat (`base_commit...HEAD` + working tree), and `Complete -> Review` / `Close` buttons.
- **Board View:**
  - Toolbar: counts, filter chips (`All | Asks me | Unassigned | <active assignees>`), search box, `Board | List` toggle, `+ New task`.
  - 6 columns (`Ready`, `In Progress`, `Review`, `Needs You`, `Waiting (Deps)`, `Done`) with priority signal bars (`P0`-`P4`) and `asks you` / `failed` / `review` chips.
  - Card click -> Task Detail modal (`DESCRIPTION`, `COMMENTS`, `ASSIGNEE` + `Spawn on <machine>`, `PRIORITY`, `MOVE TO`, `Open Room`, `Merge`, `Done`).
- **Automations / Memory / Temps Views:**
  - Automations: CRUD over `team-hub` `/automations` + run history (`/automation-runs`) + `Run now`.
  - Memory: queries `bd memories [search]` (`bd serve`) + `team-hub` `/notes` (`WHOSE MEMORY` + `KIND` filters + `Send to agent`).
  - Temps: reads `team-hub` `/runs` (machine, bead, agent, duration, outcome, worktree path, diff status, `Resume` / `Clean worktree`).

---

## 9. Security Model (Single-User + NetBird)

- **Network boundary:** Both `bd serve` (`8420`) and `team-hub` (`8421`) bind exclusively to `<hub-host>`'s NetBird IP (`<hub-ip>`) with WireGuard transport encryption and Bearer token files (`0600`).
- **Trust assumption:** Single operator across laptop and `<hub-host>` (`1 UID` per host). Advisory hop caps and `bd` provenances are operational guardrails, not adversarial multi-tenant sandboxes.

---

## 10. Failure Modes

| Failure | Detection | Behavior |
|---|---|---|
| `<hub-host>` / NetBird unreachable | `fetch()` or `hc --on <hub-host>` fails | Mod displays stale snapshot + red `Hub unreachable` banner; disables spawn/send until reconnected. |
| Duplicate spawn on same bead | `POST /runs/intent` returns `409 Conflict` | Abort before touching worktree or `bd`; return active `run_id` + terminal address. |
| Spawn failure mid-flight (steps 4-6) | Non-zero exit in worktree/claim/`hc run` | Un-claim bead, remove newly created worktree/branch, mark run `aborted`. |
| Claude trust dialog / stalled start | `first_message.sent == false` | Pre-seeding `~/.claude.json` prevents this; if triggered anyway, mark `launch_stalled`, label `needs-human`, surface `Peek` in `Ask me`. |
| Remote worker crash / unexpected exit | `team-hub` reconciler (`hc ls --all` `state == "finished"` while `run == "running"`) | Mark `exited_unreported`, label bead `failed`, retain worktree, surface `Resume in worktree` in `Ask me`. |
| `Send` while worker is busy | `hc send --if idle` returns `status_mismatch` | Keep text in Room composer; display `"Agent working -- retry or switch to Steer"`. |
| Lost terminal after remote `hc` restart | `hc` restores plain shell at same address | Reconciler sees new shell / idle state vs active `run_id` (`team.run` label check); never auto-replays tasks. |

---

## 11. Test Plan (Validated vs Theoretical)

### 11.1 Validated Now (Verified on `<laptop-host>` and `<hub-host>`)

- [x] `herdr-app check`, `herdr-app status`, `herdr-app commands`, `herdr-app ls` verified locally.
- [x] `herdr.d.ts` confirms `exec(..., { on })`, `hc`, `readTextFile(..., { on })`, `fetch`, `openOverlay`, `setAgentOrder`.
- [x] `hc machine ls` confirms `<hub-host>` connected with `keeps_running_after_logout: true`.
- [x] `hc ls --json` confirms Pi, Claude Code, and Codex emit OSC 7501.
- [x] `hc send --help` confirms `--if idle` and `--if working`.
- [x] `bd 1.3.4` verified on both `<laptop-host>` and `<hub-host>`; `bd serve --help` and `bd list --help` (`--all --limit 0`) verified.
- [x] NetBird interface `wt0` (`<hub-ip>`) and `uv`, `python3`, `systemctl` verified on `<hub-host>`.

### 11.2 Acceptance Tests (To Execute During Implementation)

0. **Gate #0 (Prerequisite before UI):** Install `dolt` (`linux-amd64`) on `<hub-host>`, initialize a test workspace with `bd init --server`, start `dolt sql-server` (`127.0.0.1:3307`) and `bd serve` (`<hub-ip>:8420`), inspect `GET /v0` OpenAPI from `<laptop-host>` over NetBird, and verify concurrent writes from `<laptop-host>` (HTTP) and a `bd worktree` on `<hub-host>` (`bd` CLI) succeed with zero Dolt lock errors.
1. **Unit tests (`uv run pytest`):**
   - Single-partition board classifier assigns every issue state (`closed`, `blocked`, `failed`, `needs-human`, `review`, `in_progress`, `ready`, dependency-blocked) to **exactly one** column.
   - `team-hub` SQLite `POST /runs/intent` rejects concurrent spawn on same bead (`409`).
   - Spawn rollback tests clean up worktree and un-claim bead when `hc run` fails.
2. **Remote harness integration (per harness: `pi`, `claude`, `codex` on `<hub-host>`):**
   - `team spawn <agent> <bead> --on <hub-host>` launches directly (no `.sh` wrapper), `first_message.sent == true` (zero Claude trust stall), `hc ls --json` shows remote OSC 7501 status on laptop.
   - Kill worker terminal -> `team-hub` reconciler marks `exited_unreported`, labels bead `failed`, preserves worktree.
   - Worker commits changes -> diff view shows `base_commit...HEAD` + working tree, `Merge` and `Approve & Close` work cleanly, `team clean` removes worktree after confirmation.
3. **Herdr mod checks & visual verification (`<laptop-host>`):**
   - `herdr-app check ~/.config/herdr-app/mods/team` exits 0.
   - `herdr-app do layout.switch --name team` shows zero errors in `herdr-app status`.
   - `herdr-app shot` visually verified across all 6 views (`Room`, `Board`, `Inbox`, `Automations`, `Memory`, `Temps`) including offline-hub stale banner state.
