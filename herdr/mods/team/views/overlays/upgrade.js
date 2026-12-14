// Upgrade dialog overlay: version matrix, target checkboxes, changelog, and live progress.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, closeOverlay, props, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { makeSleepOpts } from "../../client_transport.js";
import { btn, bumpDataVersion, fieldLabel, renderCopyBtn, renderCopyableErrorBanner } from "../ui.js";
import { iconPath } from "../helpers/status.js";
import { computeUpdateBannerState, resolveEffectiveChannel } from "../helpers/updates.js";
import { overlayShell } from "./shell.js";

const POLL_INTERVAL_MS = 1500;
const MAX_POLL_ATTEMPTS = 120;
const MAX_TRANSIENT_POLL_ERRORS = 5;
const MAX_IDLE_POLLS = 3;
const MAX_CHANGELOG_LINES = 40;

export function initUpgradeOverlayState() {
  return {
    kind: "upgrade",
    closed: false,
    loading: false,
    probeSeq: 0,
    probe: null,
    targetClient: false,
    targetServer: false,
    running: false,
    completed: false,
    steps: [],
    statusText: "",
    statusFile: "",
    error: "",
    copiedKey: "",
    copiedSeq: 0,
  };
}

function isOverlayCancelled(view, ov) {
  return Boolean(!ov || ov.closed || view?.overlayState !== ov);
}

function applyProbeTargetDefaults(ov, data) {
  const clientDirty = Boolean(data?.client?.dirty);
  const hubSupported = data?.hub_support ? data.hub_support.supported !== false : true;
  const clientBehind = Boolean(data?.client_behind ?? data?.client?.behind);
  const hubBehind = Boolean(data?.hub_behind ?? data?.server?.behind);
  ov.targetClient = !clientDirty && clientBehind;
  ov.targetServer = hubSupported && hubBehind;
}

function formatUpgradeFailure(res) {
  const data = res?.data && typeof res.data === "object" ? res.data : {};
  let msg = String(res?.error || "").trim();
  if (!msg) {
    const base = String(data.error || "").trim();
    const detail = typeof data.detail === "string" ? data.detail.trim() : "";
    msg = base && detail && detail !== base ? `${base}: ${detail}` : (base || detail || "Upgrade failed");
  }
  const rolledBack = Boolean(data.rolled_back || data.server?.rolled_back);
  if (rolledBack && !msg.toLowerCase().includes("rolled back")) {
    msg += " (Hub rolled back)";
  }
  return msg;
}

function runUpgradeProbe(view, cx, force = false) {
  if (checking()) return;
  const ov = view?.overlayState;
  if (!ov || ov.kind !== "upgrade" || ov.closed) return;
  const seq = (ov.probeSeq = (ov.probeSeq || 0) + 1);
  ov.loading = true;
  ov.error = "";
  cx?.notify?.();

  cx.spawn(async (asyncCx) => {
    try {
      const snap = view.client?.snapshot ? view.client.snapshot() : {};
      const channel = resolveEffectiveChannel(snap, snap?.config || view.client?.config);
      const res = await view.client.probeUpgradeDetails({ force: Boolean(force), channel, ...makeSleepOpts(asyncCx) });
      if (ov.probeSeq !== seq || isOverlayCancelled(view, ov)) return;
      if (res?.ok && res.data && typeof res.data === "object") {
        ov.probe = res.data;
        applyProbeTargetDefaults(ov, res.data);
      } else {
        ov.error = String(res?.error || "Failed to check local and Hub versions");
      }
    } catch (e) {
      if (ov.probeSeq !== seq || isOverlayCancelled(view, ov)) return;
      ov.error = String(e?.detail || e?.message || e || "Version check failed");
    } finally {
      if (ov.probeSeq === seq && !isOverlayCancelled(view, ov)) {
        ov.loading = false;
        bumpDataVersion();
        asyncCx?.notify?.();
      }
    }
  });
}

export function mountUpgradeOverlay(view, _p, cx) {
  if (checking()) return null;
  const ov = view?.overlayState;
  runUpgradeProbe(view, cx, false);
  return {
    cancel() {
      if (ov) {
        ov.closed = true;
        ov.probeSeq = (ov.probeSeq || 0) + 1;
      }
    },
  };
}

async function pollHandedOffStatus(view, asyncCx, ov, sleepOpts) {
  if (typeof asyncCx?.sleep !== "function") {
    ov.error = "Unable to poll upgrade progress";
    return;
  }
  ov.statusText = "Background upgrade running; waiting for status...";
  asyncCx?.notify?.();
  let transientErrors = 0;
  let idleCount = 0;
  for (let attempt = 0; attempt < MAX_POLL_ATTEMPTS; attempt += 1) {
    await asyncCx.sleep(POLL_INTERVAL_MS);
    if (isOverlayCancelled(view, ov)) return;
    const pollRes = await view.client.pollUpgradeStatus({ ...sleepOpts, statusFile: ov.statusFile });
    if (isOverlayCancelled(view, ov)) return;
    if (!pollRes?.ok) {
      transientErrors += 1;
      if (transientErrors >= MAX_TRANSIENT_POLL_ERRORS) {
        ov.error = String(pollRes?.error || "Failed to read upgrade status");
        return;
      }
      continue;
    }
    transientErrors = 0;
    const st = pollRes.data || {};
    if (Array.isArray(st.steps) && st.steps.length > 0) ov.steps = st.steps;
    const phase = String(st.status || "").toLowerCase();
    if (phase === "completed") {
      ov.completed = true;
      ov.statusText = "Upgrade completed.";
      return;
    }
    if (phase === "failed" || st.ok === false) {
      ov.error = String(st.error || "Background upgrade failed");
      return;
    }
    if (phase === "idle") {
      idleCount += 1;
      if (idleCount >= MAX_IDLE_POLLS) {
        ov.error = "Background upgrade did not start (status remained idle)";
        return;
      }
    } else {
      idleCount = 0;
    }
    ov.statusText = String(st.message || "Upgrade in progress...");
    asyncCx?.notify?.();
  }
  ov.error = "Timed out waiting for background upgrade to finish";
}

function executeUpgrade(view, evCx, ov, channel) {
  if (checking() || ov.running || ov.closed || (!ov.targetClient && !ov.targetServer)) return;
  ov.running = true;
  ov.completed = false;
  ov.error = "";
  ov.steps = [];
  ov.statusText = "Starting upgrade...";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    const sleepOpts = makeSleepOpts(asyncCx);
    try {
      const res = await view.client.runUpgrade(
        { client: ov.targetClient, server: ov.targetServer, channel },
        sleepOpts,
      );
      if (isOverlayCancelled(view, ov)) return;
      if (!res?.ok || res.data?.ok === false) {
        if (Array.isArray(res?.data?.steps)) ov.steps = res.data.steps;
        ov.error = formatUpgradeFailure(res);
        return;
      }
      const data = res.data || {};
      if (Array.isArray(data.steps)) ov.steps = data.steps;
      if (data.handed_off || data.status === "handed_off") {
        ov.statusFile = String(data.status_file || "");
        await pollHandedOffStatus(view, asyncCx, ov, sleepOpts);
        if (isOverlayCancelled(view, ov)) return;
      } else {
        ov.completed = true;
        ov.statusText = "Upgrade completed.";
      }
      if (ov.completed && !ov.error) {
        view.client.configLoaded = false;
        view.client.hubEtag = null;
        await view.client.refreshAll?.(true, sleepOpts).catch(() => null);
        if (!isOverlayCancelled(view, ov)) runUpgradeProbe(view, asyncCx, false);
      }
    } catch (e) {
      if (!isOverlayCancelled(view, ov)) {
        ov.error = String(e?.detail || e?.message || e || "Upgrade failed");
      }
    } finally {
      if (!isOverlayCancelled(view, ov)) {
        ov.running = false;
        bumpDataVersion();
        asyncCx?.notify?.();
      }
    }
  });
}

function renderTargetCheckbox(t, { id, checked, disabled, label, hint, tooltip, onToggle }) {
  const active = Boolean(checked && !disabled);
  const box = div()
    .id(`${id}-box`).size(16).flex_none().flex().items_center().justify_center().rounded(4).border_1()
    .border_color(active ? t.accent : t.input).bg(active ? t.accent : t.background)
    .when(active, (el) => el.child(svg(iconPath("check")).size(11).flex_none().text_color(t.solid_foreground)));
  return h_flex()
    .id(id).px(9).py(7).gap(8).items_center().rounded(6).border_1()
    .border_color(active ? `${t.accent}70` : t.border).bg(active ? `${t.accent}12` : t.surface)
    .tooltip(tooltip)
    .when(disabled, (el) => el.opacity(0.55))
    .when(!disabled && typeof onToggle === "function", (el) =>
      el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onToggle),
    )
    .child(box)
    .child(
      v_flex().flex_1().min_w(0).gap(1)
        .child(div().text_size(11.5).font_medium().text_color(disabled ? t.muted : t.foreground).child(label))
        .when(Boolean(hint), (el) => el.child(div().text_size(10.5).text_color(active ? t.accent : t.dim).child(hint))),
    );
}

function renderManualGuideCard(t, view, hubSupport) {
  const steps = Array.isArray(hubSupport?.manual_steps) ? hubSupport.manual_steps : [];
  const copyText = steps.join("\n");
  return v_flex()
    .id("ov-upgrade-manual-guide").flex_none().p(9).gap(5).rounded(6).border_1()
    .border_color(`${t.working}55`).bg(`${t.working}14`)
    .child(
      h_flex().gap(6).items_center()
        .child(div().flex_1().text_size(11).font_semibold().text_color(t.working).child("Manual Hub Server upgrade steps"))
        .when(Boolean(copyText), (el) =>
          el.child(renderCopyBtn(t, view, "ov-upgrade-manual-copy", copyText, {
            label: "Copy steps",
            tooltip: "Copy manual Hub Server upgrade instructions to clipboard",
          })),
        ),
    )
    .when(Boolean(hubSupport?.reason), (el) =>
      el.child(div().text_size(10.5).text_color(t.muted).child(String(hubSupport.reason))),
    )
    .children(steps.map((s, idx) => div().text_size(10.5).text_color(t.foreground).child(`${idx + 1}. ${String(s)}`)));
}

function renderTargetsSection(t, view, ov, meta) {
  const { clientDirty, hubSupport, hubSupported, hubMachine, clientHint, serverHint } = meta;
  const clientDisabled = clientDirty || ov.running || ov.loading;
  const serverDisabled = !hubSupported || ov.running || ov.loading;
  return v_flex()
    .flex_none().gap(6)
    .child(fieldLabel(t, "TARGETS"))
    .child(
      renderTargetCheckbox(t, {
        id: "ov-upgrade-target-client",
        checked: ov.targetClient,
        disabled: clientDisabled,
        label: "This Desktop (Mods & CLI)",
        hint: clientHint,
        tooltip: clientDirty
          ? "Commit or stash tracked git changes before upgrading This Desktop"
          : "Toggle upgrading Herdr mods, layout, and local team CLI on This Desktop",
        onToggle: (_e, evCx) => {
          if (checking() || clientDisabled) return;
          ov.targetClient = !ov.targetClient;
          evCx.notify();
        },
      }),
    )
    .when(clientDirty, (el) =>
      el.child(
        h_flex()
          .id("ov-upgrade-dirty-warning").p(7).gap(6).items_center().rounded(6).border_1()
          .border_color(`${t.blocked}55`).bg(`${t.blocked}18`)
          .child(svg(iconPath("alert")).size(12).flex_none().text_color(t.blocked))
          .child(div().flex_1().text_size(11).text_color(t.blocked)
            .child("Local git checkout has uncommitted tracked changes (dirty). Commit or stash them before upgrading This Desktop.")),
      ),
    )
    .child(
      renderTargetCheckbox(t, {
        id: "ov-upgrade-target-server",
        checked: ov.targetServer,
        disabled: serverDisabled,
        label: `Hub Server (${hubMachine})`,
        hint: serverHint,
        tooltip: !hubSupported
          ? "Follow the manual Hub Server steps below; automatic upgrade does not support this layout"
          : "Toggle upgrading team-hub on the Hub Server before This Desktop",
        onToggle: (_e, evCx) => {
          if (checking() || serverDisabled) return;
          ov.targetServer = !ov.targetServer;
          evCx.notify();
        },
      }),
    )
    .when(!hubSupported, (el) => el.child(renderManualGuideCard(t, view, hubSupport)));
}

function appendCappedLines(rows, t, text, color) {
  const lines = String(text || "").split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const shown = lines.slice(0, MAX_CHANGELOG_LINES);
  for (const line of shown) {
    rows.push(div().text_size(11).text_color(color).child(line));
  }
  if (lines.length > MAX_CHANGELOG_LINES) {
    rows.push(div().text_size(10.5).text_color(t.dim).child("..."));
  }
}

function pickChangelog(channel, probe, state, banner) {
  if (channel === "main") {
    const commits = Array.isArray(probe?.changelog) && probe.changelog.some((c) => c?.sha || c?.short_sha)
      ? probe.changelog
      : (Array.isArray(probe?.main?.commits) ? probe.main.commits : (state?.updates?.main?.commits || []));
    const unreleased = String(probe?.unreleased_changelog || state?.updates?.unreleased_changelog || "").trim();
    return { commits, unreleased, releases: [] };
  }
  let releases = [];
  if (Array.isArray(probe?.changelog) && probe.changelog.some((r) => r?.tag_name || r?.name)) {
    releases = probe.changelog;
  } else if (Array.isArray(probe?.releases) && probe.releases.length > 0) {
    releases = probe.releases;
  } else if (banner.changelogItems.length > 0) {
    releases = banner.changelogItems;
  } else if (Array.isArray(state?.updates?.releases)) {
    releases = state.updates.releases;
  }
  return { commits: [], unreleased: "", releases };
}

function renderChangelogPane(t, view, channel, probe, state, banner) {
  const rows = [];
  const { commits, unreleased, releases } = pickChangelog(channel, probe, state, banner);
  if (channel === "main") {
    if (commits.length > 0) {
      rows.push(fieldLabel(t, "COMMITS ON MAIN"));
      for (const c of commits.slice(0, MAX_CHANGELOG_LINES)) {
        const sha = String(c?.short_sha || String(c?.sha || "").slice(0, 7)).trim();
        const msg = String(c?.message || "").split(/\r?\n/)[0].trim();
        rows.push(
          h_flex().gap(6).items_center()
            .child(div().flex_none().text_size(10.5).font_semibold().text_color(t.accent).child(sha || "commit"))
            .child(div().flex_1().min_w(0).text_size(11).text_color(t.foreground).child(msg)),
        );
      }
    }
    if (unreleased) {
      rows.push(div().mt(4).child(fieldLabel(t, "UNRELEASED CHANGELOG")));
      appendCappedLines(rows, t, unreleased, t.muted);
    }
  } else {
    for (let i = 0; i < releases.length; i += 1) {
      const r = releases[i];
      const tag = String(r?.tag_name || r?.name || "Release").trim();
      const dateStr = String(r?.published_at || "").slice(0, 10);
      rows.push(
        h_flex().gap(6).items_center()
          .child(div().flex_1().text_size(11.5).font_semibold().text_color(t.accent).child(dateStr ? `${tag} -- ${dateStr}` : tag))
          .when(Boolean(r?.html_url), (el) =>
            el.child(renderCopyBtn(t, view, `ov-upgrade-rel-url-${i}`, String(r.html_url), {
              tooltip: `Copy GitHub release URL for ${tag}`,
            })),
          ),
      );
      appendCappedLines(rows, t, r?.body, t.foreground);
    }
  }
  if (rows.length === 0) rows.push(div().text_size(11).text_color(t.dim).child("No changelog entries available."));
  return v_flex()
    .id("ov-upgrade-changelog").flex_1().min_h(60).p(10).gap(5).rounded(7)
    .border_1().border_color(t.border).bg(t.surface).overflow_y_scrollbar()
    .children(rows);
}

function renderStepLog(t, ov) {
  const doneOk = ov.completed && !ov.error;
  return v_flex()
    .id("ov-upgrade-steps").flex_none().max_h(120).p(9).gap(4).rounded(7).border_1()
    .border_color(doneOk ? `${t.done}55` : t.border).bg(doneOk ? `${t.done}14` : t.surface)
    .overflow_y_scrollbar()
    .when(Boolean(ov.statusText), (el) =>
      el.child(div().text_size(11).font_semibold().text_color(doneOk ? t.done : t.working).child(ov.statusText)),
    )
    .children(
      ov.steps.map((step) => {
        const isRunning = step?.status === "running";
        const isOk = step?.ok !== false && step?.status !== "error" && step?.status !== "failed";
        const iconName = isRunning ? "spinner" : (isOk ? "check" : "alert");
        const color = isRunning ? t.working : (isOk ? t.done : t.blocked);
        const primary = String(step?.message || step?.name || step?.target || "Step");
        const detail = typeof step?.detail === "string" ? step.detail.trim() : "";
        const lineText = detail && detail !== primary ? `${primary}: ${detail}` : primary;
        return h_flex().gap(6).items_center()
          .child(svg(iconPath(iconName)).size(11).flex_none().text_color(color).when(isRunning, (s) => s.spin(900)))
          .child(div().flex_1().min_w(0).text_size(11).text_color(isOk ? t.foreground : t.blocked).child(lineText));
      }),
    );
}

function resolveRunLabel(ov) {
  if (ov.running) return "Upgrading...";
  if (ov.targetClient && ov.targetServer) return "Upgrade Both";
  if (ov.targetServer) return "Upgrade Server";
  if (ov.targetClient) return "Upgrade Client";
  return "Upgrade Selected";
}

function renderUpgradeFooter(view, t, ov, { ovId, channel, targetId }) {
  return h_flex()
    .flex_none().gap(8).items_center()
    .child(
      btn(t, "ov-upgrade-skip", channel === "main" ? "Skip this commit" : "Skip this release", {
        disabled: !targetId || ov.running,
        onClick: () => {
          if (checking() || !targetId || ov.running) return;
          setShared(SHARED_KEYS.SKIPPED_UPDATE_ID, targetId);
          bumpDataVersion();
          ov.closed = true;
          if (ovId) closeOverlay(ovId);
        },
        tooltip: "Hide the Sidebar upgrade pill until a newer release or commit arrives",
      }),
    )
    .child(
      btn(t, "ov-upgrade-recheck", ov.loading ? "Checking..." : "Check again", {
        disabled: ov.loading || ov.running,
        icon: ov.loading ? "spinner" : "refresh",
        onClick: (_e, evCx) => runUpgradeProbe(view, evCx, true),
        tooltip: "Check GitHub and local installs for newer versions",
      }),
    )
    .child(div().flex_1())
    .child(
      btn(t, "ov-upgrade-close", "Close", {
        onClick: () => {
          ov.closed = true;
          ov.probeSeq = (ov.probeSeq || 0) + 1;
          if (ovId) closeOverlay(ovId);
        },
        tooltip: "Close the Upgrade dialog",
      }),
    )
    .child(
      btn(t, "ov-upgrade-run", resolveRunLabel(ov), {
        primary: true,
        disabled: ov.running || ov.loading || (!ov.targetClient && !ov.targetServer),
        icon: ov.running ? "spinner" : null,
        onClick: (_e, evCx) => executeUpgrade(view, evCx, ov, channel),
        tooltip: "Upgrade the selected targets (Hub Server first, then This Desktop)",
      }),
    );
}

export function renderUpgradeOverlay(view, _cx, t, state, ov) {
  const ovId = props()?.overlay;
  const probe = ov.probe || null;
  const channel = String(probe?.channel || resolveEffectiveChannel(state, state?.config));
  const banner = computeUpdateBannerState(state, state?.config);
  const targetId = String(probe?.target_id || banner.targetId || "").trim();
  const targetLabel = String(probe?.target_label || targetId || "latest").trim();

  const clientDirty = Boolean(probe?.client?.dirty);
  const hubSupport = probe?.hub_support || null;
  const hubSupported = hubSupport ? hubSupport.supported !== false : true;
  const clientVer = String(probe?.client?.mod_version || probe?.client?.version || state?.localModMeta?.version || "unknown");
  const cliVer = String(probe?.client?.cli_version || probe?.client?.version || state?.localModMeta?.cli_version || clientVer);
  const clientMode = String(probe?.client?.mode || "").trim();
  const hubVer = String(probe?.server?.version || state?.hubVersion || "unknown");
  const hubMachine = String(probe?.server?.machine || state?.config?.hub_machine || "local");

  const targetMeta = {
    clientDirty,
    hubSupport,
    hubSupported,
    hubMachine,
    clientHint: clientDirty
      ? "Dirty git checkout (uncommitted tracked changes)"
      : `Mod ${clientVer} / CLI ${cliVer}${clientMode ? ` (${clientMode})` : ""} -> ${targetLabel}`,
    serverHint: !hubSupported
      ? String(hubSupport?.reason || "Automatic Hub Server upgrade does not support this layout")
      : `Hub ${hubVer} on ${hubMachine} -> ${targetLabel}`,
  };

  const bodyEl = v_flex()
    .flex_1().min_h(0).gap(10)
    .child(
      h_flex().flex_none().gap(8).items_center()
        .child(div().text_size(11.5).text_color(t.muted).child(`Channel: ${channel}`))
        .child(div().text_size(11.5).font_semibold().text_color(t.accent).child(`Target: ${targetLabel}`))
        .when(ov.loading, (el) => el.child(div().text_size(11).text_color(t.working).child("Checking local and Hub versions..."))),
    )
    .child(renderTargetsSection(t, view, ov, targetMeta))
    .child(fieldLabel(t, "CHANGELOG"))
    .child(renderChangelogPane(t, view, channel, probe, state, banner))
    .when(Boolean(ov.running || ov.completed || ov.steps.length > 0), (el) => el.child(renderStepLog(t, ov)))
    .when(Boolean(ov.error), (el) =>
      el.child(renderCopyableErrorBanner(t, view, "ov-upgrade-error", ov.error, { tooltip: "Copy upgrade error details to clipboard" })),
    );

  return overlayShell(view, t, "Upgrade Herdr Team", bodyEl, renderUpgradeFooter(view, t, ov, { ovId, channel, targetId }));
}
