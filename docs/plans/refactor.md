# Refactor plan: one generic core, many engines

**Status: done.** The work below merged into `main` in December 2026 and the `refactor` branch is
gone. This file is kept as the record of why the code has the shape it has; it is not a list of
work to do. [design.md](../design.md) describes the platform as it is now.

This plan turned SimpleSoftwareFactory from a working prototype tied to specific tools into a
general platform with clean, readable code.

## Why

The first version solved one setup: a Linux machine, GitHub Projects, Discord, Claude Code, Docker
and a second GitHub account for a bot. It works, but:

- **It can't run elsewhere.** A machine without any one of those tools can't use it. The first
  setup we want to support beyond the original is a restricted one: Windows, no Docker, no
  Discord, no GitHub Projects, a single GitHub login, and no right to create repos or change
  their settings.
- **The code grew by patches.** The dispatcher is one 3,300-line module with a 590-line function
  at its center, the state store is one 2,500-line module, and the worker, manager and overseer
  each carry their own copy of the logic that runs an agent.
- **It doesn't follow its own style guide.** The guide now lives at
  [SoupCoder](https://github.com/jsbryaniv/SoupCoder); the copy in `docs/soupcoder/` is out of
  date.

## Goals

1. **Generic.** The core (dispatch, roles, state) knows only shared types and plain public
   functions. Every outside tool sits behind a router and is chosen in the config.
2. **Portable.** It runs on Linux, macOS and Windows, with or without Docker, with or without a
   bot account.
3. **Beautiful.** The code follows SoupCoder throughout: small functions, one responsibility per
   module, imports that flow one way, and documentation that reads well.
4. **Self-sufficient over time.** Built-in engines (a local board, a local chat) become the
   defaults, so GitHub, Discord and the rest are optional integrations.

## Design

### Routers and engines

Each feature with interchangeable backends follows SoupCoder's
[function-router motif](https://github.com/jsbryaniv/SoupCoder/blob/main/soupcoder/motifs/function_router.md):
public functions in the feature's `core.py`, a router that names the engines, and one module per
backend in `engines/`. An engine is imported only when it runs.

| Feature | What it does | Engines moved from today's code | Engines to add |
|---|---|---|---|
| `board` | Cards: load, create, update, move, comment, link | `github_projects` | `vikunja`, `memory` |
| `forge` | Branches and pull requests: open, read, merge, comment | `github` | `memory` |
| `chat` | Post to a channel, receive the owner's messages | `discord` | `builtin`, `memory` |
| `agents` | Run one agent session on a task | `claude_code`, `qwen_code` | `kiro`, `memory` |
| `checks` | Run a project's declared builds and tests | `docker` | `local` |

Two rules keep the routers small:

- **Few routed primitives.** A board engine implements about six operations. Everything richer
  (picking the next card, repeats, deadlines, the digest) is written once, on top of them.
- **`memory` engines are the test harness.** They let a whole dispatch cycle run offline, and they
  are the template a new engine is copied from.

### Shared types

A `datatypes/` package holds what every engine speaks: card and its fields, status, pull request,
account, message, outcome. No shared type carries an engine's own identifiers except as an opaque
reference.

### State is the source of truth

Today GitHub holds facts the dispatcher relies on: which pull requests belong to a card, whether a
pull request is approved, which cards block which. Those move into the factory's own state store,
and engines report events into it. That is what lets a board with no notion of pull requests, or a
forge where the owner can't approve their own work, behave the same as GitHub.

### Target layout

```
internal/src/simplesoftwarefactory/
├── datatypes/  # card, pull request, account, message, outcome
├── board/      # core.py + engines/
├── forge/      # core.py + engines/
├── chat/       # core.py + engines/
├── agents/     # core.py + engines/
├── checks/     # core.py + engines/
├── state/      # one module per group of tables, with a schema version
├── dispatch/   # cycle, pick, run, record, review
├── roles/      # worker, manager, overseer and secretary on one shared run path
├── commands/   # what you run: dispatch, board, serve, chat, doctor, setup, new_project, ...
└── utils/      # function router, locks, processes, the web pages' server
```

## Milestones

Each milestone leaves the code it touched in its final style. Check a box when its line is done.

### 0. Safety net

- [x] Tests that pin down what the dispatch cycle and the review sync do today.
- [x] Every module's test passes on Linux and macOS.

**Done when** the tests pass on the current code and would fail on a change in behavior.

### 1. Foundations

- [x] `utils/function_router.py`, as in the motif.
- [x] Portable file locks and process control in `utils/`, replacing direct `fcntl` and
      process-group calls.
- [x] `datatypes/`: cards, pull requests, messages and runs, shared by every engine.
- [x] `state/` split into modules, with a schema version and ordered migrations.
- [x] `docs/soupcoder/` deleted; the README and contributor notes point at the public guide.

**Done when** only `utils/` touches OS-specific calls, and the new state code opens an existing
database without changes.

### 2. Routers around today's behavior

- [x] `board`, `forge`, `chat`, `agents` and `checks` each have `core.py` and `engines/`, with the
      current code moved in.
- [x] A `memory` engine for board, forge, chat and agents.
- [x] The config names each engine (`[engines]` in platform.toml); left out, it means today's tools.
- [x] The agent contract covers everything callers pass: sandboxing, credentials, session,
      model, and how an engine reports a usage limit and its reset time.

**Done when** a full dispatch cycle runs offline on the memory engines, and the branch behaves
like `main` on a real trial project. The first half is true; the trial is milestone 6.

### 3. Core rewrite

- [x] One run path for worker, manager, overseer and secretary (`roles/run.py`): session, run log,
      outcome, usage limits.
- [x] `dispatch/` as small steps, replacing `work_project` and `check_reviews`. The old
      `dispatcher.py`, `launcher.py`, `manager.py`, `overseer.py` and `repo_access.py` are deleted.
- [x] A card's pull requests tracked in state, so a board that follows none still works.
- [x] Prompts that name no specific tool.
- [x] Every script is a module in `commands/`, run as `python -m simplesoftwarefactory.commands.<name>`;
      `scripts/` holds one-line wrappers.
- [x] Every file passes the guide's lint rules: the list of exempt files in `internal/pyproject.toml` is gone.
- [x] Every docstring in the guide's `--- Arguments ---` form.
- [x] `Settings.github_token`, `board_owner` and `github_host` removed: only the GitHub engines know them.

**Done when** nothing in `dispatch/`, `roles/` or `state/` imports an engine by name, and no
function there runs much past 100 lines.

### 4. Running under restrictions

- [x] `checks` engine `local`: plain processes, no Docker.
- [x] One portable scheduler process: `commands/serve.py` runs the sync, the cycle and the chat bridge
      from one terminal. The systemd timers stay as the other way.
- [x] Single-login mode (`single_login = true` under `[github]`): no bot account, and no step that
      needs admin rights.
- [x] Approval by moving the card to Merge, for owners who can't approve their own pull request.
- [x] `projects.toml` lists each project's `repo` and `branch`; the doctor checks them.
- [x] Adopting an existing repo without any step that needs admin rights.
- [x] Self-update only where it is asked for (`self_update = true` under `[dispatcher]`).
- [x] Platform commands for agents that hold no secrets: a sandboxed agent asks through
      `.cache/platform/run`, and the platform runs the command with its own access and the agent's role
      (`roles/command_exchange.py`).
- [x] Optional sandbox for managers: `sandbox = true` on a project's manager.

**Done when** a project runs end to end on Windows with one GitHub login and no Docker. Not yet
tried on Windows: everything was built and tested on macOS.

### 5. New engines

- [x] `board` engine `web`: a board the platform hosts itself (in place of Vikunja, see the decisions).
- [x] `chat` engine `web`: a chat page the platform hosts itself, on the same small server.
- [x] `agents` engine `kiro`, written from Kiro's documentation and not yet run against a real install.
- [x] `board` engine `vikunja`: dropped (2026-12-11). The web board covers it.

**Done when** a project runs with none of GitHub Projects, Discord or Claude Code.

### 6. Trial and merge

- [x] Trial: a live install moved to the branch and ran on it (in place of a second install beside it).
- [x] `docs/setup.md`, the README and `config.example/` cover the new engines and commands.
- [x] `docs/design.md` describes the engines, the package's parts and where engines differ. Its sections on
      the cycle, the board and the agents still describe the default tools, which is what they do.

**Done when** the trial is clean; then `refactor` merges into `main`. Done.

## Working rules

- **`main` stays working.** All of this happens on `refactor`; `main` gets only small fixes until
  the merge.
- **Behavior first, then shape.** Milestones 0 to 2 change no behavior. New behavior starts at 3.
- **Milestones 0 to 3 are done in order by one hand,** since they set the shapes everything else
  follows. Items in 4 and 5 are independent once milestone 2 is done and can be worked as
  separate cards.
- **No engine before its second user.** A feature with one backend gets no router (the motif's own
  rule); the five above each have two in this plan.

## Progress notes

Where the branch stood before the trial. Since then the GitHub engines, the Discord bridge and the systemd
installer have all run for real; Windows and Kiro have not.

- **Everything runs on the routers.** `board`, `forge`, `chat`, `agents` and `checks` each have a `core.py` that
  routes to `engines/`. Nothing outside an engine imports one by name; the engine comes from the config
  (`settings.py`) and travels in a source object (`BoardSource`, `ForgeSource`, `ChatSource`).
- **Tests.** Every module has a `test_file()`; `pytest internal` runs them all (97), and `ruff` and `pyright`
  pass with no errors. The dispatch and role tests run whole cycles on the memory engines.
- **Never run for real on this branch:** the GitHub engines against GitHub, the Discord bridge, the systemd
  installer, anything on Windows, and Kiro. The web chat and web board were run for real on a throwaway
  config. The trial in milestone 6 is where the rest gets proven.
- **Moving the live install onto this branch** means running `commands.install_services` again: the units now
  start `python -m simplesoftwarefactory.commands.dispatch` and `commands.chat` instead of the scripts (the
  scripts still work as wrappers, so the old units keep running until then).

## Decisions to confirm

Choices made along the way that are the owner's to overrule.

1. **Board functions take no `engine` argument.** The motif's public function takes `engine=`; here the engine comes
   from the board's source, so it is chosen once in the config instead of at each of a hundred call sites.
2. **One router per operation,** as the motif has it, rather than one router returning a whole engine object.
3. **Line length is 120 and the lint rules are the guide's,** for every file. Two lines carry a `noqa` with its
   reason: the GitHub REST helper returns `Any`, and the check watcher catches every exception so a worker is
   always answered.
4. **The type checker is still pyright.** The guide's template uses mypy; switching is a separate, small change.
5. **A web board instead of Vikunja.** The board for machines without GitHub Projects is one the platform hosts
   itself: no install, no account, tested here. A Vikunja engine is still possible later and would be written
   blind against its API.
6. **Moving an owner-review card to Merge approves it.** The sync no longer sends such a card back to Review
   when it finds no approval on the pull request; instead the manager's own move of it to Merge is refused, so
   the move can only be the owner's.
7. **Self-update is off unless asked for** (`self_update = true`).
8. **Single-login mode skips the steps that need admin rights** (branch protection, inviting a bot) and is
   named `single_login`. The forge's owner option reuses `board_owner`.
9. **Commands are package modules** (`python -m simplesoftwarefactory.commands.board`), with `scripts/` kept
   as wrappers. Managers open and merge pull requests through the board command (`open-pull`, `merge-pull`)
   instead of `gh`.
10. **The local checks engine confines nothing:** a check runs as a plain process with the machine's access.
11. **Each project names its `repo` (and optionally `branch`) in projects.toml;** the new-project command
    writes it. Without it the repo is read from the folder's origin, as before.
12. **The web pages' password is HTTP Basic over plain HTTP.** Fine on one machine or a trusted network;
    anything wider needs HTTPS in front.
13. **Names kept for now:** the state table `cross_pulls`, the column `discord_message_id`, the service unit
    `simplesf-discord`, and `scripts/discord_bridge.py`. Renaming them touches the live install's data.
14. **A worker added to a team becomes assignable after the next cycle** (when the board is prepared again).
15. **The daily and monthly texts say "the owner"** where they used a name.
16. **Only a manager can turn its sandbox on.** Workers are always sandboxed; the overseer and secretary keep
    the machine's access, since setting up projects needs it. A sandboxed manager may ask for two commands, the
    board and the checks, and may not name a file outside its folder in their arguments.

## Not in this plan

Streaming agent output into chat, voice, and engines for Jira, Slack, Teams and GitLab. The routers are what make each of these a small, separate job later.
