// Clone agent and clone-team actions for agent context menus.

import { checking, closeOverlay, notify, run, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { runBusyKey } from "../ui.js";
import { indexBy } from "../helpers.js";
import { resolveDefaultRepoForMachine } from "./shell.js";
import { submitAddTeamAgent } from "./add_team_agent.js";

const SAFE_SLUG_RE = /^[a-z0-9-]{1,32}$/;

function sanitizeSlugStem(raw, fallback = "team") {
  const cleaned = String(raw || "")
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/-copy(?:-\d+)?$/, "")
    .replace(/^-+|-+$/g, "");
  return cleaned || fallback;
}

export function resolveUniqueTeamCloneSlug(baseRaw, existingTeams = []) {
  const existingSlugs = new Set(
    (Array.isArray(existingTeams) ? existingTeams : [])
      .map((tm) => String(tm?.slug || "").trim())
      .filter(Boolean),
  );
  const cleanBase = sanitizeSlugStem(baseRaw, "team");
  const buildCandidate = (suffix) => {
    const maxLen = Math.max(1, 32 - suffix.length);
    const stem = cleanBase.slice(0, maxLen).replace(/-+$/, "") || "team".slice(0, maxLen);
    return `${stem}${suffix}`;
  };
  const firstSlug = buildCandidate("-copy");
  if (!existingSlugs.has(firstSlug)) {
    return { slug: firstSlug, firstSlug, hadCollision: false, collisionIndex: 1 };
  }
  for (let n = 2; n < 1000; n += 1) {
    const cand = buildCandidate(`-copy-${n}`);
    if (!existingSlugs.has(cand)) {
      return { slug: cand, firstSlug, hadCollision: true, collisionIndex: n };
    }
  }
  const fallback = buildCandidate(`-copy-${Date.now().toString(36).slice(-4)}`);
  return { slug: fallback, firstSlug, hadCollision: true, collisionIndex: 2 };
}

export function canCloneAgent(target, ctx = null) {
  const slug = String(target?.agentSlug || "").trim();
  if (!slug || !SAFE_SLUG_RE.test(slug)) return false;
  const profiles = ctx?.state?.agentProfiles;
  if (Array.isArray(profiles) && profiles.length > 0) {
    return profiles.some((p) => p?.slug === slug);
  }
  if (target?.isTemp) return false;
  if (target?.hasExplicitAgent === false) return false;
  return true;
}

export function canCloneTeam(target, ctx = null) {
  const kids = Array.isArray(ctx?.teamChildren) ? ctx.teamChildren : [];
  if (!target?.isLead || target?.isOrphanedLead || kids.length === 0) return false;
  return canCloneAgent(target, ctx);
}

export function buildCloneTeamPayload(target, teamChildren = [], state = {}) {
  const profiles = Array.isArray(state?.agentProfiles) ? state.agentProfiles : [];
  const profilesBySlug = indexBy(profiles, (p) => p?.slug);
  const hasKnownProfiles = profiles.length > 0;
  const isProfileBacked = (slug, item) => {
    const clean = String(slug || "").trim();
    if (!SAFE_SLUG_RE.test(clean)) return false;
    if (item?.isTemp || item?.hasExplicitAgent === false) return false;
    if (hasKnownProfiles) return Boolean(profilesBySlug[clean]);
    return true;
  };

  const leadSlug = String(target?.agentSlug || "").trim();
  if (!isProfileBacked(leadSlug, target)) {
    return { ok: false, error: "Lead agent has no saved profile to clone into a team preset." };
  }

  const leadProfile = profilesBySlug[leadSlug] || null;
  const leadMachine = String(target?.machine || leadProfile?.default_machine || "").trim() || null;
  const leadRole = String(target?.role || leadProfile?.role || "Lead").trim() || "Lead";

  const members = [
    {
      agent: leadSlug,
      role: leadRole,
      count: 1,
      auto_spawn: true,
      machine: leadMachine,
      prompt: "",
    },
  ];

  for (const child of Array.isArray(teamChildren) ? teamChildren : []) {
    const childSlug = String(child?.agentSlug || "").trim();
    if (!isProfileBacked(childSlug, child)) continue;
    const childProfile = profilesBySlug[childSlug] || null;
    const childRole = String(child?.role || childProfile?.role || "Member").trim() || "Member";
    const childMachine = String(child?.machine || target?.machine || childProfile?.default_machine || "").trim() || null;
    members.push({
      agent: childSlug,
      role: childRole,
      count: 1,
      auto_spawn: true,
      machine: childMachine,
      prompt: "",
    });
  }

  const { slug, firstSlug, hadCollision, collisionIndex } = resolveUniqueTeamCloneSlug(
    leadSlug,
    state?.teams || [],
  );
  const baseDisplayName = String(target?.displayName || leadProfile?.display_name || leadSlug).trim();
  const cleanDisplayName = baseDisplayName.replace(/\s+Copy(?:\s+\d+)?$/i, "").trim() || leadSlug;
  const name = hadCollision ? `${cleanDisplayName} Copy ${collisionIndex}` : `${cleanDisplayName} Copy`;

  return {
    ok: true,
    firstSlug,
    hadCollision,
    payload: {
      slug,
      name,
      description: "",
      when_to_use: "",
      project: String(target?.project || "").trim(),
      repo: String(target?.repo || "").trim(),
      default_machine: leadMachine,
      launch_mode: "team",
      lead: leadSlug,
      members,
      tags: [],
    },
  };
}

export function runCloneAgent(view, cx, target, ctx = {}) {
  if (checking() || !view?.client) return;
  const agentSlug = String(target?.agentSlug || "").trim();
  if (!agentSlug) return;
  const state = ctx?.state || view.client.snapshot?.() || view.client.state || {};
  const profiles = Array.isArray(state.agentProfiles) ? state.agentProfiles : [];
  const selectedProfile = profiles.find((p) => p?.slug === agentSlug) || null;
  const machine = String(
    target?.machine || selectedProfile?.default_machine || state.config?.default_machine || "local",
  ).trim() || "local";
  const repo = String(target?.repo || resolveDefaultRepoForMachine(state, machine) || "").trim();
  const project = String(target?.project || "").trim();
  const rawParent = String(
    target?.parentAddr ||
    target?.parentTerminal ||
    (!target?.isLead ? (target?.run?.lead_addr || "") : ""),
  ).trim();
  const leadAddr = rawParent && rawParent !== "human" && rawParent !== target?.address ? rawParent : "";
  const leadRun = leadAddr
    ? (state.runs || []).find((r) => r?.terminal === leadAddr || r?.terminal === target?.parentCanonical)
    : null;

  if (ctx?.ovId) closeOverlay(ctx.ovId);
  const spawnOv = {
    kind: "clone-agent",
    busy: false,
    error: "",
    saveToPreset: false,
    bypassPermissions: Boolean(target?.bypassPermissions),
  };
  submitAddTeamAgent(view, cx, spawnOv, {
    ovId: null,
    selectedAgent: agentSlug,
    selectedProfile,
    machine,
    leadRepo: repo,
    leadAddr,
    leadName: leadRun?.agent || leadAddr,
    leadAgent: leadRun?.agent || "",
    leadRunId: leadRun?.id || "",
    project,
    asLead: Boolean(target?.isLead && !leadAddr),
    actionVerb: "Cloned",
    fallbackError: `Failed to clone ${agentSlug}`,
    spawnStepLabel: `Cloning ${agentSlug}...`,
    detachOnBgHost: true,
    notifyOnError: (errMsg) => ({
      title: `Failed to clone ${agentSlug}`,
      body: errMsg,
      level: "error",
    }),
  });
}

export function runCloneTeam(view, cx, target, ctx = {}) {
  if (checking() || !view?.client) return;
  const state = ctx?.state || view.client.snapshot?.() || view.client.state || {};
  const teamChildren = Array.isArray(ctx?.teamChildren) ? ctx.teamChildren : [];
  const built = buildCloneTeamPayload(target, teamChildren, state);
  if (!built.ok) {
    if (ctx?.ov) ctx.ov.error = built.error;
    notify({ title: "Failed to clone team", body: built.error, level: "error" });
    cx?.notify?.();
    return;
  }

  const { payload, firstSlug, hadCollision } = built;
  if (ctx?.ovId) closeOverlay(ctx.ovId);

  runBusyKey(
    cx,
    view.client,
    `clone-team:${payload.slug}`,
    {
      detachOnBgHost: true,
      client: view.client,
      errorKey: "",
      statusKey: "",
      notifyOnError: (errMsg) => ({
        title: "Failed to clone team",
        body: errMsg,
        level: "error",
      }),
    },
    async (_asyncCx, sleepOpts) => {
      const saved = await view.client.saveTeamPreset(payload, sleepOpts);
      const savedSlug = String(saved?.slug || payload.slug).trim();
      const nextNonce = (Number(shared(SHARED_KEYS.STUDIO_SELECT_TEAM_NONCE)) || 0) + 1;
      setShared(SHARED_KEYS.STUDIO_SELECT_TEAM, savedSlug);
      setShared(SHARED_KEYS.STUDIO_SELECT_TEAM_NONCE, nextNonce);
      setShared(SHARED_KEYS.STUDIO_TAB, "teams");
      setShared(SHARED_KEYS.VIEW, "agents");
      run("layout.select", { stack: "team-stage", child: "panel-stage" });

      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else if (typeof view.bumpRefresh === "function") {
        view.bumpRefresh({ hubOnly: true });
      }

      const mirrorNote = saved?._mirrorWarning
        ? ` (local mirror warning: ${saved._mirrorWarning})`
        : "";
      const body = hadCollision
        ? `Saved '${savedSlug}' ('${firstSlug}' already existed)${mirrorNote}`
        : `Saved '${savedSlug}' with ${payload.members.length} member(s)${mirrorNote}`;
      notify({
        title: "Cloned team preset",
        body,
        level: saved?._mirrorWarning ? "warning" : "success",
      });
    },
  );
}
