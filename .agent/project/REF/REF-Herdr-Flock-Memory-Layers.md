# Herdr Flock Memory Layers

Where agent knowledge lives, which layer wins, and how it stays accurate.

## Core Rule

All memory and context is current operating knowledge. Every line must be accurate now and sufficient to do the work correctly. No layer holds history: no "previously", "used to", "was changed to", dates of decisions, superseded entries, or change logs. When something changes, the text is rewritten to the new truth and the old text is deleted. History belongs in git log, CHANGELOG.md, and bead comments, never in context that agents load.

## Layers

| Layer | Home | Holds | Reaches a spawned agent |
| --- | --- | --- | --- |
| Org | Optional org baseline repo (`$HERDR_ORG_BASELINE_DIR`) | Organization-wide standards, processes, how-tos | Harness loads `AGENTS.md`/`BASELINE.md` when configured |
| Repo | `<repo>/.agent/project/{REF,PROC,STD}` + `PROJECT_AGENTS.md` | Repo-specific invariants, commands, gates, paths | `agent-ctx` search; matching sections injected |
| Flock protocol | herdr-flock (docs shipped with the extension) | Role-scoped operating protocols (`WORKER-PROTOCOL.md` for workers, `LEAD-PROTOCOL.md` for Team Leads): beads, `team complete`, worktree boundaries, integration ownership, and stage labels | Every herdr-flock spawn (selected by `is_lead`) |
| Role | Hub DB, global scope per role (`team state memory`) | Knowledge a role applies on any project (for example "designer: check contrast in both themes") | Every spawn of that role |
| Bead | The bead itself: comments plus its structured handoff (`team complete`) | Work state: progress, decisions, what is next, verification | The agent assigned to that bead receives its latest handoff and recent comments |

Herdr itself has no beads. The flock protocol belongs to herdr-flock, not to herdr, the baseline, or any one repo.

## Rules

1. One home per fact. Herdr injects each layer; no layer restates a fact owned by another.
2. The most specific layer wins: repo over org, flock protocol over org for flock mechanics. Role memory adds context and never contradicts a repo, protocol, or org rule; a contradiction is resolved by fixing the wrong layer, not by keeping both.
3. Work state lives on the bead, never on the agent. Agents record progress as bead comments and finish with the structured handoff from `team complete`; whoever picks the bead up receives that bead's handoff and recent comments. Agents keep no per-project handoff, and a coordinating lead without one bead uses the beads it coordinates (or an epic) for its notes.
4. Knowledge learned during work that applies to one repo is written into that repo's `.agent/project/` automatically, as its own git commit naming the source bead. A change that contradicts an existing doc is held for human approval instead of applied.
5. Knowledge that applies organization-wide goes to the baseline through its PR process.

## Role Memory

One plain markdown document per role, holding only what is true now.

- No structure, timestamps, or superseded entries. Changes rewrite the text in place; wrong or outdated lines are deleted.
- A size budget that fits comfortably in a spawn prompt. Exceeding it means rewriting tighter, not appending.
- Viewable and editable as plain text in Agents Studio (Memory tab per role).

Upkeep rewrites the same document:

- At bead close (`team complete`), the agent updates its role memory with knowledge that applies beyond this project and corrects or removes anything it found to be wrong.
- A weekly Shepherd pass rewrites each role document tighter: merges duplicates, removes stale or inaccurate lines, moves project-specific lines into that repo's `.agent/`, and removes anything that contradicts a repo, protocol, or org rule.
