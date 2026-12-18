# Herdr Flock

Herdr Flock is a multi-machine workspace for teams of coding agents. It runs Claude Code, Codex, Pi, Antigravity (`agy`), and OpenCode across local and remote `hc` hosts. A collapsible sidebar groups your agents under their Team Leads with 2-line status cards, filters, and a quick-launch icon rail. The main stage switches between a live Room, a dedicated Shells room, and full-width views for Overview, Board, Inbox, Automations, Memory, Temps, Timeline, Studio, and Config.

![Herdr Flock](preview.png)

## What you see

The window runs frameless (`titlebar: "none"`, `background: "canvas"`). A 1px `border` divider splits it into a left sidebar and a right stage column over a 28px status bar.

### Sidebar (280px wide, resizable 220-420px, `chrome` fill)

- **Drag header (44px tall).** Shows the app mark, **Herdr Team** title, Search (Omnibar), and Refresh icon buttons. On macOS, it leaves a 34px top inset for traffic lights at `[12, 16]`.
- **Icon rail (2 compact rows).** Switches between Room, Shells, Overview, Board, Inbox, Automations, Memory, Temps, Timeline, Studio, Config, and Shepherd. Live counts sit on each icon, and Inbox turns red when **Needs Human** items wait.
- **Launch bar.** A joined split button (`#team-add-agent-split`) pairs **+ Add agent** with a 28px **Spaces** quick-launcher trigger (`#team-btn-spaces-launcher`, separated by a 1px border) beside **Load team**.
- **Filter strip.** Holds a live search box, status pills (`All`, `Attention`, `Working`, `Idle`), and scope pills (`All`, `Managed`, `Leads`, `Unmanaged`). Host pills appear when multiple machines run, beside `Project` and `Views` dropdowns.
- **Agents list.** Scrolls sorted by Herdr layout order or `Attention first`, with optional **By space** grouping (including `A-Z` / `Activity` space sorting, **Collapse teams**, right-click space headers, and a collapsed `Other open spaces (N)` footer paged 15 rows at a time). Each card uses two compact lines. Line 1 shows the name, a collapsed Lead `[> N]` or `[v N]` chip, and the status badge or spinner. Line 2 shows the host, project or role chips, the active bead ID and short title, and a `dispatch: queued` pill when messages wait. Child workers nest under their Lead.

### Stage Column (`weight: 1`) and Status Bar (28px tall)

- **Room (`room-stage`, default active view).**
  - **Room header (74px tall, `window_drag: true`).** The top row shows the agent's name, host, role/project badges, model/harness, live status pill, Budget Radar (`turns . minutes . work-hours`), active bead link, and **Drawer** toggle. On Windows and Linux (`window()?.buttons`), native-style Minimize, Maximize/Restore, and Close buttons sit at the far right. The bottom row (`#room-tabs-bar`) shows the agent tab (`#room-tab-agent`), companion shell tabs with close buttons, and **`+ Shell`**.
  - **Room body (`8px` padding and gap).** The left column stacks the live PTY (`background` fill, `10px` radius, `1px` `border`, `terminal_padding: [14, 12]`) above the **Room Composer (82px tall)**. The composer holds a collapsible queued-message strip (`Deliver now`, `Cancel`), `Send` / `Steer` toggle, `to: <agent>` pill, text input, and Send button.
  - **Room Drawer (340px wide, resizable 280-520px).** Switches across three tabs. **Bead** shows the description, Git Diff Summary, thread, comments, and Complete / Approve & Close / Review & Merge buttons. **Overview** shows the cached or live Task/Done/Now summary and Session Journal. **Agent** shows the profile editor, permissions, handoff/memory, and an open-shell button.
- **Shells (`shells-stage`).** A 44px drag header (`+ Agent`, Links toggle, caption buttons) sits above a master-detail view. A 260px (200-420px) searchable shell list sits on the left. The right side holds the live terminal PTY (or exited status card) over a hidden 170px linked-agents tray.
- **Panels (`panel-stage`).** A 44px drag header sits over a full-weight panel body. It hosts **Overview** (2-column summary grid), **Board** (`Ready`, `In Progress`, `Awaiting merge`, `Needs You`, `Backlog / Blocked by deps`, `Done`, Jira import, Runbooks), and **Inbox** (operator-only **Needs Human** prompts, `team ask` questions with `Peek`/`Open Room`/`Tail`, held webhooks, Shepherd proposals, opt-in **Fleet** alerts, **Everyone** feed, and 1-click copy buttons). It also hosts **Automations** (Schedules, Rules, Webhooks, Chains), **Memory**, **Temps**, **Timeline**, **Agents & Teams Studio**, and **Config** (including in-app Updates).
- **Bottom status bar (28px tall).** Uses the shipped `workspace-status` mod to show layout name, connectivity, and host count.

## How it behaves

### Live agent states

- **Needs you** (`blocked` badge). The agent waits on a prompt or `team ask` question. It appears in Inbox **Needs Human** and floats to the top under `Attention first`.
- **Working** (`working` spinner). The agent is running a turn.
- **Subagents (N)** (accent indicator). The agent has child runs in flight.
- **Waiting** (`working` dot). The agent waits on a queued dispatch, dependency, or reply.
- **Done (unread)** (`done` green dot). The agent finished while unfocused. Viewing it clears the state to **Idle**.
- **Idle** (`idle` hollow dot). The agent is ready for work.
- **Orphaned** (warning badge on Leads). The Lead exited while workers still run. Right-click offers **Restart lead** with optional conversation resume.

### Clicks, hovers, and keys

- **Selecting an agent.** Clicking a Sidebar card switches to `room-stage`, focuses its PTY (`layout.select` before `agent.focus`), and clears any active shell tab. Ctrl/Cmd-clicking cards selects multiple agents for **Batch Steer**.
- **Companion shells.** Clicking **`+ Shell`** in `#room-tabs-bar` opens a shell in the agent's worktree, repo, or cwd on that host without leaving Room. Flock labels it (`team.shell=1`, `team.parent=<owner>`) and shows it in `room-terminal`. Header, Composer, Drawer, and Sidebar stay anchored to the owning agent. Running a command inside the shell never steals focus back to the chat.
- **Context menus.** Right-clicking a Sidebar card or Room header opens actions to Rename terminal, Clone agent, Clone team, Switch harness, Restart & resume, Move to host, Move team to host, Collapse/Expand team, Send `/exit`, or Stop.
- **Terminal links.** Clicking a `localhost` URL in a remote terminal runs `port-forward` to open an SSH tunnel and browser tab. Clicking a file path in a remote terminal opens `remote-files` in an 840x640 window to view, edit, download, or upload the file.
- **Space quick-launch.** The Spaces popup, the `space-menu` popup (right-click a space header, `...` in the popup, or **+ Agent** in the Shells header), and the Omnibar `tab [shell|HARNESS] [SPACE]` verb reach every open Herdr Space. Clicking a space resumes its active tab without starting a process. **+ Shell** and installed agents from `knownAgents()` open unmanaged tabs through `tab.new` with `focus: false` (never `space.new`), and the new terminal is focused only when it appears alone and the operator has not moved on. **Managed Flock** rows open Spawn Agent, Load Team, or Create Temp bound to the space, which pass `--space [MACHINE]/[SPACE_ID]` to the `team` CLI.
- **Hover tooltips.** Every button, badge, and status pill shows a short tooltip describing its action or detail.
- **Command Palette & keys.** The mod registers 40 palette commands (`team.omnibar`, `team.next-attention`, `team.focus`, `team.focus-lead`, `team.shepherd`, `team.spawn`, `team.load-team`, `team.runbook`, `team.new-task`, `team.refresh`, view jumps, saved views `1`-`3`, `team.batch-steer`, `team.escalation-rules`, `team.attention-window`, `team.group-by-space`, `team.spaces-launcher`, `team.sort-spaces-az`, `team.sort-spaces-activity`, `team.toggle-collapse-teams`, `team.upgrade`). In Inbox **Needs Human**, `j`/`k` navigates cards, `1`-`9` toggles options, `a` runs the primary approve/answer action, `r` opens reply/reject/request-changes, `s` snoozes, `f` toggles Focus mode, `Enter` opens/submits, and `Esc` blurs or cancels.
- **Live sync.** The mod streams `team-hub` Server-Sent Events (`GET /events`) with 150ms burst coalescing and `GET /snapshot` (`ETag` / `304`). When SSE drops, it polls every 15s, or every 5s while degraded. Mutations apply optimistically and roll back with an inline error on failure.

## Built from

- **Layout (`layouts/team.json`).**
  - Root `row`: `id: "root"`, `titlebar: "none"`, `traffic_lights: [12, 16]`, `background: "canvas"`, `divider: 1px border`, `terminal_padding: [14, 12]`, `link_handlers: ["port-forward", "remote-files"]`, `preview: "layouts/team.svg"`.
  - Left `column` (`sidebar`, `280px`, min `220`, max `420`, `chrome`): `sidebar-top` (`44px`, `window_drag: true`, `role: "sidebar-top"`) over `team-sidebar` (`weight: 1`, `role: "sidebar"`, `noHeader: true`).
  - Right `column` (`stage-col`): `stack` (`team-stage`, active `"room-stage"`) over `status` (`28px`, shipped `workspace-status` mod).
  - `room-stage` (`column`): `room-header` (`74px`, `window_drag: true`, `role: "room-header"`) over `room-body` (`row`, `8px` gap/padding). Inside `room-body`, `room-main` stacks `room-terminal` (`{ agent: "focused" }`) over `room-composer` (`82px`, `role: "room-composer"`), beside `room-drawer` (`340px`, min `280`, max `520`, `role: "room-drawer"`).
  - `shells-stage` (`column`): `shells-header` (`44px`, `window_drag: true`, `role: "shells-header"`) over `shells-body` (`row`, `8px` gap/padding). Inside `shells-body`, `shells-list` (`260px`, min `200`, max `420`, `role: "shells-list"`) sits left of `shells-main`, which stacks `shells-terminal-stack` (`shells-terminal` `{ agent: "focused" }` or `shells-status` `role: "shells-status"`) over hidden `shells-links` (`170px`, `role: "shells-links"`).
  - `panel-stage` (`column`): `panel-header` (`44px`, `window_drag: true`, `role: "panel-header"`) over `panel` (`weight: 1`, `role: "panel"`).
- **Mods (`mods/`).**
  - `mods/team/`: Multi-role GPUI mod (`place: "none"`, `focusable: true`, 40 palette commands) serving all 11 layout roles plus overlays (`spawn`, `load-team`, `runbook`, `new-task`, `bead-detail`, `review-cockpit`, `move-agent`, `restart-lead`, `omnibar`, `agent-menu`, `bead-menu`, `import-jira`, `attention-window`, `escalation-rules`, `upgrade`, `space-menu`).
  - `mods/port-forward/`: URL link handler (`link.js`, `logic.js`, `forward.py`, `forward.ps1`) matching `localhost`, `127.0.0.1`, and `[::1]`.
  - `mods/remote-files/`: File link handler (`link.js`) and `840x640` window file viewer/editor (`main.js`, `body_views.js`, `transfer.js`, `paths.js`, `ui_parts.js`).
  - Shipped Herdr mod: `workspace-status` (28px bottom bar).
- **Herdr APIs & commands.**
  - Live data: `spaces()`, `panes()`, `agents()`, `terminals()`, `machines()`, `focused()`, `theme()`, `settings()`, `window()`, `props()`, `shared()`, `setShared()`, `checking()`, `home()`, `appHome()`, `localStorage`, `nextCommand()`.
  - Commands: `layout.select`, `layout.hide`, `layout.show`, `agent.focus`, `space.new`, `tab.new`, `space.rename`, `tab.rename`, `terminal.kill`, `window.minimize`, `window.maximize`, `window.close`.
  - Host helpers: `knownAgents()` (installed agent harnesses per machine), `openOverlay()`, `closeOverlay()`, `notify()`, `playSound()`, `pickFolder()`, `pickFiles()`, `readTextFile()`, `writeTextFile()`, `hc()`, `exec()`, `fetch()`.
- **External programs & art.**
  - Runs `hc` (`ls`, `get`, `label`, `send`, `read`, `exec`) for live terminals across hosts.
  - Connects to `herdr-team` (`team` CLI and `team-hub` on port `8421`) and `bd serve` (port `8420`) configured in `~/.config/herdr-team/config.toml`.
  - Uses 28 monochrome SVG icons in `mods/team/icons/` plus `layouts/team.svg`.

## Watch out

- **Backend dependency.** Install the Python `herdr-team` package (`uv tool install --editable .`) and run `team-hub` and `bd serve` for full orchestration. Without them, Sidebar terminals and Shells still work via `hc`, while Board, Inbox, Studio, Automations, and Composer queue actions show an offline banner with Retry.
- **QuickJS render budget.** Never call `.set_value()`, `setShared()`, `run()`, `hc()`, or `fetch()` synchronously inside `render()`. Retain `InputState`, `TextareaState`, and `EditorState` in `init()`. Hydrate inputs in `cx.spawn` and cache `getFleetIndexes` by direct state references so large fleets do not hit QuickJS timeouts.
- **Explicit height in popups.** Auto-height `flex_1().min_h(0)` scroll lists collapse to `0px` inside `Popup.new(...)` and `kind: "popup"` overlays. Set an explicit pixel `.h(listHeight)` on every popup list.
- **`ShellFetch` timeouts.** `fetch()` and `resp.text()` have no built-in timeout or `AbortSignal`. Race every call against `asyncCx.sleep` (15s GET timeout, 1 fast retry on transient network/502-504 errors, 2-strike offline debounce). Never share SSE's `streamCx.sleep` with foreground refreshes.
- **Local `space.new` host.** In Herdr 0.1.20+, omitting `machine` in `run("space.new", ...)` inherits the focused remote machine. Pass `machine: ""` and `focus: false` for local shells.
- **Companion shell liveness.** Running `node`, `vim`, or `pytest` inside a companion shell flips `term.program.shell` to `false`. Check `term.state !== "finished"` with a 2-tick missing-terminal grace window. Tag spawned shells with `team.shell=1` and `team.parent=<owner>`, and never steal focus while `team.composer_focused` is true.
- **`hc ls` omits labels.** `hc ls --all --json` does not return terminal `labels`. Filter with `--label key=value` or call `hc get <addr> --json`.
- **Frameless drag headers.** Stop `mouse_down:left` propagation on every button inside `window_drag` blocks. Set hover colors directly on `svg()` children because parent `.hover().text_color(...)` does not tint child SVGs.
- **Checking mode.** `herdr-app check` runs `init()` and `render()` for real. Guard all timers, `hc`, `exec`, `fetch`, and `writeTextFile` calls with `if (checking()) return;`.

## Done when

- `herdr-app check` exits `0` with zero warnings on `mods/team`, `mods/port-forward`, and `mods/remote-files`.
- `layout.switch { name: "team" }` renders the 280px Sidebar, 74px Room header with `#room-tabs-bar`, live `room-terminal`, 82px Room Composer, 340px 3-tab Room Drawer, and 28px status bar cleanly.
- Clicking an agent card focuses its PTY in `room-stage` (`layout.select` before `agent.focus`), updates Room chrome, and highlights only that card in Sidebar.
- Clicking **`+ Shell`** opens a companion shell in the agent's folder inside Room, keeps Header/Composer/Drawer/Sidebar anchored to the owning agent, and keeps focus when a foreground command runs.
- Every view (Room, Shells, Overview, Board, Inbox, Automations, Memory, Temps, Timeline, Studio, Config) renders cleanly, remote `localhost` clicks trigger `port-forward`, and remote file clicks open `remote-files`.
- With `team-hub` and `bd serve` running, `team doctor` reports matching CLI, hub, and mod versions and SSE updates arrive without false offline flashes.
