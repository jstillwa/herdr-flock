#!/usr/bin/env node
// Offline, sanitized high-DPI screenshot generator for Herdr Team documentation.
// Uses the real herdr/mods/team/views/*.js renderers + tests/_herdr_loader.mjs
// and renders via headless Chrome at 1440x900 @2x (2880x1800 Retina PNGs).

import path from "node:path";
import { fileURLToPath } from "node:url";
import { renderScreenshots, resolveChromeBin } from "./screenshots/renderer.mjs";
import { assertSanitized, loadLeakConfig, sanitizeText } from "./screenshots/sanitize.mjs";
import { buildShot6LoadTeam, buildShot8CreateTemp } from "./screenshots/shots/overlays.mjs";
import {
  buildShot1RoomBeadDrawer,
  buildShot2RoomAgentDrawer,
  buildShot9Shepherd,
  buildShot12SpacesQuickLaunch,
} from "./screenshots/shots/room.mjs";
import { buildShot5AgentsStudio, buildShot7Config, buildShot10Automations } from "./screenshots/shots/studio_config.mjs";
import { buildShot3Board, buildShot4Inbox, buildShot11Overview } from "./screenshots/shots/work.mjs";

export const SHOTS = [
  { name: "room-bead-drawer.png", build: buildShot1RoomBeadDrawer },
  { name: "room-agent-drawer.png", build: buildShot2RoomAgentDrawer },
  { name: "board.png", build: buildShot3Board },
  { name: "inbox.png", build: buildShot4Inbox },
  { name: "agents-studio.png", build: buildShot5AgentsStudio },
  { name: "load-team.png", build: buildShot6LoadTeam },
  { name: "config.png", build: buildShot7Config },
  { name: "create-temp.png", build: buildShot8CreateTemp },
  { name: "shepherd.png", build: buildShot9Shepherd },
  { name: "automations.png", build: buildShot10Automations },
  { name: "overview.png", build: buildShot11Overview },
  { name: "spaces-quick-launch.png", build: buildShot12SpacesQuickLaunch },
];

export function main() {
  renderScreenshots(SHOTS);
}

export { assertSanitized, loadLeakConfig, resolveChromeBin, sanitizeText };

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
