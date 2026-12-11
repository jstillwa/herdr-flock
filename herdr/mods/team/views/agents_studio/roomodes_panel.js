// Roo Code .roomodes YAML import/export handlers and editor panel.

import { div } from "gpui-kit";
import { v_flex, h_flex, Editor } from "gpui-base";
import { checking } from "herdr";
import { HARNESSES } from "../../constants.js";
import { btn, pill, fieldLabel, inputBox, runBusy } from "../ui.js";
import { loadAgentIntoEditor } from "../agent_editor.js";

export function openExportRoomodes(view, cx) {
  const st = view.studio;
  if (!st) return;
  runBusy(cx, st, async (_asyncCx, sleepOpts) => {
    const res = await view.client.exportRoomodes(sleepOpts);
    const yaml = String(res?.yaml || "");
    st.roomodesYaml = yaml;
    st.roomodesEditor.set_value(yaml);
    st.roomodesMode = "export";
  });
}

export function submitImportRoomodes(view, cx) {
  if (checking()) return;
  const st = view.studio;
  if (!st || st.busy) return;
  const yamlText = st.roomodesEditor ? st.roomodesEditor.value() : st.roomodesYaml;
  if (!yamlText.trim()) {
    st.error = "Paste .roomodes YAML before importing";
    cx.notify();
    return;
  }
  const model = (st.roomodesModel || "sonnet").trim() || "sonnet";
  runBusy(cx, st, async (_asyncCx, sleepOpts) => {
    const res = await view.client.importRoomodes(
      yamlText,
      st.roomodesHarness || "claude",
      model,
      sleepOpts,
    );
    const imported = Array.isArray(res?.imported) ? res.imported : [];
    const items = Array.isArray(res?.items) ? res.items : [];
    st.status = `Imported ${imported.length} agent(s) (${imported.join(", ") || "none"}) & synced`;
    st.roomodesMode = "";
    if (items.length > 0) {
      st.selectedAgentSlug = items[0].slug;
      loadAgentIntoEditor(view, items[0], false);
    }
    view.bumpRefresh();
  });
}

export function renderRoomodesPanel(view, t, state) {
  const st = view.studio;
  const isImport = st.roomodesMode === "import";
  const hubDown = !state.hubOnline;

  return v_flex()
    .id("studio-roomodes-panel")
    .flex_1()
    .min_h(0)
    .p(14)
    .gap(10)
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(
          div()
            .text_size(13.5)
            .font_semibold()
            .child(isImport ? "Import Roo Code .roomodes YAML" : "Export Roo Code .roomodes YAML"),
        )
        .child(div().flex_1())
        .when(!isImport, (el) =>
          el.child(
            btn(t, "studio-roomodes-copy", "Copy YAML", {
              primary: true,
              h: 28,
              tooltip: "Copy exported .roomodes YAML to clipboard",
              onClick: (_e, evCx) => {
                const txt = st.roomodesEditor ? st.roomodesEditor.value() : st.roomodesYaml;
                evCx.write_to_clipboard(txt);
                st.status = "Copied .roomodes YAML to clipboard";
                evCx.notify();
              },
            }),
          ),
        )
        .when(isImport, (el) =>
          el.child(
            btn(t, "studio-roomodes-submit", st.busy ? "Importing..." : "Import & Sync", {
              primary: true,
              disabled: hubDown || st.busy,
              h: 28,
              tooltip: "Import YAML modes as agent profiles and sync to disk",
              onClick: (_e, evCx) => submitImportRoomodes(view, evCx),
            }),
          ),
        )
        .child(
          btn(t, "studio-roomodes-close", "Close", {
            h: 28,
            tooltip: "Close .roomodes panel and return to agent editor",
            onClick: (_e, evCx) => {
              st.roomodesMode = "";
              evCx.notify();
            },
          }),
        ),
    )
    .when(isImport, (el) =>
      el.child(
        h_flex()
          .gap(16)
          .items_center()
          .child(
            h_flex()
              .gap(5)
              .items_center()
              .child(fieldLabel(t, "DEFAULT HARNESS", { size: 11 }))
              .children(
                HARNESSES.map((h) =>
                  pill(t, `studio-roomodes-har-${h}`, h, st.roomodesHarness === h, (_e, evCx) => {
                    st.roomodesHarness = h;
                    evCx.notify();
                  }, { tooltip: `Use ${h} as default harness for imported agents` }),
                ),
              ),
          )
          .child(
            h_flex()
              .w(240)
              .gap(6)
              .items_center()
              .child(fieldLabel(t, "DEFAULT MODEL", { size: 11 }))
              .child(div().flex_1().child(inputBox(t, "studio-roomodes-model", st.roomodesModelInput, { height: 28 }))),
          ),
      ),
    )
    .child(
      div()
        .id("studio-roomodes-editor-wrap")
        .flex_1()
        .min_h(340)
        .w_full()
        .rounded(7)
        .overflow_hidden()
        .border_1()
        .border_color(t.border)
        .bg(t.background)
        .child(Editor.new(st.roomodesEditor).size_full()),
    );
}
