# Config design

How the platform is configured, for one repo or for every project on a machine. This is the
design agreed in discussion on 2026-12-11. It is built and on `main`; "What is built"
below says what was checked and what was left.

## The idea

Every setting belongs to a person or to a project. "Global" and "local" are two places to stand,
not two modes, and there is only ever one factory per machine.

| Scope | What it holds | Where it lives |
|---|---|---|
| User | who you are, logins and accounts, working hours, run limits, the board and chat tools, the local model, the list of projects | one file in the per-user config folder |
| Project | repo and branch, the team (roles, agent, model), checks, daily cap | a file in the project's repo, committed |
| Secrets | tokens | environment variables, or a `.env` beside the user file; never in a repo |

```toml
# ~/.config/simplesoftwarefactory/config.toml
version = 1
owner = "Ada"

[engines]
board = "web"

[[projects]]
folder = "~/Code/garden"

[[projects]]
folder = "~/Code/shed"
```

```toml
# ~/Code/garden/.simplesf/project.toml
version = 1
name = "Garden Planner"
manager = { name = "Gardener", agent = "claude_code" }
workers = [{ name = "Digger", agent = "kiro" }]
```

## How it is used

- **One repo.** `cd` into it, `simplesf init`, `simplesf serve`. The first `simplesf init` on a machine also makes
  the user file, asking for the logins and tools once. Later ones only ask about the project.
- **Every project.** `simplesf serve --all`, or the always-on service, runs every registered project.
  `simplesf serve` outside any project's repo does the same.
- **A team.** The project file is committed, so a teammate who clones the repo gets the team
  setup and supplies only their own logins.

## Growing from one project to many

A person who starts with one repo, adds a second, then wants one place to watch them all must
not have anything to merge or translate. The design gives that by never creating anything
separate in the first place:

1. **There is one user file from the first `simplesf init`.** Logins, tokens and tools are never
   written into a repo, so there are no per-project platform configs to merge later.
2. **`simplesf init` registers the project** in the user file's list. The factory for all projects
   exists from day one with one project in it; nobody switches to it.
3. **Project files never move.** Each stays in its repo, the same file whether the project is
   run alone or with the others.
4. **One state store per machine, keyed by project.** A board or chat opened from inside a repo
   is that project's part of the one store; opened outside, it shows every project. The second
   project does not get a second board, it gets a second lane.
5. **A project that was given its own board or chat keeps it.** When boards can be chosen per
   project, the platform reads each project's cards from wherever they are and the overview
   lists them together. Boards are never merged.

So going from one project to many is running `simplesf serve --all` where `simplesf serve` was run before.
What does change at that point is shared across projects already: the limit on runs at once, the
accounts' usage limits, and the optional overseer, which only makes sense with several projects.

The one case that needs moving anything is two factories started on two different machines: the
history and any self-hosted board live in each machine's state store. An export and import of one
project's state covers it, and is left for when someone needs it.

## Rules under the hood

- **Which project a command means:** `--project` if given; otherwise the repo the command is run
  in, if it has a project file; otherwise every registered project.
- **Precedence:** built-in defaults, then the project's own file, then the project's block in
  the user file. The block wins because it is the more specific: this project, on this machine.
  Secrets come from the `.env`, and from environment variables, which win.
- **Where the user file is:** `--config`, then `SIMPLESF_CONFIG`, then the per-user config folder.
  Never beside the code.
- **A second, separate factory on one machine** is a second user file, named with `--config` or
  `SIMPLESF_CONFIG`. It must not share the first one's state, so a user file other than the default
  names its own state folder with a `state_dir` key, and the platform refuses to start without it.
- **Inline projects.** A project's block may be written in the user file with the same keys, for
  repos that files cannot be added to. Today's installs are this case, so they keep working, and
  blocks move into repos one at a time.
- **The chat and the board page are the machine's, never one project's.** A chat bridge limited to
  one project would take the other projects' messages and drop them. So `simplesf serve` in a repo
  limits the card work to that project, while the bridge it starts serves every project, and a
  second bridge on the same machine steps aside.
- **Locks.** One per project, so a `simplesf serve` in a repo and the service never work it at once.
  Account locks stay machine-wide.
- **What a project file may not set.** Secrets, and which account pays for a run (`account`,
  `billing`): the file arrives with a clone and its reader did not write it. The files it names
  (worker files, instructions) must be inside the repo, so it cannot have an agent read anything
  else on the machine.
- **Where a project's file is read from.** The owner's checkout of the repo, not the agents'
  working copies. An agent's change to it does nothing until it is merged and the owner's
  checkout has it.
- **`simplesf config show`** prints each setting in effect and the file it came from.
- **`version`** in both files, so a later release can change the format and say what to update.

## Moving an existing install

1. Move `platform.toml` to the per-user folder as `config.toml`, and append `projects.toml` to it
   (it holds only `[[projects]]` blocks, so the result is valid as it stands).
2. Move `.env` beside it.
3. Rerun `simplesf install-services`.

`simplesf doctor` names these steps when it finds the old files.

## What is built

- One `config.toml` in the per-user folder, `simplesf --config` and `SIMPLESF_CONFIG`, `state_dir` for a
  config that is not the default one, secrets from the `.env` or the environment, and the message
  that says how to move a config of the older layout.
- `.simplesf/project.toml`, its limits, and the block that wins over it.
- `simplesf init`, `simplesf add`, `simplesf config`, and `simplesf new-project` writing the project's file into the
  new repo.
- `simplesf serve` for the project it is run in, `--all`, and `--project`; `simplesf board`, `simplesf dispatch`,
  `simplesf run-check` and `simplesf prepare-repo` taking the project from the folder they are run in.
- `simplesf setup` offering the self-hosted board and chat and a single GitHub login first.

Checked by hand, in a throwaway home folder on macOS: a first `simplesf init` making the config and
the project, a second project joining it, `simplesf config`, the board from inside each repo, the
one-project limit, and a second config refused until it named its own state folder.

Since then a real install on Linux, with GitHub, was moved to this config and runs on it. Not
checked: Windows.

Left out, on purpose:

- A board page served on another port when the usual one is taken.
- The `version` key is checked, but there is no second version yet, so nothing migrates.

## Open choices

Settled on 2026-12-11:

- The project's folder in its repo is `.simplesf/`, with `project.toml` in it and room for more.
- `simplesf setup` offers an overseer by default. Its other defaults stand: no git repo for the
  config's folder, and the platform acting as the owner on GitHub.

Still open:

1. What a plain `simplesf serve` inside a repo does. Built as that project only.

## Left for later

- Board and chat tool chosen per project (today all projects share one of each).
- Secrets from the system keychain or a secret manager.
- Several machines sharing one factory, and moving a project's state between machines.
