import { View, div, svg, image } from "gpui-kit";
import { v_flex, h_flex, InputState, Input } from "gpui-base";
import { agents, checking, focused, spaces, theme, run, shared, setShared, props, closeOverlay } from "herdr";

const ICON = (name) => `mods/voice-agent/${name}.svg`;
const MAX_TAG_LEN = 16;
const CALLSIGN_POOL = [
  "Alpha", "Bravo", "Delta", "Echo", "Fox",
  "Golf", "Hotel", "India", "Juliet", "Kilo",
  "Lima", "Metro", "Nova", "Oscar", "Papa",
  "Quebec", "Romeo", "Sierra", "Tango", "Uniform",
  "Victor", "Whiskey", "Xray", "Yankee", "Zulu",
];

function callsignKey(raw) {
  return String(raw ?? "").replace(/[\s.-]+/g, "").toLowerCase();
}

function nextPoolWord(used) {
  for (let round = 1; round < 1000; round += 1) {
    const suffix = round === 1 ? "" : ` ${round}`;
    for (const base of CALLSIGN_POOL) {
      const candidate = `${base}${suffix}`;
      if (!used.has(callsignKey(candidate))) return candidate;
    }
  }
  return `Agent ${used.size + 1}`;
}

function normalizeTag(raw) {
  const cleaned = String(raw ?? "")
    .replace(/[^A-Za-z0-9 -]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, MAX_TAG_LEN)
    .trim();
  if (!cleaned) return "";
  if (/[a-z]/.test(cleaned) && cleaned === cleaned.toLowerCase()) {
    return cleaned.replace(/\b[a-z]/g, (ch) => ch.toUpperCase());
  }
  return cleaned;
}

function validateTag(raw, address, resolvedTags) {
  const tag = normalizeTag(raw);
  if (!tag) return { ok: false, tag: "", error: "Callsign cannot be empty" };
  const needle = callsignKey(tag);
  for (const [otherAddr, otherCode] of Object.entries(resolvedTags ?? {})) {
    if (otherAddr === address) continue;
    if (callsignKey(otherCode) === needle) {
      return { ok: false, tag, error: `"${tag}" is already used by ${otherAddr}` };
    }
  }
  return { ok: true, tag, error: null };
}

const SCOPES = [
  { id: "selected", label: "Selected", tip: "Only checked agents speak (new agents start off)" },
  { id: "focused", label: "Follow focused", tip: "Automatically speak only the currently focused agent" },
  { id: "all", label: "All agents", tip: "Speak replies from every agent" },
];

export default class VoiceAgentAgents extends View {
  init(_props, cx) {
    this.filter = "";
    this.cursor = 0;
    this.editingTagAddr = null;
    this.tagError = "";
    this.input = InputState.new({ placeholder: "Filter by callsign, space, tab, program, machine, or id\u2026" });
    this.tagInput = InputState.new({ placeholder: "Custom callsign (e.g. TLC)" });
    this.handle = cx.focus_handle();

    if (checking()) return;

    this.input.on("change", (_e, cx) => {
      this.filter = this.input.value();
      this.cursor = 0;
      cx.notify();
    });
    this.input.on("submit", (_e, cx) => {
      const items = this.filteredAgents();
      const target = items[this.cursor];
      if (target) this.toggleAgent(target.address, cx);
    });
    this.tagInput.on("change", (_e, cx) => {
      if (this.tagError) this.tagError = "";
      cx.notify();
    });
    this.tagInput.on("submit", (_e, cx) => {
      if (this.editingTagAddr) this.saveTag(this.editingTagAddr, this.tagInput.value(), cx);
    });
    this.input.focus();
    cx.timer.after(150, () => this.input.focus());
  }

  close() {
    closeOverlay(props().overlay);
  }

  scope() {
    const s = shared("voice-agent.scope");
    return s === "focused" || s === "all" ? s : "selected";
  }

  onMap() {
    return shared("voice-agent.on") ?? {};
  }

  resolvedTagMap() {
    const custom = shared("voice-agent.tags") ?? {};
    const resolved = shared("voice-agent.resolved_tags") ?? {};
    const auto = shared("voice-agent.auto_tags") ?? {};
    const merged = {};
    for (const a of agents()) {
      const code = resolved[a.address] || custom[a.address] || auto[a.address] || "";
      if (code) merged[a.address] = code;
    }
    return merged;
  }

  startEditTag(addr, cx) {
    const custom = shared("voice-agent.tags") ?? {};
    this.editingTagAddr = addr;
    this.tagError = "";
    this.tagInput.set_value(custom[addr] ?? "");
    this.tagInput.focus();
    cx.notify();
  }

  cancelEditTag(cx) {
    this.editingTagAddr = null;
    this.tagError = "";
    this.input.focus();
    cx.notify();
  }

  saveTag(addr, raw, cx) {
    if (!addr) return;
    const trimmed = String(raw ?? "").trim();
    const nextTags = { ...(shared("voice-agent.tags") ?? {}) };
    const nextResolved = { ...(shared("voice-agent.resolved_tags") ?? {}) };
    const nextAuto = { ...(shared("voice-agent.auto_tags") ?? {}) };
    if (!trimmed) {
      delete nextTags[addr];
      const used = new Set();
      for (const [otherAddr, otherCode] of Object.entries(this.resolvedTagMap())) {
        if (otherAddr !== addr && otherCode) used.add(callsignKey(otherCode));
      }
      const prevAuto = normalizeTag(nextAuto[addr]);
      const fallback = prevAuto && !used.has(callsignKey(prevAuto)) ? prevAuto : nextPoolWord(used);
      nextAuto[addr] = fallback;
      nextResolved[addr] = fallback;
      setShared("voice-agent.tags", nextTags);
      setShared("voice-agent.auto_tags", nextAuto);
      setShared("voice-agent.resolved_tags", nextResolved);
      this.editingTagAddr = null;
      this.tagError = "";
      cx.notify();
      return;
    }
    const res = validateTag(trimmed, addr, this.resolvedTagMap());
    if (!res.ok) {
      this.tagError = res.error;
      cx.notify();
      return;
    }
    nextTags[addr] = res.tag;
    nextResolved[addr] = res.tag;
    setShared("voice-agent.tags", nextTags);
    setShared("voice-agent.resolved_tags", nextResolved);
    this.editingTagAddr = null;
    this.tagError = "";
    cx.notify();
  }

  togglePinTarget(addr, cx) {
    const cur = shared("voice-agent.command_target");
    setShared("voice-agent.command_target", cur === addr ? null : addr);
    cx.notify();
  }

  clearPinnedTarget(cx) {
    setShared("voice-agent.command_target", null);
    cx.notify();
  }

  focusedAddress() {
    const list = agents();
    const f = focused();
    const has = (t) => t && list.some((a) => a.address === t);
    if (has(f?.agent)) return f.agent;
    if (has(f?.terminal)) return f.terminal;
    return null;
  }

  isAgentActive(address) {
    const sc = this.scope();
    if (sc === "all") return true;
    if (sc === "focused") return address === this.focusedAddress();
    return Boolean(this.onMap()[address]);
  }

  setScope(nextScope, cx) {
    setShared("voice-agent.scope", nextScope);
    cx.notify();
  }

  toggleAgent(address, cx) {
    const sc = this.scope();
    const list = agents();
    let next;
    if (sc === "all") {
      next = {};
      for (const a of list) {
        if (a.address !== address) next[a.address] = true;
      }
      setShared("voice-agent.scope", "selected");
    } else if (sc === "focused") {
      next = { ...this.onMap(), [address]: true };
      setShared("voice-agent.scope", "selected");
    } else {
      next = { ...this.onMap() };
      if (next[address]) delete next[address];
      else next[address] = true;
    }
    setShared("voice-agent.on", next);
    cx.notify();
  }

  onlyFocused(cx) {
    const addr = this.focusedAddress();
    if (!addr) return;
    setShared("voice-agent.scope", "selected");
    setShared("voice-agent.on", { [addr]: true });
    cx.notify();
  }

  selectShown(cx) {
    const shown = this.filteredAgents();
    if (!shown.length) return;
    const next = this.scope() === "selected" ? { ...this.onMap() } : {};
    for (const a of shown) next[a.address] = true;
    setShared("voice-agent.scope", "selected");
    setShared("voice-agent.on", next);
    cx.notify();
  }

  clearAll(cx) {
    setShared("voice-agent.scope", "selected");
    setShared("voice-agent.on", {});
    cx.notify();
  }

  enrichedAgents() {
    const spaceMap = new Map(spaces().map((s) => [s.id, s]));
    const tagMap = this.resolvedTagMap();
    const fAddr = this.focusedAddress();
    return agents().map((a) => {
      const sp = spaceMap.get(a.space);
      const machine = sp?.machine ?? null;
      return {
        ...a,
        code: tagMap[a.address] ?? "",
        machine,
        machineLabel: machine ?? "This computer",
        branch: sp?.branch ?? null,
        isFocused: a.address === fAddr || a.focused,
      };
    });
  }

  filteredAgents() {
    const q = this.filter.trim().toLowerCase();
    const items = this.enrichedAgents();
    if (!q) return items;
    return items.filter((a) => {
      const hay = [
        a.code,
        a.space_name,
        a.tab_name,
        a.pane_name ?? "",
        a.program?.name ?? "",
        a.app ?? "",
        a.address,
        a.machineLabel,
        a.title ?? "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }

  renderStatusGlyph(t, status) {
    if (status === "working") {
      return svg(ICON("spinner")).size(12).flex_shrink_0().text_color(t.working).spin(900);
    }
    return div()
      .w(12)
      .flex_shrink_0()
      .text_center()
      .text_size(11)
      .text_color(t[status] ?? t.dim)
      .child(status === "idle" ? "\u25cb" : "\u25cf");
  }

  renderAgentRow(a, { t, active, highlighted, pinnedTarget, voices }) {
    const isPinned = pinnedTarget === a.address;
    const isEditing = this.editingTagAddr === a.address;
    const customVoice = voices[a.address]?.split(":").pop() ?? "";
    const progName = a.program?.name ?? a.app ?? "agent";
    const rawTitle = (a.title ?? "").trim();
    const tabPart = a.pane_name || (a.tab_name && a.tab_name.toLowerCase() !== progName.toLowerCase() && a.tab_name !== String(a.tab_index) ? a.tab_name : "");
    const titlePart = rawTitle && rawTitle.toLowerCase() !== progName.toLowerCase() && rawTitle.toLowerCase() !== a.space_name.toLowerCase() ? rawTitle : "";
    const meta = [progName, tabPart, titlePart, a.address, customVoice].filter(Boolean).join(" \u00b7 ");

    const rowMain = h_flex()
      .id(`ag-${a.address}`)
      .flex_shrink_0()
      .px(8)
      .py(6)
      .gap(6)
      .items_center()
      .rounded(7)
      .border(1)
      .cursor_pointer()
      .border_color(active ? t.accent : highlighted ? t.input : t.border)
      .bg(active ? t.selected : highlighted ? t.hover : t.surface)
      .hover((s) => s.bg(active ? t.selected : t.hover))
      .on_click((_e, cx) => this.toggleAgent(a.address, cx))
      .child(
        h_flex().flex_shrink_0().size(16).rounded(4).border(1).items_center().justify_center()
          .border_color(active ? t.accent : t.input).bg(active ? t.accent : t.background)
          .when(active, (el) => el.child(svg(ICON("check")).size(10).text_color(t.accent_foreground))),
      )
      .child(this.renderStatusGlyph(t, a.status))
      .when(Boolean(a.program?.icon), (el) =>
        el.child(a.program.tint ? svg(a.program.icon).size(13).flex_shrink_0().text_color(t.muted) : image(a.program.icon).size(13).flex_shrink_0()),
      )
      .child(
        v_flex().flex_1().min_w(0).gap(1)
          .child(
            h_flex().gap(5).items_center()
              .child(
                div().id(`tag-${a.address}`).flex_shrink_0().px(5).py(1).rounded(4).border(1).cursor_pointer()
                  .border_color(isEditing ? t.accent : t.border)
                  .bg(isEditing ? t.accent : t.raised)
                  .text_size(10).font_semibold()
                  .text_color(isEditing ? t.accent_foreground : t.foreground)
                  .tooltip("Edit voice callsign (leave blank to revert to auto)")
                  .on_click((_e, cx) => {
                    cx.stop_propagation();
                    this.startEditTag(a.address, cx);
                  })
                  .child(a.code ? `[${a.code}]` : "Tag"),
              )
              .child(
                div().truncate().text_size(12.5).when(active || a.isFocused, (d) => d.font_semibold()).text_color(t.foreground).child(a.space_name),
              )
              .when(a.isFocused, (el) =>
                el.child(
                  div().flex_shrink_0().px(5).py(1).rounded(4).bg(t.accent).text_size(9.5).font_semibold().text_color(t.accent_foreground).child("Focused"),
                ),
              ),
          )
          .child(div().truncate().text_size(11).text_color(t.muted).child(meta)),
      )
      .child(
        div().id(`target-${a.address}`).flex_shrink_0().px(6).py(2).rounded(5).border(1).cursor_pointer()
          .text_size(10.5).font_semibold()
          .border_color(isPinned ? t.accent : t.border)
          .bg(isPinned ? t.accent : t.raised)
          .text_color(isPinned ? t.accent_foreground : t.muted)
          .tooltip(isPinned ? "Pinned voice target. Click to unpin (return to Auto)" : `Pin ${a.space_name} as voice command target`)
          .hover((s) => s.bg(isPinned ? t.accent : t.hover))
          .on_click((_e, cx) => {
            cx.stop_propagation();
            this.togglePinTarget(a.address, cx);
          })
          .child("Target"),
      )
      .child(
        div().id(`jump-${a.address}`).flex_shrink_0().px(5).py(2).rounded(5).cursor_pointer()
          .text_size(10.5).text_color(t.dim)
          .tooltip(`Jump to ${a.space_name} (${a.address})`)
          .hover((s) => s.bg(t.raised).text_color(t.foreground))
          .on_click((_e, cx) => {
            cx.stop_propagation();
            this.close();
            run("agent.focus", { terminal: a.address });
          })
          .child("Focus"),
      );

    if (!isEditing) return rowMain;
    return v_flex().id(`ag-wrap-${a.address}`).flex_shrink_0().gap(4)
      .child(rowMain)
      .child(
        v_flex().px(8).py(5).gap(4).rounded(6).border(1).border_color(t.accent).bg(t.background)
          .child(
            h_flex().gap(6).items_center()
              .child(h_flex().flex_1().h(26).px(6).items_center().rounded(5).border(1).border_color(t.input).bg(t.surface)
                .child(Input.new(this.tagInput).w_full().h_full().text_size(11.5).text_color(t.foreground)))
              .child(div().id(`tag-save-${a.address}`).px(8).py(3).rounded(5).cursor_pointer().bg(t.solid).text_size(11).font_semibold().text_color(t.solid_foreground)
                .tooltip("Save callsign (empty reverts to auto)")
                .on_click((_e, cx) => {
                  cx.stop_propagation();
                  this.saveTag(a.address, this.tagInput.value(), cx);
                })
                .child("Save"))
              .child(div().id(`tag-cancel-${a.address}`).px(7).py(3).rounded(5).cursor_pointer().border(1).border_color(t.border).bg(t.surface).text_size(11).text_color(t.muted)
                .tooltip("Cancel editing callsign")
                .on_click((_e, cx) => {
                  cx.stop_propagation();
                  this.cancelEditTag(cx);
                })
                .child("Cancel")),
          )
          .when(Boolean(this.tagError), (el) => el.child(div().text_size(10.5).text_color(t.blocked).child(this.tagError))),
      );
  }

  render() {
    const t = theme();
    const sc = this.scope();
    const all = this.enrichedAgents();
    const filtered = this.filteredAgents();
    const voices = shared("voice-agent.voices") ?? {};
    const rawPinned = shared("voice-agent.command_target");
    const pinnedTarget = rawPinned && all.some((a) => a.address === rawPinned) ? rawPinned : null;
    const fAddr = this.focusedAddress();
    const activeCount = all.filter((a) => this.isAgentActive(a.address)).length;
    if (this.cursor >= filtered.length) this.cursor = Math.max(0, filtered.length - 1);

    const groups = [];
    const byMachine = new Map();
    for (const a of filtered) {
      const key = a.machine ?? "";
      if (!byMachine.has(key)) {
        const g = { key, label: a.machineLabel, remote: Boolean(a.machine), items: [] };
        byMachine.set(key, g);
        groups.push(g);
      }
      byMachine.get(key).items.push(a);
    }

    const pill = (id, on, label, tip, click) => div()
      .id(id)
      .flex_shrink_0()
      .px(9)
      .py(4)
      .rounded(11)
      .border(1)
      .cursor_pointer()
      .text_size(11.5)
      .when(Boolean(tip), (el) => el.tooltip(tip))
      .border_color(on ? t.accent : t.border)
      .bg(on ? t.accent : t.surface)
      .text_color(on ? t.accent_foreground : t.muted)
      .hover((s) => s.bg(on ? t.accent : t.hover))
      .on_click((_e, cx) => click(cx))
      .child(label);

    const actionBtn = (id, label, tip, click, disabled = false) => div()
      .id(id)
      .flex_shrink_0()
      .px(8)
      .py(3)
      .rounded(6)
      .border(1)
      .border_color(t.border)
      .bg(t.surface)
      .text_size(11)
      .text_color(disabled ? t.dim : t.foreground)
      .when(Boolean(tip), (el) => el.tooltip(tip))
      .when(disabled, (el) => el.opacity(0.45))
      .when(!disabled, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => click(cx)))
      .child(label);

    let flatIdx = 0;
    const rows = [];
    for (const grp of groups) {
      rows.push(
        h_flex()
          .id(`grp-${grp.key || "local"}`)
          .flex_shrink_0()
          .px(6)
          .pt(rows.length ? 8 : 2)
          .pb(2)
          .gap(6)
          .items_center()
          .text_size(10.5)
          .font_semibold()
          .text_color(t.dim)
          .child(svg(ICON(grp.remote ? "server" : "monitor")).size(11).flex_shrink_0().text_color(t.dim))
          .child(grp.label.toUpperCase()),
      );
      for (const a of grp.items) {
        const idx = flatIdx++;
        const active = this.isAgentActive(a.address);
        const highlighted = this.filter.trim().length > 0 && idx === this.cursor;
        rows.push(this.renderAgentRow(a, { t, active, highlighted, pinnedTarget, voices }));
      }
    }

    const summaryText = sc === "focused"
      ? (fAddr ? `Following focused (${all.find((a) => a.address === fAddr)?.space_name ?? fAddr})` : "Following focused (none focused)")
      : sc === "all"
        ? `All ${all.length} agents on`
        : `${activeCount} of ${all.length} on`;

    const extraEditH = this.editingTagAddr ? (this.tagError ? 58 : 42) : 0;
    const listHeight = Math.min(360, Math.max(96, groups.length * 26 + filtered.length * 48 + extraEditH + 12));

    return v_flex()
      .id("agents-picker")
      .track_focus(this.handle)
      .w(440)
      .p(12)
      .gap(8)
      .bg(t.popover)
      .text_size(12.5)
      .text_color(t.foreground)
      .on_key_down((e, cx) => {
        if (e.key === "escape") {
          if (this.editingTagAddr) this.cancelEditTag(cx);
          else this.close();
          cx.stop_propagation();
          return;
        }
        if (this.editingTagAddr || !filtered.length) return;
        if (e.key === "down") {
          this.cursor = (this.cursor + 1) % filtered.length;
          cx.stop_propagation();
          cx.notify();
        } else if (e.key === "up") {
          this.cursor = (this.cursor + filtered.length - 1) % filtered.length;
          cx.stop_propagation();
          cx.notify();
        }
      })
      .child(
        h_flex()
          .flex_shrink_0()
          .items_center()
          .gap(8)
          .child(div().flex_1().text_size(14).font_semibold().child("Agent Speech Routing"))
          .child(div().text_size(11).text_color(t.muted).child(summaryText))
          .child(
            div()
              .id("agents-done")
              .px(8)
              .py(3)
              .rounded(6)
              .cursor_pointer()
              .bg(t.solid)
              .text_size(11.5)
              .font_semibold()
              .text_color(t.solid_foreground)
              .on_click(() => this.close())
              .child("Done"),
          ),
      )
      .child(
        h_flex()
          .flex_shrink_0()
          .gap(6)
          .items_center()
          .children(SCOPES.map((s) => pill(`scope-${s.id}`, sc === s.id, s.label, s.tip, (cx) => this.setScope(s.id, cx)))),
      )
      .child(
        h_flex()
          .flex_shrink_0()
          .h(32)
          .px(8)
          .gap(7)
          .items_center()
          .rounded(7)
          .border(1)
          .border_color(t.input)
          .bg(t.background)
          .child(svg(ICON("search")).size(13).flex_shrink_0().text_color(t.dim))
          .child(Input.new(this.input).flex_1().h_full().text_size(12).text_color(t.foreground))
          .when(this.filter.length > 0, (el) =>
            el.child(
              div()
                .id("clear-search")
                .px(4)
                .cursor_pointer()
                .text_size(11)
                .text_color(t.dim)
                .hover((s) => s.text_color(t.foreground))
                .on_click((_e, cx) => {
                  this.input.set_value("");
                  this.filter = "";
                  cx.notify();
                })
                .child("\u2715"),
            ),
          ),
      )
      .child(
        h_flex()
          .flex_shrink_0()
          .gap(6)
          .items_center()
          .child(actionBtn("act-focused", "Only focused", "Enable only the currently focused agent", (cx) => this.onlyFocused(cx), !fAddr))
          .child(actionBtn("act-shown", this.filter.trim() ? `Enable shown (${filtered.length})` : "Enable all", "Turn on all listed agents", (cx) => this.selectShown(cx), filtered.length === 0))
          .child(actionBtn("act-clear", "Clear all", "Turn all agents off", (cx) => this.clearAll(cx), sc === "selected" && activeCount === 0))
          .when(Boolean(pinnedTarget), (el) =>
            el.child(actionBtn("act-auto-target", "Auto target", "Unpin voice command target and follow focused agent", (cx) => this.clearPinnedTarget(cx))),
          ),
      )
      .child(
        v_flex()
          .id("agents-scroll")
          .h(listHeight)
          .gap(4)
          .overflow_y_scrollbar()
          .when(rows.length === 0, (el) =>
            el.child(
              div()
                .p(16)
                .text_size(12)
                .text_color(t.dim)
                .child(all.length === 0 ? "No agents are running in Herdr." : `No agents match "${this.filter}".`),
            ),
          )
          .children(rows),
      );
  }
}
