# herdr-flock User Guide

This guide explains every view and workflow in the Herdr Desktop `team` layout (`herdr/layouts/team.json`). It also covers the companion `team` CLI workflows.

## 1. Sidebar and Navigation

The left sidebar holds the status bar, view list, launch buttons, filters, and live agent tree.

### Top Bar, Window Chrome, Refresh Reliability, and Offline Banner

- **Frameless Window Drag and Caption Controls**: `herdr/layouts/team.json` runs with `titlebar: "none"`. It places `window_drag: true` header strips across `sidebar-top`, `room-header`, `shells-header`, and `panel-header`. On macOS, `sidebar-top` leaves space for native traffic lights. On Windows and Linux (`window().buttons === true`), right-hand stage headers show Minimize, Maximize/Restore, and Close controls. Those controls stop left mouse-down drag events, so clicking a button never drags the window.
- **Connection Dot**: Shows green when `team-hub` and `bd serve` respond. Shows red when either service goes offline.
- **Refresh Button**: Fetches hub state through `GET /snapshot` with `ETag` and `304 Not Modified`, and refreshes Beads.
  - **Live SSE Push**: When `team-hub` advertises `events`, the Sidebar subscribes to `GET /events`. Each revision bump triggers an immediate `/snapshot` fetch and slows fallback polling from 15 seconds to 60 seconds.
  - **Version and Feature Gates**: If a hub returns `404` on `/snapshot`, Refresh marks `team-hub` offline and shows an upgrade hint in the Offline Banner. The UI gates `events`, `run_events`, `context_rules`, `webhooks`, `activity`, `agents_convert`, `assignments`, and `leases` on the `api_version` and `features` fields in `/snapshot`.
  - **Shared Ownership**: With `assignments` on, Board, Bead Detail, and the Room Bead Drawer share the hub's `(bead, run, terminal)` owner and state per bead. With `leases` on, they also show any active breaker badge.
  - **Timeouts**: Each read times out after 10 seconds, each write times out after 20 seconds, and each poll caps at 20 seconds. Stale refresh locks clear on their own so Refresh never hangs.
- **Offline Banner**: Appears when `team-hub` or `bd serve` goes offline. It shows the error and a **Retry** button while keeping the last snapshot visible.

### Views and Shepherd Icon Rail

The nav bar is a compact icon rail with count badges and hover tooltips. It holds `Room`, `Shells`, `Overview`, `Board`, `Inbox`, `Automations`, `Memory`, `Agents`, `Temps`, `Timeline`, `Shepherd`, and `Config`. Click any icon tile to switch views. Click **Shepherd** to focus the live Shepherd session or start it in **Room**. Sidebar agent cards also show a **handoff in flight** chip (`queued`, `sending`, `delivered`, `acked`, or `failed`) during active message or completion handoffs.

| View | Badge | Purpose |
| --- | --- | --- |
| **Room** | - | Live `{ agent: "focused" }` terminal, companion shell tab bar, Send/Steer bar with queued strip, and `Bead \| Overview \| Agent` drawer |
| **Shells** | Live shell count | Master-detail Shells room for live non-agent shells, remote `cwd` links, and output/file link parsing |
| **Overview** | Live agent count | Fleet Overview with `Task`, `Done`, and `Now` summaries across machines |
| **Board** | Open bead count | 6-column Kanban and List views of all Beads (`bd serve`) |
| **Inbox** | `Needs Human` item count | Two-pane inbox for operator-only **Needs Human** items (prompts, `team ask` questions, held webhooks, Shepherd proposals), opt-in **Fleet** alerts, and the **Everyone** feed |
| **Automations** | - | Master-detail Automations Studio for Schedules, Context Rules, and Webhooks |
| **Memory** | - | Viewer for global role memory (`memory_md`), `bd memories`, and `team-hub` notes |
| **Agents** | Saved profile count | Agents and Teams Studio with collapsible folders, profile editor, `.roomodes` interop, and team presets |
| **Temps** | Active run count | Worker run ledger, git diff viewer, manual reconcile, and worktree cleanup |
| **Timeline** | - | Flock Timeline with per-bead `run_events` threads, also embedded in Task Detail and Room Drawer |
| **Shepherd** | Status dot | Single persistent Flock assistant in Room: green idle, amber working, red blocked, gray stopped |
| **Config** | - | Live service tests, token status, endpoints, Shepherd settings, Fleet Summary settings, and roster import |

### Command Palette and Suggested Keybindings

`herdr/mods/team/mod.json` registers all `team` mod actions under the **`Team`** group in the Herdr Command Palette (`app.palette`). Open it with `Cmd+Shift+P` on macOS or `Ctrl+Shift+P` on Linux and Windows. Keep the sidebar open so the `team` mod receives palette commands.

| Command | Action |
| --- | --- |
| `team.omnibar` | Open **Team Omnibar** with target matching (`send`, `steer`, `open`, `stop`, `spawn`, `tab`, `filter`, `view`, `save view`, `snooze`, `wake`) |
| `team.next-attention` | Focus the next live blocked or error agent in Room, or open **Inbox** when **Needs Human** items wait |
| `team.focus` | Open **Inbox** directly in **Focus mode** (ranked Attention Queue) |
| `team.focus-lead` | Focus the active worker's Lead in Room, or cycle through live Lead agents |
| `team.shepherd` | Focus the live Shepherd session in Room or start it on demand |
| `team.spawn` | Open **Spawn Agent** with the active sidebar machine filter |
| `team.load-team` | Open **Load Team Preset** with the active sidebar machine filter |
| `team.runbook` | Open **Launch Runbook** with dry-run preview and built-in `bugfix`, `audit-wave`, and `release` templates |
| `team.new-task` | Open the **New Task** dialog |
| `team.refresh` | Force-refresh `team-hub`, Beads, and terminal activity |
| `team.room` / `team.shells` / `team.overview` / `team.board` / `team.inbox` / `team.automations` / `team.memory` / `team.temps` / `team.timeline` / `team.config` | Switch directly to that view |
| `team.agents` / `team.agents-raw` / `team.agents-memory` / `team.agents-teams` | Open **Agents & Teams Studio** on the chosen editor mode or tab |
| `team.drawer-bead` / `team.drawer-agent` | Switch to **Room** and open the **Bead** or **Agent** drawer tab |
| `team.saved-views` / `team.save-view` | Open **Saved Views** to apply, save, or delete view and filter presets |
| `team.saved-view-1` / `team.saved-view-2` / `team.saved-view-3` | Apply saved view slot `#1`, `#2`, or `#3` |
| `team.batch-steer` | Open **Batch Steer** for selected agents |
| `team.escalation-rules` | Open **Escalation Rules & Quiet Hours** |
| `team.attention-window` | Open the floating keep-on-screen **Attention Counter** window |
| `team.group-by-space` | Toggle **By space** grouping for Sidebar agents and teams |
| `team.spaces-launcher` | Open the Sidebar **Spaces** quick-launcher, or **Team Omnibar** prefilled with `tab` when the Sidebar is not available |
| `team.sort-spaces-az` / `team.sort-spaces-activity` | Reorder Herdr Spaces per ready machine alphabetically (`A-Z`) or by live activity/urgency |
| `team.toggle-collapse-teams` | Collapse or expand all nested Lead/worker teams in the Sidebar |
| `team.upgrade` | Open the **Upgrade** dialog to inspect release notes and upgrade This Desktop or Hub Server |

Installing the mod never edits `~/.config/herdr-app/keys.json`. To add shortcuts scoped to the `team` layout, merge these bindings into the `"layout:team"` section of `~/.config/herdr-app/keys.json`. On Linux and Windows, replace `cmd-` with `ctrl-`. Put bindings in `"global"` if you want key badges inside the Command Palette.

```json
{
  "layout:team": {
    "cmd-shift-a": "team.next-attention",
    "cmd-shift-e": "team.focus-lead",
    "cmd-shift-g": "team.shepherd",
    "cmd-shift-s": "team.spawn",
    "cmd-shift-t": "team.load-team",
    "cmd-shift-n": "team.new-task",
    "cmd-shift-u": "team.refresh",
    "cmd-shift-r": "team.room",
    "cmd-shift-o": "team.overview",
    "cmd-shift-b": "team.board",
    "cmd-shift-i": "team.inbox"
  }
}
```

### Launch Buttons, Filters, Path Pickers, and Tooltips

- **+ Add agent**: Opens **Spawn Agent Worker**. Start a worker on a bead worktree or in standby mode. The button locks when `team-hub` or the chosen machine is offline.
- **Spaces**: The icon button beside **+ Add agent** (`#team-btn-spaces-launcher`) opens the **Spaces** quick-launcher. Resume or start a tab in any open Herdr Space. See **Herdr Space Quick-Launch** below.
- **Load team**: Opens **Load Team Preset**. Start a saved team in `Team`, `Lead`, or `Fanout` mode. Click **Manage Teams in Studio** to create or edit presets.
- **Search Input**: Filters sidebar agents by name, slug, address, status, role, harness, model, project, bead, or machine. Click the inline `x` button to clear an active query.
- **Status and Scope Filter Pills**: Filter sidebar cards by status (`All`, `Attention N`, `Working N`, `Idle N`) or scope (`All`, `Managed`, `Leads`, `Unmanaged`). Click **Clear filters** in the `AGENTS` header or empty state to reset all sidebar filters.
- **Machine Filter**: Appears when two or more machines exist or a machine filter is active. It lists `All`, `local`, `<remote-host>`, and connected `hc` machines. Offline machines show `<name> (off)`.
- **Project Dropdown**: Appears when two or more projects exist or a project filter is active. Open this `Popup` menu to filter Sidebar, Overview, Board, Inbox, and Memory to one project or `All`. It reads projects from beads, runs, teams, and live terminals.
- **Team Omnibar**: Click the search icon in the Sidebar header or run `team.omnibar` to open **Team Omnibar**. It matches targets live for `send <agent> <msg>`, `steer <agent> <msg>`, `open <bead|agent>`, `stop <agent>`, and `spawn <profile> [on <bead>]`. It also supports `tab [shell|HARNESS] [SPACE]`, `filter project:<slug>`, `view <name>`, `save view <name>`, `snooze [minutes]`, and `wake`. Plain queries also list matching open Herdr Spaces (`SPACE` rows) below other matches.
- **Saved Views (`Views:` Dropdown)**: Open **`Views:`** in the Sidebar filter bar, or run `team.saved-views` or `team.saved-view-1..3`. The menu shows the active or edited view badge. Click **+ Save current view...** to save the current view and filters, or click **Update "<name>"** to overwrite it. You can also reset filters in one click or open **Manage views...**.
- **Agent Order and Attention First Toggle**: By default, Sidebar agents, Room `agent.next` / `agent.prev`, and Fleet Overview follow Herdr's `(space, tab, pane)` layout order. Pinned terminals sit first. Remote terminals outside the local layout sort by machine, space and tab order, and name. Click **Attention first** in the `AGENTS` header or Overview bar. It sorts cards by urgency and recent work. Urgency order runs from `Needs you` to `Working`, `Subagents`, `Waiting`, `Done`, and `Idle`.
- **Group by Space, Space Sorting, and Collapse Teams**: Click **By space** next to **Attention first** (or run `team.group-by-space`) to group Sidebar agent and team cards under collapsible Herdr Space headers. Each Team (Lead and nested workers) stays together under its Lead's Space, and headless terminals group under **No space**. Newly spawned Team Leads and standalone single agents automatically adopt into a matching repo Space on the target machine (or create a fresh Space), while subordinate team workers remain headless under their Lead. Space headers show live agent counts, remote host pills, and urgency badges when collapsed. Use the **A-Z** and **Activity** controls in the By-space header (or `team.sort-spaces-az` / `team.sort-spaces-activity`) to reorder Herdr Spaces per ready machine, and click **Collapse teams** / **Expand teams** (`team.toggle-collapse-teams`) to fold all nested workers in one click. Saved Views preserve the **By space** toggle. Right-click a Space header to open its space actions menu, and expand **Other open spaces (N)** to reach Spaces without live agents (see **Herdr Space Quick-Launch** below).
- **Browse Path Pickers**: Every repo, worktree root, key file, and roster path input has a **Browse** button. On `local`, **Browse** opens the native OS folder or file picker. On remote `hc` machines, **Browse** opens a remote POSIX folder popup with `~`, `..`, and folder drill-down.
- **Type-to-Filter Long Pick Lists**: Any pick list with more than 8 items opens with a focused search box at the top. Short lists with 8 or fewer items omit the search box.
  - This covers agents, folders, remote paths, machines, projects, assignees, saved views, team presets, target beads, and models.
  - Type to filter by label or group without matching case. Folder headings stay visible, and empty searches show `No matches`.
  - Press `Enter` to pick the first match, or press `Esc` to clear the filter or close an empty menu.
- **Hover Tooltips**: Every button and control across views, drawers, menus, and popups shows a short help tooltip.

### Herdr Space Quick-Launch

![By-space sidebar with expanded Other open spaces footer and open Spaces Quick-Launcher popup.](images/spaces-quick-launch.png)

Flock reaches every open Herdr Space from the Sidebar, the Omnibar, the Shells header, and the launch dialogs. A **Quick tab (unmanaged)** is a native Herdr tab. It does not need `team-hub` and gets no bead, run, or worktree. A **Managed Flock** launch opens a `team` dialog that `team-hub` tracks.

- **Spaces Quick-Launcher (`#team-btn-spaces-launcher`)**: Click the Spaces icon beside **+ Add agent**, or run `team.spaces-launcher`. A searchable popup lists every open Herdr Space with a status dot, name, remote host pill, tab count, and folder. It shows up to 20 rows. Type to filter the rest by name, folder, branch, or machine.
  - Click a row to resume the Space's active tab. Flock focuses the live terminal in **Room** (agents) or **Shells** (shells) and never starts a process.
  - Click **+ [HARNESS]** to start the machine's last used agent harness in a new tab. The button appears after your first agent quick tab on that machine.
  - Click **+ Shell** to open a shell tab in the Space folder.
  - Click **...** to open the space actions menu.
  - Launch buttons lock with a tooltip when the Space's machine is offline or still loading.
- **Space Actions Menu (`space-menu`)**: Right-click a Space header in **By space** mode, click **...** in the quick-launcher, or right-click (or click **+** on) an **Other open spaces** row. The menu shows the Space name, host, and folder, then three sections:
  - **Resume active tab**: Focuses the live terminal of the active tab. It locks when the active tab has no live terminal.
  - **Quick tab (unmanaged)**: **Open shell here** plus up to 6 installed agents that Herdr reports for that machine (`knownAgents`). The last used agent sits first with `(last used)`.
  - **Managed Flock**: **Spawn Flock agent...**, **Load team here...**, and **Create temp agent...** open their dialogs with the Space's machine, folder, and inferred project filled in, bound to that Space. These rows lock when `team-hub` is offline or the machine is not ready.
- **Quick Tab Launch and Focus**: Flock checks the Space and its machine again on click, then runs `tab.new` in that Space with `focus: false`. It never falls back to `space.new`. Flock then watches for the new terminal (about 2s on `local`, 4s on remote machines) and focuses it in **Room** or **Shells**. Focus stays put when you navigated away, typed in the composer, more than one new terminal appeared, or the launch timed out. A toast reports each of these outcomes. A toast also warns when active Sidebar filters hide the new agent. Flock ignores repeated clicks of the same action until the first launch settles.
- **Other Open Spaces (`By space` mode)**: A collapsed **Other open spaces (N)** footer sits below the Space groups. `N` counts open Spaces with no live agent card across the whole fleet, ignoring Sidebar status, scope, and project filters. The machine filter still applies. Click the footer to expand it. Rows appear in pages of 15 with **Prev** and **Next**. A Sidebar search shows matching rows without expanding the footer. Each row shows the Space name, tab count, and a status border that turns red when the machine is offline and amber while it loads. Click a row to resume its active tab.
- **Open Spaces Dropdown in Launch Dialogs**: **Spawn Agent**, **Load Team Preset**, and **Create Temp Agent** show a **Spaces** dropdown beside the repo path. It lists **THIS MACHINE** (active Space first) and **OTHER MACHINES**, with offline or loading Spaces disabled. Pick a Space to fill the repo and machine and bind the launch to that Space. The launch then passes `--space [MACHINE]/[SPACE_ID]` to the `team` CLI (see `docs/CLI-REFERENCE.md`). A Space without its own folder fills the repo from its active terminal's `cwd` (`cwd fallback; folder only`) and never binds.
- **Space Binding Notices**: When the binding cannot apply, an amber notice under the repo path states why and the launch runs without `--space`:
  - `Space binding dropped: repo changed` or `Space binding dropped: machine changed to [MACHINE]` after you edit those fields.
  - `Subordinate agent stays headless (space binding not applied)` for workers under a Lead, including every **Create Temp Agent** launch from a Lead card.
  - `Space binding dropped: this launch has no Lead to place` or `Space binding dropped: Lead launches on [MACHINE]` for team launches.
  - `Space binding dropped: unsupported space id` for Space IDs outside the `--space` format.
  - `Checking team CLI for --space support...` while Flock probes `team spawn --help`, and `Upgrade team CLI for exact --space placement` when the installed CLI lacks the flag.
- **Omnibar `tab` Verb**: Type `tab [shell|HARNESS] [SPACE]` in **Team Omnibar** to list up to 8 `TAB` rows for matching Spaces. `tab` alone or `tab shell [SPACE]` opens a shell tab. `tab [HARNESS] [SPACE]` starts an installed agent whose key or name matches `HARNESS`. Any other first word counts as part of the Space query. Rows for offline Spaces or missing agents show the reason and do not launch.
- **Omnibar Space Resume**: Plain queries also list up to 5 `SPACE` rows below agent, bead, and command matches. Pick a `SPACE` row to resume that Space's active tab. Resume rows never start a process.

### Cross-Harness 6-State Agent Card Status

Each agent card and Room header shows one live state. The state merges terminal OSC output, Flock child status, and linked bead status. It also merges cached `GET /activity` probes (`ps` child jobs plus Pi and Claude subagents).

| Status | Meaning |
| --- | --- |
| **Needs you** | Terminal reports `blocked` or `error`, or its open run reports `launch_stalled`. Live terminals and closed beads ignore stale `exited_unreported` runs. |
| **Working** / **Working (bg)** | Terminal runs actively (`working`), or an idle shell owns active background jobs such as `pytest` or `Bash(bg)`. |
| **Subagents (N)** | Terminal owns `N` active child workers in the Flock tree or active OS, Pi, or Claude subagents. |
| **Waiting (bead open)** | Terminal sits idle or done while linked to an open bead without `review`. |
| **Done (unread)** | Terminal finished a turn (`done`) with no open non-review bead. |
| **Idle** | Terminal sits idle with no active subagents, background jobs, or open non-review bead. |
| **Orphaned** | Team Lead exited while live child workers still point to its terminal address. Sidebar shows **ORPHANED** and a **Restart lead** button instead of **Working**. |

### Collapsible Lead/Worker Tree and Context Menu

- **Agent Tree**: Every sidebar card uses a compact two-line layout. This applies to Leads, orphaned Leads, standalone agents, and nested workers.
  - Line 1 shows the display name and live status. Lead cards also show the `v N` or `> N` child toggle.
  - Line 2 shows `[beadId] shortTitle` for bead-bound workers and standalone agents. For unlinked agents, Line 2 shows `[machine]` `[project]` `[role]`, or `[role]` `[team/temp]` on standby workers.
  - Hover any card to view full role, team/temp, machine, model/harness, bead, address, and budget details.
- **Orphaned Teams and Restart Lead**: When a Lead exits while its workers stay live, the sidebar keeps the team under an **ORPHANED** Lead card. That card shows a one-click **Restart lead** button and never shows **Working**.
  - Click **Restart lead** on the card, or right-click any Lead and click **Restart lead...**.
  - The Restart Lead dialog pre-fills profile, project, repo, and machine. Set optional harness, model, thinking, and bypass overrides as needed.
  - Keep **Resume prior conversation** checked to run `team resume` when an old session exists. That preserves the Lead's chat, bead link, queued messages, and open questions.
  - Uncheck **Resume prior conversation** to run `team spawn` for a fresh Lead. A fresh Lead skips old bead, run, and worktree links and does not respawn members.
  - In both modes, Restart Lead moves every live child to the new Lead via `hc label team.parent` and `PATCH /runs/{id}` `lead_addr`. It skips exited members and finished runs, and stops the old Lead only if it still runs.
- **Collapse and Expand Lead**: Click `v N` or `> N` on a Lead card to hide or show nested workers. Collapsed Leads show a summary strip beneath the card. The `> N` chip tints to the top hidden-child urgency color. Red means `needs you`, amber means `working`, teal means `subagents`, green means `done`, and blue means `idle`. Hover the chip to see the full `+N agents` breakdown.
- **Right-Click Menu on Any Agent Card** (Sidebar, Overview, Room Header, or Room Agent Card):
  - **Peek**: Opens the `terminal.peek` overlay.
  - **Rename...**: Sets or clears `team.title` on the terminal and syncs its Herdr tab or space name. Leave the field blank to restore default names on both sides. Renaming a tab or space in Herdr also updates `team.title` two-way on local and connected remote spaces.
  - **Clone agent**: Starts a second persistent agent from the same saved profile on the same machine, repo, and parent Lead. It skips bead and worktree links. This option appears only for profile-backed agents.
  - **Send /conclude-task** and **Send /exit...**: Sends `/conclude-task` at once, or asks you to confirm before sending `/exit`.
  - **Send command...**: Opens a command dialog with quick chips (`/conclude-task`, `/exit`, `/compact`, `/status`).
  - **Switch harness...**: Opens the session dialog on the current host to run `team swap`. It extracts the chat log, creates a native session or `agy` context fallback, and keeps bead, parent, title, groups, and queued messages. A session-only banner warns that local worktrees and uncommitted files stay put. It waits up to `90s` for an active turn to go idle unless you check **Switch now (interrupt active turn)** (`--force`).
  - **Restart & resume...**: Opens the session dialog to run `team resume` on a live, stopped, or orphaned agent. This works for orphaned Leads too. It works in place or on another host and moves live child workers to a resumed Lead. A session-only banner notes that source worktrees and uncommitted files stay on the origin host. It waits for an active turn to go idle unless you check **Resume now (interrupt active turn)** (`--force`).
  - **Move to host...**: Opens the session dialog to move a live agent to a new host or harness via `team move`. A session-only banner notes that source worktrees and uncommitted files stay on the origin host. It waits up to `90s` for an active turn to go idle unless you check **Move now (interrupt active turn)** (`--force`).
- **Lead Right-Click Actions** (on any Lead card):
  - **Add agent to team...**: Opens a folder-grouped picker to start a persistent teammate under that Lead (`--persistent --lead <lead> --parent <lead>`). Toggle bypass override or check **Also save to team preset**. The dialog alerts the Lead when the teammate starts.
  - **Add temp...**: Opens the **Create Temp Agent** modal in `Form` or `Raw Markdown` mode. Set identity, harness, model, thinking level, bypass, worktree policy, max hops, tool groups, and prompt fields. Set the Launch Target (Machine, Repo, worktree mode, Target Bead, and Initial Task) with live pre-flight checks. Submitting runs `team spawn --profile-markdown` without saving a file to `agents/`.
  - **Draft temp with Shepherd**: Opens Shepherd with the Lead's address, project, machine, and repo context (`temp_under_lead` workflow).
  - **Restart lead...**: Opens the Restart Lead dialog on a live or orphaned Lead card. Start a new Lead with optional harness, model, or thinking overrides and move live children to it.
- **Extra Right-Click Options on a Lead Card with Nested Workers**:
  - **Collapse team / Expand team**: Hides or shows nested worker rows.
  - **Send /conclude-task to team**: Sends `/conclude-task` to every nested worker and the Lead.
  - **Clone team to preset**: Saves the running Lead and its profile-backed workers as a new team preset (`<lead>-copy`, or `<lead>-copy-2` on collision). It skips spawning and bead links, then opens **Agents & Teams -> Teams** with the new preset loaded.
  - **Send command to team...**: Opens the command dialog for the Lead and all nested workers.
  - **Move team to host...**: Opens the session dialog in `--team` mode to move the Lead and live child workers via `team move --team`. Source worktrees and uncommitted files stay on the origin host. Apply optional harness, model, or thinking overrides to the Lead. It waits for active turns to go idle unless you check **Move now (interrupt active turn)** (`--force`).
  - **Shutdown team (/exit)...**: Shows the target list to confirm, then sends `/exit` to workers first and the Lead last.
- **Multi-Select Agent Cards and Bulk Actions** (Sidebar and Fleet Overview):
  - **Select Cards**: Press `Ctrl-click` (`Cmd-click` on macOS) to toggle cards in the Sidebar or Overview. Press `Shift-click` to select a visible range. Press `Esc` or click **Clear** to clear the selection.
  - **Batch Steer (`team send`)**: Click **Steer...** in the Sidebar `AGENTS` header or **Batch steer...** in the Overview toolbar. You can also right-click a selected card (`N agents`) and click **Batch steer (team send)...**. Preview ready and skipped targets, then pick **Queue (FIFO)** (`--mode send`, default) or **Steer now** (`--mode steer`). Send text or a quick chip (`/compact`, `/conclude-task`, `/status`), reassign a bead via `team assign`, or click **Stop all...**. Each target reports `Queued`, `Sent`, `Failed`, or `Excluded`.
  - **Bulk Right-Click Menu (`N agents`)**: Also offers **Send command...** (`hc send`), **Send /conclude-task**, and **Exit...** (`terminal.kill` / `hc kill` batch confirm). Targets with unresolved run IDs show a skip reason and never drop silently.

![Create Temp Agent dialog opened from a Lead card.](images/create-temp.png)

*Create Temp Agent pairs Lead Launch Target controls with the Agent Definition editor.*

## 2. Room

**Room** shows the focused agent terminal, a header bar, and companion shell tabs. It also shows a send bar with a queued strip and a right drawer.

### Room Header, Companion Shell Tabs, and Terminal

- **Room Header**: Shows display name, machine pill, role badge, project chip, model, and thinking level. It also shows harness, live status pill, clickable bead chip, and **Drawer** button. Its budget radar chip shows `turns`, `runtime`, `hops/max_hops`, and a high-usage hint. Right-click the Room header (outside the shell tab bar and window controls) or the drawer's **Agent** card to open the focused agent's menu. Right-click inside the live terminal keeps native terminal paste.
- **Companion Shell Tab Bar**: Sits directly below the Room header row.
  - Shows the owning agent tab (`#room-tab-agent`), one tab per live companion shell, and **`+ Shell`** (`#room-tab-new-shell`).
  - Matches live shells by `team.parent`, agent folder or worktree `cwd`, or shared Herdr space on the same machine. Space matching checks `pane.terminal -> pane.tab -> space.tabs`, `term.space`, and `herdr.space`.
  - Clicking a shell tab updates `team.roomActiveTerminal` while keeping `team.selectedTerminal` on the owning agent. The Room header, queued strip, right drawer (`Bead | Overview | Agent`), and Sidebar focus stay anchored to that agent.
  - Click **`+ Shell`** to open a shell in the agent's folder with `focus: false`. Room stays active and switches straight to the new shell tab.
  - Click the close button on a shell tab to stop that shell and return focus to the owning agent. When a companion shell exits on its own, Room also returns focus to the owning agent tab.
- **Live Terminal**: Displays the native Herdr `{ agent: "focused" }` terminal block. Click any sidebar agent card to focus it in Room via `focusAgentInRoom`.

### Send | Steer Composer, Budget Radar, and Queued Strip

- **Budget Radar Banner**: Appears above the composer when the focused agent crosses a turn, runtime, or hop limit. Thresholds trigger at `>= 20` or `>= 40` turns, `>= 30m` or `>= 60m` runtime, and `>= 75%` or `>= 100%` of `max_hops`. The banner suggests **`/compact`** or a **handoff** with **Send /compact**, **Request handoff**, and **Dismiss** buttons. Token count, context percent, and cost fields will fill in once per-harness usage parsers ship.
- **Send**: Delivers at once when the terminal sits `idle` or `done` (unread). When `working`, `blocked`, or mid-draft, `Send` queues the message FIFO in `team-hub`.
  - In the CLI, `team send` follows the same rule unless you pass `--no-queue`. It accepts full addresses, names, agent slugs, and project `lead` or `orchestrator` aliases.
  - If `team-hub` cannot reach your Desktop core directly, install the drain user service. Run `./scripts/install_drain_service.sh` on macOS, Linux, or Git Bash, or `.\scripts\install_drain_service.ps1` on Windows. That runs `team messages drain --watch --interval 5` so queued Desktop messages deliver even when the `team` layout closes or Herdr Desktop runs `main`.
- **Queued Message Strip**: Shows **`Queued for <agent>`** above the send bar when messages wait for that terminal's `core:<id>/<terminal-id>` ID. Click **Deliver now** to send a queued message at once after a live target check. **Deliver now** locks out old unresolved rows or missing Desktop core links. Click **Cancel** (`DELETE /messages/{msg_id}`) to drop the queued message.
- **Steer**: Sends text at once to guide the next turn without waiting for `idle`.

![Room view with companion shell tabs, compact 2-line sidebar cards, queued message strip, and Bead drawer.](images/room-bead-drawer.png)

*Room view shows the companion shell tab bar, compact 2-line sidebar cards, queued message strip, and Bead drawer.*

### Tabbed Right Drawer (`Bead` | `Overview` | `Agent`)

- **Header Controls**: Click the terminal icon in the drawer header to open a shell in the focused agent's folder and jump to **Shells**. It checks `run.worktree`, then `run.repo`, then terminal `cwd`. Local sessions open a new space on this host (`space.new` with `machine: ""` and `focus: false`) without leaving `team`. Remote sessions open a new space on the agent's host (`space.new` with `machine` and `focus: false`). The button locks with a clear tooltip if the folder is missing, the run ID lacks resolution, or the machine goes offline. On **Bead** or **Overview**, click the header refresh icon to reload the bead diff or run `team summary --terminal <addr>`.
- **`Bead` Tab**:
  - Shows the bead linked to the focused terminal: `title`, `status`, priority, labels, description, and comments. Restricted modes also show a `perms:` chip.
  - **Git Diff Summary**: Shows `base_branch`, `base_commit`, working tree path, `git status --porcelain`, and `git diff --stat`. Click the drawer refresh icon to update the diff.
  - **Actions**: Click **Complete -> Awaiting merge**, **Approve & Close**, **Ask human**, or **Clean worktree**. If unmerged changes exist, click **Force clean (--yes)** to confirm removal.
  - When a terminal has no linked bead, the empty state offers **Open Overview & Journal**, **Spawn agent**, and **Load team**.
- **`Overview` Tab**:
  - Shows the focused agent's compact identity strip (name, machine, project/harness, status dot). Right-click it to open agent actions.
  - Shows **SUMMARY** above **SESSION JOURNAL (N)** in one scroll pane. **SUMMARY** shows `LLM`, `Heuristic`, or `Pending` mode, `Cached`, relative age, and a **Force** button. It displays `Task` and `Now`, plus `Done` when the journal is empty.
  - **SESSION JOURNAL (N)** lists entries newest first as plain text with local `HH:MM` or `Mon D` timestamps and 2-line wrap. It keeps up to 20 entries and adds a **Show older (N)** toggle past 6 entries. Click **Clear**, then **Confirm?**, to run `team summary --terminal <addr> --clear-journal`.
  - Turn on **Background session journal** in **Config** with `[summary]` LLM settings to refresh live logs in the background. The loop polls each `60s` with **Overview** closed and each `20s` when open. Without an LLM endpoint, the journal shows **Configure LLM**. Temporary errors keep old journal lines visible and show an inline **Retry** button.
- **`Agent` Tab**:
  - Binds strictly to the focused terminal.
  - Shows a **Budget Radar** box (`turns`, `runtime`, `hops/max_hops`, pending token/context/cost note, plus **Send /compact** and **Request handoff** buttons over threshold).
  - Shows an **Effective Permissions** box with mode badge, tool groups, and harness CLI flags. It also shows bypass state and worktree or read-only status.
  - **Linked Terminal**: Opens Form, Raw Markdown, and Memory tabs for the `team.agent` profile, including `FOLDER (OPTIONAL)` and the `Folders` dropdown. Form and Memory edits auto-save after a pause, update the local mirror, and take effect on the next spawn.
  - **Unlinked Terminal**: Appears when a live agent lacks a `team.agent` label. Click **Create profile for this agent** or pick a profile from **Link to existing profile...** to set `team.agent=<slug>` via `hc label`.

When you focus Shepherd in Room, the header shows **Shepherd**, **Flock Assistant**, runtime pill, **Restart**, and **Stop**. Starter chips sit above the composer, and the right drawer shows the **Shepherd Assistant** panel. See [Section 6: Shepherd Flock Assistant](#6-shepherd-flock-assistant).

![Room view with Agent drawer tab and Lead context menu.](images/room-agent-drawer.png)

*Room view shows the `Agent` drawer tab (`FOLDER (OPTIONAL)` and `Folders` dropdown) and the Lead right-click menu.*

## 2a. Shells Room (`shells-stage`)

Click **Shells** (the `>_` icon beside **Room** in the sidebar), or run **Team: Shells** (`team.shells`) from the Command Palette. This opens the master-detail **Shells** room. Its sidebar count badge shows live non-agent shells across all machines and hides at `0`. Picking a shell in **Shells** keeps your focused **Room** agent intact. Switching between **Room** and **Shells** restores each room's active terminal.

- **Left Shell List Rail (`~260px`, collapsible)**:
  - **Search and Filters**: Filter live shells by label, `cwd`, machine, address, or owning agent. Filter with machine pills (default **All**). Switch **Group** between **Agent**, **Machine**, and **Folder**. **Agent** pins **FOR \<FOCUSED AGENT\>** above **OTHER LIVE SHELLS**. Within each group, shells sort in fixed order by normalized `cwd`, label, and address, with no-`cwd` shells last.
  - **`+ New`**: Starts a shell for the focused Room agent's machine and folder with `focus: false`, keeping focus inside **Shells**. It falls back to `local` when no agent has focus or its machine is offline or unresolved. Click the machine button beside **`+ New`** to pick any online host and folder.
  - **Offline Shells**: Unreachable remote shells stay visible in the list. Their terminal pane shows an offline banner with a two-click **Stop shell** action instead of a blank screen.
- **Shell Header and Collapsible Links/Output Strip**:
  - Shows the shell's status, label, host machine, shell program, address, and `cwd`. On online remote shells, click `cwd` to open **Remote Files** directly.
  - Click **`+ Agent`** to start work beside the selected shell. When the shell sits in an open Herdr Space, it opens that Space's actions menu (**Quick tab (unmanaged)** or **Managed Flock**). Otherwise it opens **Spawn Agent** with the shell's machine and `cwd` filled in.
  - Click **Links** to toggle the bottom **Links / Output** strip. It reads output with `hc read` and turns `:line[:column]`, `#L`, `file://`, and `cwd`-relative paths into links. Click **Peek** for `terminal.peek`, click **List** to collapse or expand the rail, or click **Stop** twice (`Confirm stop?`) to close a shell.

## 2b. Fleet Overview

Click **Overview** in the left rail to watch all live `pi`, `claude`, `codex`, `agy`, and `opencode` runs in one view. It covers team agents and solo runs across `local` and remote `hc` hosts. Overview shows live terminals and hides closed runs and Shepherd.

![Fleet Overview showing Task, Done, and Now summaries across live agents.](images/overview.png)

*Fleet Overview shows `Task`, `Done`, and `Now` cards in Herdr native layout order by default, with status, machine, project, and search filters.*

### Cached-Then-Live Refresh and Cache Control

- **Cached-Then-Live Startup**: **Overview** loads `~/.cache/herdr-team/summaries.json` first for instant display. Next, it pulls fresh transcript updates from live machines. While open, **Overview** refreshes every 20 seconds.
- **Refresh Button**: Click the header refresh icon to check transcripts while reusing cached summaries for matching log signatures.
- **Force Button**: Click **Force** to bypass the cache and rebuild every live agent summary.
- **Heuristic Fallback and LLM Setup**: Without a `[summary]` URL and key, **Overview** reads local transcripts and shows an **Open Config** banner. Add `[summary]` keys in **Config -> Fleet Summary** to get LLM text in **Overview**.

### Filters, Compact Row Mode, and Card Actions

- **Cards | Rows Mode Toggle**: Switch between the 2-column **Cards** grid (`Task`, `Done`, `Now`) and compact **Rows** mode. Each row shows status, name, machine, short role, bead chip, inline summary, mode/age, and action buttons on one line.
- **Status Pills and Sort Toggle**: Filter by `All`, `Needs you`, `Working`, `Done`, or `Idle`. Toggle **Attention first** to switch between Herdr layout order (pinned first) and status-urgency sorting. This toggle stays in sync with the Sidebar.
- **Machine Pills, Project Dropdown, and Search**: Filter by `All machines`, `local`, or any connected `hc` machine. Narrow results with the **Project** dropdown or search by name, address, path, project, bead, harness, or summary text.
- **Card Actions**: Click **Open Room** to focus that agent in **Room**. Click **Peek** to inspect recent output, or click a bead chip to open **Task Detail**.
  - Cards and rows with saved milestones show a **`Journal N`** chip. Hover it to preview the latest 3 `HH:MM` entries, or click it to open that agent's Room Drawer on **Overview**.
  - Cards and rows also show budget chips (`turn`, runtime, `hops/max_hops`). Click **Suggest /compact** or **Suggest handoff** to send `/compact` or a handoff request via `team send`.
  - Click **Stop** once to arm, then click **Confirm stop?** to run `hc kill`.

## 3. Board

**Board** shows all Beads from `bd serve` in real time.

### 6 Single-Partition Columns and List Mode

Board places every bead in one column by priority order. Hover any column header to inspect its exact rule.

1. **Done**: `status == "closed"`. Kanban shows up to 50 recent closed beads, and the header badge shows the count or `50+`.
2. **Needs You**: `status == "blocked"`, `stage:needs-human` or `stage:failed` (or bare `needs-human` / `failed`), or active run status `launch_stalled` or `exited_unreported`. Cards show **Prompt**, **Question**, **Failed**, and **Stalled** chips.
3. **In Progress** (active live run): Active run status `starting` or `running`. This beats `stage:review`.
4. **Awaiting merge**: `stage:review` (or bare `review`) with no live `starting` or `running` run. Cards show `waits on: <lead>` from the latest run's `lead_addr`, or `waits on: lead` when unknown. Beads that also need the operator route to **Needs You** with `waits on: you`.
5. **In Progress** (bead status): `status == "in_progress"` without `stage:review`.
6. **Ready**: Listed in `/v0/beads/ready` (paginated, open, and not blocked by dependencies).
7. **Backlog / Blocked by deps**: Open beads absent from `/v0/beads/ready`.

Use the toolbar toggle to switch between **Board** (6 columns) and **List** mode. **List** sorts rows by priority: `Needs You`, `Awaiting merge`, `In Progress`, `Ready`, `Backlog / Blocked by deps`, and `Done`.

### Toolbar Filters, Archive Done, and Card Actions

- **Filter Chips and Dropdowns**: Filter by `All`, `Asks me`, `Unassigned`, or `Archived (N)`. `Asks me` matches the shared Sidebar and Inbox attention model and skips closed beads. Open the **Project** and **Assignee** `Popup` dropdowns to narrow results.
- **Search Box**: Matches bead ID, title, description, assignee, labels, machine, and agent.
- **Plan with Shepherd**: Opens Shepherd with the `beads` `/grill-me` workflow scoped to the active sidebar project.
- **Archive done**: Adds `archived` to visible closed beads to hide them from the active board. Click **Archived (N)** to view or unarchive them.
- **+ New task**: Opens the New Task dialog with `title`, `description`, `project`, `priority` (`P0`-`P4`), and `type` (`task`, `bug`, `feature`). The **Project** picker defaults to the active Board filter and offers existing projects plus **No project**. Click **+ New** to enter a slug matching `^[a-z0-9-]{1,64}$`, or click **Pick existing** to go back. New tasks appear in `Ready` right away with their project badge.
- **Import from Jira**: Opens **Import from Jira** (`team beads import-jira`) with Jira key or JQL input, a target project dropdown, and a limit (`50` default). Click **Preview** to run a dry-run showing mapped types, priorities, and duplicate skips. Click **Import N** to run `--apply` in the background with instant Board cards and error alerts if you close the dialog early.
- **Runbook**: Opens **Launch Runbook** (needs the `runbooks` hub feature) to preview, edit, and run `bugfix`, `audit-wave`, `release`, or saved templates. Click **Edit** on any row to open **Edit Runbook Template**. Edit `TEMPLATE NAME`, `TEAM PRESET`, `GATES` (CSV), `EXIT CRITERIA` (split by `|`), or `DESCRIPTION`. The `TEMPLATE SLUG` field stays read-only. Click **Save Changes** to update `team-hub`. Runbook epics on the Board show a `Plan > Build > Review > Verify` progress strip.
- **Right-Click Menu on Kanban Cards and List Rows**:
  - Open **Detail** or **Room** when a live terminal works on that bead.
  - **Move to**: `Ready`, `In Progress`, `Awaiting merge`, `Needs You`, or `Done`.
  - **Priority**: `P0` through `P4`.
  - **Move to project >**: Opens a search menu with saved projects, **New project...** (`^[a-z0-9-]{1,64}$`), and **(none)** to clear `project:*`. On an epic with children, a confirm step asks whether to update **Only this epic** (default) or **Epic + N children**.
  - **Spawn Agent on Bead** or **Load Team on Bead**.
  - **Archive** (closes open beads first) or **Unarchive**.
  - **Delete Bead...**: Asks you to confirm, then deletes the bead from Dolt.

![Six-column Kanban Board with project filter, Assignee dropdown, and card menu.](images/board.png)

*Board view shows six columns, the **Assignee** dropdown, `Archive done`, and the card right-click menu.*

### Task Detail Dialog

Click any bead card or bead chip to open **Task Detail**.

- **Edit Bead Fields**: Change priority (`P0`-`P4`), move columns, or post comments. Set or clear **Project** via existing projects, **New project...**, or **(none)**. On epics with children, pick **Only this epic** (default) or **Epic + N children**.
- **Review and Merge**: Click **Review & Merge** to open the **Review & Merge Cockpit**. Or click **Merge Branch** twice to preview `<branch> -> <current branch>` and commit count before running `git merge --no-ff -- <branch>`. Then click **Done** under **MOVE TO** to close the bead.
- **Quick Launch**: Pick a machine and an agent from **Agent** for **Spawn on <machine>**. Or pick a preset from **Load Team Preset** and click **Launch Team**.
- **Open Children**: Parent beads with open children list them under **OPEN CHILDREN (N)**. Click any child row to open its Task Detail. While open children remain, **Move to -> Done** stays disabled.
- **Runbook Progress and Save as Template**: Epic beads with a runbook or phased children show a `Plan > Build > Review > Verify` strip. Click **Save as Template** in the footer to turn the epic and its child dependency DAG into a reusable runbook (`POST /runbooks/from-epic`).
- **Blockers and Dependents**: **BLOCKERS (N)** lists dependency edges (`blocks`, `tracks`, and others) with status pills, clickable links, and **Remove** buttons. Type in **Add blocker** (`Add blocker bead ID...`) to add one inline. When other beads depend on this bead, **DEPENDENTS (N)** lists them as clickable rows.

## 4. Inbox

**Inbox** splits operator work into two panes: **Needs Human** on the left and **Everyone** on the right. The Sidebar badge, Dock badge (`setBadge`), floating counter, Inbox **Needs Human** header, notifications, escalation rules, and Board **Asks me** filter share one `collectAttentionItems()` model scoped strictly to operator-actionable items (`audience: "human"`). Agent-owned operational alerts (`audience: "fleet"`) stay out of the default queue and red badges and remain inspectable on demand under the opt-in **`Fleet`** filter pill. New Needs Human questions, held webhooks, operator failed sends, launch failures, and Shepherd proposals post toast alerts. Click a toast to open **Inbox**. Alerts play the `blocked` sound when Herdr sounds are on.

### Left Pane: Ranked Attention Queue (`Needs Human`), Opt-in `Fleet`, and Focus Mode

Inbox ranks items in one priority queue:

`blocked prompts > questions blocking dependents > open questions > held webhooks > crashes and failed deliveries > needs-human beads and Shepherd proposals > awaiting-merge reviews`.

Ties break by **age** (oldest first), **dependent count**, and **priority**.

- **Filter Pills and Opt-in `Fleet`**: Filter the **Needs Human** queue with **`Needs Human`** (default, all operator-only items), **`Decide`**, **`Review`**, or **`Broken`**. Click the opt-in **`Fleet (N)`** pill to inspect orphaned agent `stage:review` / `stage:failed` beads, agent `stalled_run` / `stalled_agent_queue` runs, agent-to-agent `failed_message` rows, and orphaned `WAITING ON OPEN CHILDREN` parents without inflating the red Inbox badge or firing alerts. Click **Snooze** or press `s` to hide an item for 15 minutes. Open **`Snoozed (N)`** and click **Wake** or **Wake all** to bring items back anytime.
- **Escalation Rules, Quiet Hours, and Counter**: Click **Pause alerts 15m** or **Wake** for a global alert snooze. Click **Rules** (`team.escalation-rules` or **Config -> Escalation Rules & Quiet Hours**) to set age and priority triggers against **Needs Human** items. For example, fire sound plus toast for `blocked > 5m` and `<= P1`, or send a JSON webhook past `15m`. You can also set 24-hour quiet hours with a P0 override. Click **Counter** (`team.attention-window`) to pop out a floating keep-on-screen **Needs Human** counter window.
- **Focus Mode**: Click **Focus** in the Inbox header, press `f`, or run `team.focus` from the Command Palette. Focus mode hides `Everyone` and opens a two-column triage view with the same **Needs Human** and opt-in **`Fleet`** filter bar. Compact queue rows sit on the left, while inline evidence and actions sit on the right.
- **One-Click Copy**: Every Inbox card has a compact top-right copy button. This covers questions, prompts, held webhooks, failed sends, and launch errors. It also covers stalled runs and queues, chain alerts, reviews, Shepherd cards, and waiting parents. Every `Everyone` message, inline evidence box (terminal tail and git diff), and error banner also has a copy button. Clicking copy puts the full text on your clipboard without focusing or selecting the card.
- **Inline Evidence and Actions**:
  - **Universal `Peek` and Terminal `Tail`**: Any live-terminal item (`prompt`, `question`, `stalled_run`, `needs_you_bead`, `review_bead`, or `failed_message`) offers **Peek** (`terminal.peek`) and inline **Tail** (last 12 terminal lines via `hc read`) directly from the card or queue header, or automatically on selection in Focus mode.
  - **Review Cards (`AWAITING MERGE` / `READY FOR REVIEW`)**: Show `+insertions -deletions` counts and any active **Merge Queue** badge (`MQ: queued`, `MQ: verifying`, `MQ: bounced`).
  - **Review Cockpit**: Click **Review** to open the **Review & Merge Cockpit**. Browse the file list, read colored `+/-` hunks, and click lines to post bead comments and steer the agent. Review cross-worktree file-overlap warnings, click **Queue Merge** or **Retry Queue**, or run `team merge` via **Merge...** and **Merge + Close**.
  - **Quick Review Actions**: Toggle **Diff** for inline colored hunks, or click **Merge Branch**, **Queue Merge** (**Retry Queue** when bounced), **Approve & Close**, or **Detail**. Click **Request changes** to post a bead comment, move the bead back to `In Progress`, and alert the linked agent.
- **Keyboard Navigation** (active when no text input has focus):
  - `j` / `k` or `Down` / `Up`: Move down or up through the ranked queue.
  - `1`-`9`: Pick choice `1`-`9` on a live prompt or `team ask` card.
  - `a`: Run the main accept, approve, or retry step on the focused item.
  - `r`: Run the secondary action: reject webhook, open Request changes, open Reply, or retry or clean a broken run.
  - `s`: Snooze or wake the selected item.
  - `Enter`: Open Room, toggle Diff, or open Task Detail for the selected item (or submit the focused `team ask` reply input).
  - `f`: Toggle **Focus mode**.
  - `Esc`: Blur the active input, close inline reply or changes, or exit Focus mode.

Queue item details by kind:

1. **Outside / Held Webhooks (`OUTSIDE / HELD WEBHOOKS`, Needs Human)**: Inbound webhook events with `require_approval` wait here and raise the red Inbox badge. Each card shows the webhook name, `/hooks/<slug>` path, event type, and prompt preview. Click **Approve & Run** to dispatch to the agent, temp worker, or team, or click **Reject**.
2. **Structured `team ask` Questions (`QUESTION`, Needs Human)**: Agents ask via `team ask <bead_id> "..."` with choice lists, a subtle `Recommended` pill on the suggested option (while keeping the accent border strictly on the selected option), and `multi-select` mode. Each card displays the project chip, bead title, and origin terminal (`<agent> @ <machine> (<status>)`, falling back to a live Lead or showing `exited`), plus **Peek**, **Open Room**, **Detail**, and inline **Tail** above a full-width custom answer input. Inbox merges the question with the bead's `stage:needs-human` or `needs-human` label so it counts once. Pick options or type custom text, then press `Enter` or click **Answer**. `herdr-team` saves the answer, clears `stage:needs-human` and `needs-human`, resets `hops` to `0`, and sends the reply to the worker or Lead.
3. **Live Cross-Harness Terminal Prompts (`QUESTION`, `PROMPT`, `PERMISSION`, `BLOCKED`, `ERROR`, Needs Human)**:
   - When a terminal reports `blocked` or `error`, Inbox inspects the live session via `team prompt inspect`.
   - **Claude Code**: Reads `AskUserQuestion` blocks from `~/.claude/projects/<encoded-cwd>/*.jsonl` and parses wizard tab checkmarks from `hc read`.
   - **Pi**: Reads `ask_user_question` blocks from `~/.pi/agent/sessions/--<encoded-cwd>--/*.jsonl`.
   - **Codex**: Reads `request_user_input` and `ask_user_question` blocks from `~/.codex/sessions/**/rollout-*.jsonl`.
   - **Screen Fallback**: Parses numbered `1.`, `2.`, `3.` menus from `hc read` when no JSONL question exists.
   - Multi-question cards show descriptions, `Current` or `Answered` badges, `Recommended` pills, and `multi-select` boxes. Click **`Type something...`** on any question to enter custom text that persists as you switch tabs.
   - Click **Submit answers (N/M)** to send paced keystrokes (`left`/`right`, `down`/`space`, custom text via `hc send --force`, and `Enter`). Inbox logs the summary to `Everyone`.
   - Single-prompt permissions and numbered options also show **Allow / Enter**, **Deny / Esc**, **Open Room**, **Peek**, and **Reply...**.
4. **Failed Message Deliveries (`FAILED DELIVERY`, Needs Human for operator sends / Fleet for agent-to-agent)**:
   - A queued send can fail when its target terminal quits or drops. If the sender still runs, `team-hub` bounces a report (`[kind=report: terminal, do not reply with ack] Delivery failed: ...`) back to that sender. It marks `bounced_to` on the original message so it stays out of Inbox. Bounces never bounce again.
   - Inbox also hides `/exit` notes and Watchdog reports sent to dead targets. Closed terminals never fill Inbox.
   - Remaining non-bounced `failed` messages where `human` is the sender or recipient appear in **Needs Human**. Agent-to-agent failures appear under opt-in **`Fleet`**. Cards show error details (`undeliverable: recipient exited` when the target exited) and an optional bead link. Click **Retry** to re-queue delivery, or click **Dismiss** to delete the record.
5. **Launch Failures (`LAUNCH FAILED`, Needs Human)**: The sidebar probes every new terminal across a 1-second launch window and on later ticks. If an operator-launched agent or teammate exits right after launch, a persistent `LAUNCH FAILED` card stays in **Needs Human** and in the launch or **Task Detail** overlay. It shows the exit code, last terminal lines, **Retry**, and **Dismiss**.
6. **Stalled or Exited Runs (`launch_stalled` and `exited_unreported`, Needs Human when `lead_addr=human` / Fleet for agent runs)**:
   - Cards provide **Peek**, **Resume**, **Clean worktree**, and **Triage (Shepherd)** buttons. **Clean worktree** runs `team clean <id> --json` first and asks for **Confirm force clean** when dirty or unmerged changes exist.
   - Runs stopped on purpose via `team stop`, `hc kill`, or `/exit` record as `stopped_by_lead` and skip crash triage.
   - Runs with `lead_addr === "human"` (or on `stage:needs-human` / human-assigned beads) appear in **Needs Human**; agent-owned stalled runs appear in opt-in **`Fleet`**.
   - For bead-backed runs, Shepherd triage sends the proposal to the Lead first (`team shepherd approve` or `reject`). If the Lead stays silent past `triage_escalate_after_sec` (default `1800s`), the operator-targeted triage card escalates to **Needs Human** with a missed-lead banner (never swallowed by a Fleet-scoped `stalled_run`).
   - Ad-hoc runs without a bead never generate `retry`, `reassign`, or `split` proposals. They send at most an info-only card to the Lead.
   - Escalated triage cards show the fenced `UNTRUSTED LOGS` excerpt plus **Approve Retry**, **Approve Reassign -> <agent>**, **Approve Split**, and **Dismiss** buttons.
7. **Stalled Agent with Queued Messages (`Stalled: model API errors`, Needs Human when `lead_addr=human` / Fleet for agent runs)**:
   - A live `working` agent can get stuck retrying model API errors (`503`, `429`, `overloaded`, `timed out`, `Retry failed after`). After `stall_watchdog_sec` (default `300s`) with no turn progress, Sidebar cards and the Room drawer show **`Stalled: model API errors`**.
   - If messages wait in queue for that agent, Inbox shows `N message(s) waiting` (in **Needs Human** if human-led, or in **`Fleet`** for agent-led runs) with **Interrupt & deliver**, **Switch model**, and **Dismiss**. **Interrupt & deliver** sends `hc interrupt` (`Esc`) so normal sends run once idle. **Switch model** opens the model picker. Delivery stays non-interrupting by default unless you turn on `stall_auto_interrupt`.
8. **Shepherd Copilot Digests, Memory Upkeep, Repo Knowledge, and Proposed Context Rules (Needs Human)**:
   - **Shepherd Digest**: Click **Digest** in the Inbox header or schedule `shepherd_digest` to show the latest standup summary. It renders as a foldable Markdown **SHEPHERD DIGEST** card and adds `CONTAINS UNTRUSTED` whenever webhook or transcript excerpts appear.
   - **Upkeep Digest**: Run the weekly pass via `shepherd_memory_upkeep`, **Memory -> Memory Upkeep**, or `team shepherd memory-upkeep`. Inbox shows one **MEMORY UPKEEP DIGEST** card with a **Diff** toggle and per-role **Apply** and **Skip** buttons. Clicking **Apply** tightens that role's global memory, promotes safe project lines to `.agent/project/`, and rewrites past-tense `.agent/project/` lines while holding conflicts. Nothing changes until you click **Apply**.
   - **Repo Knowledge**: Held `--repo-knowledge` updates from `team complete` appear as **REPO KNOWLEDGE** cards. Updates hold on rule conflicts, dirty repo trees, or non-main branches. Click **Apply** to write and commit `.agent/project/` and `PROJECT_AGENTS.md` once the main branch is clean, or click **Reject**.
   - **Proposed Context Rules**: Closing a bead via `team complete --outcome done` extracts decisions into `kind=decision` hub notes. Pending `context_rule`, `memory_upkeep`, and `repo_knowledge` proposals remain visible in **Needs Human** even after their source bead closes (only stale `triage` proposals suppress on closed beads). Click **Approve Rule** or **Reject**.
9. **Needs Human and Awaiting merge Beads**:
   - **Needs Human vs Fleet vs Board**: Beads labeled `stage:needs-human` (or explicitly assigned to `human` / `lead_addr === "human"`) always surface in **Needs Human** and raise the red badge. Beads waiting on a live agent Lead (including projects where a replacement Lead started after the previous Lead exited via `live_project_lead_handoff`) stay strictly on the **Board** and in that Lead's **Room**. Orphaned non-human `stage:review` and `stage:failed` beads (projects with no live Lead) appear under opt-in **`Fleet`** rather than the default **Needs Human** queue.
   - **Handoff Status**: Surfaced review cards show the latest handoff verify status (`verified: <cmd>`, `verify failed: <cmd>`, or `unverified`) and `Next:` note. **Task Detail** and the **Room** Bead Drawer show the same handoff details.
   - **Inline Actions**: Needs Human / Failed bead cards include **Open Room** (when live), **Move to Ready**, two-click **Close**, and **Open Detail**. Review cards include **Diff**, **Merge Branch** (two-click preview), **Queue Merge** / **Retry Queue**, **Approve & Close**, **Request changes**, and **Detail**.
10. **Waiting on Open Children**: Parent beads with open children stay out of the urgent **Needs Human** badge, even with `stage:needs-human`, `stage:failed`, or `stage:review` labels. Human-assigned or `stage:needs-human` parents appear under `WAITING ON OPEN CHILDREN` at the bottom of **Needs Human**; orphaned agent parents appear under `WAITING ON OPEN CHILDREN` inside opt-in **`Fleet`**. Parents whose work or open children belong to a live Lead stay out of Inbox.

### Right Pane: `Everyone`

- **Message Feed**: Shows display names (`Floor Lead -> Coder`), addresses, kind badges (`dispatch`, `report`, `request`, `note`), and status badges (`delivered`, `queued`, `delivering`, `failed`). Messages render Markdown with raw HTML off and expand or collapse when long. Cards also show bead chips, error details, and `(bounced to <sender>)` when a failed delivery bounced to a live sender.
- **Filter Pills and Search**: Filter by `All`, `Queued (N)`, `Dispatches`, or `Reports`. Search across sender, recipient, bead, project, and body text.
- **Deliver now and Cancel**: Queued rows show **Deliver now** and **Cancel** buttons.
  - For remote targets, **Deliver now** calls `POST /messages/{id}/deliver`.
  - For local targets, it claims the message via `POST /messages/{id}/claim` and sends via `hc send`. Then it acks `delivered_to` (`core:<id>/<terminal-id>`) via `POST /messages/{id}/ack`. On brief errors, it retries only the ack.
  - Held legacy records (`identity_state: "unresolved"`) stay visible with repair reasons. They lock out send and cleanup actions until you repair them.
  - **Cancel** deletes the message via `DELETE /messages/{id}` and locks (`409`) while status is `delivering`.
  - Every 5 seconds, `team-hub` drains remote queues and the Sidebar drains local queues for `idle` or `done` targets. Both use the same claim/lease flow after reading Desktop's `core:<id>` and aliases from `hc server status --json` and `hc machine ls --json`.
- **Bottom Quick Composer**: Pick a live target from the searchable **To:** dropdown. Drafts stay saved per target. Choose `Send` or `Steer` and submit.
- **Automatic Lead Notices and Watchdogs**:
  - **Worker Lead Notices**: Workers notify `TEAM_LEAD_ADDR` when running `team complete`, `team beads close`, or `team beads update` for status or review labels. If direct delivery fails, `team complete` queues the Lead report in `team-hub`.
  - **Bead Ownership Leases**: Every 30 seconds, the `team-hub` reconciler writes a lease (`bead_id`, `agent`, `run_id`, `expires_at`, `heartbeat`) for each claimed bead. Live checks renew the lease every `bead_lease_sec` (default `300`, `0` disables expiry). If a worker dies or stops reporting past `expires_at`, the hub frees the bead in `bd` and `team-hub`.
  - **Idle, Blocked, Crash, and Open Request Watchdogs**: The watchdog marks crashed workers `failed`. It alerts the Lead on idle stops (including turn-0 silent stalls), `error`, or long `blocked` states after `idle_watchdog_sec` (default `60`). It also alerts once per open Lead `request` (`notified_request_msg_id`). That fires when an `idle` or `done` non-Lead run leaves a Lead `request` open past `idle_watchdog_sec`.
  - **Clean `/exit` Stops and Dead Leads**: The reconciler marks `/exit` stops as `stopped_by_lead` instead of false `exited_unreported` crashes. It also skips sending watchdog alerts to exited Leads.
  - **Long-Working Watchdogs**: Alerts fire when `working` time passes `working_watchdog_sec` for workers (default `1800`, `0` disables). For Leads and Orchestrators, `lead_working_watchdog_sec` defaults to `14400` (`0` disables). Lead checks match `team.lead`, `--as-lead`, and `Team Lead`, `Lead`, or `Orchestrator` roles.
  - **Loop Watchdogs**: Alerts fire on `"possible loop"` after `loop_watchdog_count` identical screen-tail reads for workers (default `5`, `0` disables). For Leads and Orchestrators, `lead_loop_watchdog_count` defaults to `0` so `hc wait` loops never trip false alerts.
  - **Provider Error Stall Watchdog**: Flags `"provider_error"` stalls when model API errors persist without turn progress past `stall_watchdog_sec` (default `300`, `0` disables). Tracked errors include `503`, `429`, `overloaded`, `timed out`, and `Retry failed after`. It sends one notice per stall episode to the Lead or `human`.
  - **Notify-Only Default**: Breakers and stall alerts only send notices by default (`breaker_interrupt_sec = 0`, `breaker_release_sec = 0`, `stall_auto_interrupt = false`). Live workers never face interrupts or forced lease release without opt-in. To turn on `notify -> hc interrupt -> release`, run `team config set --breaker-interrupt-sec <N> --breaker-release-sec <N> --sync-hub`, pass `--stall-auto-interrupt --sync-hub`, or call `PATCH /settings`. Even when on, a `working` run that keeps advancing turns avoids interrupts.

![Two-pane Inbox with Outside / Held Webhooks, live multi-question prompt, and team feed.](images/inbox.png)

*Inbox shows **Outside / Held Webhooks**, a two-question prompt, a waiting parent bead, and **Deliver now** / **Cancel** on queued rows.*

### Checking Inbox from the CLI (`team inbox`)

Run `team inbox` in a terminal to check waiting items without opening the desktop Inbox.

```bash
team inbox              # Grouped table of items needing attention
team inbox --limit 50   # Cap recent messages and webhook events inspected (default: 200)
team inbox --json       # Structured JSON output for scripts or agents
```

`team inbox` prints each non-empty bucket newest first, then a summary count. Buckets cover **Queued action messages**, **Pending human questions**, **Shepherd retry / respawn**, **Watchdog alerts**, and **Held webhook events**. It exits `0` when clear and `1` when any item still waits.

## 5. Agents and Teams Studio

Click **Agents** in the sidebar to open the Studio (`Agents` and `Teams` tabs). The top bar holds **Draft with Shepherd** (Agents tab), **Design with Shepherd** (Teams tab), and **Sync hosts**. It also holds **Export .roomodes**, **Import .roomodes**, **+ New agent**, and **+ New team**.

### Agent Folders and Tree

- **Collapsible Folder Tree**: Assign an optional `folder` to any profile, such as `Engineering`, `QA & Review`, or `Docs`. The left list groups profiles into collapsible folders with counts. Profiles without a folder sit under **Ungrouped**.
- **Folder Filter Dropdown**: Open **`Folder:`** above the list to filter to `All folders`, one folder, or `Ungrouped`.
- **Per-Folder `+` Button**: Click `+` on any folder header row to start a profile with `FOLDER (OPTIONAL)` pre-filled.

### Agent Profile Editor

Each profile opens with three tabs: `Form`, `Raw Markdown`, and `Memory`.

- **Form Tab**:
  - Set `SLUG` (`^[a-z0-9-]{1,32}$`), `DISPLAY NAME`, `FOLDER (OPTIONAL)` (with the **`Folders`** dropdown), `HARNESS` (`claude`, `codex`, `pi`, `agy`), and `ROLE`.
  - **Model Dropdown**: Pick a model from the searchable **Model** `Popup` dropdown. It lists models for the active harness and machine via `team models list`. Click **Refresh** to reload, or click **Custom...** to enter any model ID.
  - **Thinking / Effort Dropdown**: Pick a level from **Thinking / Effort**. `pi` supports `default`, `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`. `claude` and `agy` support `default`, `low`, `medium`, `high`, `xhigh`, and `max`. `codex` supports `default`, `low`, `medium`, `high`, and `xhigh`.
  - **Permissions / Sandbox Checkbox**: Sets `bypass_permissions: true` and shows the harness flag hint. That maps to `--dangerously-skip-permissions` on `claude` and `agy`, `--dangerously-bypass-approvals-and-sandbox` on `codex`, and a no-op on `pi`.
  - **Execution Defaults**: Set `DEFAULT MACHINE`, `KEEP WORKTREE` (`on_dirty` or `always`), `MAX HOPS` (default `20`), and `EXTRA ARGS`.
  - **Roo Code Fields**: Set `TOOL GROUPS` (`read`, `edit`, `command`, `mcp`), `EDIT FILEREGEX`, `RESTRICTION DESCRIPTION`, `DESCRIPTION`, `WHEN TO USE`, `ROLE DEFINITION`, `INSTRUCTIONS / BODY`, and `CUSTOM INSTRUCTIONS`.
  - **Enforce Tool Groups**: Check **Enforce capability groups at harness boundary** (`enforce_groups: true`) to opt in. It stays off by default so existing profiles stay advisory. With checks on and `groups` set, leaving out `mcp` turns off MCP tools (`--no-mcp` on `pi`, `mcp__*` blocked on `claude`). Include `mcp` when the agent needs MCP tools. Omitting `command` works on `claude`, which allow-lists `Bash(team:*)` and `Bash(hc:*)` under `--permission-mode dontAsk`. `pi`, `codex`, and `agy` cannot allow-list `team` or `hc` without `command`, so they refuse to launch an enforced no-command agent.
- **Raw Markdown Tab**: Edit YAML frontmatter (`folder:` supported) and body text in `agents/<slug>.md`. Invalid edits keep you in Raw mode with an inline error so you never lose your draft.
- **Memory Tab**: Edit global role memory (`memory_md`, up to 4000 chars) as plain markdown. Each spawn injects the full role memory for that agent.
- **Save & Sync**: Writes to `team-hub` (`PUT /agents/{slug}` or `PUT /agent-state/{slug}`) and updates the local mirror. Click **Sync hosts** or run `team agents sync` for a full roster sync.

![Agents and Teams Studio with folders, folder filter, and Form editor.](images/agents-studio.png)

*Agents Studio shows the `Folder:` filter, collapsible folder tree with per-folder `+` buttons, and `FOLDER (OPTIONAL)` with the `Folders` dropdown.*

### Roo Code `.roomodes` Import and Export

- **Export .roomodes**: Builds Roo Code `customModes` YAML from saved profiles with a **Copy YAML** button.
- **Import .roomodes**: Paste `.roomodes` YAML or JSON, pick a default harness and model, and click **Import & Sync**.

### Saved Team Presets (`Teams` Tab)

- Set `SLUG`, `NAME`, `PROJECT SLUG`, `WORKSPACE / REPO`, `DESCRIPTION`, `WHEN TO USE`, `DEFAULT MACHINE`, `LAUNCH MODE`, `LEAD AGENT`, `MEMBER ROSTER`, and `TAGS`.
- **Folder-Grouped Dropdowns**: `LEAD AGENT` and `+ Add member` use folder-grouped `Popup` search menus instead of pill walls.
- **Three Launch Modes**:
  - **`Team` (`team`)**: Starts a persistent team floor. It reuses matching live persistent Lead or member terminals (`agent`, `project`, `machine`, `repo`) and spawns missing ones with `team.persistent=1`. Persistent agents do not count toward `max_concurrent_runs`. Calling `team assign <agent> <bead_id>` reuses that live teammate and queues work FIFO if busy. Use **Project** in **Load Team Preset** to pick an existing project or enter a new slug at launch.
  - **`Lead` (`lead`)**: Spawns only the Lead agent with `team.lead=1` and injects the team roster into its prompt.
  - **`Fanout` (`fanout`)**: Creates one child bead per selected member and spawns workers in parallel worktrees. It picks members with `auto_spawn: true`, or all members when none set it.
- **Member Overrides**: Click any member in **Teams** or **Load Team Preset** to open **Customize Member**. Override `harness`, `model`, `thinking`, `machine`, `bypass`, `role`, or launch `prompt` for one launch without editing saved files. Roster rows show machine badges (`customized` when overridden) and feed into pre-flight checks. Click **Reset overrides** in **Load Team Preset** or **Reset to profile** inside the modal to clear overrides.
- **Launch-Time Naming and Pre-Flight Checks**:
  - **Team name**: **Load Team Preset** has an optional **Team name** field that defaults to the preset name (1 to 60 ASCII chars). It sets `team.title` on the Lead terminal while members keep their own titles.
  - **Shared Controls**: Both **Spawn Agent** and **Load Team** offer an unchecked **Bypass permissions / sandbox** checkbox and per-machine `[repos]` defaults. **Load Team** also uses a searchable preset list.
  - **Pre-Flight Checks**: Warn on missing folders, OS path mismatches (`/Users/...` vs `/home/...`), temp slot limits, missing profiles, and blank `agy` prompts.
  - **Crash Probes**: The sidebar checks every new terminal at launch and on later ticks. If a teammate crashes, a persistent **Launch failed** card keeps the last output lines and a **Retry** button that preserves ad-hoc overrides.

![Load Team Preset dialog with launch modes and bypass override.](images/load-team.png)

*Load Team Preset dialog shows the roster, launch modes, target machine, and bypass toggle.*

## 6. Shepherd Flock Assistant

**Shepherd** is one persistent assistant (`team.shepherd=1`, `team.persistent=1`). It helps you design teams, author agent profiles or temps, and plan project epics and beads.

### Singleton Lifecycle and Defaults

- **Hidden from Worker Roster**: Shepherd never appears in the sidebar `AGENTS` list. It stays exempt from `max_concurrent_runs` limits and worker watchdogs.
- **Default Runtime**: Uses `harness = "pi"` and `model = "inception/mercury-3"` by default. Set `harness`, `model`, `thinking`, `machine`, `bypass_permissions`, and multiline `custom_prompt` under `[shepherd]` in `config.toml` or in **Config -> Shepherd Assistant**.
- **Sidebar Nav Row**: Click **Shepherd** above **Config** to focus the live Shepherd session in Room or spawn it on demand. Its status dot reflects live state: gray stopped, green idle or done, amber working, and red blocked or error.

![Shepherd focused in Room with starter chips and Shepherd drawer.](images/shepherd.png)

*Shepherd in Room shows the Flock Assistant header, `/grill-me` starter chips, and the Shepherd Assistant drawer.*

### Room Controls, Starter Chips, and Triggers

- **Room Header**: Shows **Shepherd**, **Flock Assistant**, machine pill, runtime pill (for example `pi / inception/mercury-3`), status pill, **Restart**, **Stop**, and **Drawer** buttons.
- **Room Starter Chips**: Click **Design a Team**, **Design Agent / Temp**, or **Plan & Add Beads** above the composer. Each chip sends a `/grill-me` starter prompt.
- **Shepherd Right Drawer**: Shows the live `terminal_addr`, config summary, and **Configure Shepherd**. It also shows Flock counts (profiles, presets, open beads) and quick `/grill-me` workflow cards.
- **Contextual Triggers**:
  - **Board**: Click **Plan with Shepherd** to scope epics and child beads (`beads` workflow).
  - **Agents & Teams Studio**: Click **Draft with Shepherd** on Agents (`agent` workflow) or **Design with Shepherd** on Teams (`team` workflow).
  - **Lead Right-Click Menu**: Click **Draft temp with Shepherd** to design and launch a temp under that Lead (`temp_under_lead` workflow).

### Strict `/grill-me` Gate

On every workflow, Shepherd follows four steps:

1. **Inspect First**: Runs `team agents list --json`, `team teams list --json`, `team beads list --all --json`, and `team config show --json` before asking questions.
2. **Grill with Recommendations**: Asks 2 to 4 questions at a time with clear picks until you agree on every field and goal.
3. **Summarize the Plan**: Shows the exact agent profiles, team preset, temp spec, or epic and bead tree it plans to create.
4. **Wait for Confirmation**: Never creates or changes profiles, teams, beads, or workers until you reply `"go"` or `"yes"`.

## 7. Automations Studio, Memory, Temps, and Config

### Master-Detail Automations Studio

Click **Automations** in the left rail to open this view. The left pane lists **Schedules**, **Context Rules**, and **Webhooks** with enable/pause switches, search, and filter pills (`All`, `Schedules`, `Rules`, `Webhooks`). Click **`+ New`** to start from four templates: *Morning Triage*, *Friday Digest*, *House Style Rule*, or *Inbound Webhook (Held)*.

![Automations Studio showing schedules, rules, webhooks, chains, and the editor.](images/automations.png)

*Automations Studio edits Schedules, Context Rules, and Webhooks side by side with scoped run and event history.*

- **Schedules (`Interval`, `Daily`, `Weekdays`, `Weekly`, `Cron`)**:
  - Pick `Interval` (`15m`, `1h`, `6h`, `24h`), `Daily` (`HH:MM`), `Weekdays` (`HH:MM`), `Weekly` (days plus `HH:MM`), or 5-field `Cron`. Choose any IANA timezone such as `UTC` or `America/Los_Angeles`.
  - Pick **Target Mode** from folder-grouped dropdowns. `Persistent` reuses a live agent. `Temp` starts a short-lived worker. `Team` starts a team preset. `Digest` (`shepherd_digest`) creates a standup digest note from runs, messages, and beads. `Memory Upkeep` (`shepherd_memory_upkeep`) runs the weekly role-memory and `.agent/project/` upkeep pass.
  - Picking a concrete **Machine** pins the permanent `core:<id>`, shown with its local label and canonical ID readout. Picking `default` leaves `Persistent` open across machines within project and repo scope, or resolves defaults at `Temp` or `Team` launch. Quarantined legacy targets show `needs repair` and stay locked until you run `team config identity-repair`.
  - Use inline **Save**, **Run now**, **Duplicate**, **Delete**, and enable/pause switches. Open **`Runs`** to inspect history and jump to **Open Room** or **Open Bead**.
- **Waves (`kind=wave` over `bd ready`)**:
  - Set **MODE** to **Wave** or click **`+ New` -> `New Wave`**. Enter an **Epic Bead ID**, a **Merge Into Branch** target (such as `main`), and an optional **Max Concurrent Runs** cap bounded by the hub limit. Turn on **Auto-merge verified child branches** only if desired (off by default).
  - Enabled waves spawn ready child beads up to `max_concurrent_runs`. They resolve each worker from `agent:<slug>`, bead `assignee`, or the fallback agent. Whenever a child closes or completes, the wave wakes and queries `bd ready` again.
  - With auto-merge off, verified children report `ready to merge`. With auto-merge on, merges need passing handoff verification (`cmd` and `exit_code == 0`) and refuse (`wrong_target_branch`) unless repo `HEAD` matches `merge_into`.
- **Context Rules (`Global`, `Project`, `Folder`, `Agent`)**:
  - Create standing rules scoped to `global`, `project`, `folder`, or `agent` for targeted steering. Lower integer `priority` values inject first.
  - `team spawn`, `team assign --spawn-if-missing`, and `team teams launch` inject four context blocks. They inject the role-scoped shipped protocol (`src/herdr_team/protocol/LEAD-PROTOCOL.md` for Team Leads or `src/herdr_team/protocol/WORKER-PROTOCOL.md` for workers), the repo's `.agent/project/PROC-Bead-Workflow.md` when present, and dynamic `TEAM_PROJECT` scope. They also inject matching hub rules from `GET /context-rules?enabled=1&match=1` under `=== STANDING CONTEXT RULES ===`. `team shepherd` also injects matching enabled hub rules.
- **Webhooks and Approval Gate (`/hooks/{slug}`)**:
  - Create a webhook with a unique `slug`, target mode (`Persistent`, `Temp`, or `Team`), and prompt template (`{{webhook}}`, `{{event}}`, `{{payload}}`). Toggle **Require Approval (Hold in Inbox)** as needed.
  - `team-hub` issues a one-time secret (`whsec_...`) in a warning banner with **Copy secret** and **Copy curl** buttons. Click **Rotate Secret** anytime to issue a new secret and revoke the old one.
  - Callers auth `POST /hooks/{slug}` with `X-Herdr-Webhook-Secret`, `Authorization: Bearer <secret>`, or `X-Hub-Signature-256: sha256=<hmac>` (`256 KiB` limit). Replays within `24h` return the first event without running again. Per-hook bursts past the limit return `429`.
  - Open **`Events`** to view payloads, approve or reject held events, or click **Open Room** on dispatched runs. Held events also appear in **Inbox -> Outside / Held Webhooks**.
  - Turn on **PR / CI Feedback Loop** with **CI Max Retries** and a JSON **Payload Filter**, or use the **GitHub CI Check Loop** template. Matching GitHub `check_run` failure excerpts route to the owning agent's active run and escalate to **Inbox** once retries run out.
- **Conditional Chains (`Chains`)**:
  - Build step chains such as **Review -> Lint -> Verifier** on `bead.review`. Set `on_pass` and `on_fail` routes plus **Max Hops** and **Max Cycles** caps.
  - Inspect active, completed, or halted runs under **`Runs`** with **Pass Step**, **Fail Step**, and **Stop** buttons. Halted or escalated chain runs also appear in **Inbox -> Attention Queue**.

### Memory

- Browse and filter entries across three stores:
  1. **Role Memory (`agent-state`)**: Global role-memory (`memory_md`) records. Click **Edit in Studio** to open the profile's **Memory** tab.
  2. **Beads Shared Memory (`bd memory`)**: Shared key-value records stored in `bd serve`.
  3. **Hub Notes (`hub note`)**: Tagged `note`, `decision`, and `pattern` records stored in `team-hub`.
- Filter with the folder-grouped **`WHOSE MEMORY`** dropdown, `KIND`, **`Project`**, or search text.
- Entries render Markdown with raw HTML off and offer **Show more** / **Show less**. Click **Send to <focused agent>** to steer an entry into the focused terminal. Click **Delete**, then **Confirm delete**, to remove `bd memory` or `hub note` records. When adding a Hub note, pick the owner from the folder-grouped **Agent** dropdown.

### Temps

- **Filter Pills**: Temps opens on **Actionable** by default (live runs, unfinished failures, and kept worktrees). Switch to **Active**, **Worktrees**, **Failed**, or **History** as needed.
- **Bulk Worktree Cleanup**: Click **`Clean finished (N)`** to run `team clean --all`. It checks each worktree and checked-out branch, then deletes clean, merged, or closed-bead worktrees. It deletes branches only after confirming a merge into the base branch, and keeps unmerged branches with commit counts. When dirty or unmerged work remains, click **`Force clean (N)`** twice (`Confirm force clean (N)?`) to pass `--yes`.
- **Per-Run Actions**: Click **Diff** for git status and diff stats, **Review** for the **Review & Merge Cockpit**, or **Open Room** to focus a live worker. Click **Resume** to restart failed runs, or **Reconcile now** to sync exit states. Click **Clean worktree** on a finished run to run `team clean <id> --json` first. On `unmerged_work`, it shows dirty and commit counts and needs **Confirm force clean** to pass `--yes`.

### Config

- **Live Connections & Status**: Shows `Online` or `Offline` status, `bd serve` version and backend, active temp slots, watchdog setting, and `loaded` or `missing` token status. It never prints raw token secrets. Click **Test Connections** to run `team config test --json`.
- **Updates and In-App Upgrades**:
  - **Sidebar Upgrade Pill**: `team-hub` checks GitHub every 6 hours with ETag caching and includes update status in `/snapshot`. When a newer release, `main` commit, or client/hub version mismatch exists, the Sidebar header shows an **`Upgrade`** pill (`Upgrade vX.Y.Z`, `Upgrade <sha>`, or `Upgrade Hub`). Click the pill, or run **Team: Check & Upgrade** (`team.upgrade`) from the Command Palette, to open the **Upgrade** dialog.
  - **Updates Card**: Shows installed **Mod**, **CLI**, and **Hub** versions and short SHAs. Switch per-Desktop tracking between **`Releases (Recommended)`** (tagged non-prerelease GitHub Releases) and **`main (Bleeding edge)`** (every commit on `main`). Click **Check now** to run `POST /updates/check` (or `team upgrade check` when Hub is offline), click **Open Upgrade...**, or click **Clear skipped** to restore a hidden update pill.
  - **Upgrade Dialog**: Lists all newer release notes on `releases`, or recent commits plus `[Unreleased]` notes on `main`. Check **This Desktop** and/or **Hub Server**, or click **Skip this release** / **Skip this commit** to hide the pill until a newer version arrives. The dialog disables **This Desktop** when a local editable git checkout has uncommitted tracked changes, and shows copyable manual steps when the Hub Server uses an unmanaged layout. When you select both targets, Herdr upgrades **Hub Server** first and stops before changing **This Desktop** if `/healthz` fails or rolls back. On Windows, CLI reinstalls hand off to a detached helper, and the dialog polls its status file for live step progress.
  - **CLI**: Run `team upgrade check [--force] [--channel releases|main] [--json]` to inspect versions, or run `team upgrade --client`, `team upgrade --server`, or `team upgrade --all` from a terminal.
- **Endpoints, Defaults & Worktree Roots**: Edit `BD SERVE URL`, `TEAM HUB URL`, `DEFAULT MACHINE`, and `DEFAULT REPO` (with **Browse**). Set `MAX CONCURRENT RUNS` (`1`-`64`), `IDLE WATCHDOG SEC` (`0`-`3600`, `0` disables), and `[worktree_roots]` (with **Browse**). Click **Save & Apply** to write `~/.config/herdr-team/config.toml` and sync live settings to `team-hub`.
- **Shepherd Assistant**: Shows Shepherd `Online` or `Offline` status with **Open Shepherd** and **Restart** buttons. Set `HARNESS`, **Model**, **Thinking / Effort**, `MACHINE`, `PERMISSIONS / SANDBOX`, and `EXTRA SHEPHERD INSTRUCTIONS (OPTIONAL)`. Click **Save Shepherd** to save `[shepherd]` in `config.toml` and sync to `team-hub` via `POST /settings`.
- **Fleet Summary (Overview)**: Shows the key status pill (`Key loaded`, `Key via env`, `Key missing`, or `Heuristic mode`).
  - Toggle `Enabled` and **Background session journal** (on by default, noting the LLM endpoint and best-effort secret redaction).
  - Set `API URL`, **Model** (blank inherits Shepherd's model), `AUTH PROVIDER`, `API KEY FILE (0600)` (with **Browse**), `API KEY ENV VAR`, and `MAX TURNS` (`1`-`10`).
  - Herdr checks keys in order: `API Key File -> API Key Env Var -> Auth Provider`. Click **Save Summary** to write `[summary]` to `config.toml`. Herdr never sends raw keys to `team-hub`.
- **Worktree Merge Queue**: View queued, processing, merged, and bounced merge-queue entries with **Process Next**, **Retry**, and **Cancel** buttons. Set per-repo test commands under `repo_verify_cmds` or `"default"` to run after rebase.
- **Maintenance & Roster Import**: Click **Sync Agents & Teams**, **Reconcile Runs**, or **Import Roster**. **Import Roster** loads `roster.json` and agent state into `team-hub`, with **Browse** on the source path.

![Config view with Shepherd Assistant and Maintenance cards.](images/config.png)

*Config view shows Endpoints, Shepherd settings, and Maintenance & Roster Import.*

## 8. Troubleshooting

### Inspecting Diagnostic Logs and Timeouts

Herdr Flock collects zero external telemetry. All operational errors, timeouts, and slow calls are written locally as bounded JSONL logs under `~/.local/state/herdr-team/` (with `0600` permissions on POSIX and automatic token/URL redaction):

- **`client.log.jsonl`**: Desktop mod errors, `fetch`/`hc`/`team` CLI/SSE timeouts, slow requests, and `team-hub` / `bd serve` online/offline transitions (capped at 500 lines / 256 KiB).
- **`hub.log.jsonl`**: `team-hub` HTTP `5xx`/`504`/`4xx` responses (including timed-out subprocess command and duration), slow HTTP requests (`>= 2000ms`), `bd serve` snapshot failures, and background loop exceptions (rotating `5 MiB x 3` backups).
- **`cli.log.jsonl`**: `team` CLI errors, timeouts, and slow invocations (rotating `2 MiB x 2` backups).
- **`drain.log.jsonl`** / **`drain.log`**: Local message drain service structured JSONL log (`2 MiB x 2` backups, `0600` perms) and UTC-timestamped service text log when installed via `scripts/install_drain_service.sh` or `.ps1`. `team logs --source drain` merges both without duplicates and preserves raw crash tracebacks.

Run `team logs` to inspect or summarize recent issues across all local logs:

```bash
# Quick summary of timeouts and top failing endpoints/commands in the last hour
team logs --since 1h --summary

# Show recent timeout events across client, hub, and CLI logs
team logs --event timeout --limit 50

# Filter to Desktop mod errors only
team logs --source client --level error --since 30m

# Check file paths/sizes or clear local logs
team logs --paths
team logs --clear --source client
```

On a remote hub host, run `team logs --source hub --since 1h --summary` over SSH or `hc exec`, or inspect `journalctl --user -u herdr-team-hub -n 50 --no-pager`.

### `team-hub` or `bd serve` Unreachable

1. Run `team doctor` to check CLI, hub, and mod versions, `0600` token perms, harness trust files, `hub_url`, and `hc` reachability.
2. Run `team config test` in your shell, or click **Test Connections** in **Config**.
3. Confirm that your encrypted mesh VPN (such as NetBird) connects both machines.
4. Inspect the user services on the remote host.
   ```bash
   systemctl --user status herdr-dolt herdr-bd-serve herdr-team-hub
   journalctl --user -u herdr-team-hub -n 50 --no-pager
   ```
5. Verify that `~/.config/herdr-team/bd-token` and `hub-token` match the remote host files with `0600` perms.

### Claude Code, Codex, and Agy Folder Trust Prompts

- `team spawn` and `team shepherd` pre-trust repo and worktree paths (plus `realpath` aliases) before `hc run`.
- This seeds `~/.claude.json` for `claude` and `~/.codex/config.toml` for `codex`. For `agy`, it seeds `~/.gemini/antigravity-cli/settings.json` (`trustedWorkspaces`) and `~/.gemini/trustedFolders.json`.
- If you start a session outside `team spawn` or change `worktree_roots`, accept the trust prompt once or restart via `team spawn`.

### Exact Pi Session Mapping in Fleet Overview

- By default, `team summary` and **Overview** match Pi logs by folder under `~/.pi/agent/sessions/`.
- Install `scripts/pi-extensions/herdr-session-map.ts` when two Pi sessions share one folder. It maps `$HC_TERMINAL_ID` and PID to the active Pi JSONL file.

### `agy` Standby Prompt Context

- The `agy` CLI has no system-prompt flag for interactive standby launches.
- When starting an `agy` agent without a bead, enter an **Initial Prompt** in the dialog or pass `--task` to `team spawn`. That injects role, roster, and role memory via `--prompt-interactive`.
- Pre-flight checks warn when both bead and initial prompt stay blank on an `agy` launch.

### `hc` Remote Labels and Unlinked Terminals

- Remote `hc` terminals use `<machine>/<name>` addresses, such as `<remote-host>/coder-ab12`.
- If a terminal starts outside `team spawn` without `team.agent`, open the Room drawer's **Agent** tab. Click **Create profile for this agent** or pick one from **Link to existing profile...** to set `team.agent=<slug>`.
- To restore a default terminal name, right-click its card, click **Rename...**, clear the text, and save. That also clears any synced custom Herdr tab or space name.

### Identity Discovery and Legacy Repair (`identity_unavailable` / `identity_unresolved`)

- `team-hub` and `team` discover permanent `core:<id>` IDs from `hc server status --json` and local aliases from `hc machine ls --json`. They never trust `--hub-machine` or hostnames.
- If `hc` stops or returns a missing or ambiguous ID, startup and CLI commands fail with `identity_unavailable`. Run `team config identity --json` to inspect the local core ID and paired aliases.
- Bare terminal IDs such as `t12` always point to the caller's own core. Remote targets need `<alias>/<id>` or `core:<id>/<id>`. `team-hub` uses only its own alias map when sending or reading terminals. Reconciliation snapshots from one client check only runs on that client's visible complete core IDs.
- Upgrading an old pre-v15 hub DB marks old `local` or short alias rows as `identity_state = unresolved`. Original values stay in `identity_repairs`. Unresolved rows block send, sync, answer, clean, and scheduled runs (`409 identity_unresolved`) until you repair them.
- Preview repairs with `team config identity-repair --auto-prove` or `team config identity-repair --file mappings.json`, then commit with `--apply`.

### Queued Messages Stuck at 0 Attempts on Desktop

- Sometimes `team-hub` runs on a remote host whose `hc machine ls` has no route back to Desktop. The hub then skips queued messages sent to `core:<desktop-id>/...`, and the `team` mod drains them only while `team` stays open.
- Install the per-machine drain user service so `team messages drain --watch --interval 5` delivers Desktop messages even with the layout or window closed. Run `./scripts/install_drain_service.sh` on macOS, Linux, or Git Bash. On Windows, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_drain_service.ps1` to install a hidden Scheduled Task logging to `%LOCALAPPDATA%\herdr-team\drain.log`.
- Inspect pending local messages anytime with `team messages drain --dry-run`.

### Untracked or Empty Workspaces

- `team spawn` creates a git worktree only when the target folder is a git repo with at least one tracked file in `HEAD`. If the folder is new or empty, `team spawn` creates it (`ensure_repo_dir`) and starts the agent there (`worktree_kept=false`).
- Never use `~` paths on remote machines. Always pass an absolute path such as `/home/<user>/work/repo`.

### Remote Files Viewer and Personal Layout `link_handlers`

- **Opening Remote Files**:
  - In `team` or any layout listing `"remote-files"` in `link_handlers`, Cmd-click (macOS) or Ctrl-click (Linux/Windows) a remote terminal path. That opens `remote-files` with rendered Markdown and editable Source. It adds conflict-checked saves and verified 4 MiB chunked transfer.
  - In **Shells**, click an online remote shell's path in the list or Shell Header. Or toggle **Links** and click any parsed file path in the output strip to open `remote-files` directly.
  - From the Command Palette, run **`Remote Files: Open Path...`** (`mod.open` on `remote-files`). Without a `path` argument, it opens the focused remote terminal's machine and `cwd`. It also accepts a `path` prop via `openOverlay` or `tab.new`.
- **Personal Layouts Missing `link_handlers`**:
  - `scripts/install_mod.sh` installs `herdr/layouts/team.json` with `"link_handlers": ["port-forward", "remote-files"]`. It also adds missing mod link handlers to layouts under `~/.config/herdr-app/layouts/` that already list `"port-forward"` or a `"link_handlers"` array.
  - If a custom layout such as `main-copy.json` lacks `"link_handlers"`, add `"link_handlers": ["port-forward", "remote-files"]` at the top level of its JSON file. You can also add `"link_handlers": []` and re-run `./scripts/install_mod.sh`, then reload or switch layouts.
