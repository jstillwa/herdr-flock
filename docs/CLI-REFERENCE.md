# herdr-flock CLI and API Reference

This reference lists all `team` CLI subcommands, `team-hub` server flags, file schemas, and HTTP endpoints.

## 1. `team` CLI Reference

Every `team` subcommand accepts `--json` for JSON output, except `agents export-roomodes` and `agents import-roomodes`.

### `team spawn`

Start an agent worker on a bead worktree or in standby mode inside a repository.

```text
team spawn <agent> [bead_id] [options]
```

| Flag | Default | Description |
| --- | --- | --- |
| `agent` | Required | Agent profile slug (`^[a-z0-9-]{1,32}$`) |
| `bead_id` | Optional | Bead ID. Omit for ad-hoc or standby mode |
| `--on <machine>` | Profile or config `default_machine` | Target machine (`local`, paired `hc` alias, or canonical `core:<id>`). The CLI translates aliases locally via `hc machine ls` |
| `--repo <path_or_alias>` | Config `resolve_repo` | Repository path or key in `[repos]` |
| `--project <slug>` | `""` | Project slug (`^[a-z0-9-]{1,64}$`). Sets `TEAM_PROJECT` and `team.project` |
| `--lead <addr>` | `$HC_TERMINAL_ID` | Lead terminal address qualified on the invoking core (`TEAM_LEAD_ADDR`) |
| `--parent <addr>` | `lead` (if not Lead) | Parent terminal address qualified on the invoking core (`team.parent`) |
| `--task <text>` | None | Extra task instructions or initial prompt |
| `--as-lead` | `false` | Sets `team.lead=1` and `team.persistent=1`, and injects Lead delegation rules |
| `--persistent` | `false` | Sets `team.persistent=1` to bypass the temp `max_concurrent_runs` cap |
| `--no-worktree` | `false` | Start in the repo without a git worktree. Enforcement also triggers this when restricted `groups` omit `edit` |
| `--bypass-permissions` | `false` | Override profile to turn on harness permission and sandbox bypass flags |
| `--profile-markdown <md>` | None | Spawn ephemerally from inline YAML frontmatter and markdown without saving to `agents/` |
| `--harness {claude,codex,pi,agy}` | None | Spawn ephemerally with an inline harness instead of a saved profile |
| `--model <model>` | None | Model string required with `--harness` |
| `--override-harness {claude,codex,pi,agy}` | None | Override the profile harness while keeping its prompt, role, and capability groups |
| `--override-model <model>` | None | Override the profile model ID |
| `--override-thinking <level>` | None | Override the profile thinking or effort level |
| `--role <role>` | `Temp` | Role badge for inline `--harness` launches |
| `--display-name <name>` | `""` | Display name for inline `--harness` launches |
| `--title`, `--name <text>` | None | Custom terminal title (1-60 printable ASCII characters). Sets `team.title` |
| `--thinking <level>` | `""` | Thinking or effort level for inline `--harness` launches |
| `--keep-worktree {on_dirty,always}` | Profile or `on_dirty` | Worktree retention policy override. Defaults to profile setting, or `on_dirty` with `--harness` |
| `--max-hops <n>` | `20` | Peer-to-peer request hop cap for inline `--harness` launches |
| `--system-prompt <text>` | `""` | Prompt body for inline `--harness` launches |
| `--space [MACHINE/]SPACE_ID` | None | Attach a Lead or standalone agent as a new tab in an open Herdr Space. See **Herdr Space Placement (`--space`)** |
| `--json` | `false` | Print JSON output |

Before creating worktrees or claiming a bead, `team spawn` checks `pi` models against the target host catalog. If a model matches two or more providers, `team spawn` fails fast with `ambiguous_model` and lists `provider/model` IDs.

At launch, `team spawn` injects the agent's full global role memory (`=== ROLE MEMORY ===`). When you pass `bead_id`, it also injects the bead's latest handoff and up to 5 recent comments (`=== BEAD CURRENT STATE (<bead_id>) ===`). After `hc run --bg`, `team spawn` probes the terminal with `hc get` and `hc read`. If the worker exits during the startup probe window, `team spawn` rolls back and reports a launch failure.

Each spawned worker receives three prompt layers.

- **Role Protocol**: Built-in role-scoped guide in `herdr-team` (`src/herdr_team/protocol/LEAD-PROTOCOL.md` v2 for Team Leads spawned with `--as-lead`, covering git integration, orphaned `stage:review`/`stage:failed` adoption on startup, and reserving `stage:needs-human`/`team ask` for operator decisions; or `src/herdr_team/protocol/WORKER-PROTOCOL.md` v2 for execution workers).
- **Repository Bead Workflow**: `.agent/project/PROC-Bead-Workflow.md` read from the target worktree or repository when present.
- **Dynamic Project Scope and Standing Context Rules**: `TEAM_PROJECT` when set, matching enabled rules from `team-hub` (`=== STANDING CONTEXT RULES ===`), and stored agent memory and handoff state.

#### Herdr Space Placement (`--space`)

Without `--space`, a new Lead or standalone agent adopts a matching repo Space on the target machine or opens a fresh Space. Pass `--space [MACHINE/]SPACE_ID` to place the agent in one exact open Herdr Space instead. `team teams launch --space` uses the same rules.

- **Format**: `SPACE_ID` uses 1-64 letters, digits, `_`, or `-`. The optional `MACHINE` prefix (1-128 chars of letters, digits, `.`, `_`, `:`, or `-`) accepts `local`, a paired `hc` alias, or a canonical `core:[ID]`. The prefix must name the launch machine (`--on`).
- **Live verification before mutation**: Before `team spawn` creates a worktree, claims a bead, or runs `hc run`, it confirms that the Space has a live terminal on the launch machine. It queries `hc ls --label herdr.space=[SPACE_ID] --json` first. Then it checks the inline `space` field of each live `hc ls` terminal on that machine and probes terminals without one through `hc get`.
- **Leads and standalone agents only**: Subordinate workers stay headless under their Lead. `team spawn` rejects `--space` when the agent has a parent and is not a Lead. Inside a Herdr terminal, the default `--lead` is `$HC_TERMINAL_ID`, so pass `--as-lead` or `--lead human` to place a standalone agent.
- **Post-launch attachment check**: After launch, `team spawn` runs `hc get` on the new terminal. Herdr's live `space` field wins over the echoed `herdr.space` label. JSON output adds `space` and `space_attachment_verified`. When Herdr does not confirm the attachment, the terminal keeps running and the output adds `space_warning`.

| Error | Exit Code | Cause |
| --- | --- | --- |
| `invalid_space_id` | `2` | Malformed `SPACE_ID` or `MACHINE` prefix |
| `unknown_space_machine` | `2` | `MACHINE` prefix or launch machine does not resolve to a known machine |
| `space_machine_mismatch` | `2` | `MACHINE` prefix names a machine other than the launch machine |
| `space_not_found` | `2` | No live terminal sits in that Space on the launch machine |
| `space_not_supported_for_subordinate` | `2` | `team spawn` target is a subordinate worker, not a Lead or standalone agent |
| `space_requires_lead` | `2` | `team teams launch` mode spawns no Lead (for example `fanout` on a bead) |
| `space_verification_failed` | `1` | `hc ls` or `hc get` failed while checking the Space |

### `team assign`

Assign a bead to a live persistent teammate (`team.persistent=1` or `team.lead=1`). The dispatch brief includes the bead description, its latest handoff, and up to 5 recent comments (`=== BEAD CURRENT STATE (<bead_id>) ===`). If the target terminal is busy, `team assign` queues the dispatch FIFO in `team-hub` and delivers it when the terminal becomes idle.

```text
team assign <agent> <bead_id> [options]
```

| Flag | Default | Description |
| --- | --- | --- |
| `agent` | Required | Agent slug to match against live persistent terminals |
| `bead_id` | Required | Bead ID to claim and assign |
| `--project <slug>` | From bead `project:` label or `TEAM_PROJECT` | Project slug used to rank matching persistent terminals |
| `--note <text>` | `""` | Extra instructions included in the dispatch brief |
| `--mode {send,steer}` | `send` | `send` queues if busy. `steer` delivers at once |
| `--on <machine>` | Any matching machine | Limit lookup or fallback spawn to one machine |
| `--repo <path>` | Config default | Repository path when `--spawn-if-missing` starts a new worker |
| `--spawn-if-missing` | `false` | Fall back to `team spawn` when no live persistent terminal exists |
| `--force` | `false` | Force-release an existing claim, drop stale `agent:` labels, comment, and reassign |
| `--json` | `false` | Print JSON output |

### `team send`

Send or steer a message to a live terminal. `team send` enforces `max_hops` on peer-to-peer requests and logs each message to `team-hub`.

The `target` argument accepts any of these formats.

- Exact canonical address: `core:<id>/<term>`.
- Observer-local alias address: `<alias>/<term>` or `local/<term>`.
- Bare terminal ID on the caller's core: `<term>`.
- Terminal name, project agent slug, `lead`, or `orchestrator`.

Bad machine prefixes, offline hosts, and `hc` snapshot errors fail closed. Unresolved or ambiguous names fail closed too. The CLI returns `invalid_identity`, `unreachable_machine`, `indeterminate_snapshot`, `unresolved_target`, or `ambiguous_target`, with no raw-token `hc send` fallback.

In `send` mode, `team send` delivers at once when the terminal is `idle` or `done` and has no older pending messages. If the terminal is `working`, `blocked`, mid-draft, or behind older messages, `team send` queues the message FIFO with canonical endpoints unless you pass `--no-queue`. In `steer` mode, `team send` skips the queue check and delivers at once.

Queued sends use an **at-least-once lease** (`30s` default).

- Consumers claim `queued -> delivering` (`POST /messages/{msg_id}/claim`) before calling `hc send`, then ack via `POST /messages/{msg_id}/ack`.
- If the ack fails, consumers retry only the ack and never re-run `hc send`.
- Expired leases return to `queued`. A duplicate send happens only if a consumer crashes or stalls after `hc send` and before its acknowledgment reaches `team-hub`.
- A delivered `dispatch` message binds its bead only when the linked run matches the recipient. The run must also be persistent and unassigned, with no active bead owner.

```text
team send <target> <message> [options]
```

| Flag | Default | Description |
| --- | --- | --- |
| `target` | Required | Terminal address, terminal name, agent slug, or `lead` / `orchestrator` |
| `message` | Required | Message body |
| `--mode {send,steer}` | `send` | `send` requires idle or done and queues when busy or blocked. `steer` sends at once |
| `--kind {request,report,note,dispatch}` | `request` | `report` and `note` prepend a non-ack prefix |
| `--bead <id>` | `""` | Associate message with a bead ID |
| `--run <id>` | `$TEAM_RUN_ID` | Associate message with a run ID |
| `--from <addr>` | `$HC_TERMINAL_ID` or `human` | Sender terminal address (`human` resets `hops` to `0`) |
| `--no-queue` | `false` | Return a `busy` error at once instead of queueing when busy or blocked |
| `--json` | `false` | Print JSON output |

### `team messages drain`

Drain queued `team-hub` messages whose canonical `to_addr` targets the caller's core (`core:<id>/<terminal-id>`). The command uses the shared FIFO `claim -> hc send -> ack` lease protocol. It defers `working` or `blocked` targets without using attempts. It marks dead local terminals `failed`, and skips remote, sentinel, and `unresolved` rows.

```text
team messages drain [--watch] [--interval SEC] [--dry-run] [--limit N] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--watch` | `false` | Poll continuously every `--interval` seconds until `SIGINT` or `SIGTERM` |
| `--interval <sec>` | `5` | Poll interval in seconds for `--watch` (minimum `0.5`) |
| `--dry-run` | `false` | List queued messages for this core without claiming or sending |
| `--limit <n>` | `500` | Maximum queued messages to inspect per tick |
| `--json` | `false` | Print JSON output. `--watch` prints JSON lines on deliveries, failures, or errors |

Run `team messages drain --watch --interval 5` as a user service on Desktop machines that `team-hub` cannot reach via `hc machine ls`. This keeps delivery working even without the Herdr Desktop `team` layout open.

- On macOS, Linux, or Git Bash, run `./scripts/install_drain_service.sh` (pass `--uninstall` to remove).
- On Windows PowerShell, run `.\scripts\install_drain_service.ps1` to install the hidden `HerdrTeamDrain` Scheduled Task logging to `%LOCALAPPDATA%\herdr-team\drain.log` (pass `-Uninstall` to remove).

### `team ask` and `team answer`

`team ask` posts a structured question of up to 700 characters to `team-hub` and adds the `stage:needs-human` label. When invoked from a Team Lead or live terminal without explicit `--run` / `--agent` flags on a bead whose latest run belongs to another or completed worker, `team ask` attributes the question to the calling terminal's own agent, terminal, and run. `team answer` records the operator answer, queues the reply in the `team-hub` outbox, and removes `stage:needs-human` and legacy `needs-human` labels. It then attempts immediate delivery to the worker or Lead. If delivery fails, the reply stays `queued` and `team answer` exits non-zero.

```text
team ask <bead_id> <question> [--option OPT ...] [--recommended N] [--multi] [--run ID] [--agent SLUG] [--json]
team answer <question_id> <answer> [--chosen IDX ...] [--json]
```

### `team inbox`

Display a grouped list of operator inbox items from `team-hub` for terminals on the caller's machine. Local `hc` discovery provides `own_machine`. The view also includes pending human questions and held webhook events.

The command groups items newest-first into up to five non-empty buckets: `queued_action_messages`, `pending_questions`, `shepherd_retry`, `watchdog_alerts` (with parsed per-bullet `alerts[]`), and `held_webhooks`. It skips plain done reports, `/exit` notes, and rows with `identity_state=unresolved`. `team inbox` exits `0` when clear and `1` when items wait.

```text
team inbox [--limit N] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--limit <n>` | `200` | Maximum recent messages and held webhook events to inspect |
| `--json` | `false` | Print JSON (`own_machine`, `total`, `buckets[].name/label/count/items[]`) |

### `team complete`

`team complete` records a structured handoff `{outcome, artifacts, files, verification{cmd, exit_code}, next}` in `team-hub` via `POST /handoffs`. It enforces a verify gate before closing beads.

- `--outcome done` needs a passing verify record with a non-empty `cmd` and `exit_code == 0`. Supply it with `--verify-cmd`, `--verify-exit-code`, or `--handoff`, run it with `--verify-cmd`, or inherit it from the same run's prior passing handoff. Without passing checks, the bead lands in `review` (`stage:review`) instead of closing.
- On verified `done`, `team complete` closes the bead and removes all `stage:*` and legacy bare stage labels.
- For temp workers, it marks the run `completed`. For persistent teammates, it clears `bead_id` and resets timers.
- On `review` or `done`, it removes clean or merged temp worktrees unless the run sets `keep_worktree: always` without `--teardown`, or you pass `--keep-worktree`. Before deleting a worktree, it checks that git tracks the folder on the saved branch. It deletes the branch only after confirming the branch merged into its base branch.
- When you pass `--repo-knowledge <file|->`, it checks that the frontmatter `path` stays under `.agent/project/`. It updates the target section or doc in the run's repo and adds a `PROJECT_AGENTS.md` index row for new docs. If the repo is clean, on its configured main branch, and the edit only adds lines, it commits `.agent/project/` and `PROJECT_AGENTS.md` (`docs(agent): <summary> [<bead_id>]`) without pushing. Line edits or deletes, dirty trees, or non-main branches hold a pending `repo_knowledge` card on the bead for Lead or Inbox review.
- Finally, it notifies `TEAM_LEAD_ADDR` and queues the report in `team-hub` if direct send fails.

```text
team complete <bead_id> [--outcome {review,done,failed,needs-human}] [--note TEXT] [--run ID] [--teardown] [--keep-worktree] [--artifact TEXT ...] [--artifacts CSV] [--file PATH ...] [--files CSV] [--verify-cmd CMD] [--verify-exit-code N] [--verify-timeout SEC] [--next TEXT] [--handoff JSON_OR_PATH] [--role-memory FILE|-] [--repo-knowledge FILE|-] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--outcome` | `review` | Requested outcome. `review`, `failed`, and `needs-human` write `stage:<outcome>`. `done` closes and strips stage labels only when verification passes, else lands in `review` |
| `--note <text>` | None | Optional completion comment added to the bead |
| `--run <id>` | `$TEAM_RUN_ID` | Explicit run ID to update. Must match `bead_id`. A non-matching `$TEAM_RUN_ID` attributes Lead notices only |
| `--teardown` | `false` | Auto-commit dirty changes, remove worktree folder, and keep unmerged branch |
| `--keep-worktree` | `false` | Keep the temp worktree on disk even when clean |
| `--artifact <text>` | None | Record an artifact path, commit SHA, or URL (repeatable) |
| `--artifacts <csv>` | None | Comma-separated artifact entries |
| `--file <path>` | None | Record a changed file path (repeatable) |
| `--files <csv>` | None | Comma-separated changed file paths |
| `--verify-cmd <cmd>` | None | Verification command for the handoff. Runs in the worktree or repo (local or via `hc exec`) when you omit `--verify-exit-code` |
| `--verify-exit-code <n>` | None | Recorded integer exit code for `--verify-cmd`. Skips running the command |
| `--verify-timeout <sec>` | `300.0` | Timeout in seconds when running `--verify-cmd` |
| `--next <text>` | None | Recommended next step for the Lead or reviewer |
| `--handoff <json\|@path>` | None | JSON object or `@path` supplying `{artifacts, files, verification{cmd, exit_code}, next}` |
| `--role-memory <file\|->` | None | Rewrite the agent's global role memory (`<= 4000` chars) from `<file>` or stdin (`-`). Validates before mutating bead or run state |
| `--repo-knowledge <file\|->` | None | Markdown file or `-` (stdin) with YAML frontmatter (`path` under `.agent/project/`, optional `section`, `summary`, `purpose`) and current-truth body to commit or hold |
| `--json` | `false` | Print JSON output (`outcome`, `requested_outcome`, `handoff`, `verification_gate`, and optional `role_memory` or `repo_knowledge`) |

### `team merge`

Preview or merge a run or bead branch into the repository checkout. `team merge` shares the git safety guards and cross-worktree overlap checks of the Desktop Review & Merge cockpit.

```text
team merge <target_id> [--dry-run] [--into BRANCH] [--close] [--yes] [--require-verification] [--queue] [--verify-cmd CMD] [--allow-unverified] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `<target_id>` | Required | Run ID or bead ID whose branch you want to preview or merge |
| `--dry-run` | `false` | Inspect branch state, merge conflicts (`git merge-tree --write-tree`), dirty worktree files, and cross-worktree overlaps without editing git |
| `--into <branch>` | Current `HEAD` | Require the repository's checked-out branch to match `<branch>` before merging |
| `--close` | `false` | Run `team complete <bead_id> --outcome done` after merging. Enforces the handoff verification gate |
| `--yes` | `false` | Proceed even when the run worktree has uncommitted edits. Merges committed branch state only |
| `--require-verification` | `false` | Block preview or merge (`verification_required`) unless the run or bead has a passing handoff verification (`cmd` and `exit_code == 0`) |
| `--queue` | `false` | Enqueue onto the hub-serialized merge queue (`POST /merge-queue`: rebase -> verify -> fast-forward, or bounce on failure) |
| `--verify-cmd <cmd>` | None | Verification command for `--queue`. Overrides hub `repo_verify_cmds`. Pass `none` to skip |
| `--allow-unverified` | `false` | Opt in to `--queue` fast-forward without a verification command |
| `--json` | `false` | Print JSON output |

- **Safety Guards**: `team merge` blocks old unresolved runs (`identity_unresolved`), bad branch refs (`-`, `HEAD`, `..`), detached `HEAD`, and missing branch refs. It also rejects dirty target repos (`dirty_repo`), dirty run worktrees without `--yes` (`dirty_worktree`), and pre-detected conflicts (`merge_conflict`). Failed merges abort so the main checkout stays clean.
- **Cross-Worktree Overlap Warning**: `team merge` inspects `git diff --name-only` and working-tree status across active or kept sibling runs in the same repo, skipping closed beads. It reports `overlaps` and an `integration_suggestion`.

### `team merge-queue`

Manage the hub's per-repo worktree merge queue. Each item moves through `ready-to-merge -> rebase onto base -> verify -> fast-forward`, or bounces back to the owning agent or Lead on failure.

```text
team merge-queue list [--repo PATH] [--status STATUS] [--bead BEAD_ID] [--limit N] [--json]
team merge-queue enqueue <target_id> [--into BRANCH] [--verify-cmd CMD] [--close] [--yes] [--no-auto] [--json]
team merge-queue process [ITEM_ID] [--repo PATH] [--timeout SEC] [--json]
team merge-queue retry <item_id> [--verify-cmd CMD] [--no-auto] [--json]
team merge-queue cancel <item_id> [--json]
team merge-queue verify-cmd [REPO [CMD]] [--clear] [--json]
```

- **Per-Repo Queue**: The queue runs one item per `(machine, repo)` at a time in FIFO order. Separate repos can drain in parallel.
- **Rebase, Verify, Merge, or Bounce**: The worker runs rebase and checks inside a clean temp worktree. Failure leaves `base_branch` and the worker worktree untouched. On rebase conflict or failed checks, the hub deletes the temp worktree and strips `stage:review`. It then bounces a steer message (`from_addr=merge_queue`) to the agent or `lead_addr` and posts a bead comment. When checks pass, the hub fast-forwards `base_branch`. If you set `--close`, it closes the bead through the verify gate.
- **Repo Verification Command Precedence**: Explicit item `verify_cmd` -> hub `repo_verify_cmds[repo]` (or `"default"`) -> latest handoff `verification.cmd` for the run or bead.

### `team stop`, `team clean`, `team reconcile`, and `team activity`

```text
team stop <run_id|terminal> [--reason TEXT] [--json]
team clean [target_id] [--all] [--yes] [--dry-run] [--keep-branches] [--machine MACHINE] [--project PROJECT] [--json]
team reconcile [--json]
team activity [--local] [--json]
```

- **`team stop <run_id|terminal>`**: Deliberately stop a child or sub-lead run. The command sets `status="stopped_by_lead"` with `stop_reason`, frees any held bead lease, clears pending triage cards, and kills the live terminal if still running. The reconciler also marks an exited run `stopped_by_lead` instead of `exited_unreported` after `hc kill` (`reason="killed"`). It does the same after an authorized `/exit` message from `human` or the run's Lead. Both paths skip crash alerts and Shepherd triage.
- **`team clean <target_id>`**: Accepts a `run_id` or `bead_id`. It skips removal while the terminal is live. Without `--yes` or `--keep-branches`, it also skips dirty worktrees or branches with unmerged commits and reports `unmerged_commit_count`.
- **`team clean --all`**: Cleans finished runs that still keep worktrees. It skips live terminals and skips dirty or unmerged worktrees unless you pass `--yes` or `--keep-branches`. When the recorded branch merged into its base branch, `team clean` deletes both the worktree and the branch. For closed beads with clean worktrees, it deletes the folder while keeping any unmerged branch and reporting its unmerged commit count unless you pass `--yes`.
- **Worktree Check**: Before forced cleanup, `team clean`, `team clean --all`, and `team complete` check that git tracks the folder on the saved branch. Otherwise, they stop and report an error. They prune missing worktree paths while keeping unmerged branches unless you pass `--yes`.
- **Cleanup Filters and Modes**: Pass `--dry-run` to preview cleanup without changing git, terminals, or hub state. Pass `--keep-branches` to auto-commit dirty work, remove the worktree folder, and keep the branch. Filter `--all` with `--machine` or `--project` (rejected without `--all`).
- **`team reconcile`**: Reads `hc ls --all --json` on this host and posts to `team-hub` (`POST /reconcile`). It adds the client's `core:<id>` envelope (`observer_machine`, `complete_machines`, and full terminal IDs). A reconcile from client X evaluates only runs whose canonical `machine` is in X's complete machine list. The reconciler never marks runs on other cores exited from X's snapshot. Exited workers move to `exited_unreported` and receive `stage:failed` when not already labeled. If a live agent runs there, the reconciler heals the run back to `running` (`healed_runs`). It also strips `stage:failed` or old `failed` labels it added. Both `POST /reconcile` and the 30-second background loop give new workers a 15-second startup grace. `POST /reconcile` returns `400` if the snapshot lacks a `terminals` list. When a Lead exits or drops to a shell, the reconciler skips Watchdog, bead-watch, and triage notices to that Lead. On `provider_error` stalls, it falls back to `human`.
- **`team activity`**: Checks live terminals for child OS jobs (`ps`), Pi subagent files, and Claude background jobs. Without `--local`, it merges local checks with cached `GET /activity` data from `team-hub`.

### `team move`, `team resume`, and `team swap`

Migrate, restart, or switch the harness of a live or recently exited agent. Each command keeps chat history, bead, parent, title, and group links, queued sends, and open questions.

```text
team move <target> --on MACHINE [options]
team resume <target> [--on MACHINE] [options]
team swap <target> --harness {agy,claude,codex,pi} [options]
```

#### `team move` and `team resume` Flags

| Flag | Default | Description |
| --- | --- | --- |
| `target` | Required | Run ID, terminal address or name, or agent slug |
| `--on <machine>` | Required on `move`. Source machine on `resume` | Destination machine (`local`, paired `hc` alias, or `core:<id>`) |
| `--repo <path>` | Source `cwd` (same host) or config `[repos]` / `default_repo` | Destination workspace or repository path |
| `--override-harness {agy,claude,codex,pi}` | Source harness | Switch destination harness while keeping conversation |
| `--override-model <model>` | Source model | Override destination model ID |
| `--override-thinking <level>` | Source thinking | Override destination thinking or effort level |
| `--bypass-permissions` | Source setting | Turn on harness permission and sandbox bypass flags |
| `--team` | `false` | Move or resume the Lead and all live children together. Moves the Lead first, then re-binds children to the new Lead |
| `--force` | `false` | Interrupt an active turn instead of waiting. Falls back to empty context if no session exists |
| `--wait-timeout <sec>` | `90` | Seconds to wait for an active turn to reach idle before failing with `busy_timeout` |
| `--title <text>` | Source `team.title` | Override `team.title` for the moved or resumed agent, or the Lead in `--team` mode |
| `--dry-run` | `false` | Preflight destination, extract source turns, and report planned mode (`fast_path`, `native`, or `context_file`) without mutating state |
| `--json` | `false` | Print JSON output |

#### `team swap` Flags

| Flag | Default | Description |
| --- | --- | --- |
| `target` | Required | Run ID, terminal address or name, or agent slug to swap |
| `--harness {agy,claude,codex,pi}` | Required | Target harness to relaunch into on the source host |
| `--model <model>` | Profile model if matching, else required | Target model ID for the new harness |
| `--thinking <level>` | `""` | Target thinking or effort level |
| `--bypass-permissions` | Source setting | Turn on harness permission and sandbox bypass flags |
| `--repo <path>` | Source `cwd` | Override workspace or repository path on the current host |
| `--force` | `false` | Interrupt an active working turn instead of waiting |
| `--wait-timeout <sec>` | `90` | Seconds to wait for an active working turn to reach idle |
| `--title <text>` | Source `team.title` | Override `team.title` for the swapped agent |
| `--dry-run` | `false` | Preflight and extract without modifying state |
| `--json` | `false` | Print JSON output |

#### Examples

```bash
# Preview migrating a live worker from local to a remote host
team move coder --on dev-box --dry-run

# Move a live worker to another host and repo, waiting up to 90s for an idle turn
team move coder --on dev-box --repo /home/user/work/repo --json

# Move a Lead and all live nested workers together, interrupting any active turn
team move core:abc123/t1 --on local --team --force

# Resume an exited or orphaned Lead in place on its current host
team resume lead --on local

# Switch a running agent from Claude to Codex on its current host
team swap coder --harness codex --model gpt-5.4 --thinking high
```

- **Session Transfer**: The CLI reads turns from the source session (`claude`, `pi`, `codex`, `agy`, or `opencode`) via `session_readers` and `hc_exec_python_script`. It writes a destination-`cwd` native session (`claude`, `pi`, `codex`) or a Markdown context fallback (`agy` `--prompt-interactive`). Moves or resumes on the same host, harness, and `cwd` with a good native session use `fast_path` (`--resume` or `--session`) with no rewrite. Source worktrees and uncommitted files stay on the origin host.
- **Cutover and Continuity**: The CLI waits up to `--wait-timeout` seconds for a `working` turn to finish unless you pass `--force`. It stops the live source terminal cleanly, skipping `stop` on `resume` or `swap` if the source already exited. It starts the new agent with `resume_session` or `resume_prompt`. It then moves queued sends and open questions via `POST /messages/retarget`. When the target is a Lead, it re-parents live children (`team.parent` and `PATCH /runs/{run_id}`). Shepherd terminals return `shepherd_excluded`.

### `team models`

List models and thinking levels for one or all harnesses on `local` or a remote machine.

```text
team models list [--harness {pi,claude,codex,agy}] [--on MACHINE] [--refresh] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--harness` | All | Limit to one harness (`pi`, `claude`, `codex`, or `agy`) |
| `--on <machine>` | Config `default_machine` or `local` | Target machine. Runs discovery over `hc exec` on remote hosts |
| `--refresh` | `false` | Bypass the 10-minute disk cache and query live sources |
| `--json` | `false` | Print JSON output |

- **Discovery Sources**: Queries `pi --list-models`, `agy models`, `~/.codex/models_cache.json` (with built-in fallbacks), and Claude aliases (`opus`, `sonnet`, `haiku`, `fable`) plus `~/.claude/settings.json`.
- **Provider Prefix (`pi`)**: When a `pi` model exists under two or more providers, lookup prints `provider/model` IDs. Unique model IDs skip the prefix.
- **Disk Cache**: Saves results for 10 minutes at `~/.cache/herdr-team/models.json` (`0600`).

### `team summary`

Read recent turns from live agents on `local` and remote `hc` hosts. The command prints `Task`, `Done`, and `Now` lines for each agent, plus rolling `journal` milestones when LLM summarization runs.

```text
team summary [--cached] [--force] [--background] [--clear-journal] [--machine MACHINE] [--local] [--terminal ADDR] [--no-llm] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--cached` | `false` | Return cached entries from `~/.cache/herdr-team/summaries.json` without reading logs or calling an LLM |
| `--force` | `false` | Bypass the log-signature cache and recompute all live summaries |
| `--background` | `false` | Run in background tick mode. Enforces a 60s per-session LLM cooldown and requires a verified session before appending to `journal` |
| `--clear-journal` | `false` | Clear `journal` on the cached `--terminal` entry without reading logs or calling an LLM (requires `--terminal`) |
| `--machine <name>` | All | Filter live terminals to one `hc` machine |
| `--local` | `false` | Filter to `local` terminals only |
| `--terminal <addr>` | All | Filter live or cached extraction to one terminal without evicting other cached entries |
| `--no-llm` | `false` | Use local transcript heuristics instead of calling the configured LLM endpoint |
| `--json` | `false` | Print JSON output |

- **Supported Harnesses**: `pi`, `claude`, `codex`, `agy`, and `opencode`.
- **Log Cache and Journal**: Saves agent summaries and up to 20 `journal` lines in `~/.cache/herdr-team/summaries.json` (`0600`). Unchanged logs reuse cached results, and status-only changes update `Now` locally without an LLM call. A cap of 120 LLM calls per rolling hour sets `throttled: true` when exceeded.
- **Best-Effort Redaction**: `team summary` scrubs transcripts, status fields, and old journal lines before calling an LLM. It wraps them in `<untrusted_data>` tags. Redaction is best-effort. It cannot guarantee privacy for arbitrary prose.
- **Heuristic Fallback**: Uses local transcript heuristics when `[summary]` lacks a URL or key, or when you pass `--no-llm`.
- **Exact Pi Mapping**: Install `scripts/pi-extensions/herdr-session-map.ts` when multiple Pi sessions share one folder. It maps `$HC_TERMINAL_ID` and PID to the active Pi JSONL file.

### `team beads`

Operate the Beads board over HTTP (`bd serve /v0`) from any directory.

| Subcommand | Signature and Options |
| --- | --- |
| `beads list` | `team beads list [--project SLUG] [--status STATUS] [--assignee AGENT] [--all] [--json]` |
| `beads ready` | `team beads ready [--project SLUG] [--json]` |
| `beads show` | `team beads show <bead_id> [--json]` |
| `beads create` | `team beads create <title> [--description DESC] [--priority {0..4}] [--type {task,bug,feature,epic}] [--assignee AGENT] [--project SLUG] [--label LBL ...] [--parent ID] [--json]` |
| `beads update` | `team beads update <bead_id> [--title T] [--description D] [--status {open,in_progress,blocked,closed}] [--assignee A] [--priority {0..4}] [--project SLUG] [--add-label L ...] [--remove-label L ...] [--json]` |
| `beads close` | `team beads close <bead_id> [--reason TEXT] [--json]` |
| `beads move` | `team beads move <bead_id> <column> [--json]` |
| `beads comment` | `team beads comment <bead_id> <text> [--author NAME] [--json]` |
| `beads dep add` | `team beads dep add <bead_id> <depends_on_id> [-t/--type TYPE] [--json]` |
| `beads dep rm` | `team beads dep rm <bead_id> <depends_on_id> [--json]` (alias: `remove`) |
| `beads dep list` | `team beads dep list <bead_id> [--direction {down,up,both}] [-t/--type TYPE] [--json]` |
| `beads import-jira` | `team beads import-jira <JQL\|KEY> [--project SLUG] [--machine M] [--apply] [--limit N] [--json]` |

- **Dependencies**: `beads dep add` (`-t/--type`, default `blocks`), `beads dep rm`, and `beads dep list` use `bd serve /v0/beads/dependencies*` and `/v0/beads/issues/{id}?include_dependents=true`. For `beads dep list`, `--direction` defaults to `both` (`down` lists blockers, `up` lists dependents). An older `bd serve` returning `404` prints a clear upgrade error. `beads show` also prints blockers and dependents when present.
- **Reconciled Owners**: When `team-hub` responds, `beads list`, `beads ready`, and `beads show` add each bead's row from `GET /snapshot` (`owner`, `column`, `reconciled_state`, `assignment`, and `drift`). `--assignee` filters against the reconciled `owner` so CLI output matches Board and Room. If `team-hub` is offline, these commands fall back to `bd serve` data.
- **Project Labels**: `beads update --project SLUG` sets `project:<slug>` after checking `^[a-z0-9-]{1,64}$`. It removes other `project:*` labels and keeps `stage:*` labels intact. Pass `--project ""` to clear `project:*` labels.
- **Stage Labels**: Board stage labels use namespaces (`stage:review`, `stage:needs-human`, `stage:failed`). `beads create --label` and `beads update --add-label` reject `stage:*` and bare `review`, `failed`, and `needs-human`. Use `team beads move <bead_id> <column>` (`ready`, `in-progress`, `review` for **Awaiting merge**, `needs-you`, or `done`) or `team complete` instead.
- **Stage Cleanup**: `beads close`, `beads update --status`, `beads move` (including reopening), `team assign`, and `team spawn` clear old stage labels. They remove all `stage:*` and legacy bare labels (`review`, `failed`, `needs-human`) unless setting the target column label.

### `team teams`

Manage and launch saved team presets (`teams/<slug>.yaml`).

| Subcommand | Signature and Options |
| --- | --- |
| `teams list` | `team teams list [--json]` |
| `teams show` | `team teams show <slug> [--json]` |
| `teams save` | `team teams save <slug> --name NAME --members SPEC [--mode {team,lead,fanout}] [--lead SLUG] [--description DESC] [--when-to-use TEXT] [--project SLUG] [--repo PATH] [--machine M] [--dir DIR] [--local-only] [--json]` |
| `teams launch` | `team teams launch <slug> [bead_id] [--on M] [--repo PATH] [--project SLUG] [--mode {team,lead,fanout}] [--task TEXT] [--title TITLE] [--no-worktree] [--bypass-permissions] [--member-overrides-json JSON] [--batch-id ID] [--no-resume] [--space [MACHINE/]SPACE_ID] [--json]` |
| `teams sync` | `team teams sync [--json]` (mirrors `team-hub` presets into local `teams_dir`) |
| `teams delete` | `team teams delete <slug> [--json]` (deletes preset from `team-hub` and local `teams_dir`) |

- **Saving Presets**: `teams save` pushes the preset to `team-hub` and writes the local YAML file by default. Pass `--local-only` to skip `team-hub`. For `--members`, pass comma-separated `agent[:role[:count[:auto]]]` values, such as `planner:Lead:1:auto,coder:Implementer:1`.
- **Titles and Overrides**: Pass `--title` or `--name` (1-60 ASCII chars) to `teams launch` to set `team.title` on the Lead. The sidebar card and Room then show the team name while members keep their own titles. Pass `--member-overrides-json JSON` to change agent launch fields (`harness`, `model`, `thinking`, `bypass_permissions`, `machine`, `role`, `prompt`) for one launch. Saved `agents/*.md` and `teams/*.yaml` files stay unchanged.
- **Reuse and Resume**: In `team` mode, the launcher reuses live floor agents only when `harness`, `model`, `thinking`, and `bypass_permissions` match. It reports gaps in `mismatches`. Partial launches save each member's run and child-bead IDs in `team-hub` so retries resume on their own. Pass `--batch-id ID` to target one batch, or pass `--no-resume` to start fresh.
- **Space Placement**: Pass `--space [MACHINE/]SPACE_ID` to attach the newly spawned Lead to an open Herdr Space. The launcher resolves the Lead's machine the same way for `team`, `lead`, and `fanout` modes, honoring a per-Lead `machine` override, and verifies the Space there before any mutation. Only the first spawned Lead receives the Space; members stay headless. A mode that spawns no Lead fails with `space_requires_lead` (exit code `2`). When `team` mode reuses a live Lead, that Lead keeps its current Space and the output adds `space_warning`. Errors and checks match `team spawn` (see **Herdr Space Placement (`--space`)**).

### `team runbooks`

Manage, preview, launch, and extract reusable team runbooks (`runbooks/<slug>.yaml` plus built-in `bugfix`, `audit-wave`, and `release` templates).

| Subcommand | Signature and Options |
| --- | --- |
| `runbooks list` | `team runbooks list [--project SLUG] [--json]` |
| `runbooks show` | `team runbooks show <slug> [--json]` |
| `runbooks preview` | `team runbooks preview <slug> [--title TEXT] [--project SLUG] [--repo PATH] [--on MACHINE] [--mode {wave,lead,team,fanout}] [--merge-into BRANCH] [--auto-merge] [--no-auto-merge] [--max-concurrent-runs N] [--no-worktree] [--json]` |
| `runbooks launch` | `team runbooks launch <slug> [--title TEXT] [--project SLUG] [--repo PATH] [--on MACHINE] [--mode {wave,lead,team,fanout}] [--merge-into BRANCH] [--auto-merge] [--no-auto-merge] [--max-concurrent-runs N] [--no-worktree] [--bypass-permissions] [--no-start] [--dry-run] [--json]` |
| `runbooks from-epic` | `team runbooks from-epic <epic_id> <slug> [--name NAME] [--team SLUG] [--description TEXT] [--gates G1,G2] [--exit-criteria C1\|C2] [--dir DIR] [--local-only] [--json]` |
| `runbooks save` | `team runbooks save <slug> --file PATH [--dir DIR] [--local-only] [--json]` |
| `runbooks sync` | `team runbooks sync [--json]` (mirrors custom `team-hub` runbooks into local `runbooks_dir`) |
| `runbooks delete` | `team runbooks delete <slug> [--json]` (deletes a custom runbook. Built-in templates cannot delete) |

Without `--dry-run`, `team runbooks launch` creates the root epic (`runbook:<slug>` label) and ordered child bead tree in `bd serve`. Without `--no-start`, it starts a `kind=wave` automation or launches the bound team preset in `lead`, `team`, or `fanout` mode. It also logs a `runbook_runs` entry in `team-hub`.

Pass `--dry-run` or run `team runbooks preview` without mutating Beads or `team-hub`. Preview shows the DAG, resolved team and agents, machine status, slot budget (`max_concurrent_runs`), worktree count, gates, and exit criteria. Run `team runbooks from-epic` to turn an existing epic and its child dependency graph into a reusable runbook template.

### `team agents`

Inspect, save, convert, sync, and delete agent profiles (`agents/<slug>.md`).

| Subcommand | Signature and Options |
| --- | --- |
| `agents list` | `team agents list [--json]` |
| `agents show` | `team agents show <slug> [--json]` |
| `agents save` | `team agents save (--markdown MD \| --file PATH \| --slug SLUG --harness H --model M --role R [options]) [--folder NAME] [--local-only] [--json]` |
| `agents export-roomodes` | `team agents export-roomodes [--output PATH]` |
| `agents import-roomodes` | `team agents import-roomodes <path> [--dest DIR] [--harness {claude,codex,pi,agy}] [--model MODEL]` |
| `agents sync` | `team agents sync [--json]` (mirrors `team-hub` profiles into local `agents_dir`) |
| `agents delete` | `team agents delete <slug> [--json]` (deletes profile from `team-hub` and local `agents_dir`) |

`agents save` accepts `--markdown`, `--file`, or inline flags. Pass `--folder` with `--markdown` or `--file` to set a folder, or `--folder ""` to clear it. By default, `agents save` writes to `team-hub` and the local file unless you pass `--local-only`.

| Flag Group | Inline Flags for `agents save` |
| --- | --- |
| **Identity** | `--slug`, `--name`, `--harness`, `--model`, `--role`, `--folder`, `--thinking`, `--default-machine` |
| **Runtime** | `--keep-worktree`, `--max-hops`, `--bypass-permissions`, `--no-bypass-permissions`, `--enforce-groups`, `--no-enforce-groups`, `--extra-arg` |
| **Prompt & Tools** | `--description`, `--when-to-use`, `--role-definition`, `--body`, `--custom-instructions`, `--group`, `--edit-regex`, `--edit-desc` |

### `team rules`

Manage standing context rules stored on `team-hub`. At spawn time, `team spawn` injects matching rules (`=== STANDING CONTEXT RULES ===`) alongside the role protocol (`LEAD-PROTOCOL.md` or `WORKER-PROTOCOL.md`) and `.agent/project/PROC-Bead-Workflow.md`.

| Subcommand | Signature and Options |
| --- | --- |
| `rules list` | `team rules list [--enabled] [--project SLUG] [--folder NAME] [--agent SLUG] [--json]` |
| `rules create` | `team rules create <name> --body TEXT [--scope {global,project,folder,agent}] [--target VALUE] [--priority N] [--disabled] [--json]` |
| `rules update` | `team rules update <rule_id> [--name NAME] [--body TEXT] [--scope {global,project,folder,agent}] [--target VALUE] [--priority N] [--enable \| --disable] [--json]` |
| `rules delete` | `team rules delete <rule_id> [--json]` |

### `team webhooks`

Manage inbound webhooks and the operator approval hold queue on `team-hub`.

| Subcommand | Signature and Options |
| --- | --- |
| `webhooks list` | `team webhooks list [--json]` |
| `webhooks create` | `team webhooks create <slug> [--name NAME] [--mode {persistent,temp,team}] [--agent SLUG] [--team SLUG] [--project SLUG] [--on MACHINE] [--repo PATH] [--template TEXT] [--bypass-permissions] [--allow-unscoped] [--ci-loop] [--max-retries N] [--filter JSON] [--require-approval \| --no-require-approval] [--disabled] [--json]` |
| `webhooks update` | `team webhooks update <webhook_id> [--name NAME] [--mode {persistent,temp,team}] [--agent SLUG] [--team SLUG] [--project SLUG] [--on MACHINE] [--repo PATH] [--template TEXT] [--bypass-permissions \| --no-bypass-permissions] [--allow-unscoped \| --no-allow-unscoped] [--ci-loop \| --no-ci-loop] [--max-retries N] [--filter JSON] [--require-approval \| --no-require-approval] [--enable \| --disable] [--json]` |
| `webhooks rotate-secret` | `team webhooks rotate-secret <webhook_id> [--json]` (issues and prints a new one-time secret) |
| `webhooks delete` | `team webhooks delete <webhook_id> [--json]` |
| `webhooks events` | `team webhooks events [--webhook ID] [--status {held,approved,dispatching,dispatched,rejected,failed,filtered}] [--limit N] [--json]` |
| `webhooks approve` | `team webhooks approve <event_id> [--json]` |
| `webhooks reject` | `team webhooks reject <event_id> [--json]` |

On `webhooks create` and `webhooks update`, `--on <machine>` resolves `local` or local paired aliases to canonical `core:<id>` before sending to `team-hub`. Omitting `--on` leaves machine scope open for `persistent` targets. For `temp` and `team` targets, it uses profile or team defaults at launch.

Pass `--ci-loop` with `--max-retries N` (default `3`) and `--filter JSON` (for example `{"event":"github:check_run","action":"completed","check_run.conclusion":["failure","timed_out"]}`). Matching GitHub `check_run` failures route excerpts straight to the owning agent's live run. After hitting the retry cap, the hub escalates to Inbox and Lead (`stage:needs-human`), and resets the counter on `conclusion: success`.

### `team chains`

Manage conditional workflow chains (`review pass -> lint -> verifier`) with hop and cycle limits on `team-hub`.

| Subcommand | Signature and Options |
| --- | --- |
| `chains list` | `team chains list [--json]` |
| `chains create` | `team chains create <name> --steps JSON_OR_@FILE [--trigger {bead.review,bead.done,bead.failed,ci.failed,manual}] [--project SLUG] [--on MACHINE] [--repo PATH] [--max-hops N] [--max-cycles N] [--disabled] [--json]` |
| `chains update` | `team chains update <chain_id> [--name NAME] [--trigger ...] [--steps JSON_OR_@FILE] [--project SLUG] [--on MACHINE] [--repo PATH] [--max-hops N] [--max-cycles N] [--enable \| --disable] [--json]` |
| `chains delete` | `team chains delete <chain_id> [--json]` |
| `chains trigger` | `team chains trigger <chain_id> [bead_id] [--branch B] [--repo PATH] [--project SLUG] [--outcome review] [--json]` |
| `chains runs` | `team chains runs [--chain ID] [--bead BEAD_ID] [--status {running,completed,escalated,halted,failed,stopped}] [--limit N] [--json]` |
| `chains advance` | `team chains advance <chain_run_id> --verdict {pass,fail} [--outcome STR] [--note TEXT] [--json]` |
| `chains stop` | `team chains stop <chain_run_id> [--json]` |

Each step object in `--steps` accepts `{id, name, target_mode, agent, team_slug, machine, bypass_permissions, prompt_template, on_pass, on_fail}`. Terminal targets are `complete`, `escalate`, and `stop`. When `POST /handoffs` records a bead transition such as `team complete <bead_id> --outcome review`, `team-hub` triggers matching chains or advances active chain runs. The hub enforces `max_hops` (`1`-`50`, default `5`) and `max_cycles` (`1`-`20`, default `2`), and escalates to Inbox (`stage:needs-human`) when a run hits either limit.

### `team state`

Inspect or rewrite an agent's global role memory (`memory_md`, up to 4000 chars) stored on `team-hub`.

```text
team state show <agent> [--json]
team state memory <agent> --set <file|-> [--json]
```

`team state memory` reads markdown from `<file>` or stdin (`-`) and rewrites the single global role-memory document in place. Record work progress and per-bead state on the bead with `team beads comment` and `team complete`.

### `team prompt`

Inspect and answer live terminal prompts.

```text
team prompt inspect <terminal> [--cwd DIR] [--on MACHINE] [--json]
team prompt answer <terminal> --answers-json JSON --prompt-id ID [--bead BEAD_ID] [--project SLUG] [--json]
```

Pass `--prompt-id` from `team prompt inspect` so `team prompt answer` checks the live screen before typing and checks the state after. Pass a JSON array to `--answers-json`. Each object needs `"index"` (0-based question index) and one answer field: `"option_index"` for single-select, `"option_indices"` for multi-select, or `"custom_text"` for custom text.

### `team shepherd`

Manage the single Shepherd Flock helper (`team.shepherd=1`, `team.persistent=1`).

| Subcommand | Signature and Options |
| --- | --- |
| `shepherd status` | `team shepherd status [--json]` |
| `shepherd ensure` | `team shepherd ensure [--task TEXT] [--restart] [--mode {send,steer}] [--json]` |
| `shepherd prompt` | `team shepherd prompt <workflow> [--project SLUG] [--repo PATH] [--machine M] [--lead ADDR] [--lead-name NAME] [--note TEXT] [--restart] [--mode {send,steer}] [--json]` |
| `shepherd stop` | `team shepherd stop [--json]` |
| `shepherd triage` | `team shepherd triage [--run RUN_ID] [--bead BEAD_ID] [--no-llm] [--json]` |
| `shepherd digest` | `team shepherd digest [--project SLUG] [--hours N] [--prompt TEXT] [--no-llm] [--json]` |
| `shepherd retro` | `team shepherd retro <bead_id> [--note TEXT] [--no-llm] [--json]` |
| `shepherd memory-upkeep` | `team shepherd memory-upkeep [--project SLUG] [--repo PATH] [--prompt TEXT] [--no-llm] [--json]` |
| `shepherd proposals` | `team shepherd proposals [--kind {triage,context_rule,memory_upkeep,repo_knowledge}] [--status {pending,approved,rejected,dismissed,failed}] [--bead BEAD_ID] [--run RUN_ID] [--json]` |
| `shepherd approve` | `team shepherd approve <proposal_id> [--action {retry,reassign,split}] [--agent SLUG] [--note TEXT] [--json]` |
| `shepherd reject` | `team shepherd reject <proposal_id> [--dismiss] [--note TEXT] [--json]` |

- **Lifecycle and Workflows**: Valid `<workflow>` values are `team`, `agent`, `beads`, and `temp_under_lead`. `shepherd ensure` and `shepherd prompt` serialize startup across machines with the hub lease (`POST /shepherd/lease/acquire` and `release`). Both inject Shepherd's standby identity and context rules even for no-task `agy` launches, and fail loudly if workspace trust seeding fails. `shepherd stop` kills all live Shepherd terminals, reports per-host results (`stopped`, `failed`, `results`, `by_host`), continues past host errors, and exits `1` if any host fails.
- **Triage**: `shepherd triage` skips `stopped_by_lead` runs and adds fenced untrusted log and message tails. For bead-backed runs, it proposes `retry`, `reassign`, or `split` to the Lead first. It moves to the Inbox only after `triage_escalate_after_sec` (default `1800s`) if the Lead does not reply. For ad-hoc no-bead runs, it sends at most an informational `info` card to the Lead and never proposes `retry`, `reassign`, or `split`.
- **Digest, Retro, and Memory Upkeep**: `shepherd digest` builds a standup note (`kind=digest`) from runs, messages, and beads. `shepherd retro` extracts decisions to hub notes (`kind=decision`) and holds proposed context rules for approval. `shepherd memory-upkeep` trims global role memory and pulls project rules to promote. It also flags past-tense lines in `.agent/project/` docs as one gated `memory_upkeep` card.

### `team config`

```text
team config show [--json]
team config test [--json]
team config set [options]
team config identity [--json]
team config identity-repair [--file PATH] [--auto-prove] [--dry-run | --apply] [--json]
```

`team config identity` inspects the local `hc server status --json` core ID (`core:<id>`) and local `hc machine ls --json` alias bindings without calling a remote hub or socket hostname.

`team config identity-repair` lists unresolved legacy rows when run with no flags, previews repairs (`--dry-run`, default), or applies them atomically (`--apply`). Mapping files hold a JSON array or `{"mappings": [...]}` of objects with `entity_type`, `row_id`, `field`, `expected_old_value`, `replacement`, and `evidence`. Pass `--auto-prove` to propose repairs only where `hc get` independently proves a matching `team.run` ID.

`team config set` updates `config.toml` with these flags.

| Flag Group | Options |
| --- | --- |
| **Endpoints & Tokens** | `--bd-url`, `--hub-url`, `--bd-token-file`, `--hub-token-file` |
| **Host & Repo Defaults** | `--default-machine`, `--hub-machine`, `--default-repo`, `--worktree-root` |
| **Machine Maps** | `--worktree-root-machine M=PATH ...`, `--remove-worktree-root-machine M ...`, `--repo-alias K=PATH ...`, `--remove-repo-alias K ...`, `--repo-main-branch REPO=BRANCH ...`, `--remove-repo-main-branch REPO ...` |
| **Limits & Watchdog** | `--max-concurrent-runs N` (`1`-`64`), `--idle-watchdog-sec N` (`0`-`3600`), `--working-watchdog-sec N` (`0`-`86400`), `--lead-working-watchdog-sec N` (`0`-`86400`), `--loop-watchdog-count N` (`0` or `2`-`100`), `--lead-loop-watchdog-count N` (`0` or `2`-`500`), `--bead-lease-sec N` (`0` or `10`-`86400`), `--breaker-interrupt-sec N` (`0` or `10`-`86400`), `--breaker-release-sec N` (`0` or `10`-`86400`), `--stall-watchdog-sec N` (`0` or `10`-`86400`), `--stall-auto-interrupt` / `--no-stall-auto-interrupt` |
| **Shepherd** | `--shepherd-harness {claude,codex,pi,agy}`, `--shepherd-model MODEL`, `--shepherd-thinking LEVEL`, `--shepherd-machine M`, `--shepherd-bypass` / `--no-shepherd-bypass`, `--shepherd-prompt TEXT`, `--shepherd-enabled` / `--no-shepherd-enabled` |
| **Fleet Summary** | `--summary-enabled` / `--no-summary-enabled`, `--summary-background-journal {true,false}`, `--summary-api-url URL`, `--summary-model MODEL`, `--summary-api-key-file PATH`, `--summary-api-key-env VAR`, `--summary-auth-provider NAME`, `--summary-max-turns N` (`1`-`10`), `--summary-timeout-sec N` (`5`-`120`) |
| **Upgrade** | `--upgrade-channel {releases,main}`, `--upgrade-repo OWNER/REPO`, `--upgrade-auto-check` / `--no-upgrade-auto-check`, `--upgrade-check-interval-hours N` (`1`-`168`) |
| **Permissions** | `--enforce-capability-groups` / `--no-enforce-capability-groups` |
| **Sync & Output** | `--sync-hub` (pushes `max_concurrent_runs`, `idle_watchdog_sec`, `working_watchdog_sec`, `lead_working_watchdog_sec`, `loop_watchdog_count`, `lead_loop_watchdog_count`, `bead_lease_sec`, `breaker_interrupt_sec`, `breaker_release_sec`, `stall_watchdog_sec`, `stall_auto_interrupt`, `repo_main_branches`, and `shepherd` to `team-hub`), `--json` |

When any `--shepherd-*` flag changes, `team config set` also sends the `shepherd` object to `team-hub`. This sync returns an error only if you pass `--sync-hub`.

### `team doctor`

Check CLI, `team-hub`, and Herdr mod builds (including `cli_git_sha`, `hub_git_sha`, and `mod_git_sha` in `--json`), `0600` token perms, and harness trust files. It also tests `hub_url` access and `hc` links per host. `team doctor` prints one actionable line per problem, or one `OK:` line, and exits non-zero if it finds any problem.

```text
team doctor [--json]
```

### `team upgrade`

Check for newer GitHub Releases or `main` commits and upgrade the local Desktop client, `team-hub` server, or both.

```text
team upgrade check [--force] [--channel {releases,main}] [--json]
team upgrade status [--status-file PATH] [--json]
team upgrade [--client] [--server] [--all] [--channel {releases,main}] [--ref TAG_OR_SHA] [--dry-run] [--force-cli] [--json]
```

- **`team upgrade check`**: compares local Mod, CLI, and Hub versions/SHAs against GitHub (`POST /updates/check` on `team-hub`, with local ETag-cached fallback when Hub is offline), probes install mode (`editable_git`, `standalone_src`, `uv_tool`), and checks whether `hub_machine` supports automated Linux `systemd --user` upgrades.
- **`team upgrade --client`**: fast-forwards clean editable git checkouts (refusing dirty trees and non-`main` branches) or downloads a verified GitHub tarball into `~/.local/share/herdr-team-src`, atomically installs all bundled mods and layouts, and restarts the drain service. On Windows, CLI reinstalls hand off to a detached PowerShell helper that writes progress to `~/.local/state/herdr-team/upgrade-status.json`.
- **`team upgrade --server`**: on Linux `systemd --user` hubs (`systemd_src` or `systemd_uv`, local or over `hc exec`), backs up `hub.db` (`0600`), validates cold-import, swaps source / updates `uv` tool, restarts `herdr-team-hub.service`, and auto-rolls back if `/healthz` fails. Non-systemd hubs return copyable manual steps.
- **`team upgrade --all`**: upgrades the Hub Server first and stops before modifying the local client if the server upgrade fails or rolls back.
- **`team upgrade status`**: reads the detached helper status JSON (`running`, `completed`, `failed`, `idle`).

### `team logs`

Inspect, filter, summarize, or clear local structured JSONL diagnostic logs across the Desktop mod (`client.log.jsonl`), `team-hub` (`hub.log.jsonl`), `team` CLI (`cli.log.jsonl`), and local drain service (`drain.log.jsonl` + `drain.log`) under `~/.local/state/herdr-team/`. All log entries are local-only (no external telemetry) and scrub Bearer tokens, secrets, and URL query strings.

```text
team logs [--source {all,client,hub,cli,drain}] [--level {debug,info,warn,error}] [--since DURATION_OR_ISO] [--event SUBSTR] [--grep SUBSTR] [--limit N] [--summary] [--paths] [--clear] [--state-dir DIR] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--source` | `all` | Log source to read (`all`, `client`, `hub`, `cli`, or `drain`) |
| `--level` | `warn` | Minimum log level (`debug`, `info`, `warn`, or `error`) |
| `--since` | None | Relative duration (`15m`, `2h`, `7d`) or UTC ISO-8601 timestamp |
| `--event` | None | Substring filter on event kind (for example `timeout`, `http_`, `sse_`) |
| `--grep` | None | Case-insensitive substring filter across serialized log entries |
| `--limit` | `50` | Maximum recent matching entries to return |
| `--summary` | `false` | Summarize counts by source, level, event, timeout total, and top failing targets/commands |
| `--paths` | `false` | Show canonical local log file paths and sizes |
| `--clear` | `false` | Truncate local log files (and rotated backups) for `--source` |
| `--state-dir` | `~/.local/state/herdr-team` | Override state directory (also honors `HERDR_TEAM_STATE_DIR`) |
| `--json` | `false` | Print JSON output |

### `team import-roster`

Import agent profiles, team presets, and global role memory (`memory.md`) from a roster folder (`roster.json` and `hive/agents/`).

```text
team import-roster <source_dir> [--projects SLUG1,SLUG2] [--machine M] [--no-orchestrator] [--sync-hub] [--json]
```

## 2. `team-hub` Server Flags

Start `team-hub` with these flags. Most hosts run it through `deploy/herdr-team-hub.service`.

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Interface IP to bind. Pass an explicit address such as `<netbird-ip>` for remote access |
| `--port` | `8421` | HTTP listen port |
| `--db` | Config `db_path` | Path to SQLite WAL database (`hub.db`) |
| `--token-file` | Config `hub_token_file` | Path to `0600` Bearer token file |
| `--bd-url` | Config `bd_url` | `bd serve` base URL |
| `--bd-token-file` | Config `bd_token_file` | Path to `bd serve` Bearer token file |
| `--hub-machine` | Config `hub_machine` | Deprecated display metadata only. `team-hub` discovers its permanent `core:<id>` locally via `hc server status` |
| `--agents-dir` | Config `agents_dir` | Directory holding `agents/<slug>.md` profiles |
| `--teams-dir` | Config `teams_dir` | Directory holding `teams/<slug>.yaml` presets |
| `--runbooks-dir` | Config `runbooks_dir` | Directory holding custom `runbooks/<slug>.yaml` templates |
| `--max-concurrent-runs` | Config `max_concurrent_runs` (`8`) | Default limit for active temporary worker runs |
| `--log-file` | `<db-dir>/hub.log.jsonl` (`HERDR_HUB_LOG_FILE`) | Rotating `0600` JSONL diagnostic log path (`5 MiB x 3` backups). Pass `none` to disable file logging |
| `--log-level` | `INFO` (`HERDR_HUB_LOG_LEVEL`) | Python log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) for stderr (`journalctl`) and JSONL log output |
| `--slow-request-ms` | `2000` | Log non-SSE HTTP requests slower than this threshold in milliseconds (`0` disables) |

## 3. Configuration and Definition Schemas

### `~/.config/herdr-team/config.toml`

Override the config path with `HERDR_TEAM_CONFIG`. String fields and summary fields also accept env vars.

| Config Key | Environment Variable |
| --- | --- |
| `bd_url`, `hub_url` | `HERDR_TEAM_BD_URL`, `HERDR_TEAM_HUB_URL` |
| `bd_token_file`, `hub_token_file` | `HERDR_TEAM_BD_TOKEN_FILE`, `HERDR_TEAM_HUB_TOKEN_FILE` |
| `default_machine`, `hub_machine` | `HERDR_TEAM_DEFAULT_MACHINE`, `HERDR_TEAM_HUB_MACHINE` |
| `agents_dir`, `teams_dir`, `runbooks_dir`, `db_path` | `HERDR_TEAM_AGENTS_DIR`, `HERDR_TEAM_TEAMS_DIR`, `HERDR_TEAM_RUNBOOKS_DIR`, `HERDR_TEAM_DB_PATH` |
| `[summary]` fields | `HERDR_TEAM_SUMMARY_BACKGROUND_JOURNAL`, `HERDR_TEAM_SUMMARY_API_URL`, `HERDR_TEAM_SUMMARY_MODEL`, `HERDR_TEAM_SUMMARY_API_KEY_FILE`, `HERDR_TEAM_SUMMARY_API_KEY_ENV`, `HERDR_TEAM_SUMMARY_AUTH_PROVIDER` |

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `bd_url` | string | None | `bd serve` HTTP URL |
| `hub_url` | string | None | `team-hub` HTTP URL |
| `bd_token_file` | string | `~/.config/herdr-team/bd-token` | Path to `bd serve` Bearer token file |
| `hub_token_file` | string | `~/.config/herdr-team/hub-token` | Path to `team-hub` Bearer token file |
| `default_machine` | string | `local` | Client launch-policy default for spawns (`local`, paired `hc` alias, or `core:<id>`). The invoking client evaluates this value |
| `hub_machine` | string | `local` | Legacy display metadata for `team-hub`. The hub discovers its own identity via `hc server status --json` |
| `worktree_root` | string | None | Fallback git worktree root directory |
| `default_repo` | string | None | Fallback repository or workspace path |
| `agents_dir` | string | `~/.config/herdr-team/agents` | Local agent profiles directory |
| `teams_dir` | string | `~/.config/herdr-team/teams` | Local team presets directory |
| `runbooks_dir` | string | `~/.config/herdr-team/runbooks` | Local custom runbooks directory |
| `db_path` | string | `~/.local/state/herdr-team/hub.db` | SQLite database path for `team-hub` |
| `max_concurrent_runs` | int (`1`-`64`) | `8` | Max active temporary worker runs (`is_temp=true`) |
| `idle_watchdog_sec` | int (`0`-`3600`) | `60` | Idle or blocked watchdog threshold in seconds (`0` disables) |
| `working_watchdog_sec` | int (`0`-`86400`) | `1800` | Continuous `working` watchdog ceiling in seconds for workers (`0` disables) |
| `lead_working_watchdog_sec` | int (`0`-`86400`) | `14400` | Continuous `working` watchdog ceiling in seconds for Leads (`team.lead`, `--as-lead`, or lead role). `0` disables |
| `loop_watchdog_count` | int (`0` or `2`-`100`) | `5` | Consecutive identical screen-tail reads before a `"possible loop"` notice for workers (`0` disables) |
| `lead_loop_watchdog_count` | int (`0` or `2`-`500`) | `0` | Consecutive identical screen-tail reads before a `"possible loop"` notice for Leads. `0` suppresses alerts during `hc wait` |
| `bead_lease_sec` | int (`0` or `10`-`86400`) | `300` | Ownership lease TTL in seconds. Live reconciler checks renew it (`0` disables expiry) |
| `breaker_interrupt_sec` | int (`0` or `10`-`86400`) | `0` | Seconds after breaker `notify` before sending `hc interrupt`. `0` keeps notify-only default. Opt in with `--breaker-interrupt-sec` and `--sync-hub` |
| `breaker_release_sec` | int (`0` or `10`-`86400`) | `0` | Seconds after `interrupt` before releasing the bead lease. `0` disables by default. Opt in with `--breaker-release-sec` and `--sync-hub` |
| `stall_watchdog_sec` | int (`0` or `10`-`86400`) | `300` | Seconds without progress before repeated provider API errors (`503`, `429`, `overloaded`, `timed out`) set `stall_reason='provider_error'` (`0` disables) |
| `stall_auto_interrupt` | bool | `false` | Opt-in hub switch to send `hc interrupt` once per stall after `stall_watchdog_sec`. Opt in with `--stall-auto-interrupt` and `--sync-hub` |
| `enforce_capability_groups` | bool | `false` | Opt-in switch to enforce non-empty `AgentProfile.groups` via harness flags and no-worktree spawn. Default `false` keeps `groups` advisory unless a profile sets `enforce_groups: true` |
| `[shepherd]` | table | `pi` / `inception/mercury-3` | Shepherd launch policy (`enabled`, `harness`, `model`, `thinking`, `machine` where `""` inherits client `default_machine` or `local`, `bypass_permissions`, `custom_prompt`) |
| `[summary]` | table | inherits `shepherd.model` | Fleet Overview summary settings (`enabled`, `background_journal`, `api_url`, `model`, `api_key_file`, `api_key_env`, `auth_provider`, `max_turns`, `timeout_sec`) |
| `[upgrade]` | table | `releases` / `jstillwa/herdr-flock` | In-app update check settings (`channel`, `repo`, `auto_check`, `check_interval_hours`) |
| `[worktree_roots]` | table | `{}` | Per-machine worktree root map, such as `local = "~/.herdr/worktrees"` |
| `[repos]` | table | `{}` | Alias or machine-to-repo path map |
| `[repo_main_branches]` | table | `{}` | Per-repo integration or main branch map, such as `default = "main"` |

#### `[summary]` Table Fields

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `enabled` | bool | `true` | Turn on LLM summaries in `team summary` and **Overview**. `false` forces heuristics |
| `background_journal` | bool | `true` | Turn on background session journaling when `[summary]` LLM is configured |
| `api_url` | string | `""` | OpenAI-compatible `/v1/chat/completions` endpoint URL |
| `model` | string | `""` | Model ID sent to `api_url`. Blank inherits `shepherd.model` (default `inception/mercury-3`) |
| `api_key_file` | string | `""` | Path to a `0600` file holding the summary LLM API key. Checked first |
| `api_key_env` | string | `""` | Environment variable name holding the summary LLM API key. Checked second |
| `auth_provider` | string | `""` | Provider key inside `~/.pi/agent/auth.json`. Checked third |
| `max_turns` | int (`1`-`10`) | `3` | Maximum recent user turns in transcript windows |
| `timeout_sec` | int (`5`-`120`) | `25` | Timeout in seconds for `hc`, remote extraction, and LLM HTTP calls |

### Agent Profile Schema (`agents/<slug>.md`)

Each file contains YAML frontmatter followed by an optional markdown body.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `slug` | Yes (or `name`) | None | Must match filename stem and `^[a-z0-9-]{1,32}$` |
| `name` / `display_name` | No | `slug` | Display name shown in UI cards and message feeds |
| `folder` | No | `""` | Optional folder label (`^[A-Za-z0-9 _&./-]{0,48}$`, no `..`, no leading or trailing `/`) |
| `harness` | Yes | None | One of `claude`, `codex`, `pi`, `agy` |
| `model` | Yes | None | Model ID passed to the harness CLI |
| `role` | Yes | None | Short role badge, such as `Implementer`, `Lead`, or `Reviewer` |
| `thinking` | No | `""` | Accepts `effort` or `reasoning_effort` aliases: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` |
| `bypass_permissions` | No | `false` | Accepts `bypassPermissions` alias. Turns on harness skip-permissions or sandbox bypass flags |
| `enforce_groups` | No | `false` | Accepts `enforceGroups` alias. Turns on harness enforcement of `groups` (`claude` `--allowedTools`/`--disallowedTools`/`--permission-mode dontAsk`, `codex` `--sandbox`, `pi` `--tools`/`--no-mcp`, `agy` `--mode plan --sandbox`) and no-worktree spawn when `groups` omits `edit`. Omitting `command` requires `claude` (allows `Bash(team:*)` and `Bash(hc:*)`). `pi`, `codex`, and `agy` reject no-command enforcement |
| `default_machine` | No | `null` | Preferred machine (`defaultMachine` alias) |
| `keep_worktree` | No | `on_dirty` | `on_dirty` or `always` |
| `max_hops` | No | `20` | Advisory peer-to-peer request hop cap (`>= 0`) |
| `policy` | No | `none` | Policy tag |
| `extra_args` | No | `[]` | Extra CLI flags passed directly to the harness |
| `description` | No | `""` | Roo Code compatible short description |
| `role_definition` | No | `""` | Roo Code `roleDefinition` placed first in the system prompt |
| `when_to_use` | No | `""` | Roo Code `whenToUse` added to team Lead rosters |
| `groups` | No | `[]` | Roo Code groups (`read`, `edit`, `command`, `mcp` or `[group, {fileRegex, description}]`). Advisory by default. `team spawn` enforces them when `enforce_groups: true` or `enforce_capability_groups = true`. Omitting `mcp` disables MCP tools only when enforcement is on and `groups` is non-empty |
| `custom_instructions` | No | `""` | Roo Code `customInstructions` appended after the prompt body |

### Team Preset Schema (`teams/<slug>.yaml`)

Each preset defines a team roster in YAML.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `slug` | Yes | None | Must match filename stem and `^[a-z0-9-]{1,32}$` |
| `name` | Yes | None | Human-readable team name |
| `description` | No | `""` | Team summary |
| `when_to_use` | No | `""` | Guidance for selecting the team (`whenToUse` alias) |
| `project` | No | `""` | Project slug (`^[a-z0-9-]{1,64}$`) |
| `repo` | No | `""` | Default workspace or repo path for the team |
| `default_machine` | No | `null` | Portable launch-policy default (`defaultMachine` alias). Evaluated at explicit launch |
| `launch_mode` | No | `lead` | One of `team`, `lead`, `fanout` (`launchMode` alias) |
| `lead` | No | `null` | Lead agent slug |
| `members` | Yes (non-empty) | None | List of `{ agent, role, count, auto_spawn, machine, prompt }` |
| `tags` | No | `[]` | List of string tags |

## 4. `team-hub` HTTP API Summary

Every management route requires `Authorization: Bearer <hub-token>` and accepts or returns JSON. List endpoints accepting `?limit=` clamp the value to `1..1000`.

| Group | Method and Path | Purpose |
| --- | --- | --- |
| **Health, Snapshot, Activity, Settings** | `GET /healthz` | Return liveness, `version`, `git_sha`, `api_version`, `features`, `identity_version`, canonical `hub_machine` (`core:<id>`), `hub_display_name`, and `capabilities` |
| | `GET /snapshot` | Return the hub snapshot with `hub_version`, `hub_git_sha`, `updates`, `api_version`, `features` (`events`, `run_events`, `assignments`, `handoffs`, `leases`, `chains`, `wave_automations`, `merge_queue`, `shepherd_copilot`, `updates`), `identity_version`, `hub_machine`, `capabilities`, `leases`, reconciled `assignments` (joining `bd`, `run`, `hc`, and `lease` with `owner`, `column`, `state`, and `drift`), `handoffs`, `merge_queue`, `copilot_proposals`, latest 300 `run_events`, bounded `questions` (all `pending` plus up to 100 recent answered), and summarized `agent_state` (full markdown via `GET /agent-state`). Uses a monotonic `ETag` across restarts, returns `304` when unchanged, and skips malformed presets |
| | `GET /updates`, `POST /updates/check` | Return the cached GitHub release and `main` commit snapshot (`hub_version`, `hub_git_sha`, `updates`), or trigger an immediate ETag-aware check (`{"force": true}`) |
| | `GET /events` | Stream Server-Sent Events (`text/event-stream`) emitting `{"revision": <rev>}` frames on hub revision bumps plus `: keepalive` comments. Supports `Last-Event-ID`, `?since=`, `?max_events=`, and `?max_duration_sec=`. The append-only `run_events` ledger drives revision bumps |
| | `GET /run-events` | Query the append-only `run_events` ledger by `bead_id`, `run_id`, `kind`, `since_id`, and `limit` (`1..1000`). Each row includes `payload_data` and run metadata (`bead_id`, `agent`, `terminal`, `lead_addr`, `machine`, `project`) |
| | `GET /activity` | Return cached OS descendant and Pi or Claude subagent probes per terminal with an independent `version` and `ETag` (`304 Not Modified`) |
| | `GET /settings`, `PATCH /settings`, `POST /settings` | Read or update `max_concurrent_runs` (`1`-`64`), `idle_watchdog_sec` (`0`-`3600`), `working_watchdog_sec` (`0`-`86400`), `lead_bead_notices` (bool, default `true`), `lead_working_watchdog_sec` (`0`-`86400`), `triage_escalate_after_sec` (`0`-`86400`, default `1800`), `loop_watchdog_count` (`0` or `2`-`100`), `lead_loop_watchdog_count` (`0` or `2`-`500`), `bead_lease_sec` (`0` or `10`-`86400`), `breaker_interrupt_sec` (`0` or `10`-`86400`), `breaker_release_sec` (`0` or `10`-`86400`), `stall_watchdog_sec` (`0` or `10`-`86400`), `stall_auto_interrupt` (bool, default `false`), `repo_verify_cmds` (repo or `"default"` command map, `null` or empty clears), `repo_main_branches` (repo or `"default"` branch map, `null` or empty clears), `batch_watchdog_reports` (bool, default `false`), and `shepherd` |
| | `GET /leases`, `GET /leases/{bead_id}` | List bead ownership leases (`status`, `bead_id`, `run_id`) or inspect one bead lease (`expires_at`, `heartbeat`, `escalation_stage`, `breaker_reason`) |
| | `POST /leases/acquire`, `POST /leases/{bead_id}/renew`, `POST /leases/{bead_id}/release` | Acquire (supports `force`), renew heartbeat and expiry, or release a bead ownership lease |
| | `POST /shepherd/lease/acquire`, `POST /shepherd/lease/release` | Acquire or release the TTL-backed singleton Shepherd startup lease (`409 shepherd_lease_held` or `shepherd_lease_mismatch`) |
| **Shepherd Copilot** | `GET /copilot/proposals`, `POST /copilot/proposals`, `POST /copilot/proposals/{pid}/approve`, `POST /copilot/proposals/{pid}/reject`, `POST /copilot/proposals/{pid}/memory-upkeep/item` | List (`kind`, `status`, `bead_id`, `run_id`, `project`, `target_audience`), create (`repo_knowledge`), approve and run (`retry`, `reassign`, `split`, `create_rule`, `memory_upkeep`, `apply_repo_knowledge`), apply or skip one `memory_upkeep` item (`{item_type, key, action}`), or reject and dismiss proposals (`409 proposal_not_pending`) |
| | `POST /shepherd/triage`, `POST /shepherd/digest`, `POST /shepherd/retro`, `POST /shepherd/memory-upkeep` | Triage a stalled or crashed run with fenced logs, build a standup note (`kind=digest`), run a bead-close retro (decisions plus held rule proposals), or run the memory-upkeep pass (`kind=memory_upkeep`) |
| | `GET /identity/repairs`, `POST /identity/repairs/preview`, `POST /identity/repairs/apply` | List quarantined legacy identity rows, preview repairs, or apply repairs atomically (`400 invalid_identity`, `409 identity_unresolved` or conflict, `503 identity_unavailable`) |
| **Runs** | `POST /runs/intent` | Atomically reserve a run slot. Returns `409` on duplicate bead or `max_concurrent_runs` for `is_temp=true` |
| | `GET /runs`, `GET /runs/{run_id}`, `PATCH /runs/{run_id}`, `POST /runs/{run_id}/stop` | List, inspect, or update runs (supports `lead_addr` re-parenting on active runs, `409` on finished runs), or stop a run (`status="stopped_by_lead"`, `stop_reason`, lease release, triage dismissal) |
| | `POST /runs/{run_id}/hop` | Increment or reset peer-to-peer message `hops`. Returns `409` if `hops` exceeds `max_hops` |
| **Handoffs** | `POST /handoffs`, `GET /handoffs` | Record or list structured handoffs (`{outcome, artifacts, files, verification{cmd, exit_code}, next}`). `POST /handoffs` enforces the verification gate so unverified `done` lands in `review` |
| **Merge Queue** | `GET /merge-queue`, `POST /merge-queue`, `GET /merge-queue/{item_id}` | List, enqueue (`409 merge_already_queued` on duplicate active branch or bead), or inspect merge queue items |
| | `POST /merge-queue/process`, `POST /merge-queue/{item_id}/retry`, `POST /merge-queue/{item_id}/cancel`, `DELETE /merge-queue/{item_id}` | Process the next ready item per repo (one active merge per repo), retry a bounced or cancelled item, or cancel a queued or bounced item |
| **Messages** | `GET /messages`, `POST /messages`, `PATCH /messages/{msg_id}` | Query, log or queue, or update message delivery status. Returns `409` while `delivering` without a matching `claim_token` |
| | `POST /messages/{msg_id}/claim`, `POST /messages/{msg_id}/ack` | Claim a `queued` message (`queued -> delivering` with `delivery_owner`, `claim_token`, and `lease_expires_at`, default `30s`) before sending, then acknowledge (`delivered`, `queued`, or `failed`) by `claim_token` with canonical `delivered_to`. Both `team-hub` and Desktop drain share this protocol |
| | `DELETE /messages/{msg_id}` | Cancel and delete a queued message. Returns `409 message_is_delivering` while an active lease is `delivering` |
| | `POST /messages/deliver`, `POST /messages/{msg_id}/deliver` | Process a rotating batch of queue targets or force-deliver one message via `claim -> send -> ack`. If acknowledgment fails, consumers retry only the acknowledgment |
| | `POST /messages/retarget` | Atomically retarget in-flight queued messages (reclaiming expired leases and resetting `next_retry_at` and `bounced_to`) and pending questions (`terminal` and `lead_addr`) from `from_terminals` to `to_terminal` and `to_machine` |
| **Questions** | `GET /questions`, `GET /questions/{qid}`, `POST /questions` | List, fetch, or create a human question |
| | `POST /questions/{qid}/answer` | Record an answer, reset run `hops` to `0`, and atomically enqueue or claim the reply in the outbox. Optional `sync_bd` and `deliver` flags schedule background bead cleanup and immediate delivery after returning `200` |
| **Automations** | `GET /automations`, `POST /automations`, `PATCH /automations/{aid}`, `DELETE /automations/{aid}` | Manage schedules (`kind="schedule"`, `interval`/`daily`/`weekdays`/`weekly`/`cron`, IANA `timezone`, `target_mode`) and wave runners (`kind="wave"`, `epic_id`, `merge_into`, opt-in `auto_merge` default `false`, `max_concurrent_runs`). Waves spawn ready children up to `max_concurrent_runs`, re-query `bd ready` on completion, report `ready to merge` when `auto_merge=false`, and gate `auto_merge=true` on passing verification and `HEAD == merge_into` (`wrong_target_branch` otherwise). Requires `machine` empty or `core:<id>` (`400 invalid_identity`, `409 identity_unresolved`) |
| | `POST /automations/{aid}/run`, `GET /automation-runs` | Trigger an automation (`409 automation_already_running` while claimed, `409 identity_unresolved` on quarantined rows) or list execution history |
| **Context Rules** | `GET /context-rules`, `POST /context-rules` | List (supports `enabled`, `match`, `project`, `folder`, `agent`) or create standing rules |
| | `PATCH /context-rules/{rule_id}`, `DELETE /context-rules/{rule_id}` | Update or delete a standing context rule |
| **Webhooks** | `GET /webhooks`, `POST /webhooks`, `PATCH /webhooks/{wid}`, `DELETE /webhooks/{wid}` | List, create (returns one-time `secret`), update, or delete webhooks. Requires `machine` empty or canonical `core:<id>` (`400 invalid_identity`, `409 identity_unresolved`). Supports `ci_loop`, `ci_max_retries`, and `payload_filter` |
| | `POST /webhooks/{wid}/rotate-secret` | Issue a fresh one-time secret and invalidate the previous secret |
| | `GET /webhook-events`, `POST /webhook-events/{eid}/approve`, `POST /webhook-events/{eid}/reject` | List webhook events or approve or reject held events |
| | `POST /hooks/{slug}` | Public inbound webhook receiver (`X-Herdr-Webhook-Secret`, `Authorization: Bearer`, or `X-Hub-Signature-256` HMAC-SHA256, `256 KiB` cap). Checks `payload_filter` (`200 filtered` on mismatch, resets CI retries on `check_run` `success`) and routes `ci_loop` failures to the owning agent up to `ci_max_retries` before escalating. Reads `{{event}}` from signed body fields (`event`, `type`, `object_kind`, `event_name`) and checks provider headers against allowlists (`400` if unknown). Deduplicates replays for `24h`, enforces per-hook limits (`429`), returns `202` when held or queued (`dispatching -> dispatched` or `failed`), and returns `200` on finished replays |
| **Chains** | `GET /chains`, `POST /chains`, `PATCH /chains/{cid}`, `DELETE /chains/{cid}`, `POST /chains/{cid}/trigger` | Manage and manually trigger conditional workflow chains (`trigger_event`, `max_hops`, `max_cycles`, `steps[]` with `on_pass` and `on_fail` edges) |
| | `GET /chain-runs`, `POST /chain-runs/{cr_id}/advance`, `POST /chain-runs/{cr_id}/stop` | Inspect chain runs, advance active runs (`pass` or `fail`) with hop and cycle limits, or stop escalated runs |
| **Notes** | `GET /notes`, `POST /notes`, `DELETE /notes/{nid}` | Manage `note`, `decision`, and `pattern` hub notes |
| **Agents** | `GET /agents`, `GET /agents/{slug}`, `PUT /agents/{slug}`, `DELETE /agents/{slug}` | Read, write, or delete `agents/<slug>.md` files |
| | `POST /agents/convert` | Convert agent profiles between structured JSON (`to_markdown`) and YAML frontmatter Markdown (`from_markdown`) |
| | `GET /agents/export-roomodes`, `POST /agents/import-roomodes` | Export or import Roo Code `.roomodes` YAML |
| **Agent State** | `GET /agent-state`, `GET /agent-state/{agent}`, `PUT /agent-state/{agent}` | Read or rewrite global role memory (`scope=global`, `memory_md` <= 4000 chars) |
| **Teams** | `GET /teams`, `GET /teams/{slug}`, `POST /teams`, `DELETE /teams/{slug}` | List, fetch, upsert, or delete team presets |
| | `POST /teams/launches`, `GET /teams/launches/resumable`, `GET /teams/launches/{batch_id}`, `PATCH /teams/launches/{batch_id}` | Create, query resumable, inspect, or update multi-member team launch batch checkpoints |
| **Runbooks** | `GET /runbooks`, `GET /runbooks/{slug}`, `POST /runbooks`, `PUT /runbooks/{slug}`, `DELETE /runbooks/{slug}` | List built-in, file, and DB runbooks, fetch YAML or JSON, upsert or update custom templates (slug immutable), or delete custom templates (`400` on built-ins) |
| | `POST /runbooks/{slug}/preview`, `POST /runbooks/{slug}/launch` | Run a non-mutating dry-run preview (DAG, team, agents, machines, slots, worktrees) or create the epic and bead DAG and start wave or team execution |
| | `POST /runbooks/from-epic`, `GET /runbook-runs`, `POST /runbook-runs` | Save an epic and its child dependency graph as a runbook template, or list and record runbook runs |
| **Reconcile** | `POST /reconcile` | Reconcile `hc ls --all --json` snapshots with `identity_version`, canonical `observer_machine`, `captured_at`, `complete_machines`, and canonical terminal keys. Marks exited runs (`stopped_by_lead` on `hc kill` or authorized `/exit`, otherwise `exited_unreported`), emits watchdog alerts, and suppresses Lead notices when the Lead exited or reverted to a shell (falling back to `human` on `provider_error` stalls) |
