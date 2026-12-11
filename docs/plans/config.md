# Config design

How the platform is configured, for one repo or for every project on a machine. This is the
design agreed in discussion on 2026-12-11. Nothing here is built yet; the code still reads
`platform.toml` and `projects.toml` from one folder.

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
projects = ["~/Code/garden", "~/Code/shed"]

[engines]
board = "web"
```

```toml
# ~/Code/garden/.ssf/project.toml
version = 1
name = "Garden Planner"
manager = { name = "Gardener", agent = "claude_code" }
workers = [{ name = "Digger", agent = "kiro" }]
```

## How it is used

- **One repo.** `cd` into it, `ssf init`, `ssf serve`. The first `ssf init` on a machine also makes
  the user file, asking for the logins and tools once. Later ones only ask about the project.
- **Every project.** `ssf serve --all`, or the always-on service, runs every registered project.
- **A team.** The project file is committed, so a teammate who clones the repo gets the team
  setup and supplies only their own logins.

## Growing from one project to many

A person who starts with one repo, adds a second, then wants one place to watch them all must
not have anything to merge or translate. The design gives that by never creating anything
separate in the first place:

1. **There is one user file from the first `ssf init`.** Logins, tokens and tools are never
   written into a repo, so there are no per-project platform configs to merge later.
2. **`ssf init` registers the project** in the user file's list. The factory for all projects
   exists from day one with one project in it; nobody switches to it.
3. **Project files never move.** Each stays in its repo, the same file whether the project is
   run alone or with the others.
4. **One state store per machine, keyed by project.** A board or chat opened from inside a repo
   is that project's part of the one store; opened outside, it shows every project. The second
   project does not get a second board, it gets a second lane.
5. **A project that was given its own board or chat keeps it.** When boards can be chosen per
   project, the platform reads each project's cards from wherever they are and the overview
   lists them together. Boards are never merged.

So going from one project to many is running `ssf serve --all` where `ssf serve` was run before.
What does change at that point is shared across projects already: the limit on runs at once, the
accounts' usage limits, and the optional overseer, which only makes sense with several projects.

The one case that needs moving anything is two factories started on two different machines: the
history and any self-hosted board live in each machine's state store. An export and import of one
project's state covers it, and is left for when someone needs it.

## Rules under the hood

- **Which project a command means:** `--project` if given; otherwise the repo the command is run
  in, if it has a project file; otherwise every registered project.
- **Precedence:** built-in defaults, then the user file, then the project file, then environment
  variables, then command-line options.
- **Where the user file is:** `--config`, then `SSF_CONFIG`, then the per-user config folder.
  Never beside the code.
- **A second, separate factory on one machine** is a second user file, named with `--config` or
  `SSF_CONFIG`. It must not share the first one's state, so a user file other than the default
  names its own state folder with a `state_dir` key, and the platform refuses to start without it.
- **Inline projects.** A project's block may be written in the user file with the same keys, for
  repos that files cannot be added to. Today's installs are this case, so they keep working, and
  blocks move into repos one at a time.
- **Locks.** One per project, so a `ssf serve` in a repo and the service never work it at once.
  Account locks stay machine-wide.
- **What a project file may not set.** Secrets, and which account a token goes to: the file
  arrives with a clone and its reader did not write it.
- **`ssf config show`** prints each setting in effect and the file it came from.
- **`version`** in both files, so a later release can change the format and say what to update.

## Moving an existing install

1. Move `platform.toml` to the per-user folder as `config.toml`, and append `projects.toml` to it
   (it holds only `[[projects]]` blocks, so the result is valid as it stands).
2. Move `.env` beside it.
3. Rerun `ssf install-services`.

`ssf doctor` names these steps when it finds the old files.

## Build order

1. One user file in the per-user folder, `--config`, secrets from `.env` or the environment, and
   the doctor message for old layouts.
2. The project file in a repo, the list of registered folders, `ssf init` and `ssf add`.
3. Which-project resolution from the current folder, `ssf serve` for one and `--all` for all, and
   per-project locks.
4. `ssf config show`.

## Open choices

1. The project file's name: `.ssf/project.toml` (room for more files later) or `ssf.toml` at the
   repo root (easier to spot).
2. Whether a plain `ssf serve` inside a repo runs that project only (as written above) or every
   project, with a flag for the other.

## Left for later

- Board and chat tool chosen per project (today all projects share one of each).
- Secrets from the system keychain or a secret manager.
- Several machines sharing one factory, and moving a project's state between machines.
