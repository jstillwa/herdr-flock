// Overlap banner, file list sidebar, and clickable hunk diff pane for the Review & Merge cockpit.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { btn, fieldLabel } from "../ui.js";

const INITIAL_MAX_LINES = 220;

export function renderOverlapBanner(t, preview) {
  const overlaps = Array.isArray(preview?.overlaps) ? preview.overlaps : [];
  if (overlaps.length === 0) return null;
  const grouped = [];
  const seen = new Set();
  for (const ovItem of overlaps) {
    const key = `${ovItem.file}::${ovItem.run_id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const owner = ovItem.bead_id || ovItem.run_id || "other run";
    const where = ovItem.dirty ? "dirty" : "modified";
    const agent = ovItem.agent ? ` (${ovItem.agent})` : "";
    grouped.push(`${ovItem.file} also ${where} in ${owner}${agent}`);
  }
  return v_flex()
    .id("ov-cockpit-overlaps")
    .flex_none()
    .p(8)
    .gap(3)
    .rounded(6)
    .bg(t.working + "1A")
    .border_1()
    .border_color(t.working + "66")
    .child(
      div()
        .text_size(11)
        .font_semibold()
        .text_color(t.working)
        .child(`Cross-worktree overlap (${grouped.length})`),
    )
    .children(
      grouped.slice(0, 4).map((line, idx) =>
        div()
          .id(`ov-cockpit-overlap-${idx}`)
          .text_size(10.5)
          .text_color(t.foreground)
          .truncate()
          .child(`overlap: ${line}`),
      ),
    )
    .when(Boolean(preview?.integration_suggestion), (el) =>
      el.child(
        div()
          .id("ov-cockpit-integration-order")
          .text_size(10.5)
          .text_color(t.muted)
          .child(preview.integration_suggestion),
      ),
    );
}

export function renderFilesSidebar(t, ov, parsedDiff, overlapFiles) {
  const files = parsedDiff?.files || [];
  const allActive = !ov.selectedFile || ov.selectedFile === "__all__";
  return v_flex()
    .id("ov-cockpit-files-pane")
    .w(230)
    .flex_none()
    .h_full()
    .min_h(0)
    .rounded(7)
    .border_1()
    .border_color(t.border)
    .bg(t.surface)
    .child(
      h_flex()
        .flex_none()
        .px(9)
        .py(7)
        .justify_between()
        .items_center()
        .border_b(1)
        .border_color(t.border)
        .child(fieldLabel(t, `FILES (${files.length})`, { size: 10.5 }))
        .when(Boolean(parsedDiff), (el) =>
          el.child(
            div()
              .text_size(10)
              .text_color(t.muted)
              .child(`+${parsedDiff.totalInsertions} -${parsedDiff.totalDeletions}`),
          ),
        ),
    )
    .child(
      v_flex()
        .id("ov-cockpit-files-scroll")
        .flex_1()
        .min_h(0)
        .p(6)
        .gap(3)
        .overflow_y_scrollbar()
        .when(files.length > 1, (el) =>
          el.child(
            h_flex()
              .id("ov-cockpit-file-all")
              .px(7)
              .py(5)
              .rounded(5)
              .bg(allActive ? t.selected : t.background)
              .border_1()
              .border_color(allActive ? t.accent : t.border)
              .text_size(11)
              .font_medium()
              .text_color(allActive ? t.foreground : t.muted)
              .tooltip("Show hunks for all changed files")
              .cursor_pointer()
              .on_click((_e, evCx) => {
                ov.selectedFile = "__all__";
                ov.showAllLines = false;
                evCx.notify();
              })
              .child(`All files (${files.length})`),
          ),
        )
        .children(
          files.map((f, idx) => {
            const active = ov.selectedFile === f.path;
            const hasOverlap = overlapFiles.has(f.path);
            const statCol = f.status === "A" ? t.done : (f.status === "D" ? t.blocked : t.accent);
            return h_flex()
              .id(`ov-cockpit-file-${idx}`)
              .px(7)
              .py(5)
              .gap(5)
              .items_center()
              .rounded(5)
              .when(active, (el) => el.bg(t.selected).border_1().border_color(t.accent))
              .tooltip(`View hunks for ${f.path}${f.dirty ? " (dirty in worktree)" : ""}${hasOverlap ? " (cross-worktree overlap)" : ""}`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover))
              .on_click((_e, evCx) => {
                ov.selectedFile = f.path;
                ov.showAllLines = false;
                if (ov.selectedLine && ov.selectedLine.file !== f.path) {
                  ov.selectedLine = null;
                }
                evCx.notify();
              })
              .child(
                div()
                  .flex_none()
                  .text_size(10)
                  .font_semibold()
                  .text_color(statCol)
                  .child(f.status || "M"),
              )
              .child(
                div()
                  .flex_1()
                  .min_w(0)
                  .truncate()
                  .text_size(11)
                  .text_color(active ? t.foreground : t.muted)
                  .child(f.path),
              )
              .when(Boolean(f.dirty), (d) =>
                d.child(div().flex_none().text_size(10).text_color(t.working).child("*")),
              )
              .when(hasOverlap, (d) =>
                d.child(div().flex_none().text_size(10).font_semibold().text_color(t.blocked).child("!")),
              )
              .child(
                div()
                  .flex_none()
                  .text_size(9.5)
                  .text_color(t.dim)
                  .child(`+${f.insertions}/-${f.deletions}`),
              );
          }),
        ),
    );
}

export function renderHunkDiffPane(t, ov, parsedDiff) {
  const files = parsedDiff?.files || [];
  const visibleFiles = (!ov.selectedFile || ov.selectedFile === "__all__")
    ? files
    : files.filter((f) => f.path === ov.selectedFile);

  const flatRows = [];
  for (let fi = 0; fi < visibleFiles.length; fi += 1) {
    const f = visibleFiles[fi];
    flatRows.push({ type: "file", file: f, key: `f-${fi}` });
    if (f.binary) {
      flatRows.push({ type: "note", text: "Binary file differs.", key: `bin-${fi}` });
      continue;
    }
    if (f.hunks.length === 0) {
      flatRows.push({ type: "note", text: f.dirty ? "Untracked or uncommitted file (no committed hunk)." : "No text hunks.", key: `empty-${fi}` });
      continue;
    }
    for (let hi = 0; hi < f.hunks.length; hi += 1) {
      const h = f.hunks[hi];
      flatRows.push({ type: "hunk", header: h.header, key: `h-${fi}-${hi}` });
      for (let li = 0; li < h.lines.length; li += 1) {
        flatRows.push({ type: "line", file: f.path, line: h.lines[li], key: `l-${fi}-${hi}-${li}` });
      }
    }
  }

  const maxRows = ov.showAllLines ? flatRows.length : INITIAL_MAX_LINES;
  const shownRows = flatRows.slice(0, maxRows);
  const hasMore = flatRows.length > maxRows;

  return v_flex()
    .id("ov-cockpit-hunks-pane")
    .flex_1()
    .min_w(0)
    .h_full()
    .min_h(0)
    .rounded(7)
    .border_1()
    .border_color(t.border)
    .bg(t.background)
    .child(
      h_flex()
        .flex_none()
        .px(10)
        .py(7)
        .justify_between()
        .items_center()
        .bg(t.surface)
        .border_b(1)
        .border_color(t.border)
        .child(
          div()
            .text_size(11)
            .font_semibold()
            .text_color(t.foreground)
            .truncate()
            .child(
              !ov.selectedFile || ov.selectedFile === "__all__"
                ? "All changed files"
                : ov.selectedFile,
            ),
        )
        .child(
          div()
            .text_size(10)
            .text_color(t.dim)
            .child("Click any line to comment & steer"),
        ),
    )
    .child(
      v_flex()
        .id("ov-cockpit-hunks-scroll")
        .flex_1()
        .min_h(0)
        .p(6)
        .gap(1)
        .overflow_y_scrollbar()
        .when(Boolean(ov.loadingDiff), (el) =>
          el.child(div().p(8).text_size(11.5).text_color(t.dim).child("Loading git diff...")),
        )
        .when(!ov.loadingDiff && Boolean(ov.diffError), (el) =>
          el.child(div().p(8).text_size(11.5).text_color(t.blocked).child(ov.diffError)),
        )
        .when(!ov.loadingDiff && !ov.diffError && flatRows.length === 0, (el) =>
          el.child(div().p(8).text_size(11.5).text_color(t.dim).child("No diff hunks found.")),
        )
        .children(
          shownRows.map((row) => {
            if (row.type === "file") {
              return div()
                .id(`ov-cockpit-hdr-${row.key}`)
                .mt(4)
                .px(6)
                .py(3)
                .rounded(4)
                .bg(t.surface)
                .text_size(10.5)
                .font_semibold()
                .text_color(t.foreground)
                .child(`${row.file.path} (+${row.file.insertions} -${row.file.deletions})`);
            }
            if (row.type === "note") {
              return div()
                .id(`ov-cockpit-note-${row.key}`)
                .px(6)
                .py(3)
                .text_size(10.5)
                .text_color(t.dim)
                .child(row.text);
            }
            if (row.type === "hunk") {
              return div()
                .id(`ov-cockpit-hunk-${row.key}`)
                .px(6)
                .py(2)
                .bg(t.accent + "14")
                .text_size(10.5)
                .font_medium()
                .text_color(t.accent)
                .truncate()
                .child(row.header);
            }
            const ln = row.line;
            const isSelected = Boolean(
              ov.selectedLine &&
              ov.selectedLine.file === row.file &&
              ov.selectedLine.lineNum === ln.lineNum &&
              ov.selectedLine.kind === ln.kind &&
              ov.selectedLine.text === ln.text,
            );
            const lineCol = ln.kind === "add"
              ? t.done
              : (ln.kind === "del" ? t.blocked : t.muted);
            const rowBg = isSelected
              ? t.selected
              : (ln.kind === "add" ? t.done + "0D" : (ln.kind === "del" ? t.blocked + "0D" : t.background));
            const numLabel = ln.lineNum != null ? String(ln.lineNum).padStart(4, " ") : "    ";
            return h_flex()
              .id(`ov-cockpit-line-${row.key}`)
              .px(5)
              .py(1)
              .gap(6)
              .items_center()
              .rounded(3)
              .bg(rowBg)
              .when(isSelected, (el) => el.border_1().border_color(t.accent))
              .tooltip(`Select ${row.file}:${ln.lineNum ?? "?"} to comment and steer`)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover))
              .on_click((_e, evCx) => {
                ov.selectedLine = {
                  file: row.file,
                  lineNum: ln.lineNum,
                  oldLine: ln.oldLine,
                  newLine: ln.newLine,
                  kind: ln.kind,
                  text: ln.text,
                };
                ov.lineCommentInput.focus();
                evCx.notify();
              })
              .child(div().w(34).flex_none().text_size(10).text_color(t.dim).child(numLabel))
              .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(lineCol).child(ln.raw || " "));
          }),
        )
        .when(hasMore || Boolean(ov.diffBundle?.truncated), (el) =>
          el.child(
            h_flex()
              .p(6)
              .gap(8)
              .items_center()
              .when(hasMore, (inner) =>
                inner.child(
                  btn(t, "ov-cockpit-show-all", `Show all ${flatRows.length} lines`, {
                    px: 8,
                    py: 3,
                    textSize: 10.5,
                    tooltip: "Render remaining diff lines",
                    onClick: (_e, evCx) => {
                      ov.showAllLines = true;
                      evCx.notify();
                    },
                  }),
                ),
              )
              .when(Boolean(ov.diffBundle?.truncated), (inner) =>
                inner.child(
                  div().text_size(10).text_color(t.dim).child("(Diff truncated at 2 MiB output cap)"),
                ),
              ),
          ),
        ),
    );
}
