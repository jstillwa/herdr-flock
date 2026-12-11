# Absolute machine identity implementation plan

## Goal

Bead `herdr-ymb.3`, design only. Make a run, message endpoint, question endpoint,
and terminal reference identify the same Herdr core from every observer. A hub
must never interpret another client's `local` or `t12` as its own terminal.
This document specifies implementation; it changes no product behavior.

Reviewed base: `530cb991660bc3072d4c0f70710b9179a3e15fec`. All existing file
references below were opened in this worktree or, for the review reports and
architecture invariants, at the authoritative main-checkout locations supplied
in the task. That checkout was read-only. The lead confirmed this document
path.

Evidence: backend report `02-backend-hub-bugs-perf.md`, F-02/F-04; CLI report
`03-python-cli-core.md`, findings 6-8 and 30; frontend report
`04-frontend-mod-bugs-gpui.md`, H-9/M-5/L-4; architecture report
`09-architecture-workflows-roadmap.md`, topology/N2; synthesis
`REPORT-2026-11-30-Comprehensive-Team-Review.md`, sections 3 and 10. The consulted
`REF-Herdr-Flock-Architecture-Invariants.md` assigns Python terminal resolution
to TerminalIndex and Desktop local queue resolution to the shared queue helper.

## Design contract

### Canonical identity and discovery

- Persist machine identity as `core:<id>`, where `id` is the full, opaque
  `core.id` from `hc server status --json`. Persist terminal identity as
  `core:<id>/<terminal-id>`. The prefix makes a canonical key distinguishable
  from a user-supplied machine alias. Validate nonempty safe components; never
  truncate, lowercase, or reconstruct the opaque ID from a hostname.
- `hc schema` describes CoreInfo.id as permanent until core state is wiped,
  CoreInfo.name as a display name, Machine.id as the remote permanent ID, and
  Machine.name as what the observing core calls that remote machine.
  `hc machine rename --help` explicitly says the rename applies here.
  These inspected contracts favor IDs over names without a new identity service.
- Every CLI process learns its own core from its local `hc server status`.
  It learns remote alias-to-ID bindings from `hc machine ls --json`.
  Neither a remote hub, `cfg.hub_machine`, socket hostname, nor an injected
  `TEAM_MACHINE` is authoritative for discovering the caller's own identity.
- The observed `hc ls --all --json` contains `machines` entries with name/state
  and terminal addresses, but no `local_machine`, IDs, or terminal labels.
  Enrich it using a separate identity context. Obtain labels with filtered
  queries or `hc get` when ownership evidence is required.
- Keep canonical key, display name, and executable route separate. For the
  observing core's own ID, execute with bare terminal ID and no `--on`.
  For a connected remote ID, use that observer's verified alias. A peer's alias
  map does not provide a route from the hub. Unknown/disconnected IDs remain
  unreachable, even if their terminal suffix exists locally.
- Discovery is bounded, injectable in tests, and cached only with explicit
  invalidation/refresh. Detect alias binding changes before effects; discovery
  failure returns `identity_unavailable`, not an empty successful snapshot.
  Do not pass `core:<id>` directly to `hc --on`, `hc send`, or GPUI focus.

Example: caller A, hub H, and worker B all have `t12`. A local send to `t12`
means `core:A/t12`. A remote spawn on B stores `machine=core:B` and
`terminal=core:B/t12`; its originating lead remains `core:A/t12`. The hub can
only send/read that lead if H has an actual route to A. A client snapshot from
A does not turn H's `t12` into A's terminal. A/B/H are symbolic fixture IDs.

### Storage and network boundaries

| Field or boundary | Required representation |
| --- | --- |
| `runs.machine` | Canonical `core:<id>`; required for new runs. |
| `runs.terminal` | Canonical key on the recorded machine; empty only before terminal creation. A conflicting prefix is an error. |
| `runs.lead_addr`, `team.parent`, `TEAM_LEAD_ADDR` | Canonical endpoint on the lead/parent's own core; empty or `human` only where the existing root/human semantics permit it. |
| `TEAM_MACHINE` | Target core's canonical identity in the runtime context. Discovery still works when no environment header exists. |
| `messages.from_addr`, `messages.to_addr` | Canonical endpoints, with `human` allowed and exact service sender sentinels `automation`, `webhook`, `watchdog`. Agent slugs belong in agent metadata, not unresolved routing fields. |
| `questions.terminal`, `questions.lead_addr` | Canonical worker and lead endpoints, qualified independently; empty optional endpoints remain permitted. |
| Activity keys and message `delivered_to` | Canonical terminal keys. Never bare IDs or `local/<id>`. |
| Concrete automation/webhook machine selectors | Canonical machine ID captured when the setting is saved. Empty persistent scope retains its separately documented unrestricted meaning. |
| Profiles, portable team defaults, local repo/root maps | Input policy, not realized identity. `local` remains valid shorthand and is resolved in the invoking execution context before producing runtime records. |

The hub rejects new relative `local` machine values, bare terminal endpoints,
unresolved friendly names, and inconsistent prefixes with a structured 400
identity error before any store, activity, message, or Board mutation. A known
canonical endpoint may be accepted for durable queueing while unreachable.
Do not confuse inability to route with invalid identity. Store-level entry
points enforce the same rules for internal writers that bypass HTTP routes.
Nonterminal sentinels are never passed to terminal execution. Use 400
`invalid_identity` for invalid wire values, 409 `identity_unresolved` for a held
legacy row, and 503 `identity_unavailable` for failed discovery. Manual delivery
to a valid unreachable endpoint returns a route error; background delivery
defers it without consuming a delivery attempt.

Expose `identity_version: 1` and canonical `hub_machine` in `/healthz` and
`/snapshot`, with display metadata separate. Coordinate the feature name
`absolute_machine_identity_v1` with the existing API handshake bead.
This capability indicates a complete backend contract, not merely an added
column. An incompatible client receives an actionable upgrade error.
At hub startup discover the hub core locally as well. Retain `--hub-machine`
and the old config field only as legacy display/configuration inputs during
transition; neither may override the discovered execution identity. Document
their deprecation and expose the discovered identity in config diagnostics.

For external reconcile/delivery snapshot bodies, require an identity envelope:
`identity_version`, canonical `observer_machine`, UTC `captured_at`, explicit
`complete_machines` canonical IDs, and terminal records whose `address` and
`machine` are canonical and agree. Keep `local_machine` as a compatibility
field equal to `observer_machine`; reject disagreement or literal `local`.
Validate all entries before effects. Only machines explicitly covered by a
fresh complete capture may be reconciled for absence; connected does not by
itself mean completely observed. Keep the startup grace from `herdr-ymb.1`
and Desktop freshness policy from `herdr-ymb.8`.

Keep two contexts distinct: the sender's observation context establishes which
run a snapshot describes; the hub's own execution context establishes which
screen it can read or where it can send. Do not probe foreign snapshot PIDs or
working directories with the hub's local activity scanner.

### Resolution and lifecycle rules

1. Normalize input using the caller's identity context. Bare terminal IDs and
   `local/<id>` mean that caller's core only. Resolve friendly names to a
   concrete ID within the required project and machine scope. Return explicit
   unresolved/ambiguous outcomes, including after discovery failure; never
   return the raw name for `hc` to resolve again outside project rules.
2. When reading a run, use its recorded machine before terminal lookup. A
   matching run label does not override a contradictory machine. Eliminate
   unknown-prefix-as-local and remote bare-suffix matching. Keep live/finished
   selection within the exact canonical key and verified ownership.
3. Resolve `spawn --on` separately from the invoking core. Qualify a default
   `HC_TERMINAL_ID` and explicit bare `--lead`/`--parent` on the invoker before
   building the intent, role labels, prompt context, or remote launch.
   Preserve an already canonical lead on a third core unchanged.
4. Team launch passes the actual canonical lead key for both reused and newly
   spawned leads. Persistent claim matching uses canonical machine IDs and
   preserves per-member override precedence.
5. Send, ask, answer, completion notices, and completion's durable fallback
   normalize sender and recipient independently. `messages.run_id` can be
   sender context or dispatch context; it is not proof of recipient location.
   Self-notification checks compare canonical keys, not terminal suffixes.
6. Convert canonical keys to current observer routes only at effect boundaries.
   Apply the same rule to cleanup, worktree inspection, prompts, Shepherd,
   summaries, activity, and dispatch consumers of run.machine. Unresolved
   ownership must block cleanup rather than mean the worktree is absent.
7. Deduplicate/fairly group queue aliases by canonical destination. An invisible
   target stays deferred; a same-ID local terminal does not justify send,
   screen read, failure, or exit transition. Lease/FIFO delivery semantics
   remain owned by the messaging beads.

### Legacy migration and repair

The database does not contain enough provenance to infer every old `local`
row. Names are also observer-relative, so a non-local alias alone is not proof.
The safe migration is partial automatic repair plus explicit unresolved state,
not `UPDATE ... SET machine = <hub ID>`.

Append one ordered migration after the latest existing version in
`src/herdr_team/hub/migrations.py` (v7 is taken by `allow_unscoped` from
`herdr-r54.2`; use the next free number; the lead renumbers at merge).
The implementation completion note must say `adds migration vN`.

- Add a durable repair audit keyed by entity type, row ID, and field, retaining
  old value, reason, proposed/replacement value, evidence, and repair time.
  Add explicit `identity_state` to affected runtime rows (canonical/unresolved).
  Cover runs, messages, questions, saved automation/webhook targets, and their
  terminal-bearing execution history. Reuse this facility in `herdr-ymb.10`.
- Copy noncanonical originals to the audit before clearing unsafe routing
  values. Mark the row unresolved; preserve body, ID, timestamps, ordering,
  lifecycle status, and Board state. Retain historical display through audit
  metadata. Existing canonical fields and allowed sentinels remain unchanged.
  Do not reinterpret an unresolved empty field as wildcard/default scope.
- Repair automatically only with independent proof, such as a fresh identity
  observation plus `hc get` proving the same run ID on that core. Conflicting
  observations remain unresolved. A unique bare ID/name, repo path, current
  hostname, current hub visibility, or latest-run ranking is insufficient.
- A repaired run can qualify its own terminal and a question explicitly tied
  to that same endpoint. It cannot automatically qualify its lead, both ends
  of an arbitrary message, or a historical recipient. Require field-specific
  evidence or an explicit operator row/field mapping for those cases.
- Exclude unresolved rows from automatic routing, reconcile/heal, reply
  delivery, cleanup, and scheduled dispatch, and expose a repair reason in
  reads. Do not mark these runs failed or messages delivered. Keep unresolved
  queued records out of the delivery-head index so they cannot starve others.
- Provide `team config identity --json` for read-only local discovery and
  `team config identity-repair --file <mapping> --dry-run|--apply` for a
  concrete report/apply workflow. The mapping names entity, row, field,
  expected old value, replacement, and evidence. Put the authenticated
  `GET /identity/repairs`, `POST /identity/repairs/preview`, and
  `POST /identity/repairs/apply` APIs in the existing settings route module.
  Preview is the CLI default; applying requires the explicit apply flag.
  Document the mapping/result payload with the CLI. Reject unknown entity/field identifiers;
  never interpolate user input into SQL identifiers.
- Preview changes without mutation. Apply with expected-value validation in
  one transaction, reject concurrent drift with 409, and make exact repeat
  application a no-op. Commit audit and routing updates together, then bump
  snapshot revision. A simulated failure must roll back everything.
- Rewrite/rebuild `queue_targets` atomically. Current v6 triggers observe
  insert/delete/status changes but do not maintain counts for `to_addr`
  rewrites with unchanged status. Add address/identity-state maintenance or
  rebuild during repair and verify subsequent enqueue/dequeue/delete counts.

Single-host users keep `--on local`, bare CLI targets, and existing local repo
maps. Updated clients discover their core without manual setup. Old single-host
data still needs proof or an explicit migration mapping; current single-host
visibility alone does not prove historical origin. Old clients do not get a
special exemption to submit ambiguous network writes.

### Desktop normalization

Discover Desktop's own core and alias bindings asynchronously outside render;
do not infer them from hub settings. Use the same normalization case table as
Python and one pure shared helper, with canonical key and UI address returned
separately. `t1` and `local/t1` are equivalent only for raw Desktop-local input.
Unresolved legacy hub rows do not become Desktop-local by being displayed.

Cards, parent rollups, Temps, focus, activity lookup, queue collection and queue
delivery use canonical keys. Convert back to the live UI address for
`agent.focus` and `terminal.peek`, preserving layout selection before focus.
Room queue visibility and Deliver now share the same recipient result; recheck
the message/selected recipient before sending, and acknowledge the canonical
`delivered_to`. Remote `box/t1` never inherits bare local ID/name aliases.
Remove the activity fallback from a bare Desktop terminal to hub_machine/t1.
Failed or stale identity discovery disables dependent effects with an error.
Keep checking() guards, explicit async timers, and generation counters.

## File map and module boundaries

These are verified existing targets, not permission to make unrelated edits.
Keep normalization in the canonical owners; split focused helpers if their
implementation would exceed repository size limits, after verifying that
extraction's destination during implementation.

| Responsibility | Opened target files |
| --- | --- |
| Discovery/transport and pure identity/index | `src/herdr_team/herdr.py`; `src/herdr_team/terminals.py` |
| Schema, repair audit, queue counts, runtime validation | `src/herdr_team/hub/migrations.py`; `src/herdr_team/hub/store_core.py`; `src/herdr_team/hub/store_runs.py`; `src/herdr_team/hub/helpers.py` |
| HTTP contracts, snapshots, repair API | `src/herdr_team/hub/routes/runs.py`; `src/herdr_team/hub/routes/messages.py`; `src/herdr_team/hub/routes/questions.py`; `src/herdr_team/hub/routes/snapshot.py`; `src/herdr_team/hub/routes/settings.py`; `src/herdr_team/hub_client.py` |
| Hub observer/executor separation | `src/herdr_team/hub/context.py`; `src/herdr_team/hub/app.py`; `src/herdr_team/hub_server.py`; `src/herdr_team/hub/delivery.py`; `src/herdr_team/hub/reconciler.py`; `src/herdr_team/activity.py` |
| Origin qualification and runtime writers | `src/herdr_team/commands/_common.py`; `src/herdr_team/commands/_spawn_prompt.py`; `src/herdr_team/commands/spawn.py`; `src/herdr_team/commands/teams.py`; `src/herdr_team/commands/assign.py`; `src/herdr_team/commands/messaging.py`; `src/herdr_team/commands/complete.py` |
| Existing consumers and config/repair CLI | `src/herdr_team/commands/clean.py`; `src/herdr_team/commands/activity.py`; `src/herdr_team/commands/config.py`; `src/herdr_team/config.py`; `src/herdr_team/worktrees.py`; `src/herdr_team/prompts.py`; `src/herdr_team/summaries.py`; `src/herdr_team/shepherd.py`; `src/herdr_team/dispatch.py` |
| Saved dispatch targets and policy distinction | `src/herdr_team/hub/store_automations.py`; `src/herdr_team/hub/store_webhooks.py`; `src/herdr_team/hub/routes/automations.py`; `src/herdr_team/hub/routes/webhooks.py`; `src/herdr_team/hub/scheduler.py`; `src/herdr_team/commands/webhooks.py`; `src/herdr_team/teams.py`; `src/herdr_team/hub/store_state.py` |
| Desktop discovery, network normalization, reconciliation | `herdr/mods/team/client.js`; `herdr/mods/team/client_actions.js`; `herdr/mods/team/client_transport.js`; `herdr/mods/team/lifecycle.js` |
| Desktop shared identity and consumers | `herdr/mods/team/views/helpers/queue.js`; `herdr/mods/team/views/helpers.js`; `herdr/mods/team/views/helpers/cards.js`; `herdr/mods/team/views/helpers/focus.js`; `herdr/mods/team/views/helpers/status.js`; `herdr/mods/team/views/temps.js`; `herdr/mods/team/views/room/queued_strip.js` |
| Durable target UI | `herdr/mods/team/views/automations/target_section.js`; `herdr/mods/team/views/automations/schedule_form.js`; `herdr/mods/team/views/automations/webhook_form.js` |
| Living CLI/API and user guidance | `docs/CLI-REFERENCE.md`; `docs/USER-GUIDE.md` |

## Ordered implementation steps

1. **Foundation and migration: `herdr-ymb.9`.** Establish the discovery context,
   canonical key operations, strict persistence contract, version advertisement,
   repair schema/API/CLI, and explicit unresolved gating. Add no daemon or
   global hostname registry. Coordinate migration version with other store work.
   **Complete evidence:** identity/route round-trip fixtures, malformed discovery
   zero-effect assertions, fresh/legacy/reopen/rollback migration tests, exact
   queue counts, dry-run/apply/idempotency results, and documented API errors.
2. **Backend and CLI consumers: `herdr-ymb.4`, after .9 and .1.** Replace relative
   inference throughout run lookup and lifecycle paths, qualify origin
   endpoints, adapt all machine-consuming effects, and separate foreign
   observations from hub routes/activity. Preserve other beads' git-safety and
   project-scope fixes. **Complete evidence:** exact argv recordings for three
   cores sharing t12; correct remote spawn/lead/answer/completion routing;
   unknown/wrong-project/foreign-screen tests prove zero wrong-core effects.
3. **Desktop consumers: `herdr-ymb.5`, after the .9 interface; deploy after .4.**
   Add asynchronous identity discovery and one normalization helper; update
   queue/focus/activity/card/Temps and payload consumers. Coordinate .8 freshness
   and the messaging lease work. **Complete evidence:** same-ID/name collision
   UI tests, exact selected recipient/send/ack identity, canonical-run Open Room
   behavior, stale discovery guards, and zero render-time side effects.
4. **Durable dispatch selectors: `herdr-ymb.10`, after .9/.4/.5 interfaces.**
   Canonicalize saved automation/webhook targets on the creating client and
   validate them on the hub. Preserve empty persistent selection policy; for
   temp/team execution, materialize the effective core before dispatch. Keep
   portable template defaults distinct from saved concrete destinations.
   Use .9's repair facility for old selectors and execution-history terminals.
   **Complete evidence:** two clients saving local targets retain distinct IDs;
   execution after alias rename targets the same core; unreachable/unresolved
   targets never execute on the hub; per-member precedence and scope pass.
5. **Integrated rollout and docs, owned by the lead.** Finish backend .9/.4
   integration before advertising the capability, deploy backend before mod,
   and coordinate a short write pause while upgrading all participating CLIs,
   repairing existing records, and enabling .10 targets. No compatibility mode
   may guess the origin of old relative writes. Back up the database before
   migration; rollback uses a coordinated restored stack/database, not an old
   binary writing a migrated database. **Complete evidence:** version matrix,
   repair report including unresolved rows, single-host smoke test, three-core
   integration trace, and docs matching exact wire/CLI behavior. Deployment is
   not authorized by this design bead; the lead handles the epic's approval.

The new beads are children of `herdr-ymb`; dependencies above are recorded in
their descriptions/comments for lead scheduling. Existing bead descriptions
were not edited. `herdr-ymb.4` and `.5` now have concrete acceptance comments.
Coordinate shared files with `herdr-r54.2` (scope), `herdr-84t.1` (queue lease),
`herdr-h34.1` (capabilities), `herdr-p0p.12` (session activity/cache attribution),
and the git-safety children. This plan does not implement those independent fixes.

## Test strategy

Use real hc output shapes, not invented `local_machine`/label fields on ls.
Status and machine-ls responses supply IDs separately. Inject the observer
context so tests never depend on the developer's hostname or live core IDs.
Every behavior regression must fail at the main baseline and pass on its
implementation branch. Pure Python/JS cases must agree on canonical keys.

| Evidence group | Opened test targets and required cases |
| --- | --- |
| Identity and scope | `tests/test_terminals.py`: A/H/B each has t12; duplicate names; omitted identity; malformed/unknown prefix; disconnected core; alias rename/rebind; same-core aliases; conflicting run machine; wrong-project friendly name. |
| Migration and boundaries | `tests/test_hub.py`: old schema through v6, reopen/idempotency, injected rollback, mixed canonical/relative rows, ambiguous message recipient/lead, queue destination rewrite counts, invalid API payload changes no state, foreign complete snapshot cannot touch other cores or read local screen. |
| Lifecycle and notices | `tests/test_spawn_rollback.py`; `tests/test_messaging_reliability.py`; `tests/test_teams_member_overrides.py`: canonical intent and runtime context; local/reused/third-core lead; ask/answer and completion fallback; no raw-token send after scoped failure. |
| Existing machine consumers | `tests/test_clean_and_teardown.py`; `tests/test_activity.py`; `tests/test_prompts.py`; `tests/test_summaries.py`; `tests/test_shepherd.py`: adapter routes to exact core, unresolved cleanup has no filesystem effect, local scanner ignores foreign PIDs, local and hub activity cannot overwrite each other's t12. |
| Durable targets | `tests/test_automations_v2.py`; `tests/test_webhooks.py`: target captured on save survives another executor, rename, missing route, and migration quarantine; persistent empty scope and project filtering remain explicit. |
| Desktop | `tests/test_mod_ui.mjs`; `tests/test_mod_temps_overview.mjs`; `tests/_herdr_loader.mjs`: three cores, same names/IDs, local and local/ raw forms, missing hub setting, unresolved rows, exact delivery and ack, focus route, activity isolation, discovery generation/timeout/checking guards. |

Required implementation checks: `uv run --python 3.13 pytest -q`,
`node --test tests/test_mod_*.mjs`, and `ruff check` on changed Python files
with no new findings against main. Keep source/docs ASCII and scrub private
infrastructure. Update both living docs for flags/routes/UI changes. Do not
edit the changelog; supply its one-line entry in the completion note.

For this planning bead, both baseline suites were run on the inspected base:
**386 Python tests passed in 43.63 seconds; 75 Node tests passed.** These are
baseline evidence, not validation of the proposed implementation. No Python
files changed, so changed-file Ruff is not applicable. Document-only checks
must verify references, ASCII/privacy, whitespace, and the final diff.

## Risks, alternatives, and decisions

- **Names versus IDs:** choose the inspected permanent hc core ID. A globally
  configured unique name is smaller initially but duplicates hc identity and
  requires synchronizing aliases across clients. Hostname inference is rejected
  because aliases are local and may collide or change.
- **Migration certainty:** quarantine costs temporary availability but preserves
  provenance. A blanket local-to-hub rewrite is unsafe. If the operator later
  confirms a historical single-host data set, record that evidence in an
  explicit mapping; do not infer it from today's topology.
- **Topology:** absolute identity does not create reverse connectivity. Keep
  the Desktop local drain with correct identity; messages may remain queued
  while no observer can reach the target. A per-machine spoke could remove
  that availability limitation, but is a separate architecture project.
- **Compatibility:** existing relative network writers will be rejected. Test
  old/new client and hub combinations and show upgrade errors before lifecycle
  side effects. Do not treat a capability flag as proof that every client is
  upgraded. `local` stays a user-facing policy shorthand, satisfying the
  architecture's portable default rule without persisting it as runtime identity.
- **Core reset and alias races:** wiped state is a new identity. Recheck current
  alias bindings before effects; alias-only hc transport still has a residual
  concurrent-rebind window unless hc supports an atomic expected-core guard.
  Do not claim that a cached map eliminates that transport limitation. Validate
  supported hc versions and require upgrades if identity fields are absent.
- **Scope and ownership:** identity is not authentication; the hub's existing
  bearer-token trust model remains. Terminal-session reuse, exactly-once
  delivery, lease recovery, scheduler liveness, and project authorization retain
  their own contracts and beads. Labels and snapshots require provenance and
  freshness; they do not override a conflicting canonical identity.
- **Review size:** the backend consumer sweep is broad because stored
  run.machine currently doubles as `hc --on`. Review effect boundaries explicitly
  and split further if necessary; do not silently leave cleanup or prompts
  accepting canonical IDs as aliases. New module paths must be verified before
  being added to an implementer's file map.

No unresolved operator product choice blocks this design: the inspected core
schema resolves the name-versus-ID question, and ambiguous data remains held
until proven. Actual migration mappings and deployment approval are operational
inputs for implementation/cutover, not claims made here. If implementation
reveals a choice that changes this contract, use `team ask` and stop as required
by the project protocol.

## Acceptance checklist

- [x] Task, architecture invariants, reports, and mapped repository files read.
- [x] Permanent ID and non-hub discovery grounded in live hc schema/CLI output.
- [x] Run/message/question storage, hub rejection, migration, origin-qualified
  spawn/team/completion, Desktop normalization, and single-host behavior specified.
- [x] Dependency order, module boundaries, test evidence, risks and alternatives
  specified without implementation code.
- [x] Existing implementation beads `.4` and `.5` refined via comments.
- [x] Additional foundation `.9` and durable-target `.10` beads created with
  project label and epic parent, without assigning or closing them.
- [x] Final design comment posted to `herdr-ymb.3` and lead notified of sequence
  through a queued team message.
- [x] All 73 existing target/test/document paths verified; ASCII/privacy and
  required sections checked. Final staged whitespace and diff check precede commit.

The bead's completion note records the document commit SHA, handoff/memory,
test results, changelog line, and new bead IDs after the commit is created.

Implementation acceptance remains open until the child beads supply their
listed evidence. Completion of this bead means the design is ready for review.
