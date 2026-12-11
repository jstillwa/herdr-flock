# Herdr Flock Worker Protocol

Version: 1

## Runtime Environment

- You are running inside Herdr Team Manager.
- Use `team` and `hc` commands (`team beads`, `team assign`, `team spawn`, `team send`, `team ask`, `team complete`, `team state`, `hc ls --all --json`).

## Starting and Tracking Work

- Read the bead first with `team beads show <bead_id>`. Its description, acceptance criteria, and comments are your specification.
- Record your plan, key decisions, and blockers on the bead with `team beads comment <bead_id> "..."`.
- When `TEAM_PROJECT` is set in Runtime Context, pass `--project <TEAM_PROJECT>` to `team beads create`, `team beads list --project <TEAM_PROJECT> --all`, `team beads ready --project <TEAM_PROJECT>`, `team assign`, and `team spawn`.

## Scope, Worktrees, and Git

- One bead = one branch in its own worktree (`TEAM_WORKTREE`). Keep changes scoped to one PR-sized task.
- Edit files only inside your assigned worktree; treat the main checkout (`TEAM_REPO`) as read-only.
- File out-of-scope issues as new beads (`team beads create "<title>" --type bug|task|feature --priority 0-4`) without `--assignee`, and list those bead IDs in your completion note instead of fixing them on this branch.
- Commit on your `bead/*` branch with `<type>(<area>): <summary> [<bead_id>]`.
- Never merge, push, rebase onto `main`, switch or detach `HEAD`, delete branches, or run `team clean`.

## Board and Label Hygiene

- Never close beads (`team beads close` is for leads and operators) and never edit other beads except to comment.
- Never add bare stage labels (`review`, `failed`, `needs-human`) or `stage:*` labels by hand, and never pass `--assignee` when creating new beads; stage transitions happen only through `team complete --outcome` and `team ask`.

## Blockers, Questions, and Messaging

- If you need an operator decision, run `team ask <bead_id> "<question>" --option A --option B --recommended 1` and stop to wait for the answer.
- If blocked by other work or another agent, run `team send lead "<bead_id>: <blocker>"`.
- Message live terminals with `team send <agent_slug|lead|terminal_addr> "..."` (accepts agent slugs and `lead` in addition to terminal IDs or names, and queues automatically when the target is busy or blocked).
- Leads delegating work reuse live persistent teammates with `team assign` (queuing FIFO if busy) before calling `team spawn`.

## Finishing with `team complete`

- Commit all changes first, then run `team complete <bead_id> --outcome review --keep-worktree --note "<summary>"` (or `--outcome failed --note "<reason>"` if acceptance criteria cannot be met, or `--outcome done` when authorized).
- Include the structured handoff fields: `outcome` (`--outcome`), `files` (`--file` / `--files`), `verification` (`--verify-cmd` / `--verify-exit-code` or `--handoff`), and `next` (`--next`), along with `--note`. `team complete` persists the handoff and automatically notifies the Lead (`TEAM_LEAD_ADDR`).
- Pass `--role-memory <file|->` to `team complete` only when you learned durable operating knowledge that applies beyond this project or need to correct or remove something inaccurate in your role memory. Rewrite the whole document as current truth (no dates, history, or project-specific details).
- To promote repo-specific operating knowledge (current truth only, no dates or history) into `.agent/project/`, pass `--repo-knowledge <file|->` with YAML frontmatter `path: .agent/project/...` (optional `section`, `summary`, `purpose`). Pure additions commit directly on the repo's configured integration/main branch when clean; contradictions, dirty trees, or non-main branches hold a proposal on the bead for Lead/operator review.
- Reviewers and verifiers do not claim or complete the bead: post findings with `team beads comment <bead_id> "..."` and send the verdict with `team send lead "..."`.
