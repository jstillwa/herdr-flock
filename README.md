# herdr-flock

`herdr-flock` (package `herdr-team`) manages coding-agent teams across machines for Herdr Desktop and `herdr-core` (`hc`). It connects a shared `bd serve` task board on Dolt, a `team-hub` coordinator, the `team` CLI, and a Herdr Desktop `team` mod.

## Capabilities

`herdr-flock` connects `hc` terminals across a laptop and remote hosts into one workspace.

- **Live Room, Companion Shells, Shells Room, and Sidebar**: Inspect live terminals across machines with 2-line compact Sidebar cards and collapsed Lead toggles.
  - Track six states via Flock rollup, OS process probes, and Pi or Claude probes: `Needs you`, `Working` or `Working (bg)`, `Subagents (N)`, `Waiting (bead open)`, `Done (unread)`, and `Idle`.
  - Send tasks at once when an agent is idle or unread. Queue messages FIFO in `team-hub` when busy, with inline **Deliver now** and **Cancel** buttons.
  - Open companion shell tabs in Room with `+ Shell`. Tabs match by parent, space, or folder and support per-tab close and automatic recovery.
  - Switch between the 3-tab Room drawer (**Bead**, **Overview**, **Agent**) and the **Shells** view with clickable remote file links.
  - Move frameless windows with top drag bars, and use Minimize, Maximize, and Close controls on Windows and Linux.
- **Fleet Overview**: Read `Task`, `Done`, and `Now` summaries for live `pi`, `claude`, `codex`, `agy`, and `opencode` sessions. Overview hides closed sessions and Shepherd at once. Click **Stop** twice to kill a live session. It caches summaries by log signature. Add `scripts/pi-extensions/herdr-session-map.ts` for exact Pi session lookup.
- **Shepherd Flock Assistant**: Start the built-in Flock assistant (`pi / inception/mercury-3` by default) from the sidebar, Board, Studio, or a Lead card. Shepherd uses a `/grill-me` gate. It inspects your roster, asks 2 to 4 questions, and confirms your plan before it saves profiles, teams, or beads.
- **Shared Kanban Board**: Track Beads tasks from `bd serve` across six columns: `Ready`, `In Progress`, `Awaiting merge`, `Needs You`, `Backlog / Blocked by deps`, and `Done`. Switch to List view, filter by **Project** or **Assignee**, and create tasks with the **New Task** project picker. Track parent-child links and archive closed tasks. Preview, edit, and launch **Runbooks** (`bugfix`, `audit-wave`, `release`, or saved templates).
- **Operator Inbox (`Needs Human` + Opt-in `Fleet`)**: Focus the default queue and red badge strictly on operator-actionable items: live prompts from Claude Code (`AskUserQuestion`), Pi (`ask_user_question`), Codex (`request_user_input`), and screen menus; `team ask` questions with terminal origin context, `Peek`, `Open Room`, `Detail`, and inline `Tail`; **Outside / Held Webhooks**; explicit `stage:needs-human` / human-assigned beads; and Shepherd Copilot proposals (including retro context rules from closed beads). Inspect orphaned agent reviews, failures, and stalled runs on demand via the opt-in **`Fleet`** filter without badge noise, and manage queued sends in **Everyone**. Copy any card or message with 1-click copy buttons, or run `team inbox` (`--json`, `--limit N`) in a terminal.
- **Automations Studio**: Manage three automation types from one view. Set recurring **Schedules** (`Interval`, `Daily`, `Weekdays`, `Weekly`, and `Cron` with IANA timezones) for `Persistent`, `Temp`, or `Team` targets. Write **Context Rules** (`global`, `project`, `folder`, or `agent`) that `team spawn` injects at launch. Configure **Webhooks** with one-time secrets and an approval queue.
- **Agents and Teams Studio**: Group `agents/<slug>.md` profiles into folders with per-folder `+` buttons. Pick models and thinking levels from searchable `Popup` dropdowns (`team models list`) to avoid typos. Edit `teams/<slug>.yaml` presets with folder-grouped dropdowns. Click any member name in Studio or Load Team to set launch overrides without editing saved files. Edit global role memory (`memory.md`); task handoffs live in bead comments and structured `team complete` handoffs. Import or export Roo Code `.roomodes` YAML.
- **Herdr Space Quick-Launch and Exact Space Placement**: Reach every open Herdr Space (including shell-only spaces) from the joined **Spaces** split button beside **+ Add agent** (`team.spaces-launcher`), **By space** header right-click (`space-menu`), a collapsed 15-row paged **Other open spaces (N)** footer, the **Shells** header **`+ Agent`** button, and the Omnibar `tab [shell|HARNESS] [SPACE]` verb. Start unmanaged quick tabs in place through `tab.new` (even while `team-hub` is offline), or pick an open Space from the **Spaces** dropdown beside **Browse** in Spawn Agent, Load Team Preset, and Create Temp Agent to bind managed launches via `team spawn --space` / `team teams launch --space` with pre-mutation `hc ls`/`hc get` verification.
- **Path Pickers and Hover Tooltips**: Click **Browse** beside path inputs to pick folders or files (native OS dialogs on `local` or remote `hc` hosts), or **Spaces** on agent launch dialogs to pick an open Herdr Space. Every button and control shows a short help tooltip.
- **Cross-Host Session Migration, Resume, and Harness Swap**: Migrate live agents (`team move`) or whole teams (`team move --team`) across macOS, Linux, and Windows hosts. Use **Move to host...** or **Move team to host...** in the UI. Restart and resume exited or orphaned agents in place (`team resume`, **Restart & resume...**). Switch harnesses mid-chat (`team swap`, **Switch harness...**) while keeping chat logs, links, queued sends, and open questions.
- **Isolated Worktrees and Run Ledger**: Start temporary workers in isolated git worktrees for each bead. `team complete` deletes clean or merged temp worktrees on exit. Pass `--teardown` to commit dirty changes and remove the worktree. Run `team clean --all` or click **Clean finished** or **Force clean** in **Temps** for bulk cleanup. Reuse persistent teammates through `team assign`, which queues messages FIFO when busy.

## Screenshots

### Room, Sidebar Tree, and Bead Drawer

![Room view with companion shell tabs, 2-line sidebar tree, queued message strip, and Bead drawer.](docs/images/room-bead-drawer.png)

*Room view shows the 2-line sidebar tree, companion shell tabs, queued message strip, and Bead drawer. Status badges track 6 states: `Subagents (2)` on Lead, `Waiting`, `Working`, and `Needs you`.*

### Herdr Space Quick-Launch and Other Open Spaces

![By-space sidebar with expanded Other open spaces footer and open Spaces Quick-Launcher popup.](docs/images/spaces-quick-launch.png)

*Grouping by Herdr Space keeps active Teams under their Space headers, folds shell-only Spaces under a paged **Other open spaces (N)** footer, and opens the **Spaces** quick-launcher from the split button beside **+ Add agent** to resume tabs or launch `+ Pi` / `+ Claude` / `+ Shell` in place.*

### Fleet Overview

![Fleet Overview with Task, Done, and Now summaries for live agents.](docs/images/overview.png)

*Fleet Overview shows `Task`, `Done`, and `Now` summaries for team and standalone agents on `local` and remote hosts.*

### Kanban Board and Card Actions

![Six-column Kanban Board with project filters, Assignee dropdown, and card menu.](docs/images/board.png)

*Board view groups tasks into six columns with the **Assignee** dropdown, `Archive done`, and a card menu.*

### Operator Inbox

![Two-pane Inbox with Needs Human queue, opt-in Fleet filter, live prompt, held webhook, and team message feed.](docs/images/inbox.png)

*Inbox scopes **Needs Human** on the left strictly to operator prompts, `team ask` questions, held webhooks, and Shepherd proposals (with agent alerts tucked under **Fleet**), paired with **Everyone** on the right.*

### Master-Detail Automations Studio

![Automations Studio showing schedules, rules, webhooks, chains, and the editor.](docs/images/automations.png)

*Automations Studio lists Schedules, Context Rules, and Webhooks on the left. The Schedule editor sits on the right.*

### Shepherd Flock Assistant

![Shepherd in Room with the /grill-me prompts and Shepherd drawer.](docs/images/shepherd.png)

*Shepherd runs in Room with `/grill-me` starter chips and quick workflows.*

See the [User Guide](docs/USER-GUIDE.md) for screenshots of the Agent drawer, Agents Studio folders, Create Temp, Load Team, and Config.

## Architecture

```text
+--------------------------------------------------+
| Laptop (macOS / Linux)                           |
|                                                  |
|  Herdr Desktop (`herdr-app`)                     |
|   +-- Team Mod (`herdr/mods/team/`)              |
|   |    +-- Sidebar, Room, Overview, Board, Inbox,  |
|   |    |   Automations, Memory, Agents, Temps,     |
|   |    |   Config                                |
|   +-- Live Terminal (`{ agent: "focused" }`)     |
|                                                  |
|  `team` CLI + `hc` (herdr-core client)           |
+------------------------+-------------------------+
                         |
         Encrypted Mesh (e.g. NetBird / VPN)
         HTTP + 0600 Bearer Tokens + hc Mesh
                         |
+------------------------v-------------------------+
| Remote Host (`<remote-host>` / `<netbird-ip>`)   |
|                                                  |
|  systemd --user units (`deploy/`):               |
|   1. `herdr-dolt.service` (127.0.0.1:3307)       |
|   2. `herdr-bd-serve.service` (`<netbird-ip>:8420`)
|   3. `herdr-team-hub.service` (`<netbird-ip>:8421`)
|       +-- SQLite WAL (`hub.db`)                  |
|       +-- Reconciler + Watchdog + Activity Probe |
|       +-- Queued Message Delivery Loop (5s)      |
|       +-- Scheduler, Context Rules, & Webhooks   |
|       +-- Synced `agents/` and `teams/`          |
|                                                  |
|  `hc` Daemon + Worker Terminals & Git Worktrees  |
+--------------------------------------------------+
```

## Prerequisites and Installation

### Prerequisites

Install these tools before setup:

- Python `>= 3.11` and `uv`.
- Node.js for UI unit tests.
- `herdr-core` (`hc`) and Herdr Desktop (`herdr-app`).
- `dolt` and `bd` (`bd serve`) on the remote host, or on the local host for single-machine setups.
- An encrypted mesh network (such as NetBird) connecting your laptop and remote host with `hc` machine access.

### 1. Install `herdr-team` CLI and `team-hub`

Install the package on your laptop for the `team` CLI. Install it on the remote host for `team-hub` and agent `team` commands.

```bash
git clone <repo-url>
cd herdr-app
uv tool install .
```

For editable local development, install in editable mode.

```bash
uv tool install -e .
```

Both commands place the `team` and `team-hub` binaries in `~/.local/bin`.

### 2. Create `0600` Bearer Tokens

Generate two random token files with `0600` permissions.

```bash
mkdir -p ~/.config/herdr-team ~/.local/state/herdr-team
umask 077
openssl rand -hex 32 > ~/.config/herdr-team/bd-token
openssl rand -hex 32 > ~/.config/herdr-team/hub-token
chmod 600 ~/.config/herdr-team/bd-token ~/.config/herdr-team/hub-token
```

Copy `bd-token` and `hub-token` to the remote host under `~/.config/herdr-team/`. Set `chmod 600` on both remote token files.

### 3. Deploy `systemd --user` Services on the Remote Host

The `deploy/` directory provides three hardened `systemd --user` units. Each unit sets `UMask=0077`, `NoNewPrivileges=yes`, `%h` specifiers, `StartLimitIntervalSec=60`, `StartLimitBurst=5`, and `TimeoutStopSec=15`:

- `deploy/herdr-dolt.service`: Starts `dolt sql-server -H 127.0.0.1 -P 3307 --data-dir %h/.local/state/herdr-team/dolt`.
- `deploy/herdr-bd-serve.service`: Starts `bd serve --addr ${HERDR_BIND_IP}:8420 --allow-non-loopback --auth-token-file %h/.config/herdr-team/bd-token --allowed-host ${HERDR_ALLOWED_HOST}` (`Wants=herdr-dolt.service`).
- `deploy/herdr-team-hub.service`: Starts `team-hub --host ${HERDR_BIND_IP} --port 8421 --db %h/.local/state/herdr-team/hub.db --token-file %h/.config/herdr-team/hub-token --bd-url http://${HERDR_BIND_IP}:8420 --bd-token-file %h/.config/herdr-team/bd-token --hub-machine ${HERDR_HUB_MACHINE} --agents-dir %h/.config/herdr-team/agents --teams-dir %h/.config/herdr-team/teams` (`Wants=herdr-bd-serve.service`).

Both `herdr-bd-serve.service` and `herdr-team-hub.service` read optional overrides from `~/.config/herdr-team/service.env`. Defaults are `HERDR_BIND_IP=127.0.0.1`, `HERDR_ALLOWED_HOST=localhost`, and `HERDR_HUB_MACHINE=local`. For remote mesh access, create `~/.config/herdr-team/service.env` with `0600` permissions.

```bash
install -m 600 /dev/null ~/.config/herdr-team/service.env
cat <<'EOF' > ~/.config/herdr-team/service.env
HERDR_BIND_IP=<netbird-ip>
HERDR_ALLOWED_HOST=<remote-host>
HERDR_HUB_MACHINE=<remote-host>
EOF
```

Copy the units, reload `systemd --user`, and start the services.

```bash
mkdir -p ~/.config/systemd/user
cp deploy/herdr-*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now herdr-dolt.service herdr-bd-serve.service herdr-team-hub.service
```

### 4. Configure `~/.config/herdr-team/config.toml`

Create `~/.config/herdr-team/config.toml` on your laptop. Create the same file on any remote host where agents run `team`.

```toml
bd_url = "http://<netbird-ip>:8420"
hub_url = "http://<netbird-ip>:8421"
bd_token_file = "~/.config/herdr-team/bd-token"
hub_token_file = "~/.config/herdr-team/hub-token"
default_machine = "<remote-host>"
hub_machine = "<remote-host>"
worktree_root = "/path/to/remote/.herdr-worktrees"
default_repo = "/path/to/remote/workspace"
agents_dir = "~/.config/herdr-team/agents"
teams_dir = "~/.config/herdr-team/teams"
db_path = "~/.local/state/herdr-team/hub.db"
max_concurrent_runs = 8
idle_watchdog_sec = 60

[shepherd]
enabled = true
harness = "pi"
model = "inception/mercury-3"
thinking = ""
machine = ""
bypass_permissions = false
custom_prompt = ""

[summary]
enabled = true
api_url = ""
model = "" # empty inherits shepherd.model ("inception/mercury-3")
api_key_file = ""
api_key_env = ""
auth_provider = ""
max_turns = 3
timeout_sec = 25

[worktree_roots]
local = "~/.herdr/worktrees"
"<remote-host>" = "/path/to/remote/.herdr-worktrees"

[repos]
local = "/path/to/local/workspace"
"<remote-host>" = "/path/to/remote/workspace"
```

You can also set these fields with `team config set` or in **Config** inside Herdr Desktop. After editing, test all endpoints and `hc` machines.

```bash
team config test
```

### 5. Install the Herdr Desktop Mod and Layout

Run the mod installer from the repository root.

```bash
./scripts/install_mod.sh
```

The script copies `mod.json` first, then top-level modules (`client.js`, `client_transport.js`, `client_actions.js`, `constants.js`, `lifecycle.js`, `toml.js`) and helper scripts. It syncs `icons/**` and `views/**` and removes stale files. It copies `main.js` last so Herdr Desktop reloads a complete mod tree. It also installs `team.json` and `team.svg` into `~/.config/herdr-app/layouts/` or `$HERDR_APP_HOME/layouts/`.

Switch Herdr Desktop to the `team` layout.

```bash
herdr-app do layout.switch --name team
```

### 6. Enable the Desktop Local Message Drain Service

Sometimes `team-hub` runs on a remote host without a paired `hc` route back to your Desktop core. In that setup, your Desktop host sends queued messages to local terminals. The `team` mod drains local queued messages while the `team` layout stays open. Install the drain user service to deliver messages within 5 seconds even without the `team` layout open.

Run the installer on macOS, Linux, or Windows Git Bash.

```bash
./scripts/install_drain_service.sh
```

On Windows PowerShell, run the Scheduled Task installer directly.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_drain_service.ps1
```

The installer runs `team messages drain` through the native service manager for your OS.

- **macOS**: Installs a `launchd` LaunchAgent at `~/Library/LaunchAgents/io.herdr.team-drain.plist`.
- **Linux**: Installs a `systemd --user` unit from `deploy/herdr-team-drain.service`.
- **Windows**: Creates a hidden per-user Scheduled Task named `HerdrTeamDrain` that logs to `%LOCALAPPDATA%\herdr-team\drain.log`.

Pass `--uninstall` (or `-Uninstall` in PowerShell) to remove the service. Run `team messages drain` manually for a one-shot drain.

### Uninstall the Mod

Run the uninstall script to switch back to the `main` layout and remove the mod and layout files.

```bash
./scripts/uninstall_mod.sh
```

## Quickstart Workflow

1. **Sync or create profiles**: Click **Agents** in the sidebar to edit `agents/<slug>.md` profiles, assign folders, and edit `teams/<slug>.yaml` presets. You can also run `team agents sync` and `team teams sync`, or click **Draft with Shepherd**.
2. **Load a team or summon Shepherd**: Click **Load team** in the sidebar, or run `team teams launch <slug>`. In `team` mode, the Lead and all persistent teammates start on the target machine. Click **Shepherd** in the sidebar to design a team, agent, or epic first.
3. **Talk to the Lead in Room**: Click a Lead card in the sidebar to focus its terminal in **Room**. Send tasks with the **Send | Steer** bar, which delivers when idle and queues FIFO when busy. Right-click a Lead card to add a teammate or temp worker, switch harnesses (**Switch harness...**), or resume in place (**Restart & resume...**). You can also migrate one agent (**Move to host...**) or the whole team (**Move team to host...**) to another host.
4. **Monitor Board and Inbox**: Open **Board** to watch tasks move across columns. Open **Inbox** when the **Needs Human** badge shows waiting prompts, `team ask` questions, Shepherd proposals, or held webhooks (switch to **Fleet** anytime to inspect orphaned agent alerts).
5. **Answer prompts and approve webhooks**: Select options or enter custom text inside the Inbox **Needs Human** card (with `Peek`, `Open Room`, and inline `Tail` for live context). Click **Submit answers** or **Answer** to reply, or click **Approve & Run** to dispatch a held webhook event.
6. **Review and archive**: Inspect git diffs in the Room drawer or in **Temps**, and merge finished worktree branches. Click **Approve & Close** to finish beads. Click **Archive done** on the Board to clear closed cards.

## Supported Harnesses

`herdr-team` starts each harness binary directly through `hc run` without wrapper shell scripts.

| Harness | Binary and Base Flags | Thinking / Effort Mapping (`thinking` field) | Bypass Permissions (`bypass_permissions: true`) | System Prompt and Task Injection |
| --- | --- | --- | --- | --- |
| `claude` | `claude --model <model>` | `--effort <level>` (`minimal` maps to `low`, `off` omitted. Pills: `low`, `medium`, `high`, `xhigh`, `max`) | `--dangerously-skip-permissions` | `--append-system-prompt <prompt>`, optional positional `<task>` |
| `codex` | `codex --no-daemon -m <model>` | `-c model_reasoning_effort="<level>"` (`minimal` maps to `low`, `max` maps to `xhigh`, `off` omitted. Pills: `low`, `medium`, `high`, `xhigh`) | `--dangerously-bypass-approvals-and-sandbox` | Standby uses `-c developer_instructions="<prompt>"`. Task uses positional `"<prompt>\n\n<task>"`. |
| `pi` | `pi --model <model>` | `--thinking <level>` (omitted if model uses `:<level>` suffix. Pills: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`) | No-op (`pi` starts unrestricted by default) | `--append-system-prompt <prompt>`, optional positional `<task>` |
| `agy` | `agy --model <model>` | `--effort <level>` (`minimal` maps to `low`, `off` omitted. Pills: `low`, `medium`, `high`, `xhigh`, `max`) | `--dangerously-skip-permissions` | Task only: `--prompt-interactive "<prompt>\n\n<task>"` (standby skips prompt injection) |

Explicit flags in `extra_args` override generated flags. This includes `--effort`, `--thinking`, `model_reasoning_effort=`, `--permission-mode`, `--sandbox`, and `--ask-for-approval`.

Before starting `agy`, `claude`, or `codex`, `team spawn` and `team shepherd` pre-trust repo and worktree paths. Both commands resolve real paths so trust prompts do not block new agents.

## Security Model

- **Bearer Auth**: Every `team-hub` management route and `bd serve` route requires `Authorization: Bearer <token>`, except `team-hub` middleware exemptions for `OPTIONS` preflight requests and inbound `POST /hooks/{slug}` webhooks (which verify a per-webhook secret or HMAC-SHA256 signature). The server checks tokens with `hmac.compare_digest`. Store token files outside git with `0600` permissions.
- **Webhook Secrets and Approval Gate**: `POST /hooks/{slug}` checks a per-webhook secret via `X-Herdr-Webhook-Secret`, `Authorization: Bearer`, or `X-Hub-Signature-256` HMAC-SHA256, with a 256 KiB body cap. `team-hub` stores a SHA-256 hash for header and bearer checks and keeps raw signing material in SQLite for HMAC verification. The API and UI reveal the secret only once at creation or rotation. When `require_approval` is on, events wait in **Inbox -> Outside / Held Webhooks** until you click **Approve & Run**.
- **SQLite State Permissions**: `team-hub` enforces `0700` on the state directory and `0600` on `hub.db`, `hub.db-wal`, and `hub.db-shm`. The server fails closed if it cannot apply those permissions. Keep the database, WAL, SHM files, and backups private.
- **No Secret Leakage**: `team config show`, `GET /settings`, and the Herdr UI show only token paths and `loaded` or `missing` status. They never print raw tokens.
- **Direct Argv Execution**: Harnesses and git commands run with argument arrays (`hc run ... -- ...` and `hc exec ... -- ...`), not shell scripts.
- **Slug and Path Checks**: The CLI and server check every slug before disk access. This covers agents (`^[a-z0-9-]{1,32}$`), folders (`^[A-Za-z0-9 _&./-]{0,48}$`), teams (`^[a-z0-9-]{1,32}$`), webhooks (`^[a-z0-9-]{1,48}$`), and projects (`^[a-z0-9-]{1,64}$`).
- **Recursion Guard**: Temp workers (`TEAM_IS_TEMP=1` or label `team.temp=1`) cannot spawn child workers.
- **Explicit Permission Bypass**: Bypass flags stay off by default. Turn them on only per agent profile or per launch dialog.

## Testing

Run the Python tests, Node UI tests, and installed Herdr mod validator from the repository root.

```bash
uv run pytest -q
node --test tests/test_mod_*.mjs
./scripts/install_mod.sh
herdr-app check ~/.config/herdr-app/mods/team
```

## Further Documentation

- [User Guide](docs/USER-GUIDE.md) covers all desktop views, Automations Studio, 6-state status, Shepherd workflows, live prompts, and troubleshooting.
- [CLI and API Reference](docs/CLI-REFERENCE.md) lists all `team` commands, `team-hub` flags, schemas, and HTTP routes.
- [Changelog](CHANGELOG.md) lists changes for each release.
