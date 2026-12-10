# Refactor plan: one generic core, many engines

This plan turns SimpleSoftwareFactory from a working prototype tied to specific tools into a
general platform with clean, readable code. It is the reference for anyone, person or agent,
working on the `refactor` branch.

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
└── utils/      # function router, locks, processes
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
- [x] `datatypes/cards.py`: card, status, field, pull request and board, shared by every board engine.
- [ ] `datatypes/`: account and message types (moved when agents and chat get their routers).
- [x] `state/` split into modules, with a schema version and ordered migrations.
- [x] `docs/soupcoder/` deleted; the README and contributor notes point at the public guide.

**Done when** only `utils/` touches OS-specific calls, and the new state code opens an existing
database without changes.

### 2. Routers around today's behavior

- [ ] `board`, `forge`, `chat`, `agents` and `checks` each have `core.py` and `engines/`, with the
      current code moved in.
- [ ] A `memory` engine for board, forge, chat and agents.
- [ ] The config names each engine; left out, it means today's tools.
- [ ] The agent contract covers everything callers pass: sandboxing, credentials, session,
      model, and how an engine reports a usage limit and its reset time.

**Done when** a full dispatch cycle runs offline on the memory engines, and the branch behaves
like `main` on a real trial project.

### 3. Core rewrite

- [ ] One run path for worker, manager, overseer and secretary: session, run log, outcome,
      usage limits.
- [ ] `dispatch/` as small steps over a run context, replacing `work_project` and
      `check_reviews`.
- [ ] A card's pull requests, approvals and blockers tracked in state.
- [ ] Prompts that name no specific tool; engines supply their own wording where needed.
- [ ] The library no longer shells out to `scripts/`, changes `os.environ`, or reads paths at
      import.

**Done when** nothing in `dispatch/`, `roles/` or `state/` imports an engine by name, and no
function there runs much past 100 lines.

### 4. Running under restrictions

- [ ] `checks` engine `local`: plain processes, no Docker.
- [ ] One portable scheduler process, replacing the systemd timers (which stay as one way to keep
      it running).
- [ ] Single-login mode: no bot account; the factory marks its own comments and commits so the
      owner's are still heard.
- [ ] Approval by moving the card, for owners who can't approve their own pull request.
- [ ] `projects.toml` lists each project's repo and working branch; the doctor checks them.
- [ ] Adopting an existing repo without any step that needs admin rights.
- [ ] A board command for agents that holds no secrets.
- [ ] Optional sandbox for managers.

**Done when** a project runs end to end on Windows with one GitHub login and no Docker.

### 5. New engines

- [ ] `board` engine `vikunja`.
- [ ] `chat` engine `builtin`: a minimal local chat, hostable so another machine can reach it.
- [ ] `agents` engine `kiro`.

**Done when** a project runs with none of GitHub Projects, Discord or Claude Code.

### 6. Trial and merge

- [ ] A second install from the branch runs beside the live one for several days.
- [ ] `docs/design.md`, `docs/setup.md` and the README rewritten for the new shape.

**Done when** the trial is clean; then `refactor` merges into `main`.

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

Where the branch stands, for whoever picks it up next.

- **Board (milestone 2, in progress).** `board/core.py` routes ten operations to `engines/memory.py` and
  `engines/github_projects/`. The GitHub engine's `core.py` fits the old board code, now `api.py` beside it, to the
  shared types. The dispatcher, manager, overseer and scripts still import `api.py` directly; they move onto
  `board/core.py` when they are rewritten in milestone 3, and `api.py` then loses the functions only they used.
- **A board's engine travels with the board.** `load_board` takes a `BoardSource` (engine name plus the options the
  engine needs); every later call routes by `board.source.engine`, so callers never pass an engine.

## Decisions to confirm

Choices made along the way that are the owner's to overrule.

1. **Board functions take no `engine` argument.** The motif's public function takes `engine=`; here the engine comes
   from the board's source, so it is chosen once in the config instead of at each of a hundred call sites.
2. **One router per board operation,** ten in all, as the motif has it, rather than one router returning a whole
   engine object.
3. **Line length is 120 and the lint rules are the guide's,** for new code. Files not yet rewritten are listed as
   exempt in `internal/pyproject.toml` and leave the list as they are rewritten.
4. **The type checker is still pyright.** The guide's template uses mypy; switching is a separate, small change.

## Not in this plan

Streaming agent output into chat, voice, a built-in board interface, and engines for Jira, Slack,
Teams and GitLab. The routers are what make each of these a small, separate job later.
