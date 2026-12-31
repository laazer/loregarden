# Loregarden

Loregarden is an Agent SDLC IDE: a local control plane for orchestrating multi-agent software development. It tracks work as tickets in SQLite, runs agents through configurable pipelines, isolates concurrent work in Git worktrees, surfaces approval prompts in an inbox, and exposes the same workflow tools over MCP.

![Home: what is running, the merge queue drawn as a tree with fruit ripening toward main, what needs you, and recent agent activity](docs/screenshots/home.png)

## Architecture

| Layer | Stack | Role |
|-------|-------|------|
| **Control plane** | FastAPI + SQLModel + SQLite | Tickets, workflows, runs, approvals, memory, and MCP |
| **IDE shell** | React 19 + TypeScript 6 + Vite 8 + Zustand | Home, Baxter chat, console, work items, initiatives, schedule, editor, Studios, review, branch triage, machine, workspaces, memory, and composed views |
| **Desktop shell** | Tauri 2 | Native packaging for the React frontend and FastAPI sidecar |
| **Agent runtime** | Claude Code, Cursor, Codex, LM Studio, and OpenCode adapters | Executes agent turns and bridges permission requests to the approval inbox |
| **Workflow system** | Versioned SQLite records plus YAML orchestration profiles | Stores live agent/workflow definitions and controls gates, Git automation, and run policy |

The database is the source of truth for tickets, workflow templates, agent definitions, runs, approvals, and artifacts. The workflow YAML under `agent_context/workflows/` only seeds missing built-in templates; editing it does not update an existing database template. Orchestration profiles under `agent_context/orchestration/` remain live file-based configuration.

## Current capabilities

The screenshots in this section show generated demo data, not a real project.

### Plan and track work

- Tickets, milestones and features with acceptance criteria, in a console tree or a filterable table across every workspace

  ![Console listing every workspace beside its work items, with status, blocker and type filters](docs/screenshots/console.png)

- A page per ticket: its workflow, criteria, diff, pull request and outputs, with Baxter beside it. A parent's Timeline shows which stage each child has reached

  ![A milestone's page: its autopilot and child tickets, a timeline of where each child is, and Baxter on the right](docs/screenshots/ticket.png)

- Initiatives, which group milestones across workspaces, with progress, autopilot and the active ticket in one table

  ![Initiatives table with state, progress, what needs you, autopilot and active ticket per initiative](docs/screenshots/initiatives.png)

- A plan for each initiative as a schedule, Gantt chart or board, with a forecast from its recent pace. Autopilot starts ready tickets as lanes free up, and never starts work marked for a person

  ![An initiative's Gantt chart, with milestones expanded to their tickets and the critical path marked](docs/screenshots/initiative-plan.png)

- A Schedule page for tickets waiting on you, another ticket, a pull request or a date. A ticket waiting on a pull request resumes when it merges
- Two-way sync between tickets and GitHub issues

### Run agents

- Configurable, versioned multi-agent workflows. Agents can ask you a question mid-run, or ask an earlier stage on the same ticket
- Concurrent runs isolated in Git worktrees, in lanes you can watch and add tickets to

  ![Parallel execution queue with six lanes, two of them running, and the queue's status](docs/screenshots/queue.png)

- A provider fallback chain that moves a stage to the next provider when one is out of quota, signed out or broken
- Agent processes that survive a control-plane restart
- A host and Docker capacity ledger that queues agent runs, test suites and builds, so concurrent work does not overload the machine
- A run monitor that turns thrashing, stalled and drifted runs into tickets
- Token accounting and trends, plus Claude, Cursor and Codex usage limits

### Check and land it

- Transition gates (lint, types, organization, silent failures, UX states, theme and more) on stage handoffs, with Gate Studio to see and edit which run where

  ![Gate Studio's matrix: each gate command against the workflow stages it runs on](docs/screenshots/gate-studio.png)

- Acceptance criteria checked by rerunning the tests that prove them, so a person is asked only for a judgment
- A Review page for everything waiting on a person, with the steps to try, screenshots and a button to launch the build
- A merge queue that tests each pull request merged onto the latest base branch before landing it. A repository can declare its own checks and run them on your machine instead of GitHub Actions
- Automatic fix attempts when a ticket's pull request fails CI
- Branch Triage, which lists every branch with its next move

### Talk to it and tune it

- Baxter, an assistant for a workspace, ticket, initiative or branch, backed by the live control plane. It can propose a ticket tree for you to approve, or drive a ticket or initiative until it is done
- Studios for agents, workflows, gates and skills, with version history and restore for agents and workflows. Agent Studio shows each agent's run record and can turn a written rule into an enforced check

  ![Agent Studio listing agents with their runs, rule breaks and the stage each fails at most](docs/screenshots/agent-studio.png)

- A memory graph of learnings and knowledge with an optional Obsidian export, and a reference library that surveys outside projects for ideas worth adopting

  ![Memory map linking learnings and memories that share a ticket, milestone or tag](docs/screenshots/memory.png)

- Instances for launching, inspecting and stopping a workspace's branch servers and clients, from the UI or over MCP
- Flex-grid and canvas views composed from reusable IDE panels
- MCP access over HTTP, stdio, or the in-process `loregarden` CLI
- A Claude Code plugin that brings the MCP tools, skills, guardrail hooks and a `/garden` panel into every Claude Code session (see [Claude Code plugin](#claude-code-plugin))

## Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/) (Python package manager)
- Node.js 20.19+, 22.13+, or 24+ and npm
- Python 3.11+
- [Task](https://taskfile.dev/installation/) for the convenience commands below (the underlying scripts can also be run directly)
- [Rust](https://www.rust-lang.org/tools/install) only for desktop development and packaging

## Quick start

Start the API and browser IDE together:

```bash
task setup   # first run, or after a pull that changed dependencies
task dev
```

Or run them in separate terminals:

```bash
task server   # FastAPI at http://127.0.0.1:8000
task client   # Vite at http://localhost:5173
```

`task dev` checks your Claude Code login before it starts Vite, because Vite's output would otherwise bury the prompt.

To open the IDE from a phone or another computer, run `LOREGARDEN_DEV_LAN_ACK=1 task dev:lan`. It has no authentication, so use it only on a network you trust.

To try a change against a copy of your real data without touching the live database, run `task sandbox` (server on :8123, client on :5174). Without a live database it seeds a production-shaped one instead (`task sandbox -- --seeded`).

The equivalent scripts are `./scripts/dev-server.sh` and `./scripts/dev-client.sh`. The backend script creates its virtual environment and synchronizes Python dependencies; the frontend script expects `client/node_modules/` to be installed already.

Health check: `curl http://127.0.0.1:8000/health`

> [!WARNING]
> `./scripts/init-db.sh` and `./scripts/loregarden-cli.sh db init` delete the current SQLite database before recreating and seeding it. Use them only when you intend to discard existing tickets, runs, and configuration.

## Development

### Tests and lint

```bash
# Backend
server/.venv/bin/python -m pytest server/tests/ -q -n auto   # serial takes ~an hour

# Frontend
cd client && npm test
cd client && npm run lint
```

`./scripts/test-server.sh` is the dependency-syncing backend test wrapper. The full pre-push checks are also available as `task hooks:server` and `task hooks:client`.

The backend deliberately does not reload on ordinary Python edits. While a development server is running, trigger a reload with:

```bash
./scripts/reload-backend.sh
```

It reports whether the new build is serving. A build that does not import is refused, and the previous one keeps running.

### MCP and CLI

The API serves streamable HTTP MCP at `http://127.0.0.1:8000/mcp`. For stdio-based clients:

```bash
./scripts/mcp-server.sh
```

Every Loregarden MCP tool can also run in-process against the database, without a server:

```bash
task cli -- mcp list
task cli -- mcp describe loregarden_get_ticket
task cli -- mcp call loregarden_get_ticket ticket_id=<ticket-uuid>
```

An installed package exposes the same interface as `loregarden mcp ...` and `loregarden db ...`.

### Other workspaces

Loregarden can drive other repositories. Two idempotent installers carry its gates and tool docs into a workspace (`--check` reports drift without writing, `--all` covers every registered workspace):

```bash
task workspace:hooks -- <workspace-root>   # pre-commit gates
task workspace:docs  -- <workspace-root>   # control-plane section in AGENTS.md
```

`task workspace:hooks:pr` lands a refreshed hook block as one PR per repo instead of editing checkouts in place. See [docs/workspaces.md](docs/workspaces.md) for registering a workspace, its gates, and landing without GitHub Actions.

## Claude Code plugin

`claude-plugin/` packages Loregarden for Claude Code, so a session in any repository gets:

- the `loregarden` MCP server, so its tools work outside this checkout;
- the cross-repo skills (`autopilot`, `reference-survey`, `refactor`, `human-verification-brief`);
- the guardrail hooks: commit signing, the PR "User-facing surfaces" check and the duplicate-work check. Each one steps aside in a repository that ships its own copy;
- `/garden`, a panel beside the chat showing what Home shows, without Baxter: machine capacity, what needs you, running lanes, the merge queue and recent activity.

![The /garden panel: machine capacity with the suite holding it and two commands waiting, then what needs you](docs/screenshots/garden-panel.png)

While the plugin is loaded, the status line keeps a one-line summary, even with the panel closed:

![Status line reading "21 need you · 2 waiting for capacity"](docs/screenshots/garden-status.png)

It needs a running Loregarden server (`task server` or `task dev`). `/garden` needs Claude Code 2.1.317 or newer.

### Install

From GitHub:

```bash
claude plugin marketplace add laazer/loregarden
claude plugin install loregarden@loregarden
```

From a local checkout, which is read straight from the folder, so your edits take effect on `/reload-plugins` with no reinstall:

```bash
claude plugin marketplace add /path/to/loregarden
claude plugin install loregarden@loregarden
```

Inside a session, the same commands work as `/plugin marketplace add …` and `/plugin install …`. Then type `/garden` to open the panel.

### Configure

The panel reads `http://127.0.0.1:8000` and links into `http://localhost:5173` by default. To point it elsewhere, for example at `task sandbox`:

```bash
claude plugin configure loregarden@loregarden   # shows the options and which are set
echo '{"serverUrl": "http://127.0.0.1:8123", "appUrl": "http://localhost:5174"}' \
  | claude plugin configure loregarden@loregarden --values-stdin
```

To open the panel in every new session, without typing `/garden`:

```bash
echo '{"openOnStart": "true"}' | claude plugin configure loregarden@loregarden --values-stdin
```

Options left out keep their values. Restart Claude Code to apply them. `/plugin configure loregarden@loregarden` does the same inside a session.

The MCP server reads `LOREGARDEN_MCP_URL` from the environment Claude Code starts in (default `http://127.0.0.1:8000/mcp`).

### Update

A GitHub install runs the copy made when it was installed. Pull the latest commit with:

```bash
claude plugin marketplace update loregarden
claude plugin update loregarden@loregarden
```

Then run `/reload-plugins` in open sessions, or restart them. A local-checkout install needs only `/reload-plugins` after you pull.

> [!NOTE]
> The skills and guardrail hooks are symbolic links into `agent_context/skills/` and `.claude/hooks/`. A local-checkout install resolves them. A GitHub install has not been verified to keep them yet; if the skills or hooks are missing after one, install from a local checkout instead.

## Desktop app

> [!WARNING]
> The desktop app is under active development and not yet working. Use the browser IDE (`task dev`) instead.

The desktop app is a Tauri shell around the same React frontend and FastAPI backend:

```bash
npm install
npm run tauri:dev
```

`npm run tauri:build` creates a distributable installer with the Python backend bundled. See [docs/tauri.md](docs/tauri.md) for backend lifecycle, configuration, and native integration details.

## Project layout

```text
loregarden/
├── agent_context/     # Bootstrap prompts/skills plus live orchestration profiles
├── client/            # React IDE shell
├── server/loregarden/ # FastAPI control plane, agent runtime, services, and MCP
├── src-tauri/         # Tauri desktop shell
├── scripts/           # Development, CLI, database, and packaging scripts
├── docs/              # Architecture, operations, audits, and design references
└── data/              # SQLite databases and local credentials (gitignored)
```

## Configuration

Settings use the `LOREGARDEN_` environment-variable prefix and can be placed in a gitignored repository-root `.env` for `scripts/dev-server.sh`.

| Variable | Default | Description |
|----------|---------|-------------|
| `LOREGARDEN_REPO_ROOT` | auto-detected | Loregarden repository root |
| `LOREGARDEN_DATABASE_URL` | `sqlite:///data/loregarden.db` | Control-plane database |
| `LOREGARDEN_CLI_ADAPTER` | `claude` | Default runner: `claude`, `cursor`, `codex`, `lmstudio`, or `opencode` (`local` is a test stub that runs no model) |
| `LOREGARDEN_MCP_URL` | `http://127.0.0.1:8000/mcp` | MCP endpoint injected into agent runs |
| `LOREGARDEN_API_TOKEN` | empty | Optional bearer token protecting `/api` and `/mcp` |
| `LOREGARDEN_ALLOW_PERMISSION_BYPASS` | `false` | Development-only bypass for Claude permission prompts |
| `LOREGARDEN_MAX_PARALLEL_AGENTS` | `3` | Maximum concurrent agent runs |
| `LOREGARDEN_LMSTUDIO_BASE_URL` | `http://127.0.0.1:1234/v1` | OpenAI-compatible LM Studio endpoint |
| `LOREGARDEN_OBSIDIAN_VAULT_DIR` | empty | Optional Obsidian vault the memory graph exports to |
| `LOREGARDEN_MEMORY_SQLITE_URL` | empty | Memory-graph SQLite database (defaults under the vault when one is set) |

See [server/loregarden/config.py](server/loregarden/config.py) and [scripts/dev-server.sh](scripts/dev-server.sh) for the complete settings and local authentication options.

## Agent workflows

Live workflow templates and agent definitions are editable, versioned database records. Built-ins are seeded from `agent_context/workflows/` and `agent_context/agents/` only when missing, so later file edits do not overwrite database changes. In-flight tickets pin a workflow-template version for repeatable execution.

`agent_context/orchestration/*.yaml` separately controls how Loregarden drives a workspace: transition gates, retry budgets, worktree isolation, and Git automation. Workspace and ticket settings select the effective workflow and CLI adapter; there is no single hard-coded default pipeline that every run uses.

For contributors and coding agents, [AGENTS.md](AGENTS.md) is the repository map and [CLAUDE.md](CLAUDE.md) is the operating manual. Do not use `agent_context/agents/readme.md` as current contributor guidance.

## More docs

- [AGENTS.md](AGENTS.md): repository map and code layout
- [CLAUDE.md](CLAUDE.md): operating manual for coding agents working in this repo
- [docs/tauri.md](docs/tauri.md): desktop backend lifecycle and packaging
- [docs/ci-setup.md](docs/ci-setup.md): CI status and automatic fixes
- [docs/workspaces.md](docs/workspaces.md): setting up another repository
- [docs/pushing-and-landing.md](docs/pushing-and-landing.md): how pushes are tested and how the merge queue lands them
- [docs/thresholds.md](docs/thresholds.md): every limit the gates enforce, and why
- [docs/AUDIT.md](docs/AUDIT.md): architecture/security audit notes

## License

AGPL-3.0. See [LICENSE](LICENSE). If you run a modified version of Loregarden as a network service, the AGPL requires you to make the corresponding source available to users of that service.
