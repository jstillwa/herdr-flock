// Connections and live status card for Config Studio.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import { btn, bumpDataVersion } from "../ui.js";
import { isMachineOffline, getIdentityContext, machineDisplayLabel } from "../helpers.js";
import { statusPill, cfgFeedback, cardShell } from "./index.js";

export function collectAvailableMachines(connectedMachines, extraMachines = []) {
  const seen = new Set(["local"]);
  const out = ["local"];
  for (const m of connectedMachines || []) {
    if (m?.name && !seen.has(m.name)) {
      seen.add(m.name);
      out.push(m.name);
    }
  }
  for (const m of extraMachines || []) {
    if (m && !seen.has(m)) {
      seen.add(m);
      out.push(m);
    }
  }
  return out;
}

export function runTestConnections(view, evCx) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.testing) return;
  cfgSt.testing = true;
  cfgSt.testError = "";
  evCx.notify();
  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.testConfigConnections();
      if (res.data && (res.data.bd || res.data.hub || res.data.machines)) {
        cfgSt.testResult = res.data;
        cfgSt.testError = "";
      } else {
        cfgSt.testResult = null;
        cfgSt.testError = res.error || "Connection test failed";
      }
      await view.client.refreshAll(true, makeSleepOpts(asyncCx));
    } catch (e) {
      cfgSt.testResult = null;
      cfgSt.testError = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.testing = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function whenTestFeedback(t, testError, testRes) {
  if (testError) {
    return cfgFeedback(t, "config-test-result", testError, "");
  }
  if (!testRes) return null;
  const bd = testRes.bd || {};
  const hub = testRes.hub || {};
  const mach = testRes.machines || {};
  const ok = Boolean(testRes.ok);
  const bdText = bd.ok ? "bd: ok" : `bd: ${bd.error || "failed"}`;
  const hubText = hub.ok ? "hub: ok" : `hub: ${hub.error || "failed"}`;
  const machItems = Array.isArray(mach.items) ? mach.items : [];
  const machText = mach.ok ? `machines: ${machItems.length} online` : `machines: ${mach.error || "failed"}`;

  return h_flex()
    .id("config-test-result")
    .flex_none()
    .px(10)
    .py(7)
    .gap(8)
    .flex_wrap()
    .items_center()
    .rounded(6)
    .bg((ok ? t.done : t.blocked) + "18")
    .border_1()
    .border_color((ok ? t.done : t.blocked) + "50")
    .child(statusPill(t, ok ? "Probe OK" : "Probe Failed", ok ? "ok" : "error"))
    .child(div().text_size(11).text_color(bd.ok ? t.foreground : t.blocked).child(bdText))
    .child(div().text_size(11).text_color(hub.ok ? t.foreground : t.blocked).child(hubText))
    .child(div().text_size(11).text_color(mach.ok ? t.foreground : t.blocked).child(machText));
}

export function runRetryIdentity(view, evCx) {
  if (checking()) return;
  const cfgSt = view.cfg;
  if (!cfgSt || cfgSt.identityRetrying) return;
  cfgSt.identityRetrying = true;
  evCx.notify();
  evCx.spawn(async (asyncCx) => {
    try {
      await view.client.discoverIdentity(true, {
        ...makeSleepOpts(asyncCx),
        throwOnError: false,
      });
    } catch {
      // discoverIdentity surfaces unavailability on client.state; finally still bumps DATA_VERSION.
    } finally {
      cfgSt.identityRetrying = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function formatVersionLabel(rawVersion, { synced, online }) {
  if (!synced) return "checking...";
  const ver = String(rawVersion || "").trim();
  if (!ver) return online ? "version unknown" : "version unavailable";
  return /^v/i.test(ver) ? ver : `v${ver}`;
}

function shortCoreId(coreId) {
  const clean = String(coreId || "").trim();
  if (!clean.startsWith("core:")) return clean;
  return clean.length > 14 ? `${clean.slice(0, 11)}...` : clean;
}

function formatMachineInline(rawMachine, displayHint) {
  const cleanRaw = String(rawMachine || "").trim();
  const cleanDisplay = String(displayHint || "").trim();
  if (!cleanRaw) return { text: "", tooltip: "" };
  if (cleanRaw.startsWith("core:")) {
    if (cleanDisplay && cleanDisplay !== cleanRaw) {
      return { text: cleanDisplay, tooltip: `${cleanDisplay} (${cleanRaw})` };
    }
    return { text: shortCoreId(cleanRaw), tooltip: cleanRaw };
  }
  const label = cleanDisplay || cleanRaw;
  const tip = cleanDisplay && cleanDisplay !== cleanRaw ? `${cleanDisplay} (${cleanRaw})` : "";
  return { text: label, tooltip: tip };
}

function renderBdServeStatusBox(t, cfg, state, bdCtx) {
  const synced = Boolean(state?.hasSynced);
  const tokenReady = state?.configLoaded !== false;
  const bdBackendRaw = [bdCtx?.backend, bdCtx?.database].filter(Boolean).join(" / ");
  const bdBackendText = !synced
    ? "checking..."
    : (bdBackendRaw || (state.bdOnline ? "unknown" : "unavailable"));
  const bdVerText = formatVersionLabel(bdCtx?.bd_version, { synced, online: Boolean(state?.bdOnline) });
  const bdReachPill = synced
    ? statusPill(t, state.bdOnline ? "Online" : "Offline", state.bdOnline ? "ok" : "error")
    : statusPill(t, "Checking...", "neutral");
  const bdTokenPill = !synced && !tokenReady
    ? statusPill(t, "checking...", "neutral")
    : statusPill(t, state.bdTokenLoaded ? "loaded" : "missing", state.bdTokenLoaded ? "ok" : "error");

  return v_flex()
    .id("config-status-bd")
    .flex_1()
    .min_w(260)
    .p(10)
    .gap(6)
    .rounded(8)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(div().text_size(12).font_semibold().child("bd serve"))
        .child(bdReachPill)
        .child(div().flex_1())
        .child(div().id("config-bd-version").text_size(10.5).text_color(t.muted).child(bdVerText)),
    )
    .child(
      div()
        .text_size(11)
        .text_color(t.muted)
        .truncate()
        .child(cfg.bd_url || (tokenReady ? "not configured" : "loading...")),
    )
    .child(
      h_flex()
        .gap(10)
        .flex_wrap()
        .text_size(10.5)
        .text_color(t.dim)
        .child(`backend/db: ${bdBackendText}`),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().text_size(10.5).text_color(t.dim).child("bd-token:"))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(10.5)
            .text_color(t.muted)
            .child(cfg.bd_token_file || "~/.config/herdr-team/bd-token"),
        )
        .child(bdTokenPill),
    );
}

function renderHubDesktopEl(t, state, idCtx) {
  if (idCtx) {
    const deskText = idCtx.ownName ? `desktop: ${idCtx.ownName}` : `desktop: ${shortCoreId(idCtx.ownMachine)}`;
    const deskTip = idCtx.ownName ? `${idCtx.ownName} (${idCtx.ownMachine})` : idCtx.ownMachine;
    return div().id("config-hub-desktop").flex_none().tooltip(deskTip).child(deskText);
  } else if (state.identityStatus === "unavailable") {
    return div()
      .id("config-hub-desktop")
      .flex_none()
      .text_color(t.blocked)
      .tooltip(state.identityError || "Desktop identity discovery failed")
      .child("desktop: unavailable");
  } else {
    return div().id("config-hub-desktop").flex_none().child("desktop: discovering...");
  }
}

function renderTeamHubStatusBox(view, t, cfg, state, hubSet, cfgSt) {
  const synced = Boolean(state?.hasSynced);
  const tokenReady = state?.configLoaded !== false;
  const hasSlots = Boolean(hubSet && hubSet.active_runs !== undefined && hubSet.active_runs !== null);
  const activeTotal = hasSlots ? hubSet.active_runs : null;
  const activeTemp = hasSlots
    ? (hubSet.active_temp_runs !== undefined && hubSet.active_temp_runs !== null
      ? hubSet.active_temp_runs
      : activeTotal)
    : null;
  const maxRunsLive = hubSet?.max_concurrent_runs ?? (synced ? cfg.max_concurrent_runs : null);
  const slotsText = !synced
    ? "temp slots: checking..."
    : (activeTotal !== null && maxRunsLive !== undefined && maxRunsLive !== null
      ? `temp slots: ${activeTemp} / ${maxRunsLive} (${activeTotal} total active)`
      : (state.hubOnline ? "temp slots: unknown" : "temp slots: unavailable"));
  const watchdogLive = hubSet?.idle_watchdog_sec ?? (synced ? cfg.idle_watchdog_sec : null);
  const watchdogText = !synced
    ? "watchdog: checking..."
    : (watchdogLive !== undefined && watchdogLive !== null
      ? `watchdog: ${Number(watchdogLive) > 0 ? `${watchdogLive}s` : "off"}`
      : (state.hubOnline ? "watchdog: unknown" : "watchdog: unavailable"));
  const idCtx = getIdentityContext(state);
  const hubMachRaw = hubSet?.hub_machine || (synced || hubSet ? cfg.hub_machine : "") || "";
  const hubDisplay = hubSet?.hub_display_name || machineDisplayLabel(hubMachRaw, idCtx) || "";
  const hostInfo = !synced && !hubSet?.hub_machine
    ? { text: "checking...", tooltip: "" }
    : (hubMachRaw
      ? formatMachineInline(hubMachRaw, hubDisplay)
      : { text: state.hubOnline ? "unknown" : "unavailable", tooltip: "" });

  const desktopEl = renderHubDesktopEl(t, state, idCtx);

  const hubReachPill = synced
    ? statusPill(t, state.hubOnline ? "Online" : "Offline", state.hubOnline ? "ok" : "error")
    : statusPill(t, "Checking...", "neutral");
  const hubTokenPill = !synced && !tokenReady
    ? statusPill(t, "checking...", "neutral")
    : statusPill(t, state.hubTokenLoaded ? "loaded" : "missing", state.hubTokenLoaded ? "ok" : "error");

  return v_flex()
    .id("config-status-hub")
    .flex_1()
    .min_w(260)
    .p(10)
    .gap(6)
    .rounded(8)
    .bg(t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(div().text_size(12).font_semibold().flex_none().child("team-hub"))
        .child(hubReachPill)
        .child(div().flex_1().min_w(0))
        .child(
          div()
            .id("config-hub-host")
            .min_w(0)
            .truncate()
            .text_size(10.5)
            .text_color(t.muted)
            .when(Boolean(hostInfo.tooltip), (el) => el.tooltip(hostInfo.tooltip))
            .child(`host: ${hostInfo.text}`),
        ),
    )
    .child(
      div()
        .text_size(11)
        .text_color(t.muted)
        .truncate()
        .child(cfg.hub_url || (tokenReady ? "not configured" : "loading...")),
    )
    .child(
      h_flex()
        .id("config-hub-meta")
        .gap(10)
        .flex_wrap()
        .items_center()
        .text_size(10.5)
        .text_color(t.dim)
        .child(div().flex_none().child(slotsText))
        .child(div().flex_none().child(watchdogText))
        .child(desktopEl),
    )
    .when(state.identityStatus === "unavailable", (el) =>
      el.child(
        h_flex()
          .id("config-identity-error-row")
          .px(8)
          .py(5)
          .gap(8)
          .items_center()
          .rounded(6)
          .bg(t.blocked + "18")
          .border_1()
          .border_color(t.blocked + "45")
          .child(
            div()
              .flex_1()
              .min_w(0)
              .text_size(10.5)
              .text_color(t.blocked)
              .child(
                `Desktop identity unavailable: ${state.identityError || "hc server status failed"}. Ensure herdr-core (hc) is running, then retry.`,
              ),
          )
          .child(
            btn(t, "config-btn-retry-identity", cfgSt?.identityRetrying ? "Retrying..." : "Retry", {
              disabled: Boolean(cfgSt?.identityRetrying),
              px: 8,
              py: 3,
              textSize: 10.5,
              tooltip: "Retry desktop hc identity discovery",
              onClick: (_e, evCx) => runRetryIdentity(view, evCx),
            }),
          ),
      ),
    )
    .child(
      h_flex()
        .gap(6)
        .items_center()
        .child(div().text_size(10.5).text_color(t.dim).child("hub-token:"))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .truncate()
            .text_size(10.5)
            .text_color(t.muted)
            .child(cfg.hub_token_file || "~/.config/herdr-team/hub-token"),
        )
        .child(hubTokenPill),
    );
}

export function renderConnectionsCard(view, t, state, { cfgSt, connectedMachines, machineList }) {
  const cfg = state.config || {};
  const bdCtx = state.bdContext || null;
  const hubSet = state.hubSettings || null;

  return cardShell(
    t,
    "config-card-connections",
    "Live Connections & Status",
    "Service reachability, token file status (never token contents), and connected machines",
    btn(t, "config-btn-test", cfgSt.testing ? "Testing..." : "Test Connections", {
      disabled: cfgSt.testing,
      tooltip: "Run team config test to verify bd serve, team-hub, and hc machines",
      onClick: (_e, evCx) => runTestConnections(view, evCx),
    }),
    [
      h_flex()
        .gap(10)
        .flex_wrap()
        .child(renderBdServeStatusBox(t, cfg, state, bdCtx))
        .child(renderTeamHubStatusBox(view, t, cfg, state, hubSet, cfgSt)),
      v_flex()
        .gap(4)
        .child(div().text_size(10.5).font_semibold().text_color(t.dim).child("CONNECTED HC MACHINES"))
        .child(
          h_flex()
            .id("config-machines-list")
            .flex_wrap()
            .gap(6)
            .children(
              machineList.map((m) => {
                const mDown = isMachineOffline(m, connectedMachines);
                const isLocal = m === "local";
                const label = isLocal ? "local (this Mac)" : (mDown ? `${m} (offline)` : `${m} (connected)`);
                return div()
                  .id(`config-conn-machine-${m}`)
                  .px(8)
                  .py(3)
                  .rounded(5)
                  .border_1()
                  .border_color(mDown ? t.blocked + "60" : t.border)
                  .bg(t.surface)
                  .text_size(11)
                  .text_color(mDown ? t.blocked : (isLocal ? t.foreground : t.done))
                  .child(label);
              }),
            ),
        ),
      whenTestFeedback(t, cfgSt.testError, cfgSt.testResult),
    ].filter(Boolean),
  );
}
