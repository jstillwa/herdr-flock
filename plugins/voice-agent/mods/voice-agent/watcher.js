// Universal agent turn-done / blocked watcher across Herdr agents() and terminals().
//
// Herdr's agents() API marks a focused agent "idle" (not "done") the moment its turn finishes
// ("done" only persists for agents you aren't looking at), and 1-second polling can miss fast
// turns between ticks. Combining terminals().turn ("goes up each time the status leaves working")
// with status transitions catches focused, unfocused, fast, and Room/Peek agent turns reliably.

const DONE_STATES = new Set(["done", "idle", "blocked", "error"]);
const BLOCKED_STATES = new Set(["blocked", "error"]);

export function normalizeStatus(raw) {
  if (typeof raw === "string") return raw.trim().toLowerCase();
  if (raw && typeof raw === "object" && typeof raw.state === "string") {
    return raw.state.trim().toLowerCase();
  }
  return "";
}

export function isLiveAgentTerminal(term) {
  if (!term?.address) return false;
  if (term.state && term.state !== "live") return false;
  return Boolean(normalizeStatus(term.status) || term.reported || term.program?.agent);
}

export function effectiveStatus(agent, term) {
  const aSt = normalizeStatus(agent?.status);
  const tSt = normalizeStatus(term?.status);
  if (aSt === "working" || tSt === "working") return "working";
  if (aSt === "blocked" || tSt === "blocked") return "blocked";
  if (aSt === "error" || tSt === "error") return "error";
  return aSt || tSt;
}

export function resolveFocusedAgent(agentList, termList, focus) {
  const agentsArr = Array.isArray(agentList) ? agentList : [];
  const termsArr = Array.isArray(termList) ? termList : [];
  const candidates = [focus?.shown, focus?.agent, focus?.terminal].filter(Boolean);
  for (const addr of candidates) {
    if (agentsArr.some((a) => a?.address === addr)) return addr;
  }
  for (const addr of candidates) {
    const term = termsArr.find((t) => t?.address === addr);
    if (isLiveAgentTerminal(term)) return addr;
  }
  return null;
}

export function collectWatchedAgents(agentList, termList, focus, onMap) {
  const agentsArr = Array.isArray(agentList) ? agentList : [];
  const termsArr = Array.isArray(termList) ? termList : [];
  const termsByAddr = new Map();
  for (const t of termsArr) {
    if (t?.address) termsByAddr.set(t.address, t);
  }

  const watched = new Map();
  const addEntry = (addr, agent, term) => {
    if (!addr || watched.has(addr)) return;
    const turn = typeof term?.turn === "number"
      ? term.turn
      : (typeof agent?.turn === "number" ? agent.turn : null);
    watched.set(addr, {
      address: addr,
      status: effectiveStatus(agent, term),
      turn,
    });
  };

  for (const a of agentsArr) {
    if (a?.address) addEntry(a.address, a, termsByAddr.get(a.address));
  }

  const focusedAddr = resolveFocusedAgent(agentsArr, termsArr, focus);
  if (focusedAddr && !watched.has(focusedAddr)) {
    const term = termsByAddr.get(focusedAddr);
    if (isLiveAgentTerminal(term)) addEntry(focusedAddr, null, term);
  }

  if (onMap && typeof onMap === "object") {
    for (const [addr, enabled] of Object.entries(onMap)) {
      if (!enabled || watched.has(addr)) continue;
      const term = termsByAddr.get(addr);
      if (isLiveAgentTerminal(term)) addEntry(addr, null, term);
    }
  }

  return watched;
}

export function createTurnWatcher() {
  let seeded = false;
  const observed = {};

  return {
    seed(agentList, termList, focus, onMap) {
      if (seeded) return;
      const watched = collectWatchedAgents(agentList, termList, focus, onMap);
      for (const [addr, entry] of watched.entries()) {
        observed[addr] = { status: entry.status, turn: entry.turn };
      }
      seeded = true;
    },

    poll(agentList, termList, focus, onMap) {
      if (!seeded) {
        this.seed(agentList, termList, focus, onMap);
        return { triggered: [], removed: [] };
      }
      const watched = collectWatchedAgents(agentList, termList, focus, onMap);
      const triggered = [];
      for (const [addr, entry] of watched.entries()) {
        const prev = observed[addr];
        observed[addr] = { status: entry.status, turn: entry.turn };
        if (!prev) continue;
        const isDone = DONE_STATES.has(entry.status);
        const turnAdvanced = entry.turn !== null && prev.turn !== null && entry.turn > prev.turn && isDone;
        const leftWorking = prev.status === "working" && isDone;
        const enteredBlocked = !BLOCKED_STATES.has(prev.status) && BLOCKED_STATES.has(entry.status);
        if (turnAdvanced || leftWorking || enteredBlocked) {
          triggered.push({ address: addr, status: entry.status, turn: entry.turn });
        }
      }
      const removed = [];
      for (const addr of Object.keys(observed)) {
        if (!watched.has(addr)) {
          delete observed[addr];
          removed.push(addr);
        }
      }
      return { triggered, removed };
    },

    statusOf(addr, agentList, termList) {
      const agent = (Array.isArray(agentList) ? agentList : []).find((a) => a?.address === addr);
      const term = (Array.isArray(termList) ? termList : []).find((t) => t?.address === addr);
      return effectiveStatus(agent, term);
    },
  };
}
