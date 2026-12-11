// Terminal link handler for remote file paths (Cmd/Ctrl-click in remote terminals).

import { checking, openOverlay } from "herdr";
import { resolveRemoteLinkPath, validateRemoteMachine } from "./paths.js";

export function buildViewerProps(click, resolved) {
  const source = click?.source || {};
  const link = click?.link || {};
  return {
    machine: String(source.machine || ""),
    path: resolved.path,
    raw: typeof link.raw === "string" ? link.raw : "",
    cwd: typeof source.cwd === "string" ? source.cwd : null,
    terminal: typeof source.terminal === "string" ? source.terminal : null,
    line: resolved.line,
    column: resolved.column,
  };
}

export async function handleLink(click) {
  if (checking()) return "pass";
  if (!click || click.link?.kind !== "file") return "pass";

  const machineCheck = validateRemoteMachine(click.source?.machine);
  if (!machineCheck.ok) {
    // Local terminal (machine is null) or invalid machine passes to native opener.
    return "pass";
  }

  const resolved = resolveRemoteLinkPath(click.link, click.source);
  if (!resolved.path) return "pass";

  openOverlay({
    mod: "remote-files",
    kind: "window",
    key: "remote-files",
    width: 840,
    height: 640,
    props: buildViewerProps(click, resolved),
  });
  return "handled";
}
