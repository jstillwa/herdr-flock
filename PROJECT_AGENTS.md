# Project-Specific Agent Instructions

> Repo-specific configuration. Not synced via baseline.

## Project Overview

Herdr Flock (`herdr-flock`) is a multi-machine coding-agent team manager for Herdr Desktop (`herdr/mods/team/`) and `herdr-core` (`hc`), backed by `bd serve` (`dolt`), `team-hub` (FastAPI + SQLite WAL), and the `team` CLI (`src/herdr_team/`).

## Reference Documents (Project)

Located in `.agent/project/REF/`:

| Document | Purpose |
| --- | --- |
| `REF-Herdr-Flock-Architecture-Invariants.md` | MUST consult before editing `herdr/mods/team/`, `src/herdr_team/`, `scripts/install_mod.sh`, or `hc` test mocks |
| `REF-Herdr-Flock-Documentation-Maintenance.md` | Consult before concluding features, refactors, CLI/API changes, or UI updates to keep living docs, `CHANGELOG.md`, and screenshots in sync |
| `REF-Herdr-Flock-Memory-Layers.md` | MUST consult before changing what agents are told at spawn (protocol, context rules, role memory, bead handoff) or writing to any memory/context layer |

## Procedure Documents (Project)

| Document | Purpose |
| --- | --- |
| `.agent/project/PROC-Bead-Workflow.md` | `herdr-app` bead workflow specifics: project slug, reference/report paths, test and ruff gates, `herdr-app check` cleanup, 800-line/ASCII caps, migration note, and doc rules (auto-injected at spawn) |
