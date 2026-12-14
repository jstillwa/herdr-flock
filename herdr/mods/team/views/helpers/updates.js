// Pure update-status evaluation and Upgrade dialog opener for Herdr Team mod.

import { checking, openOverlay, shared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";

const SEMVER_RE = /^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/i;

export const UPGRADE_OVERLAY_SPEC = Object.freeze({ width: 660, height: 580 });

export function parseSemver(raw) {
  const clean = String(raw || "").trim();
  const match = SEMVER_RE.exec(clean);
  if (!match) return null;
  return [
    Number.parseInt(match[1], 10),
    Number.parseInt(match[2], 10),
    Number.parseInt(match[3], 10),
  ];
}

export function compareVersions(current, latest) {
  const a = parseSemver(current);
  const b = parseSemver(latest);
  if (a && b) {
    for (let i = 0; i < 3; i += 1) {
      if (a[i] < b[i]) return -1;
      if (a[i] > b[i]) return 1;
    }
    return 0;
  }
  if (!a && b) return -1;
  if (a && !b) return 1;
  const normA = String(current || "").trim().replace(/^v+/i, "");
  const normB = String(latest || "").trim().replace(/^v+/i, "");
  if (normA < normB) return -1;
  if (normA > normB) return 1;
  return 0;
}

export function resolveEffectiveChannel(state, config = null) {
  const sharedCh = String(shared(SHARED_KEYS.UPGRADE_CHANNEL) || "").trim();
  if (sharedCh === "releases" || sharedCh === "main") return sharedCh;
  const cfgCh = String(config?.upgrade?.channel || state?.config?.upgrade?.channel || "").trim();
  if (cfgCh === "releases" || cfgCh === "main") return cfgCh;
  return "releases";
}

function shaDiffers(installed, remote) {
  const a = String(installed || "").trim().toLowerCase();
  const b = String(remote || "").trim().toLowerCase();
  if (!b) return false;
  if (!a) return true;
  if (a === b) return false;
  if (a.length >= 7 && b.startsWith(a)) return false;
  if (b.length >= 7 && a.startsWith(b)) return false;
  return true;
}

function oldestInstalledVersion(versions) {
  let oldest = "";
  for (const raw of versions) {
    const clean = String(raw || "").trim();
    if (!clean || !parseSemver(clean)) continue;
    if (!oldest || compareVersions(clean, oldest) < 0) oldest = clean;
  }
  return oldest;
}

function computeReleasesBanner(updates, installed, hubOnline, effectiveSkipped, includeChangelog) {
  const releases = Array.isArray(updates.releases) ? updates.releases : [];
  const latestRel = releases[0] || null;
  const latestVer = String(latestRel?.version || latestRel?.tag_name || "").trim();
  const targetId = String(
    latestRel?.tag_name || (latestVer ? `v${latestVer.replace(/^v/i, "")}` : ""),
  ).trim();
  const modBehind = Boolean(latestVer && installed.modVer && compareVersions(installed.modVer, latestVer) < 0);
  const cliBehind = Boolean(latestVer && installed.cliVer && compareVersions(installed.cliVer, latestVer) < 0);
  const clientBehind = modBehind || cliBehind;
  const hubBehind = Boolean(hubOnline && latestVer && installed.hubVer && compareVersions(installed.hubVer, latestVer) < 0);
  const skewOnly = !clientBehind && hubBehind;
  const available = clientBehind || hubBehind;
  let changelogItems = [];
  if (includeChangelog) {
    const oldest = oldestInstalledVersion([installed.modVer, installed.cliVer, hubOnline ? installed.hubVer : ""]);
    const filtered = oldest
      ? releases.filter((r) => compareVersions(oldest, r?.version || r?.tag_name || "") < 0)
      : releases;
    changelogItems = filtered.length > 0 ? filtered : releases;
  }
  const skipped = Boolean(available && effectiveSkipped && targetId && effectiveSkipped === targetId);
  return {
    available,
    channel: "releases",
    label: skewOnly ? `Hub ${targetId || installed.modVer} update` : (targetId || "Update"),
    badgeText: skewOnly ? "Upgrade Hub" : (targetId ? `Upgrade ${targetId}` : "Upgrade"),
    targetId,
    clientBehind,
    modBehind,
    cliBehind,
    hubBehind,
    skewOnly,
    changelogItems,
    unreleasedChangelog: "",
    skipped,
  };
}

function computeMainBanner(updates, installed, hubOnline, effectiveSkipped, includeChangelog) {
  const main = updates.main && typeof updates.main === "object" ? updates.main : null;
  const mainSha = String(main?.sha || "").trim();
  const shortSha = String(main?.short_sha || mainSha.slice(0, 7)).trim();
  const modBehind = Boolean(mainSha && (installed.modSha ? shaDiffers(installed.modSha, mainSha) : Boolean(installed.modVer)));
  const cliBehind = Boolean(mainSha && (installed.cliSha ? shaDiffers(installed.cliSha, mainSha) : false));
  const clientBehind = modBehind || cliBehind;
  const hubBehind = Boolean(hubOnline && mainSha && (installed.hubSha ? shaDiffers(installed.hubSha, mainSha) : Boolean(installed.hubVer)));
  const skewOnly = !clientBehind && hubBehind;
  const available = clientBehind || hubBehind;
  const skipped = Boolean(
    available &&
    effectiveSkipped &&
    ((shortSha && effectiveSkipped === shortSha) || (mainSha && !shaDiffers(effectiveSkipped, mainSha))),
  );
  return {
    available,
    channel: "main",
    label: skewOnly ? `Hub ${shortSha} update` : (shortSha ? `main ${shortSha}` : "main update"),
    badgeText: skewOnly ? "Upgrade Hub" : (shortSha ? `Upgrade ${shortSha}` : "Upgrade"),
    targetId: shortSha,
    clientBehind,
    modBehind,
    cliBehind,
    hubBehind,
    skewOnly,
    changelogItems: includeChangelog && Array.isArray(main?.commits) ? main.commits : [],
    unreleasedChangelog: includeChangelog ? String(updates.unreleased_changelog || "") : "",
    skipped,
  };
}

export function computeUpdateBannerState(state, config = null, skippedId = undefined, { includeChangelog = true } = {}) {
  const channel = resolveEffectiveChannel(state, config);
  const updates = state?.updates;
  if (!updates || typeof updates !== "object") {
    return {
      available: false,
      channel,
      label: "",
      badgeText: "",
      targetId: "",
      clientBehind: false,
      modBehind: false,
      cliBehind: false,
      hubBehind: false,
      skewOnly: false,
      changelogItems: [],
      unreleasedChangelog: "",
      skipped: false,
    };
  }
  const effectiveSkipped = String(
    (skippedId !== undefined ? skippedId : shared(SHARED_KEYS.SKIPPED_UPDATE_ID)) || "",
  ).trim();
  const installed = {
    modVer: String(state?.localModMeta?.version || "").trim(),
    cliVer: String(
      state?.localModMeta?.cli_version || state?.upgradeProbe?.client?.cli_version || "",
    ).trim(),
    modSha: String(state?.localModMeta?.git_sha || state?.localModMeta?.short_sha || "").trim(),
    cliSha: String(state?.upgradeProbe?.client?.git_sha || state?.upgradeProbe?.client?.short_sha || "").trim(),
    hubVer: String(state?.hubVersion || "").trim(),
    hubSha: String(state?.hubGitSha || "").trim(),
  };
  const hubOnline = state?.hubOnline !== false;
  return channel === "main"
    ? computeMainBanner(updates, installed, hubOnline, effectiveSkipped, includeChangelog)
    : computeReleasesBanner(updates, installed, hubOnline, effectiveSkipped, includeChangelog);
}

export function openUpgradeOverlay() {
  if (checking()) return;
  openOverlay({
    mod: "team",
    kind: "dialog",
    width: UPGRADE_OVERLAY_SPEC.width,
    height: UPGRADE_OVERLAY_SPEC.height,
    props: { role: "overlay", overlayKind: "upgrade" },
  });
}
