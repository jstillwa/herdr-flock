// Updates card for Config Studio: version summary, channel toggle, check, and skip controls.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, shared, setShared } from "herdr";
import { SHARED_KEYS } from "../../constants.js";
import { makeSleepOpts } from "../../client_transport.js";
import { btn, bumpDataVersion, pill, fieldLabel } from "../ui.js";
import { formatShortTime } from "../helpers/status.js";
import {
  computeUpdateBannerState,
  openUpgradeOverlay,
  resolveEffectiveChannel,
} from "../helpers/updates.js";
import { cardShell, cfgFeedback, statusPill } from "./index.js";

function formatVersionWithSha(version, sha) {
  const ver = String(version || "").trim() || "unknown";
  const shortSha = String(sha || "").trim().slice(0, 7);
  return shortSha ? `${ver} (${shortSha})` : ver;
}

function switchUpgradeChannel(view, evCx, cfgSt, nextChannel, currentChannel) {
  if (checking() || !cfgSt || cfgSt.upgradeBusy || nextChannel === currentChannel) return;
  const prevShared = shared(SHARED_KEYS.UPGRADE_CHANNEL);
  const restoreChannel = prevShared === "releases" || prevShared === "main" ? prevShared : currentChannel;
  setShared(SHARED_KEYS.UPGRADE_CHANNEL, nextChannel);
  cfgSt.upgradeBusy = true;
  cfgSt.upgradeError = "";
  cfgSt.upgradeStatus = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const sleepOpts = makeSleepOpts(asyncCx);
      const res = await view.client.runTeamCli(
        ["config", "set", "--upgrade-channel", nextChannel, "--json"],
        sleepOpts,
      );
      if (!res?.ok) {
        setShared(SHARED_KEYS.UPGRADE_CHANNEL, restoreChannel);
        cfgSt.upgradeError = res?.error || "Failed to save upgrade channel";
      } else {
        if (view.client?.config?.upgrade) view.client.config.upgrade.channel = nextChannel;
        cfgSt.upgradeStatus = `Upgrade channel set to ${nextChannel}.`;
        view.client.configLoaded = false;
        await view.client.refreshAll?.(false, sleepOpts).catch(() => null);
      }
    } catch (e) {
      setShared(SHARED_KEYS.UPGRADE_CHANNEL, restoreChannel);
      cfgSt.upgradeError = String(e?.detail || e?.message || e);
    } finally {
      cfgSt.upgradeBusy = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function triggerManualUpdateCheck(view, evCx, cfgSt) {
  if (checking() || !cfgSt || cfgSt.upgradeChecking) return;
  cfgSt.upgradeChecking = true;
  cfgSt.upgradeError = "";
  cfgSt.upgradeStatus = "";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    try {
      const res = await view.client.checkForUpdates(true, makeSleepOpts(asyncCx));
      if (res?.last_error) cfgSt.upgradeError = String(res.last_error);
      else cfgSt.upgradeStatus = "Update check completed.";
    } catch (e) {
      cfgSt.upgradeError = String(e?.detail || e?.message || e || "Update check failed");
    } finally {
      cfgSt.upgradeChecking = false;
      bumpDataVersion();
      asyncCx.notify();
    }
  });
}

function renderVersionBox(t, id, label, value, behind) {
  return v_flex()
    .id(id).flex_1().min_w(140).p(8).gap(3).rounded(7).border_1()
    .border_color(behind ? `${t.accent}66` : t.border).bg(t.surface)
    .child(div().text_size(10).font_semibold().text_color(t.dim).child(label))
    .child(div().text_size(11.5).font_medium().text_color(behind ? t.accent : t.foreground).child(value));
}

function renderChannelRow(view, t, cfgSt, channel) {
  return h_flex()
    .gap(8).items_center().flex_wrap()
    .child(fieldLabel(t, "CHANNEL"))
    .child(
      pill(t, "cfg-updates-channel-releases", "Releases (Recommended)", channel === "releases",
        (_e, evCx) => switchUpgradeChannel(view, evCx, cfgSt, "releases", channel),
        { disabled: cfgSt.upgradeBusy, tooltip: "Track tagged GitHub Releases for stable upgrades" }),
    )
    .child(
      pill(t, "cfg-updates-channel-main", "main (Bleeding edge)", channel === "main",
        (_e, evCx) => switchUpgradeChannel(view, evCx, cfgSt, "main", channel),
        { disabled: cfgSt.upgradeBusy, tooltip: "Track every commit on the main branch" }),
    );
}

function renderActionRow(view, t, cfgSt, banner, skippedId) {
  return h_flex()
    .gap(8).items_center().flex_wrap()
    .child(
      btn(t, "cfg-updates-check", cfgSt.upgradeChecking ? "Checking..." : "Check now", {
        disabled: cfgSt.upgradeChecking,
        icon: cfgSt.upgradeChecking ? "spinner" : "refresh",
        onClick: (_e, evCx) => triggerManualUpdateCheck(view, evCx, cfgSt),
        tooltip: "Check GitHub and team-hub for newer releases or commits",
      }),
    )
    .child(
      btn(t, "cfg-updates-open", "Open Upgrade...", {
        primary: banner.available && !banner.skipped,
        onClick: () => openUpgradeOverlay(),
        tooltip: "Open the Upgrade dialog with changelog and target selection",
      }),
    )
    .when(Boolean(skippedId), (el) =>
      el.child(
        btn(t, "cfg-updates-clear-skip", `Clear skipped (${skippedId})`, {
          onClick: (_e, evCx) => {
            if (checking()) return;
            setShared(SHARED_KEYS.SKIPPED_UPDATE_ID, "");
            cfgSt.upgradeStatus = `Cleared skipped update ${skippedId}.`;
            bumpDataVersion();
            evCx.notify();
          },
          tooltip: "Restore the Sidebar upgrade pill for this release or commit",
        }),
      ),
    );
}

export function renderUpdatesCard(view, t, state, { cfgSt }) {
  const channel = resolveEffectiveChannel(state, state?.config);
  const skippedId = String(shared(SHARED_KEYS.SKIPPED_UPDATE_ID) || "").trim();
  const banner = computeUpdateBannerState(state, state?.config, skippedId, { includeChangelog: false });
  const updates = state?.updates || null;

  const modVer = state?.localModMeta?.version || "unknown";
  const modSha = state?.localModMeta?.short_sha || state?.localModMeta?.git_sha || "";
  const cliVer = state?.localModMeta?.cli_version
    || state?.upgradeProbe?.client?.cli_version
    || state?.upgradeProbe?.client?.version
    || "unknown";
  const hubVer = state?.hubVersion
    || state?.upgradeProbe?.server?.version
    || (state?.hubOnline === false ? "offline" : "unknown");
  const hubSha = state?.hubGitSha || state?.upgradeProbe?.server?.short_sha || "";

  const latestText = channel === "main"
    ? (updates?.main?.short_sha ? `main ${updates.main.short_sha}` : "not checked")
    : (updates?.releases?.[0]?.tag_name || "not checked");
  const checkedAt = updates?.checked_at ? formatShortTime(updates.checked_at) : "never";
  const lastErr = String(updates?.last_error || "").trim();
  const feedback = cfgFeedback(t, "cfg-updates-feedback", cfgSt.upgradeError || lastErr, cfgSt.upgradeStatus);
  const headerPill = banner.available
    ? statusPill(t, banner.skipped ? `Skipped ${banner.targetId}` : banner.badgeText, banner.skipped ? "neutral" : "error")
    : (lastErr
      ? statusPill(t, "Check failed", "error")
      : statusPill(t, updates ? "Up to date" : "Unchecked", updates ? "ok" : "neutral"));

  return cardShell(
    t,
    "cfg-card-updates",
    "Updates",
    `Channel: ${channel} | Latest: ${latestText} | Checked: ${checkedAt}`,
    headerPill,
    [
      h_flex().gap(8).flex_wrap()
        .child(renderVersionBox(t, "cfg-updates-ver-mod", "MOD", formatVersionWithSha(modVer, modSha), banner.modBehind))
        .child(renderVersionBox(t, "cfg-updates-ver-cli", "CLI", cliVer, banner.cliBehind))
        .child(renderVersionBox(t, "cfg-updates-ver-hub", "HUB", formatVersionWithSha(hubVer, hubSha), banner.hubBehind)),
      renderChannelRow(view, t, cfgSt, channel),
      renderActionRow(view, t, cfgSt, banner, skippedId),
      feedback,
    ].filter(Boolean),
  );
}
