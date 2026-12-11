// Import from Jira dialog overlay (dry-run Preview -> optimistic Apply).

import { div } from "gpui-kit";
import { v_flex, h_flex, InputState } from "gpui-base";
import { checking, closeOverlay, props, shared, terminals } from "herdr";
import { makeSleepOpts } from "../../client_transport.js";
import {
  clearPendingOverlay,
  spliceBeadIntoState,
  updateStateForBeadColumn,
} from "../../client_optimistic.js";
import { SHARED_KEYS, SENTINELS } from "../../constants.js";
import {
  btn,
  bindField,
  bumpDataVersion,
  fieldLabel,
  inputBox,
  runOptimistic,
} from "../ui.js";
import { collectProjects } from "../helpers.js";
import { createDropdownSearchState, renderProjectDropdown } from "../dropdown.js";
import { overlayShell, overlayOfflineWarning } from "./shell.js";
import {
  getWouldCreateItems,
  renderResultsSection,
  renderSteppedProgressBar,
} from "./import_jira_ui.js";

const DEFAULT_LIMIT = 50;
const IMPORT_CLI_TIMEOUT_MS = 60000;

export function parseJiraLimit(raw) {
  const clean = String(raw ?? "").trim();
  if (!clean) return { ok: true, value: DEFAULT_LIMIT };
  if (!/^\d+$/.test(clean)) {
    return { ok: false, error: "Limit must be a positive integer." };
  }
  const parsed = Number.parseInt(clean, 10);
  if (!Number.isFinite(parsed) || parsed < 1) {
    return { ok: false, error: "Limit must be at least 1." };
  }
  return { ok: true, value: parsed };
}

export function buildImportJiraArgs(ov, { apply = false } = {}) {
  const src = String(ov?.source || "").trim();
  const proj = String(ov?.project || "").trim();
  const parsedLimit = parseJiraLimit(ov?.limit);
  const limitNum = parsedLimit.ok ? parsedLimit.value : DEFAULT_LIMIT;
  const args = ["beads", "import-jira", src];
  if (proj && proj !== SENTINELS.FILTER_ALL) {
    args.push("--project", proj);
  }
  args.push("--limit", String(limitNum));
  if (apply) {
    args.push("--apply");
  }
  args.push("--json");
  return args;
}

export function extractJiraCliError(res) {
  const data = res?.data;
  if (data && typeof data === "object") {
    const code = String(data.error || "").trim();
    const twgCode = String(data.twg_code || "").trim();
    const detail = String(data.detail || data.message || "").trim();
    const runner = String(data.runner || "").trim();
    if (code === "twg_not_found") {
      return detail || "twg CLI is not installed on local PATH and no remote hub_machine is configured.";
    }
    if (twgCode && detail) {
      return runner ? `${twgCode} (${runner}): ${detail}` : `${twgCode}: ${detail}`;
    }
    if (detail) {
      return code && code !== detail ? `${code}: ${detail}` : detail;
    }
  }
  return String(res?.error || "Jira import failed");
}

function resetPreviewState(ov) {
  ov.previewSeq = (ov.previewSeq || 0) + 1;
  ov.previewBusy = false;
  ov.preview = null;
  ov.applyResult = null;
  ov.error = "";
  ov.status = "";
}

export function initImportJiraOverlayState(p = {}, _cx = null, view = null) {
  const rawBoardProj = String(p?.project || shared(SHARED_KEYS.PROJECT) || "").trim();
  const initialProject =
    rawBoardProj && rawBoardProj !== SENTINELS.FILTER_ALL ? rawBoardProj : "";
  const ov = {
    kind: "import-jira",
    source: String(p?.source || "").trim(),
    project: initialProject,
    limit: String(p?.limit || DEFAULT_LIMIT),
    projectMenuOpen: false,
    previewBusy: false,
    previewSeq: 0,
    preview: null,
    importBusy: false,
    applyResult: null,
    error: "",
    status: "",
  };
  ov.sourceInput = bindField(
    ov,
    "source",
    InputState.new({
      value: ov.source,
      placeholder: "PROJ-123 or project = PROJ AND status != Done",
    }),
    {
      onChange: () => resetPreviewState(ov),
    },
  );
  ov.sourceInput.on("submit", (_e, evCx) => {
    if (view) triggerJiraPreview(view, evCx, ov);
  });
  ov.limitInput = bindField(
    ov,
    "limit",
    InputState.new({
      value: ov.limit,
      placeholder: String(DEFAULT_LIMIT),
    }),
    {
      onChange: () => resetPreviewState(ov),
    },
  );
  ov.projectSearch = createDropdownSearchState({ placeholder: "Search projects..." });
  ov.sourceInput.focus();
  return ov;
}

export function triggerJiraPreview(view, evCx, ov) {
  if (checking() || !ov || ov.previewBusy || ov.importBusy) return false;
  const src = String(ov.source || "").trim();
  if (!src) {
    ov.error = "Enter a Jira issue key or JQL query.";
    evCx?.notify?.();
    return false;
  }
  const lim = parseJiraLimit(ov.limit);
  if (!lim.ok) {
    ov.error = lim.error;
    evCx?.notify?.();
    return false;
  }
  if (!view?.client?.state?.bdOnline) {
    ov.error = "bd serve is unreachable";
    evCx?.notify?.();
    return false;
  }
  if (!evCx || typeof evCx.spawn !== "function" || typeof view?.client?.runTeamCli !== "function") {
    return false;
  }

  const seq = (ov.previewSeq = (ov.previewSeq || 0) + 1);
  ov.previewBusy = true;
  ov.error = "";
  ov.applyResult = null;
  ov.status = "Querying Jira via twg (dry-run)...";
  evCx.notify();

  evCx.spawn(async (asyncCx) => {
    const sleepOpts = makeSleepOpts(asyncCx);
    const args = buildImportJiraArgs(ov, { apply: false });
    try {
      const res = await view.client.runTeamCli(args, {
        ...sleepOpts,
        timeoutMs: IMPORT_CLI_TIMEOUT_MS,
      });
      if (ov.previewSeq !== seq) return;
      if (!res || !res.ok) {
        ov.preview = null;
        ov.error = extractJiraCliError(res);
        ov.status = "";
        return;
      }
      const data = res.data;
      if (!data || typeof data !== "object" || !Array.isArray(data.items)) {
        ov.preview = null;
        ov.error = "Malformed JSON response from team beads import-jira.";
        ov.status = "";
        return;
      }
      ov.preview = data;
      ov.error = "";
      const wouldN = Number(data.would_create_count ?? getWouldCreateItems(data).length);
      const skipN = Number(
        data.skipped_count ?? data.items.filter((it) => it?.action === "skipped").length,
      );
      const runner = data.runner ? ` via ${data.runner}` : "";
      ov.status = `Preview ready${runner}: ${wouldN} will create, ${skipN} skipped.`;
    } catch (e) {
      if (ov.previewSeq !== seq) return;
      ov.preview = null;
      ov.error = String(e?.detail || e?.message || e || "Jira preview failed");
      ov.status = "";
    } finally {
      if (ov.previewSeq === seq) {
        ov.previewBusy = false;
        bumpDataVersion();
        asyncCx?.notify?.();
      }
    }
  });
  return true;
}

export function triggerJiraImport(view, evCx, ov) {
  if (checking() || !ov || ov.previewBusy || ov.importBusy) return false;
  const wouldItems = getWouldCreateItems(ov.preview);
  if (wouldItems.length === 0) {
    ov.error = "Run Preview first to select Jira issues to import.";
    evCx?.notify?.();
    return false;
  }
  const lim = parseJiraLimit(ov.limit);
  if (!lim.ok) {
    ov.error = lim.error;
    evCx?.notify?.();
    return false;
  }
  if (!view?.client?.state?.bdOnline) {
    ov.error = "bd serve is unreachable";
    evCx?.notify?.();
    return false;
  }
  if (typeof view?.client?.runTeamCli !== "function") return false;

  ov.importBusy = true;
  ov.error = "";
  ov.status = `Importing ${wouldItems.length} issue(s) into Dolt...`;

  const applyArgs = buildImportJiraArgs(ov, { apply: true });
  const targetProject = String(ov.project || "").trim();
  const optimisticEntities = wouldItems.map((it) => {
    const key = String(it.key || "").trim().toUpperCase();
    const tempId = `jira:${key}`;
    const labels = Array.isArray(it.labels) ? [...it.labels] : [`jira:${key}`];
    if (targetProject && !labels.includes(`project:${targetProject}`)) {
      labels.push(`project:${targetProject}`);
    }
    return {
      entityType: "bead",
      entityId: tempId,
      createIfMissing: true,
      apply: (existing) => {
        if (existing) return existing;
        return {
          id: tempId,
          title: it.title || key,
          status: "open",
          issue_type: it.issue_type || "task",
          priority: it.priority ?? 2,
          description: it.description || "",
          labels,
          optimisticImporting: true,
        };
      },
      matchesServer: (_serverBead, state) =>
        Array.isArray(state?.beads) &&
        state.beads.some(
          (b) =>
            b?.id !== tempId &&
            Array.isArray(b?.labels) &&
            b.labels.some((l) => String(l).toLowerCase() === `jira:${key.toLowerCase()}`),
        ),
      applyState: (draft, clonedMeta) =>
        updateStateForBeadColumn(draft, tempId, "Ready", clonedMeta),
    };
  });

  return runOptimistic(view, evCx, {
    entities: optimisticEntities,
    detachOnBgHost: true,
    errorTarget: ov,
    errorKey: "error",
    statusKey: "",
    notifyOnError: (errMsg) => ({
      title: "Jira import failed",
      body: errMsg,
      level: "error",
    }),
    notifyOnSuccess: (res) => {
      const data = res?.data;
      const createdN = Number(data?.created_count || 0);
      const skippedN = Number(data?.skipped_count || 0);
      return {
        title: "Jira import complete",
        body: `Created ${createdN} bead${createdN === 1 ? "" : "s"}${
          skippedN > 0 ? ` (${skippedN} skipped)` : ""
        }`,
        level: createdN > 0 ? "success" : "info",
      };
    },
    mutate: async (sleepOpts) => {
      const res = await view.client.runTeamCli(applyArgs, {
        ...sleepOpts,
        timeoutMs: IMPORT_CLI_TIMEOUT_MS,
      });
      if (!res || !res.ok) {
        throw new Error(extractJiraCliError(res));
      }
      if (!res.data || typeof res.data !== "object" || !Array.isArray(res.data.items)) {
        throw new Error("Malformed JSON response from team beads import-jira --apply.");
      }
      return res;
    },
    onSuccess: ({ result, registered }) => {
      const data = result.data;
      for (const { spec, token } of registered) {
        clearPendingOverlay(view.client, spec.entityType, spec.entityId, token);
      }
      const createdIds = [];
      for (const item of data.items || []) {
        if (item?.action === "created" && item?.bead_id) {
          createdIds.push(item.bead_id);
          spliceBeadIntoState(
            view.client,
            {
              id: item.bead_id,
              title: item.title || item.key || item.bead_id,
              status: "open",
              issue_type: item.issue_type || "task",
              priority: item.priority ?? 2,
              description: item.description || "",
              labels: Array.isArray(item.labels) ? [...item.labels] : [],
            },
            { column: "Ready" },
          );
        }
      }
      ov.importBusy = false;
      ov.applyResult = data;
      ov.preview = data;
      ov.error = "";
      ov.status =
        createdIds.length > 0
          ? `Imported ${createdIds.length} bead(s): ${createdIds.join(", ")}`
          : "Import complete (0 new beads created).";
    },
    onRollback: (_err, errMsg) => {
      ov.importBusy = false;
      ov.status = "";
      ov.error = errMsg;
    },
  });
}

export function renderImportJiraOverlay(view, _cx, t, state, ov) {
  const ovId = props()?.overlay;
  const bdDown = !state?.bdOnline;
  const warnBanner = overlayOfflineWarning(
    t,
    "ov-jira-offline",
    bdDown ? ["bd serve is unreachable"] : [],
  );

  const projSet = new Set(collectProjects(state, terminals()));
  if (ov.project) projSet.add(ov.project);
  const projects = Array.from(projSet).sort();

  const limCheck = parseJiraLimit(ov.limit);
  const displayError = ov.error || (!limCheck.ok ? limCheck.error : "");
  const isBusy = Boolean(ov.previewBusy || ov.importBusy);
  const hasSource = Boolean(String(ov.source || "").trim());
  const canPreview = Boolean(!isBusy && !bdDown && hasSource && limCheck.ok);

  const wouldItems = getWouldCreateItems(ov.preview);
  const wouldCount = ov.applyResult ? 0 : wouldItems.length;
  const canImport = Boolean(!isBusy && !bdDown && !ov.applyResult && wouldCount > 0);
  const importLabel = ov.importBusy
    ? `Importing ${wouldItems.length}...`
    : `Import ${wouldCount}`;

  const body = v_flex()
    .id("ov-jira-body")
    .flex_1()
    .min_h(0)
    .gap(10)
    .overflow_y_scrollbar()
    .when(Boolean(warnBanner), (el) => el.child(warnBanner))
    .child(renderSteppedProgressBar(t, ov))
    .child(
      v_flex()
        .flex_none()
        .gap(5)
        .child(fieldLabel(t, "JIRA KEY OR JQL", { size: 11 }))
        .child(
          inputBox(t, "ov-jira-source-wrap", ov.sourceInput, {
            height: 34,
            px: 10,
            rounded: 7,
            textSize: 12.5,
          }),
        ),
    )
    .child(
      h_flex()
        .flex_none()
        .gap(12)
        .items_end()
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(5)
            .child(fieldLabel(t, "TARGET PROJECT", { size: 11 }))
            .child(
              renderProjectDropdown(t, {
                id: "ov-jira-project-dropdown",
                open: Boolean(ov.projectMenuOpen),
                selectedProject: ov.project || SENTINELS.FILTER_ALL,
                projects,
                width: 260,
                triggerWidth: "full",
                compact: false,
                allLabel: "(none)",
                triggerPrefix: "",
                tooltip: "Project label to apply to imported beads",
                searchState: ov.projectSearch,
                onOpenChange: (next, evCx) => {
                  ov.projectMenuOpen = Boolean(next);
                  evCx.notify();
                },
                onSelect: (proj, evCx) => {
                  ov.project = proj === SENTINELS.FILTER_ALL ? "" : proj;
                  resetPreviewState(ov);
                  evCx.notify();
                },
              }),
            ),
        )
        .child(
          v_flex()
            .w(110)
            .flex_none()
            .gap(5)
            .child(fieldLabel(t, "LIMIT", { size: 11 }))
            .child(
              inputBox(t, "ov-jira-limit-wrap", ov.limitInput, {
                height: 30,
                px: 10,
                rounded: 6,
                textSize: 12,
              }),
            ),
        ),
    )
    .when(Boolean(displayError), (el) =>
      el.child(
        div()
          .id("ov-jira-error")
          .flex_none()
          .p(9)
          .rounded(6)
          .bg(`${t.blocked}18`)
          .border_1()
          .border_color(`${t.blocked}55`)
          .text_size(11.5)
          .text_color(t.blocked)
          .child(displayError),
      ),
    )
    .when(Boolean(ov.status && !displayError && !isBusy), (el) =>
      el.child(
        div()
          .id("ov-jira-status")
          .flex_none()
          .p(8)
          .rounded(6)
          .bg(`${t.done}16`)
          .border_1()
          .border_color(`${t.done}45`)
          .text_size(11.5)
          .text_color(t.done)
          .child(ov.status),
      ),
    )
    .child(renderResultsSection(t, ov));

  const footer = h_flex()
    .flex_none()
    .items_center()
    .justify_between()
    .gap(8)
    .child(
      div()
        .flex_1()
        .min_w(0)
        .truncate()
        .text_size(11)
        .text_color(t.dim)
        .child(
          ov.importBusy
            ? "Closing keeps import running in background."
            : "Step 1 previews dry-run; Step 2 creates beads.",
        ),
    )
    .child(
      h_flex()
        .flex_none()
        .gap(8)
        .child(
          btn(t, "ov-jira-cancel", ov.applyResult && !ov.importBusy ? "Close" : "Cancel", {
            px: 10,
            py: 5,
            textSize: 11.5,
            tooltip: ov.importBusy
              ? "Close dialog (import continues in background)"
              : "Close dialog",
            onClick: () => ovId && closeOverlay(ovId),
          }),
        )
        .child(
          btn(
            t,
            "ov-jira-preview",
            ov.previewBusy ? "Previewing..." : (ov.preview ? "Re-preview" : "Preview"),
            {
              primary: !ov.preview || wouldCount === 0,
              disabled: !canPreview,
              px: 10,
              py: 5,
              textSize: 11.5,
              tooltip: "Run dry-run Jira preview (team beads import-jira --json)",
              onClick: (_e, evCx) => triggerJiraPreview(view, evCx, ov),
            },
          ),
        )
        .child(
          btn(t, "ov-jira-import", importLabel, {
            primary: canImport || ov.importBusy,
            disabled: !canImport,
            px: 12,
            py: 5,
            textSize: 11.5,
            tooltip:
              wouldCount > 0
                ? `Import ${wouldCount} Jira issue(s) as Ready beads (--apply)`
                : "Run Preview to find new Jira issues to import",
            onClick: (_e, evCx) => triggerJiraImport(view, evCx, ov),
          }),
        ),
    );

  return overlayShell(view, t, "Import from Jira", body, footer);
}
