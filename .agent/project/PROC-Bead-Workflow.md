# herdr-app Bead Workflow Procedure

Repository-specific rules and verification gates for `herdr-app`. Generic Flock worker rules live in `src/herdr_team/protocol/WORKER-PROTOCOL.md`.

## Project Identity and References

- **Project slug**: `herdr-app`. The `herdr-` bead ID prefix is shared with other projects, so `project:herdr-app` is the only project marker.
- **Bead creation**: pass `--project herdr-app --parent <epic_id> --type bug|task|feature --priority 0-4 --label area:<name>` to `team beads create` (without `--assignee`).
- **Architecture invariants**: read `.agent/project/REF/REF-Herdr-Flock-Architecture-Invariants.md` before modifying `src/herdr_team/`, `herdr/mods/team/`, `scripts/install_mod.sh`, or `hc` test fixtures.
- **Documentation maintenance**: consult `.agent/project/REF/REF-Herdr-Flock-Documentation-Maintenance.md` when changing CLI flags, routes, schemas, or UI views.
- **Memory layers**: consult `.agent/project/REF/REF-Herdr-Flock-Memory-Layers.md` before changing spawn prompts, context rules, role memory, or bead handoffs.
- **Review evidence reports**: untracked `.project/Reports/` in the main checkout (the first entry of `git worktree list`; not in `$TEAM_REPO` or bead worktrees). The cross-cutting review is `.project/Reports/REPORT-2026-11-30-Comprehensive-Team-Review.md` with evidence in `.project/Reports/review-2026-11-30/`.

## Verification and Quality Gates

Run these checks before running `team complete`:

- **Python test suite**: `uv run --python 3.13 pytest -q` passes.
- **Herdr mod test suite**: `node --test tests/test_mod_*.mjs` passes.
- **Regression tests**: every behavior change includes a regression test that fails on the base branch and passes on your bead branch.
- **Ruff lint and format gate**: `ruff check <changed .py files>` adds no new findings compared with the base branch, and `ruff check --no-cache .` plus `ruff format --no-cache --check .` pass; do not reformat code you did not change.
- **Production file size cap**: keep production `.py` and `.js` files under 800 lines (enforced by `tests/test_code_hygiene.py`).
- **7-bit ASCII and privacy hygiene**: keep source and docs strictly 7-bit ASCII and free of personal hostnames, IPs, and home paths.
- **`herdr-app check` cleanup**: if you run `herdr-app check`, delete the generated `jsconfig.json`, `gpui-kit.d.ts`, and `.coverage` files before committing.

## Migrations, Docs, and Changelog

- **Schema migrations**: append one new version at the end of `src/herdr_team/hub/migrations.py` and write `"adds migration vN"` in your completion note (the lead renumbers at merge).
- **Documentation**: update `docs/CLI-REFERENCE.md` and `docs/USER-GUIDE.md` when CLI flags, HTTP routes, or UI behavior change.
- **Changelog**: do not edit `CHANGELOG.md` on a bead branch; include a one-line changelog summary in your `team complete --note`.
