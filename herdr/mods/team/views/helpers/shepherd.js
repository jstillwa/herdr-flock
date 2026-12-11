// Shepherd discovery and summon helpers for the Herdr Team mod.

import { terminals, notify, checking, shared, setShared } from "herdr";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import { bumpDataVersion } from "../../client_optimistic.js";
import { focusAgentInRoom } from "./focus.js";
import { normalizeStatus } from "./status.js";

export function isShepherdBusy(view) {
  return Boolean(
    shared(SHARED_KEYS.SHEPHERD_BUSY) ||
    view?.client?._shepherdBusy ||
    view?._shepherdBusy,
  );
}

export function setShepherdBusy(view, busy) {
  const val = Boolean(busy);
  if (view) view._shepherdBusy = val;
  if (view?.client) view.client._shepherdBusy = val;
  setShared(SHARED_KEYS.SHEPHERD_BUSY, val);
}

export function isShepherdTerminal(term) {
  return Boolean(term?.labels && term.labels["team.shepherd"] === "1");
}

export function findShepherdTerminal(terms) {
  const candidates = [];
  for (const term of terms || []) {
    if (!term || !isShepherdTerminal(term)) continue;
    const st = String(term.state || "").trim().toLowerCase();
    const status = normalizeStatus(term.status);
    if (st === "finished" || status === "exited") continue;
    candidates.push(term);
  }
  if (candidates.length === 0) return null;
  const rank = (term) => {
    const s = normalizeStatus(term.status);
    if (s === "idle" || s === "working" || s === "running") return 0;
    if (s === "done" || s === "") return 1;
    return 2;
  };
  candidates.sort((a, b) => {
    const ra = rank(a);
    const rb = rank(b);
    if (ra !== rb) return ra - rb;
    return String(a.address || "").localeCompare(String(b.address || ""));
  });
  return candidates[0];
}

export function summonShepherd(view, cx, opts = {}) {
  const {
    workflow = "",
    project = "",
    repo = "",
    machine = "",
    leadAddr = "",
    leadName = "",
    note = "",
    restart = false,
    task = "",
    onComplete = null,
  } = opts || {};

  if (checking() || isShepherdBusy(view)) {
    if (typeof onComplete === "function") onComplete(null);
    return;
  }

  if (!workflow && !restart && !task) {
    const live = findShepherdTerminal(terminals());
    if (live?.address) {
      focusAgentInRoom(live.address, cx);
      if (typeof onComplete === "function") {
        onComplete({ ok: true, data: { action: "reused", terminal_addr: live.address } });
      }
      return;
    }
  }

  if (!cx || typeof cx.spawn !== "function" || !view?.client) {
    if (typeof onComplete === "function") onComplete(null);
    return;
  }

  const cleanProj = project && project !== SENTINELS.FILTER_ALL ? String(project).trim() : "";
  const args = workflow
    ? [
        "shepherd",
        "prompt",
        workflow,
        ...(cleanProj ? ["--project", cleanProj] : []),
        ...(repo ? ["--repo", String(repo)] : []),
        ...(machine ? ["--machine", String(machine)] : []),
        ...(leadAddr ? ["--lead", String(leadAddr)] : []),
        ...(leadName ? ["--lead-name", String(leadName)] : []),
        ...(note ? ["--note", String(note)] : []),
        ...(restart ? ["--restart"] : []),
        "--json",
      ]
    : [
        "shepherd",
        "ensure",
        ...(task ? ["--task", String(task)] : []),
        ...(restart ? ["--restart"] : []),
        "--json",
      ];

  setShepherdBusy(view, true);
  cx.notify();

  cx.spawn(async (asyncCx) => {
    let res = null;
    try {
      res = await view.client.runTeamCli(args);
      if (!res?.ok) {
        notify({
          level: "error",
          title: "Shepherd",
          body: res?.error || "Failed to summon Shepherd",
        });
      } else {
        if (typeof view.bumpRefresh === "function") {
          view.bumpRefresh();
        }
        if (res.data?.terminal_addr) {
          focusAgentInRoom(res.data.terminal_addr, asyncCx);
        }
      }
    } catch (e) {
      const errMsg = String(e?.message || e || "Failed to summon Shepherd");
      res = { ok: false, error: errMsg };
      notify({
        level: "error",
        title: "Shepherd",
        body: errMsg,
      });
    } finally {
      setShepherdBusy(view, false);
      bumpDataVersion();
      let didClose = false;
      if (typeof onComplete === "function") {
        didClose = Boolean(onComplete(res));
      }
      if (!didClose) asyncCx.notify();
    }
  });
}
