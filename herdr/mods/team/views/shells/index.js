// Shells room barrel exporting state initializers, renderers, data helpers, and actions.

import { initShellsListState, renderShellsList } from "./list.js";
import { initShellsHeaderState, renderShellsHeader } from "./header.js";
import { initShellsLinksState, renderShellsLinks } from "./links.js";
import { initShellsStatusState, renderShellsStatus } from "./status_pane.js";

export * from "./data.js";
export * from "./actions.js";
export {
  initShellsListState,
  renderShellsList,
  initShellsHeaderState,
  renderShellsHeader,
  initShellsLinksState,
  renderShellsLinks,
  initShellsStatusState,
  renderShellsStatus,
};

export function initShellsState(view) {
  initShellsListState(view);
  initShellsHeaderState(view);
  initShellsLinksState(view);
  initShellsStatusState(view);
}
