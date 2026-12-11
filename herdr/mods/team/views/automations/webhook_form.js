// Webhook editor, save/secret rotation logic, settings form, and inbound events tab.

import { div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { checking, terminals } from "herdr";
import { btn, isBusyKey, runBusyKey, toggleSwitch, checkboxRow, fieldLabel, inputBox, textareaBox, setField } from "../ui.js";
import { focusAgentInRoom, iconPath, formatShortTime, truncateText, getIdentityContext, isCanonicalMachine, isCanonicalTerminal, normalizeMachineId, routeForCanonicalTerminal } from "../helpers.js";
import { hydrateTargetState, renderTargetSection } from "./target_section.js";

export function loadWebhookIntoEditor(view, webhook, isNew = false, opts = {}) {
  const st = view.auto;
  if (!st) return;
  const src = webhook || {};
  st.hydrating = true;
  try {
    if (!st.isNew && st.hasLoaded && st.selectedId) {
      st.prevSelectedKind = st.selectedKind;
      st.prevSelectedId = st.selectedId;
    }
    st._loadHydrator?.clear();
    st.loadSeq = (st.loadSeq || 0) + 1;
    st.busy = false;
    st.selectedKind = "webhook";
    st.isNew = Boolean(isNew);
    st.hasLoaded = !isNew && Boolean(src.id);
    const nextId = isNew ? "" : String(src.id || "");
    st.selectedId = nextId;
    if (!isNew && nextId) {
      st.prevSelectedKind = "webhook";
      st.prevSelectedId = nextId;
    }
    if (isNew || st.rightTab === "runs") st.rightTab = "settings";
    st.dirty = Boolean(opts.markDirty);
    st.confirmDelete = false;
    st.confirmDiscard = false;
    st.ruleScopeMenuOpen = false;

    if (!opts.preserveSecret) {
      if (isNew || opts.explicitSelect || !nextId || nextId !== st.revealedSecretForId) {
        st.revealedSecret = "";
        st.revealedSecretForId = "";
      }
    }
    if (!opts.preserveFeedback) {
      st.error = "";
      st.status = "";
    }

    st.whEnabled = src.enabled !== undefined ? Boolean(src.enabled) : true;
    st.whRequireApproval = src.require_approval !== undefined ? Boolean(src.require_approval) : true;
    st.whCiLoop = Boolean(src.ci_loop);

    hydrateTargetState(st.target, src, {
      defaultMode: "persistent",
      defaultAgent: opts.defaultAgent,
      defaultTeam: opts.defaultTeam,
    });

    setField(st, "whSlugVal", st.whSlugInput, String(src.slug || ""));
    setField(st, "whNameVal", st.whNameInput, String(src.name || ""));
    setField(
      st,
      "whCiMaxRetriesVal",
      st.whCiMaxRetriesInput,
      String(src.ci_max_retries !== undefined && src.ci_max_retries !== null ? src.ci_max_retries : 3),
    );
    const filterText = src.payload_filter && typeof src.payload_filter === "object" && Object.keys(src.payload_filter).length > 0
      ? JSON.stringify(src.payload_filter, null, 2)
      : (typeof src.payload_filter === "string" && src.payload_filter.trim() ? src.payload_filter : "{}");
    setField(st, "whFilterVal", st.whFilterInput, filterText);
    setField(
      st,
      "whTemplateVal",
      st.whTemplateInput,
      String(
        src.prompt_template !== undefined
          ? src.prompt_template
          : "Inbound webhook '{{webhook}}' ({{event}}):\n\n{{payload}}",
      ),
    );

    st.lastLoadedDigest = isNew ? "" : JSON.stringify(src);
  } finally {
    st.hydrating = false;
  }
}

export function saveWebhook(view, cx, state) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy) return;

  const slug = String(st.whSlugVal || "").trim();
  const name = String(st.whNameVal || "").trim();
  const tgt = st.target;
  const targetMode = tgt.mode || "persistent";
  const promptTemplate = String(st.whTemplateVal || "");

  if ((st.isNew || !st.selectedId) && !slug) {
    st.error = "Webhook slug is required";
    cx.notify();
    return;
  }
  if (!name) {
    st.error = "Webhook name is required";
    cx.notify();
    return;
  }
  if (targetMode === "team" && !String(tgt.team || "").trim()) {
    st.error = "Select a team preset for team mode";
    cx.notify();
    return;
  }
  if (targetMode !== "team" && !String(tgt.agent || "").trim()) {
    st.error = "Select an agent";
    cx.notify();
    return;
  }

  const idCtx = getIdentityContext(state);
  const rawMachine = String(tgt.machine || "").trim();
  let machine = rawMachine;
  if (rawMachine) {
    if (isCanonicalMachine(rawMachine)) {
      machine = rawMachine;
    } else if (idCtx) {
      const normMach = normalizeMachineId(rawMachine, idCtx);
      if (!normMach.ok || !isCanonicalMachine(normMach.canonical)) {
        st.error = normMach.error || `Cannot resolve machine '${rawMachine}'`;
        cx.notify();
        return;
      }
      machine = normMach.canonical;
    } else if (state?.identityStatus === "unavailable") {
      st.error = state.identityError || "Desktop identity is unavailable; cannot save machine target";
      cx.notify();
      return;
    }
  }

  const maxRetries = Number.parseInt(String(st.whCiMaxRetriesVal || "3").trim(), 10);
  if (!Number.isFinite(maxRetries) || maxRetries < 0 || maxRetries > 100) {
    st.error = "CI max retries must be between 0 and 100";
    cx.notify();
    return;
  }
  let payloadFilter = {};
  const rawFilter = String(st.whFilterVal || "").trim();
  if (rawFilter) {
    try {
      payloadFilter = JSON.parse(rawFilter);
      if (!payloadFilter || typeof payloadFilter !== "object" || Array.isArray(payloadFilter)) {
        st.error = "Payload filter must be a JSON object";
        cx.notify();
        return;
      }
    } catch (err) {
      st.error = `Invalid payload filter JSON: ${err?.message || err}`;
      cx.notify();
      return;
    }
  }

  const defaultAgent = (state?.agentProfiles || [])[0]?.slug || "coder";
  const isCreate = Boolean(st.isNew || !st.selectedId);
  const targetId = String(st.selectedId || "");
  const myLoadSeq = st.loadSeq || 0;
  const includeMachine = isCreate || tgt.identityState !== "unresolved" || Boolean(machine);
  const payload = {
    ...(isCreate ? { slug } : {}),
    name,
    enabled: Boolean(st.whEnabled),
    require_approval: Boolean(st.whRequireApproval),
    ci_loop: Boolean(st.whCiLoop),
    ci_max_retries: maxRetries,
    payload_filter: payloadFilter,
    target_mode: targetMode,
    agent: targetMode === "team" ? (tgt.agent || defaultAgent) : tgt.agent,
    team_slug: targetMode === "team" ? tgt.team : "",
    ...(includeMachine ? { machine } : {}),
    project: String(tgt.projectVal || "").trim(),
    repo: String(tgt.repoVal || "").trim(),
    bypass_permissions: targetMode === "persistent" ? false : Boolean(tgt.bypass),
    prompt_template: promptTemplate,
  };

  const busyKey = `detail:webhook:${isCreate ? "new" : (targetId || "new")}`;
  runBusyKey(
    cx,
    st,
    busyKey,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      if (isCreate) {
        const res = await view.client.createWebhook(payload, sleepOpts);
        if ((st.loadSeq || 0) !== myLoadSeq) {
          if (typeof view.refreshHubAfterMutation === "function") {
            await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
          } else {
            view.bumpRefresh();
          }
          return;
        }
        const created = res?.webhook || res;
        const secret = String(res?.secret || "");
        loadWebhookIntoEditor(view, created || payload, false, {
          preserveFeedback: true,
          preserveSecret: true,
        });
        st.revealedSecret = secret;
        st.revealedSecretForId = String(created?.id || "");
        st.status = `Created webhook "${created?.name || name}"`;
      } else {
        const updated = await view.client.updateWebhook(targetId, payload, sleepOpts);
        if ((st.loadSeq || 0) !== myLoadSeq) {
          if (typeof view.refreshHubAfterMutation === "function") {
            await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
          } else {
            view.bumpRefresh();
          }
          return;
        }
        loadWebhookIntoEditor(view, updated || payload, false, {
          preserveFeedback: true,
          preserveSecret: true,
        });
        st.status = `Saved webhook "${updated?.name || name}"`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function rotateSelectedWebhookSecret(view, cx) {
  if (checking()) return;
  const st = view.auto;
  if (!st || st.busy || st.selectedKind !== "webhook" || st.isNew || !st.selectedId) return;

  const targetId = String(st.selectedId);
  const myLoadSeq = st.loadSeq || 0;
  runBusyKey(
    cx,
    st,
    `detail:webhook:${targetId}`,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      const res = await view.client.rotateWebhookSecret(targetId, sleepOpts);
      if ((st.loadSeq || 0) !== myLoadSeq) {
        if (typeof view.refreshHubAfterMutation === "function") {
          await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
        } else {
          view.bumpRefresh();
        }
        return;
      }
      const updated = res?.webhook || null;
      const secret = String(res?.secret || "");
      if (updated) {
        loadWebhookIntoEditor(view, updated, false, {
          preserveFeedback: true,
          preserveSecret: true,
        });
      }
      st.revealedSecret = secret;
      st.revealedSecretForId = String(updated?.id || targetId);
      st.status = "Rotated webhook secret -- copy the new secret below";
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function renderWebhookSecretBanner(t, state, st) {
  const secret = String(st.revealedSecret || "");
  if (
    st.selectedKind !== "webhook" ||
    !secret ||
    (st.revealedSecretForId && st.selectedId && st.revealedSecretForId !== st.selectedId)
  ) {
    return null;
  }
  const hubBase = String(state?.config?.hub_url || "http://127.0.0.1:8421").replace(/\/+$/, "");
  const slug = String(st.whSlugVal || "my-hook").trim() || "my-hook";
  const hookUrl = `${hubBase}/hooks/${slug}`;
  const curlCmd =
    `curl -X POST ${hookUrl} -H "Content-Type: application/json" ` +
    `-H "X-Herdr-Webhook-Secret: ${secret}" -d '{"event":"ping","message":"hello"}'`;

  return v_flex()
    .id("auto-wh-secret-banner")
    .flex_none()
    .mx(16)
    .mt(10)
    .p(10)
    .gap(8)
    .rounded(8)
    .border_1()
    .border_color(t.working)
    .bg(t.working + "16")
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(svg(iconPath("alert")).size(13).flex_none().text_color(t.working))
        .child(
          div()
            .flex_1()
            .min_w(0)
            .text_size(11.5)
            .font_semibold()
            .text_color(t.working)
            .child("Shown once -- copy now. Closing or navigating away clears it forever."),
        )
        .child(
          btn(t, "auto-wh-secret-copy-raw", "Copy secret", {
            textSize: 11,
            tooltip: "Copy webhook signing secret to clipboard",
            onClick: (_e, evCx) => {
              evCx.write_to_clipboard(secret);
              st.status = "Copied webhook secret to clipboard";
              evCx.notify();
            },
          }),
        )
        .child(
          btn(t, "auto-wh-secret-copy-curl", "Copy curl", {
            primary: true,
            textSize: 11,
            tooltip: "Copy ready-to-run curl test command to clipboard",
            onClick: (_e, evCx) => {
              evCx.write_to_clipboard(curlCmd);
              st.status = "Copied curl command to clipboard";
              evCx.notify();
            },
          }),
        )
        .child(
          btn(t, "auto-wh-secret-dismiss", "Dismiss", {
            textSize: 11,
            tooltip: "Hide one-time secret banner",
            onClick: (_e, evCx) => {
              st.revealedSecret = "";
              st.revealedSecretForId = "";
              evCx.notify();
            },
          }),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .p(8)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(
          div()
            .text_size(11)
            .font_semibold()
            .text_color(t.foreground)
            .child(`Secret: ${secret}`),
        )
        .child(
          div()
            .text_size(10.5)
            .text_color(t.muted)
            .child(curlCmd),
        ),
    );
}

export function renderWebhookSettings(_view, t, state, st) {
  const activeWh = (state.webhooks || []).find((w) => w.id === st.selectedId) || null;
  const hubBase = String(state?.config?.hub_url || "http://127.0.0.1:8421").replace(/\/+$/, "");
  const slugPreview = String(st.whSlugVal || activeWh?.slug || "").trim();
  const fullHookUrl = `${hubBase}/hooks/${slugPreview || "my-hook"}`;

  return v_flex()
    .id("auto-wh-settings")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(12)
    .overflow_y_scrollbar()
    .child(
      h_flex()
        .gap(12)
        .items_end()
        .child(
          v_flex()
            .w(240)
            .gap(4)
            .child(fieldLabel(t, st.isNew ? "SLUG" : "WEBHOOK URL", { size: 10 }))
            .when(st.isNew, (el) => el.child(inputBox(t, "auto-wh-slug-input", st.whSlugInput)))
            .when(!st.isNew, (el) =>
              el.child(
                h_flex()
                  .id("auto-wh-url-pill")
                  .h(30)
                  .px(8)
                  .gap(6)
                  .items_center()
                  .rounded(6)
                  .border_1()
                  .border_color(t.border)
                  .bg(t.surface)
                  .child(
                    div()
                      .flex_1()
                      .min_w(0)
                      .truncate()
                      .text_size(11)
                      .text_color(t.accent)
                      .child(fullHookUrl),
                  )
                  .child(
                    div()
                      .id("auto-wh-copy-url")
                      .px(6)
                      .py(2)
                      .rounded(4)
                      .bg(t.raised)
                      .border_1()
                      .border_color(t.border)
                      .text_size(10)
                      .text_color(t.foreground)
                      .tooltip("Copy webhook URL")
                      .cursor_pointer()
                      .hover((s) => s.bg(t.hover))
                      .on_click((_e, evCx) => {
                        evCx.write_to_clipboard(fullHookUrl);
                        st.status = `Copied ${fullHookUrl}`;
                        evCx.notify();
                      })
                      .child("Copy"),
                  ),
              ),
            ),
        )
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "NAME", { size: 10 }))
            .child(inputBox(t, "auto-wh-name-input", st.whNameInput)),
        )
        .child(
          v_flex()
            .flex_none()
            .gap(4)
            .child(fieldLabel(t, "ENABLED", { size: 10 }))
            .child(
              toggleSwitch(
                t,
                "auto-wh-enabled",
                st.whEnabled,
                st.whEnabled ? "Enabled" : "Paused",
                (_e, evCx) => {
                  st.whEnabled = !st.whEnabled;
                  st.dirty = true; st.confirmDiscard = false;
                  evCx.notify();
                },
                { tooltip: st.whEnabled ? "Pause this webhook endpoint" : "Enable this webhook endpoint" },
              ),
            ),
        ),
    )
    .child(
      checkboxRow(
        t,
        "auto-wh-require-approval",
        st.whRequireApproval,
        "REQUIRE APPROVAL (HOLD IN INBOX)",
        (_e, evCx) => {
          st.whRequireApproval = !st.whRequireApproval;
          st.dirty = true; st.confirmDiscard = false;
          evCx.notify();
        },
        {
          boxId: "auto-wh-require-approval-box",
          boxSize: 15,
          px: 10,
          py: 8,
          rounded: 8,
          hint: "Hold inbound requests in Inbox -> Ask me until an operator approves dispatch.",
          tooltip: "Toggle holding inbound requests in Inbox until approved",
        },
      ),
    )
    .when(Boolean(activeWh), (el) =>
      el.child(
        h_flex()
          .gap(14)
          .px(2)
          .text_size(10.5)
          .text_color(t.dim)
          .child(`Last triggered: ${activeWh.last_triggered_at ? formatShortTime(activeWh.last_triggered_at) : "never"}`)
          .child(`Held events: ${activeWh.held_count ?? 0}`),
      ),
    )
    .child(
      renderTargetSection(t, state, st.target, {
        idPrefix: "auto-wh",
        bypassLabel: "Bypass permissions / sandbox on webhook launch",
        onDirty: () => {
          st.dirty = true;
        },
      }),
    )
    .child(
      checkboxRow(
        t,
        "auto-wh-ci-loop",
        Boolean(st.whCiLoop),
        "PR / CI FEEDBACK LOOP (CHECK_RUN -> OWNING AGENT)",
        (_e, evCx) => {
          st.whCiLoop = !st.whCiLoop;
          st.dirty = true; st.confirmDiscard = false;
          evCx.notify();
        },
        {
          boxId: "auto-wh-ci-loop-box",
          boxSize: 15,
          px: 10,
          py: 8,
          rounded: 8,
          hint: "Match check_run branch/bead, queue failure excerpt to owning agent up to Max Retries, then escalate to Attention.",
          tooltip: "Toggle automated PR/CI feedback loop routing to owning agent",
        },
      ),
    )
    .child(
      h_flex()
        .gap(12)
        .items_start()
        .when(Boolean(st.whCiLoop), (el) =>
          el.child(
            v_flex()
              .w(140)
              .gap(4)
              .child(fieldLabel(t, "CI MAX RETRIES", { size: 10 }))
              .child(inputBox(t, "auto-wh-ci-retries-input", st.whCiMaxRetriesInput)),
          ),
        )
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(fieldLabel(t, "PAYLOAD FILTER (JSON)", { size: 10 }))
            .child(textareaBox(t, "auto-wh-filter-input", st.whFilterInput, 3, { minH: 64, rowPad: 16, pad: 7 })),
        ),
    )
    .child(
      v_flex()
        .gap(4)
        .child(fieldLabel(t, "PROMPT TEMPLATE", { size: 10 }))
        .child(textareaBox(t, "auto-wh-template-input", st.whTemplateInput, 4, { minH: 88, rowPad: 16, pad: 7 }))
        .child(
          div()
            .text_size(10.5)
            .text_color(t.dim)
            .child("Placeholders: {{webhook}}, {{event}}, {{payload}}"),
        ),
    );
}

function runWebhookEventDecision(view, evCx, st, evId, approve) {
  if (checking() || st.busy) return;
  const myLoadSeq = st.loadSeq || 0;
  runBusyKey(
    evCx,
    st,
    `wh_ev:${evId}`,
    { isActive: () => (st.loadSeq || 0) === myLoadSeq },
    async (_asyncCx, sleepOpts) => {
      if (approve) {
        const res = await view.client.approveWebhookEvent(evId, sleepOpts);
        if ((st.loadSeq || 0) !== myLoadSeq) {
          if (typeof view.refreshHubAfterMutation === "function") {
            await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
          } else {
            view.bumpRefresh();
          }
          return;
        }
        st.status = res?.terminal
          ? `Dispatched event to ${res.terminal}`
          : `Approved & dispatched event ${evId}`;
      } else {
        await view.client.rejectWebhookEvent(evId, sleepOpts);
        if ((st.loadSeq || 0) !== myLoadSeq) {
          if (typeof view.refreshHubAfterMutation === "function") {
            await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
          } else {
            view.bumpRefresh();
          }
          return;
        }
        st.status = `Rejected event ${evId}`;
      }
      if (typeof view.refreshHubAfterMutation === "function") {
        await view.refreshHubAfterMutation(sleepOpts).catch(() => null);
      } else {
        view.bumpRefresh();
      }
    },
  );
}

export function renderWebhookEventsTab(view, t, state, st) {
  const events = (state.webhookEvents || []).filter((ev) => ev.webhook_id === st.selectedId);
  const hubDown = !state.hubOnline;
  const idCtx = getIdentityContext(state);
  const allTerms = terminals() || [];

  return v_flex()
    .id("auto-wh-events-tab")
    .flex_1()
    .min_h(0)
    .p(16)
    .gap(8)
    .overflow_y_scrollbar()
    .when(events.length === 0, (el) =>
      el.child(
        v_flex()
          .id("auto-wh-events-empty")
          .p(16)
          .gap(8)
          .rounded(8)
          .border_1()
          .border_color(t.border)
          .bg(t.surface)
          .child(
            div()
              .text_size(12)
              .text_color(t.dim)
              .child("No inbound requests recorded for this webhook yet."),
          ),
      ),
    )
    .children(
      events.map((ev) => {
        const statusRaw = String(ev.status || "held").toLowerCase();
        const isHeld = statusRaw === "held";
        const isDispatched = statusRaw === "dispatched";
        const isFail = statusRaw === "failed" || statusRaw === "rejected";
        const stColor = isHeld ? t.working : (isDispatched ? t.done : (isFail ? t.blocked : t.muted));
        const preview = truncateText(ev.payload_preview || ev.rendered_prompt || "", 260);
        return v_flex()
          .id(`auto-wh-event-row-${ev.id}`)
          .flex_none().p(10).gap(6).rounded(8).border_1()
          .border_color(isHeld ? t.working + "70" : t.border).bg(t.surface)
          .child(
            h_flex().gap(6).items_center()
              .child(div().px(6).py(1).rounded(4).bg(stColor + "22").text_size(10).font_semibold().text_color(stColor).child(statusRaw))
              .when(Boolean(ev.event_type), (inner) =>
                inner.child(div().px(6).py(1).rounded(4).bg(t.raised).border_1().border_color(t.border).text_size(10).text_color(t.muted).child(ev.event_type)),
              )
              .when(Boolean(ev.escalated), (inner) =>
                inner.child(div().px(6).py(1).rounded(4).bg(t.blocked + "24").text_size(10).font_semibold().text_color(t.blocked).child("escalated")),
              )
              .when(Boolean(ev.bead_id), (inner) =>
                inner.child(div().text_size(10.5).text_color(t.accent).child(ev.bead_id)),
              )
              .when(Number(ev.retry_count) > 0, (inner) =>
                inner.child(div().text_size(10.5).text_color(t.dim).child(`retry ${ev.retry_count}`)),
              )
              .when(Boolean(ev.run_id), (inner) => inner.child(div().text_size(10.5).text_color(t.dim).child(`run: ${ev.run_id}`)))
              .child(div().flex_1())
              .child(div().text_size(10.5).text_color(t.dim).child(formatShortTime(ev.received_at))),
          )
          .when(Boolean(preview), (inner) =>
            inner.child(div().p(7).rounded(6).bg(t.background).border_1().border_color(t.border).text_size(11).text_color(t.muted).child(preview)),
          )
          .when(Boolean(ev.error || ev.summary), (inner) =>
            inner.child(div().text_size(11).text_color(ev.error ? t.blocked : t.foreground).child(ev.error || ev.summary)),
          )
          .when(isHeld || Boolean(ev.terminal), (inner) => {
            const termUi = ev.terminal && isCanonicalTerminal(ev.terminal)
              ? (idCtx ? routeForCanonicalTerminal(ev.terminal, idCtx, allTerms).uiAddress : "")
              : (ev.identity_state === "unresolved" ? "" : ev.terminal);
            return inner.child(
              h_flex().gap(6)
                .when(isHeld, (act) =>
                  act
                    .child(btn(t, `auto-wh-approve-${ev.id}`, "Approve & Run", { primary: true, disabled: Boolean(st.busy) || isBusyKey(st, `wh_ev:${ev.id}`) || hubDown, textSize: 11, tooltip: "Approve payload and dispatch to target agent", onClick: (_e, evCx) => !hubDown && runWebhookEventDecision(view, evCx, st, ev.id, true) }))
                    .child(btn(t, `auto-wh-reject-${ev.id}`, "Reject", { disabled: Boolean(st.busy) || isBusyKey(st, `wh_ev:${ev.id}`) || hubDown, textSize: 11, tooltip: "Reject and discard this inbound event", onClick: (_e, evCx) => !hubDown && runWebhookEventDecision(view, evCx, st, ev.id, false) })),
                )
                .when(Boolean(termUi), (act) =>
                  act.child(btn(t, `auto-wh-open-room-${ev.id}`, "Open Room", { primary: !isHeld, textSize: 11, tooltip: "Focus target terminal in Room view", onClick: (_e, evCx) => focusAgentInRoom(termUi, evCx) })),
                ),
            );
          });
      }),
    );
}
