import "./_herdr_loader.mjs";
import test from "node:test";
import assert from "node:assert/strict";

const beadsHelpers = await import("../herdr/mods/team/views/helpers/beads.js");
const {
  BOARD_COLUMNS,
  classifyBead,
  partitionBeads,
  isBeadIncompleteOpen,
} = beadsHelpers;

const STATUSES = ["closed", "blocked", "in_progress", "open"];
const LABEL_POOL = [
  "stage:needs-human",
  "stage:failed",
  "stage:review",
  "needs-human",
  "failed",
  "review",
  "agent:coder",
];
const READY_OPTIONS = [false, true];
const RUN_STATUSES = [null, "starting", "running", "launch_stalled", "exited_unreported", "completed"];

function expectedColumn(status, labels, inReady, runStatus) {
  if (status === "closed") return "Done";
  if (
    status === "blocked" ||
    labels.has("stage:needs-human") ||
    labels.has("stage:failed") ||
    labels.has("needs-human") ||
    labels.has("failed") ||
    runStatus === "launch_stalled" ||
    runStatus === "exited_unreported"
  ) {
    return "Needs You";
  }
  if (runStatus === "starting" || runStatus === "running") {
    return "In Progress";
  }
  if (labels.has("stage:review") || labels.has("review")) {
    return "Awaiting merge";
  }
  if (status === "in_progress") {
    return "In Progress";
  }
  if (inReady) {
    return "Ready";
  }
  return "Backlog / Blocked by deps";
}

function labelSubsets(pool) {
  const out = [];
  const total = 1 << pool.length;
  for (let mask = 0; mask < total; mask += 1) {
    const sub = [];
    for (let i = 0; i < pool.length; i += 1) {
      if (mask & (1 << i)) sub.push(pool[i]);
    }
    out.push(sub);
  }
  return out;
}

test("classifyBead exhaustive matrix across statuses, stage/legacy labels, ready, and run statuses", () => {
  const subsets = labelSubsets(LABEL_POOL);
  const cases = [];
  for (const status of STATUSES) {
    for (const labels of subsets) {
      for (const inReady of READY_OPTIONS) {
        for (const runStatus of RUN_STATUSES) {
          cases.push([status, labels, inReady, runStatus]);
        }
      }
    }
  }
  assert.equal(cases.length, 4 * 128 * 2 * 6);

  for (let idx = 0; idx < cases.length; idx += 1) {
    const [status, labels, inReady, runStatus] = cases[idx];
    const beadId = `bd-${String(idx).padStart(4, "0")}`;
    const bead = { id: beadId, status, labels };
    const readyIds = inReady ? new Set([beadId]) : new Set();
    const activeRun = runStatus !== null ? { id: `run-${idx}`, status: runStatus } : null;

    const actual = classifyBead(bead, readyIds, activeRun);
    const expected = expectedColumn(status, new Set(labels), inReady, runStatus);
    assert.ok(BOARD_COLUMNS.includes(actual), `unexpected column ${actual}`);
    assert.equal(
      actual,
      expected,
      `Mismatch for status=${status}, labels=${JSON.stringify(labels)}, inReady=${inReady}, runStatus=${runStatus}`,
    );
  }
});

test("partitionBeads places every bead in exactly one column", () => {
  const subsets = labelSubsets(["stage:needs-human", "stage:failed", "stage:review", "agent:coder"]);
  const beads = [];
  const readyIds = new Set();
  const activeRuns = {};
  let idx = 0;
  for (const status of STATUSES) {
    for (const labels of subsets) {
      for (const inReady of READY_OPTIONS) {
        for (const runStatus of RUN_STATUSES) {
          const beadId = `bd-${String(idx).padStart(4, "0")}`;
          beads.push({ id: beadId, title: `Task ${idx}`, status, labels });
          if (inReady) readyIds.add(beadId);
          if (runStatus !== null) {
            activeRuns[beadId] = { id: `run-${idx}`, bead_id: beadId, status: runStatus };
          }
          idx += 1;
        }
      }
    }
  }

  const partition = partitionBeads(beads, readyIds, activeRuns);
  assert.deepEqual(Object.keys(partition), BOARD_COLUMNS);

  const seenIds = [];
  for (const [col, items] of Object.entries(partition)) {
    for (const item of items) {
      seenIds.push(item.id);
      assert.equal(classifyBead(item, readyIds, activeRuns[item.id] || null), col);
    }
  }

  assert.equal(seenIds.length, beads.length);
  assert.equal(new Set(seenIds).size, beads.length);
});

test("closed beats stale workflow labels and all active/failed runs", () => {
  const bead = {
    id: "bd-closed-stale",
    status: "closed",
    labels: ["stage:failed", "stage:needs-human", "stage:review", "failed", "needs-human", "review", "agent:coder"],
  };
  for (const runStatus of ["launch_stalled", "exited_unreported", "running", "starting"]) {
    const col = classifyBead(
      bead,
      new Set(["bd-closed-stale"]),
      { id: "r1", status: runStatus },
    );
    assert.equal(col, "Done");
  }
});

test("priority precedence boundaries (including live run beating stage:review and stage:review beating in_progress)", () => {
  // Needs You beats live running, stage:review, in_progress, Ready
  assert.equal(
    classifyBead(
      { id: "b1", status: "in_progress", labels: ["stage:review", "stage:needs-human"] },
      new Set(["b1"]),
      { status: "running" },
    ),
    "Needs You",
  );
  assert.equal(
    classifyBead(
      { id: "b1-legacy", status: "in_progress", labels: ["review", "needs-human"] },
      new Set(["b1-legacy"]),
      { status: "running" },
    ),
    "Needs You",
  );
  assert.equal(
    classifyBead(
      { id: "b2", status: "open", labels: ["stage:review"] },
      new Set(["b2"]),
      { status: "launch_stalled" },
    ),
    "Needs You",
  );
  assert.equal(
    classifyBead(
      { id: "b3", status: "in_progress", labels: ["stage:review"] },
      new Set(["b3"]),
      { status: "exited_unreported" },
    ),
    "Needs You",
  );
  assert.equal(
    classifyBead(
      { id: "b3f", status: "open", labels: ["stage:failed"] },
      new Set(["b3f"]),
      { status: "running" },
    ),
    "Needs You",
  );

  // Live starting/running run beats stage:review and legacy review -> In Progress
  assert.equal(
    classifyBead(
      { id: "b4-run", status: "in_progress", labels: ["stage:review", "agent:coder"] },
      new Set(["b4-run"]),
      { status: "running" },
    ),
    "In Progress",
  );
  assert.equal(
    classifyBead(
      { id: "b4-start", status: "open", labels: ["review"] },
      new Set(["b4-start"]),
      { status: "starting" },
    ),
    "In Progress",
  );

  // stage:review and legacy review beat status in_progress and Ready when no live starting/running run
  assert.equal(
    classifyBead(
      { id: "b4", status: "in_progress", labels: ["stage:review", "agent:coder"] },
      new Set(["b4"]),
      { status: "completed" },
    ),
    "Awaiting merge",
  );
  assert.equal(
    classifyBead(
      { id: "b4-legacy", status: "in_progress", labels: ["review"] },
      new Set(["b4-legacy"]),
      null,
    ),
    "Awaiting merge",
  );

  // status in_progress beats Ready
  assert.equal(
    classifyBead(
      { id: "b5", status: "in_progress", labels: ["agent:coder"] },
      new Set(["b5"]),
      { status: "completed" },
    ),
    "In Progress",
  );

  // Ready vs Backlog / Blocked by deps (Set and Array readyIds)
  assert.equal(classifyBead({ id: "b6", status: "open", labels: null }, new Set(["b6"])), "Ready");
  assert.equal(classifyBead({ id: "b6", status: "open", labels: null }, ["b6"]), "Ready");
  assert.equal(classifyBead({ id: "b7", status: "open" }, new Set(["b6"])), "Backlog / Blocked by deps");
});

test("partitionBeads handles empty inputs and isBeadIncompleteOpen respects stage:review and legacy review", () => {
  const partition = partitionBeads([], new Set(), null);
  assert.deepEqual(Object.keys(partition), BOARD_COLUMNS);
  for (const items of Object.values(partition)) {
    assert.deepEqual(items, []);
  }

  assert.equal(isBeadIncompleteOpen({ id: "b1", status: "in_progress", labels: [] }), true);
  assert.equal(isBeadIncompleteOpen({ id: "b2", status: "in_progress", labels: ["stage:review"] }), false);
  assert.equal(isBeadIncompleteOpen({ id: "b3", status: "in_progress", labels: ["review"] }), false);
  assert.equal(isBeadIncompleteOpen({ id: "b4", status: "closed", labels: [] }), false);
});
