// Room companion shell tab strip: Agent tab, live companion shell tabs, and + Shell launcher.

import { div, svg } from "gpui-kit";
import { h_flex } from "gpui-base";
import { agents, checking, focused, machines, setShared, shared, terminals } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { makeSleepOpts, runHc } from "../../client_transport.js";
import {
  focusAgentInRoom,
  focusRoomShellTab,
  iconPath,
  isShepherdTerminal,
  killShellTerminal,
  openAgentShell,
  truncateText,
} from "../helpers.js";
import { resolveFleetIndexes } from "../helpers/fleet_indexes.js";
import { getIdentityContext } from "../helpers/queue.js";
import { isTerminalLive, matchesLocalNormalizedAddr } from "../helpers/terminal_kind.js";
import { schedulePollNewShell } from "../shells/actions.js";
import {
  collectRoomShells,
  normalizeFolderPath,
  shellStatusColor,
} from "../shells/data.js";

function matchesShellEntryAddr(shell, addr) {
  if (!shell || !addr) return false;
  return (
    matchesLocalNormalizedAddr(shell.address, addr) ||
    matchesLocalNormalizedAddr(shell.peekAddress, addr) ||
    Boolean(shell.canonicalAddress && shell.canonicalAddress === addr)
  );
}

function labelSpawnedCompanionShell(match, ownerParentRef, timerCx) {
  const labelTarget = String(match?.peekAddress || match?.address || "").trim();
  if (!labelTarget || typeof runHc !== "function") return;
  const labelArgs = ["label", labelTarget, "team.shell=1"];
  if (ownerParentRef) labelArgs.push(`team.parent=${ownerParentRef}`);
  try {
    if (timerCx && typeof timerCx.spawn === "function") {
      timerCx.spawn(async (asyncCx) => {
        await runHc(labelArgs, {
          ...makeSleepOpts(asyncCx),
          timeoutMs: 5000,
          label: `hc label ${labelTarget}`,
        }).catch(() => null);
      });
    } else {
      Promise.resolve(runHc(labelArgs, { timeoutMs: 5000, label: `hc label ${labelTarget}` })).catch(() => null);
    }
  } catch {
    // Ignore hc label errors when hc is unavailable in test stubs.
  }
}

export function spawnRoomCompanionShell(ctx, state, view, cx) {
  if (checking()) return { ok: false, reason: "checking" };
  const allTerms = terminals() || [];
  const beforeAddrs = new Set(
    allTerms.filter((term) => term?.address && isTerminalLive(term)).map((term) => term.address),
  );
  const ownerAddr = String(ctx?.address || "").trim();
  if (ownerAddr) {
    setShared(SHARED_KEYS.SELECTED_TERMINAL, ownerAddr);
  }
  const res = openAgentShell(ctx, state);
  if (!res?.ok) return res;

  setShared(SHARED_KEYS.VIEW, "room");
  const wantMachine = res.displayMachine || res.machine || "";
  const ownerParentRef = String(ctx?.canonicalAddress || ownerAddr).trim();
  schedulePollNewShell(view, cx, beforeAddrs, res, {
    expectedView: "room",
    originOwner: ownerAddr,
    ctx,
    state,
    onFound: ({ addedMatching, addedAll, effState, allTerms: nextTerms, targetFolder, timerCx, composerFocused }) => {
      const sameMachineAdded = wantMachine
        ? addedAll.filter((s) => s.machine === wantMachine)
        : addedAll;
      const pool = addedMatching.length > 0 ? addedMatching : sameMachineAdded;
      if (pool.length === 0) return false;
      const match = pool.find((s) => {
        const folderOk = !targetFolder || normalizeFolderPath(s.cwd) === targetFolder;
        const machOk = !wantMachine || s.machine === wantMachine;
        return folderOk && machOk;
      });
      if (!match) return false;
      labelSpawnedCompanionShell(match, ownerParentRef, timerCx);
      if (composerFocused) {
        setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, match.peekAddress || match.address);
        return true;
      }
      focusRoomShellTab(match, timerCx, {
        ownerAddress: ownerAddr,
        identityContext: getIdentityContext(effState),
        terminals: nextTerms,
      });
      return true;
    },
  });
  return res;
}

function renderAgentTab(t, state, ctx, isShepherd, isActive) {
  const label = isShepherd
    ? "Shepherd"
    : truncateText(ctx.displayName || ctx.agentSlug || ctx.address || "Agent", 24);
  const tip = isShepherd
    ? `Focus Shepherd session (${ctx.address})`
    : `Focus agent terminal ${ctx.displayName || ctx.address} (${ctx.address})`;

  return h_flex()
    .id("room-tab-agent")
    .flex_none()
    .h(22)
    .px(8)
    .gap(5)
    .items_center()
    .rounded(5)
    .border_1()
    .border_color(isActive ? `${t.accent}88` : t.border)
    .bg(isActive ? t.selected : t.surface)
    .text_size(11)
    .font_medium()
    .text_color(isActive ? t.foreground : t.muted)
    .cursor_pointer()
    .when(!isActive, (el) => el.hover((s) => s.bg(t.hover).text_color(t.foreground)))
    .tooltip(tip)
    .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
    .on_mouse_down("right", (_e, evCx) => evCx.stop_propagation())
    .on_click((_e, evCx) => {
      evCx?.stop_propagation?.();
      if (checking()) return;
      setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, "");
      focusAgentInRoom(ctx.address, evCx, {
        identityContext: getIdentityContext(state),
        terminals: terminals() || [],
      });
      evCx?.notify?.();
    })
    .child(
      svg(iconPath(isShepherd ? "teams" : "room"))
        .size(11)
        .flex_none()
        .text_color(isActive ? t.accent : t.muted),
    )
    .child(label);
}

function renderCompanionShellTab(t, state, ctx, shell, activeShell) {
  const isActive = activeShell?.address === shell.address;
  const label = truncateText(shell.label || shell.shellName || shell.address, 22);
  const dotColor = shell.offline ? t.blocked : shellStatusColor(t, shell.status);
  const tabTip = shell.offline
    ? `Machine "${shell.machine}" is offline (${shell.address})`
    : (shell.cwd
      ? `Switch Room terminal to shell ${shell.label || shell.address} in ${shell.cwd}`
      : `Switch Room terminal to shell ${shell.label || shell.address} (${shell.address})`);

  const tabBtn = h_flex()
    .id(`room-tab-shell-${shell.address}`)
    .h_full()
    .pl(7)
    .pr(4)
    .gap(5)
    .items_center()
    .text_size(11)
    .font_medium()
    .text_color(isActive ? t.foreground : t.muted)
    .tooltip(tabTip)
    .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
    .on_mouse_down("right", (_e, evCx) => evCx.stop_propagation())
    .when(shell.offline, (el) => el.opacity(0.45))
    .when(!shell.offline, (el) =>
      el
        .cursor_pointer()
        .when(!isActive, (inner) => inner.hover((s) => s.text_color(t.foreground)))
        .on_click((_e, evCx) => {
          evCx?.stop_propagation?.();
          if (checking()) return;
          focusRoomShellTab(shell, evCx, {
            ownerAddress: ctx?.address || "",
            identityContext: getIdentityContext(state),
            terminals: terminals() || [],
          });
          evCx?.notify?.();
        }),
    )
    .child(div().size(6).flex_none().rounded(3).bg(dotColor))
    .child(label);

  const closeBtn = div()
    .id(`room-tab-shell-close-${shell.address}`)
    .size(16)
    .mr(3)
    .flex_none()
    .flex()
    .items_center()
    .justify_center()
    .rounded(4)
    .text_color(t.muted)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover).text_color(t.foreground))
    .tooltip(`Close companion shell ${shell.label || shell.address} (${shell.address})`)
    .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
    .on_mouse_down("right", (_e, evCx) => evCx.stop_propagation())
    .on_click((_e, evCx) => {
      evCx?.stop_propagation?.();
      if (checking()) return;
      const curActive = String(shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || "").trim();
      const curFocused = String(focused()?.terminal || focused()?.agent || "").trim();
      const wasActive =
        isActive ||
        matchesShellEntryAddr(shell, curActive) ||
        matchesShellEntryAddr(shell, curFocused);
      killShellTerminal(shell.peekAddress || shell.address);
      if (wasActive && ctx?.address) {
        setShared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL, "");
        focusAgentInRoom(ctx.address, evCx, {
          identityContext: getIdentityContext(state),
          terminals: terminals() || [],
        });
      }
      evCx?.notify?.();
    })
    .child(svg(iconPath("win-close")).size(9).flex_none().text_color(isActive ? t.foreground : t.muted));

  return h_flex()
    .id(`room-tab-shell-wrap-${shell.address}`)
    .flex_none()
    .h(22)
    .items_center()
    .rounded(5)
    .border_1()
    .border_color(isActive ? `${t.accent}88` : t.border)
    .bg(isActive ? t.selected : t.surface)
    .on_mouse_down("right", (_e, evCx) => evCx.stop_propagation())
    .child(tabBtn)
    .child(closeBtn);
}

function renderNewShellTab(view, t, state, ctx, shellTarget) {
  const canSpawn = Boolean(shellTarget?.ok);
  const hostLabel = shellTarget?.isLocal
    ? "local"
    : (shellTarget?.displayMachine || shellTarget?.machine || "host");
  const tip = canSpawn
    ? `Spawn companion shell on ${hostLabel} in ${shellTarget.folder}`
    : `Cannot spawn companion shell: ${shellTarget?.reason || "target unavailable"}`;

  return h_flex()
    .id("room-tab-new-shell")
    .flex_none()
    .h(22)
    .px(7)
    .gap(4)
    .items_center()
    .rounded(5)
    .border_1()
    .border_color(t.border)
    .bg(t.raised)
    .text_size(10.5)
    .font_medium()
    .text_color(canSpawn ? t.muted : t.dim)
    .tooltip(tip)
    .on_mouse_down("left", (_e, evCx) => evCx.stop_propagation())
    .on_mouse_down("right", (_e, evCx) => evCx.stop_propagation())
    .when(!canSpawn, (el) => el.opacity(0.45))
    .when(canSpawn, (el) =>
      el
        .cursor_pointer()
        .hover((s) => s.bg(t.hover).text_color(t.foreground))
        .on_click((_e, evCx) => {
          evCx?.stop_propagation?.();
          if (checking()) return;
          spawnRoomCompanionShell(ctx, state, view, evCx);
          evCx?.notify?.();
        }),
    )
    .child("+ Shell");
}

export function renderRoomTabsBar(view, t, state, ctx, renderCtx = null) {
  if (!ctx) return null;
  const isShepherd = isShepherdTerminal(ctx);
  const allTerms = renderCtx?.allTerms !== undefined ? renderCtx.allTerms : (terminals() || []);
  const focusedInfo = renderCtx?.focusedInfo !== undefined ? renderCtx.focusedInfo : focused();
  const fleetIndexes = renderCtx?.fleetIndexes || resolveFleetIndexes(view, state, agents() || [], allTerms, focusedInfo);
  const shellData = collectRoomShells(ctx, state, allTerms, machines(), {
    agentCards: fleetIndexes.cards,
    fleetIndexes,
    matchingOnly: true,
  });
  const companionShells = shellData.matching || [];
  const rawActive = String(shared(SHARED_KEYS.ROOM_ACTIVE_TERMINAL) || "").trim();
  const focusedAddr = String(focusedInfo?.terminal || focusedInfo?.agent || "").trim();
  const activeShell = rawActive
    ? (companionShells.find((s) => matchesShellEntryAddr(s, rawActive)) || null)
    : (focusedAddr
      ? (companionShells.find((s) => matchesShellEntryAddr(s, focusedAddr)) || null)
      : null);

  return h_flex()
    .id("room-tabs-bar")
    .flex_none()
    .h(30)
    .px(12)
    .gap(6)
    .items_center()
    .overflow_hidden()
    .border_t(1)
    .border_color(t.border)
    .on_mouse_down("right", (_e, evCx) => evCx.stop_propagation())
    .child(renderAgentTab(t, state, ctx, isShepherd, !activeShell))
    .children(companionShells.map((shell) => renderCompanionShellTab(t, state, ctx, shell, activeShell)))
    .child(renderNewShellTab(view, t, state, ctx, shellData.shellTarget));
}
