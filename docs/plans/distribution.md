# Distribution plan

How SimpleSoftwareFactory goes from "clone the repo" to something a stranger can install, set up
and keep up to date in the way the Python community expects. Items marked **Decision** need the
owner's answer before the work starts; the answers given so far are under "Decisions" at the end.

## Progress

- [x] The `ssf` command, with `--version`.
- [x] Phase 1, items 1 to 6: the code runs as an installed package. A wheel built from the branch,
      installed into a clean environment with no clone, ran `ssf doctor` and `ssf dispatch status`
      against a config in the per-user folder (macOS only so far).
- [x] Phase 2, items 1 to 5: `pyproject.toml` at the root with full metadata; Discord is an extra.
- [ ] Phase 1, item 7: the clean-install check as something that runs on every change (with
      Phase 4).
- [ ] Everything else.

The code itself then moved from `internal/src/` to `src/`, the standard layout, since `internal/`
held nothing else once `pyproject.toml` had left it.

What changes for an existing clone: reinstall once with `pip install -e ".[dev]"` (the old
`internal[dev]` path is gone), and the checks are now `pytest`, `ruff check src scripts` and
`pyright` from the root. Config, state and services stay where they are on Linux. On macOS the
state folder moves from `~/.local/state` to `~/Library/Application Support`.

## The target

A new user, on Linux, macOS or Windows, does this and nothing else:

```
uv tool install simplesoftwarefactory      # or: pipx install simplesoftwarefactory
ssf setup                                  # asks a few questions, writes the config
ssf doctor                                 # says what is missing and how to fix it
ssf serve                                  # runs it
```

`uv tool install` and `pipx install` are the standard ways to install a Python command-line
application: each puts the tool in its own environment and its command on the path. `uv` also
fetches a suitable Python when the machine has none, so Python itself stops being a prerequisite.
Upgrading is `uv tool upgrade simplesoftwarefactory`; removing is `uv tool uninstall`.

A downloadable desktop application, a Docker image and a Homebrew formula are not part of this
plan. The users are developers who already have git and an agent tool; a signed installer for
three systems is a large standing cost for no gain to them. A Docker image is worth revisiting
later for people who run it on a server.

## Where the project stands

| Area | Today | Standard |
|---|---|---|
| Package metadata | name, version, description, license | also readme, authors, URLs, keywords, classifiers |
| Layout | `pyproject.toml` in `internal/`, README and LICENSE at the root | all three in one folder |
| Command | `ssf` exists | also `--version`, consistent help and exit codes |
| Install without a clone | breaks in four places | works |
| Config location | `config/` beside the code | the per-user config folder of each system |
| State and logs | `~/.local/state` on every system | the per-user state folder of each system |
| Dependencies | `discord.py` always installed | optional tools as extras |
| Automated checks | run by hand | run on every push, on all three systems |
| Releases | none | tagged versions, changelog, published to PyPI |
| Upgrades | `git pull` by the platform itself | the installer's upgrade command |
| Community files | LICENSE only | contributing, security, conduct, issue forms |
| Docs | written for a clone on Linux | quickstart for the installed command, per system |

## Phase 1: Works from a plain install

The code must stop assuming it lives in a git clone.

1. **Config folder.** Use, in order: `SSF_CONFIG` if set; `config/` beside the code if the code is
   a clone (so today's installs do not move); otherwise the per-user config
   folder (`~/.config/simplesoftwarefactory` on Linux, `~/Library/Application Support/...` on
   macOS, `%APPDATA%\...` on Windows). The `platformdirs` library is the standard way to get
   these paths.
2. **State and logs.** Same treatment for the state folder, which today is `~/.local/state` even
   on Windows. Existing Linux installs resolve to the same path, so nothing moves.
3. **Files shipped with the package.** The review workflow file is found by a path through the
   repo; read it from inside the installed package (`importlib.resources`). `ssf setup` should
   write the example config from templates inside the package, so `config.example/` does not have
   to exist on the user's disk.
4. **Self-update.** It runs `git pull` on the clone. Keep it for clones, where it is already off
   unless asked for. For an installed package, never update itself; `ssf doctor` says when a
   newer release exists and names the upgrade command.
5. **Service installer.** The systemd units carry the clone's path. Write them from the running
   Python and the resolved config folder instead.
6. **Messages that name files in the repo.** Errors and help that say "see `config.example/`" or
   "run `scripts/setup.py`" should name `ssf` commands and a docs URL.
7. **Proof.** A check that builds the wheel, installs it into a fresh environment away from the
   repo, and runs `ssf setup`, `ssf doctor` and one dispatch cycle on the in-memory engines.

## Phase 2: Package metadata and layout

1. **Decision: where `pyproject.toml` lives.** PyPI shows the README as the project's page and
   expects the license file inside the package; build tools only include files from the folder
   that holds `pyproject.toml`. With it in `internal/`, the README and LICENSE at the root are
   out of reach. Three ways out:
   - **Move `pyproject.toml` to the repo root** and leave the code in `internal/src/`.
     Recommended. It is the one file every Python tool, GitHub's dependency scanner and
     `pip install git+URL` look for at the root. It breaks the no-root-config-files rule for
     exactly one file.
   - Keep it in `internal/` and copy the README and LICENSE in at build time. Works, but it is a
     custom build step that every contributor has to learn.
   - Keep it in `internal/` with a second, short README there. Two READMEs drift apart.
2. **Full metadata** in the standard form: `readme`, `authors`, `keywords`, `classifiers`
   (Python versions, operating systems, development status), `license` as an SPDX expression
   with `license-files`, and `[project.urls]` for the homepage, docs, issues and changelog.
3. **Optional tools as extras.** `discord.py` is only needed for the Discord chat. Make it
   `pip install simplesoftwarefactory[discord]`, and have the Discord engine say so when it is
   missing. Lower bounds on dependencies only, no upper caps.
4. **One source for the version**, shown by `ssf --version` and in `ssf doctor`.
5. **The names** (checked 2026-12-11). `simplesoftwarefactory` is free on PyPI, with or without
   hyphens. The command `ssf` is free where it matters: no Homebrew formula or cask installs a
   command of that name. Two unrelated libraries are called `ssf` (a spreadsheet number
   formatter on PyPI, last released in 2020, and its JavaScript original on npm); neither
   installs a command, and our package would not use that name, so they do not collide. A
   different project holds `software-factory` on PyPI, which is one more reason to keep the full
   name. A name is only held once something is published under it, so the first TestPyPI and
   PyPI upload should not wait long after the decision to release.
6. **Supported Python versions.** State them (3.12 and newer today) and test each one.

## Phase 3: The command line

The conventions most command-line tools follow (see clig.dev):

1. `ssf --version`, and `ssf` alone prints the commands (done).
2. Every command: `--help` with an example, errors on stderr, exit code 0 on success and non-zero
   on failure, no stack trace for an expected mistake such as a missing config.
3. **A missing config says what to do.** Any command run before `ssf setup` should print one line
   naming `ssf setup`, not a file-not-found error.
4. **`ssf setup` leads with the easiest path.** **Decision:** which setup is the default for a
   newcomer. Recommended: the web board, the web chat, local checks and `ssf serve`, which need
   only git, one forge token and an agent tool. GitHub Projects, Discord, Docker and the Linux
   services become choices the wizard offers, as they are in the config today.
5. `ssf doctor` reports the version, the system, where the config and state folders are, and
   which optional pieces are installed. This is what people paste into a bug report.
6. Commands that only make sense in one setup (`install-services` on Linux, `grant-access` with
   a bot account) say so plainly when run elsewhere.

## Phase 4: Automated checks

Nothing runs automatically today. Standard practice is a GitHub Actions workflow in `.github/`:

1. On every push and pull request: the tests, the linter and the type checker, on Linux, macOS
   and Windows, for each supported Python version. Windows has never been run; this is where it
   gets its first real test, and it will find problems.
2. The Phase 1 install check: build, install the wheel clean, run the commands.
3. A scan of dependencies for known vulnerabilities (`pip-audit`), and Dependabot for updates.
4. Branch protection on `main` requiring the checks, once they are stable.

## Phase 5: Releases and upgrades

1. **Versioning.** Semantic versioning, starting at `0.x` while the config format can still
   change. A git tag `v0.2.0` is a release.
2. **Changelog.** `CHANGELOG.md` in the "Keep a Changelog" form: what was added, changed, fixed
   and removed in each version, with breaking changes called out.
3. **Publishing.** A workflow that runs on a tag: build the wheel and source archive, check them,
   publish to TestPyPI, then to PyPI through "trusted publishing" (PyPI trusts the GitHub
   workflow directly, so no upload password is stored anywhere), and create the GitHub release
   with the changelog entry. **Decision:** the owner creates the PyPI account and approves the
   workflow as a publisher; this cannot be done for them.
4. **Upgrades that do not break installs.** A release may change the config keys or the state
   database. The state store needs numbered migrations that run on start. `ssf doctor` should
   name any config key a release renamed or dropped and say what replaces it.
5. **What a release must not break.** Write down what counts as the public surface: the `ssf`
   commands and their options, the config keys, and the files the platform writes into project
   repos. The Python modules are internal and may change freely.

## Phase 6: Documentation

1. **README rewritten for the installed command:** what it is in three sentences, the four-line
   quickstart, a screenshot of the web board, then links. The detail moves to the docs.
2. **`docs/setup.md` per path:** quickstart (web board and chat), then one section each for
   GitHub Projects, Discord, Linux services, the local model, and Windows.
3. **New pages:** upgrading, uninstalling (which folders to delete), troubleshooting, and a
   command reference generated from the commands' own `--help` so it cannot go stale.
4. **Decision: a docs website.** MkDocs on GitHub Pages is the common choice. Recommended later;
   Markdown files rendered by GitHub are enough for a first release.
5. **For contributors:** how to clone, install in editable mode, run the checks, and the style
   guide the code follows.

## Phase 7: Security and trust

This tool holds tokens and runs agents that write code, so newcomers will look for these first.

1. **`SECURITY.md`** saying how to report a vulnerability, with GitHub's private reporting
   turned on.
2. **A security page in the docs:** which tokens are needed and the least permissions each needs,
   what an agent can and cannot reach in each sandbox setting, and that local checks confine
   nothing.
3. **Safe defaults.** The secrets file written with owner-only permissions. The web pages
   listening on `127.0.0.1` only, and refusing another address without a password. A clear
   warning that the password travels unencrypted, with advice to put a reverse proxy in front
   for anything beyond one machine.
4. **Repo settings:** secret scanning and push protection on, and one scan of the git history
   for anything that should not be public before the project is promoted.
5. **No telemetry,** and a sentence in the README saying so.

## Phase 8: Community files

GitHub looks for these and shows a checklist under Insights → Community Standards. They can live
in `.github/`, which keeps the root clean.

1. `CONTRIBUTING.md`: how to propose a change, run the checks, and what a pull request needs.
2. `CODE_OF_CONDUCT.md`: the Contributor Covenant is the usual choice.
3. Issue forms for a bug report (asks for `ssf doctor` output) and a feature request, and a pull
   request template.
4. Repo description, topics and a social preview image, so it is findable.
5. **Decision: how much support to offer.** Say in the README which setups are supported (tested
   on every change) and which are best effort (written but not regularly run, such as Kiro).

## Phase 9: Running as a service on each system

`ssf serve` works everywhere but stops when the terminal closes.

1. Linux: the systemd user units, already there.
2. macOS (launchd) and Windows (Task Scheduler): **Decision.** Recommended to leave out of the
   first release and document `ssf serve` for both, then add them if people ask.

## Phase 10: One repo on its own

Deferred: not in the first release (see Decisions). Kept here as the design to start from.

Today the platform is one install that oversees every project. The same tool is also useful
inside a single repo: `cd` into it, set it up there, and have agents work that repo's cards,
with nothing else to register. This is how git, ruff and pre-commit already behave (settings for
the user, overridden by settings in the repo), so users will expect it, and it is the shortest
path from install to a first result.

It should not become a second mode with its own code paths. A repo on its own is the platform
with one project; the only thing that differs is where the config is found.

1. **Finding the config.** In order: `SSF_CONFIG` if set; a `.ssf/` folder in the current
   directory or any folder above it, up to the top of the git repo; then the per-user config
   folder. Every command prints which one it used when asked (`ssf doctor`).
2. **What the repo's folder holds.** `.ssf/platform.toml` with the settings, and a project entry
   whose folder is the repo itself, so `--project` is never needed there. It holds no secrets and
   is meant to be committed, so a team shares one setup.
3. **What comes from the user's folder.** The secrets file always, since tokens must never sit
   in a repo. Settings are read from the user's `platform.toml` first, then the repo's, and a
   table in the repo's file replaces the same table in the user's. So accounts, the working
   hours and the engines can be set once per user and overridden by a repo that needs to.
4. **State kept apart.** Boards, chats, logs and worker copies are stored per config, so two
   repos, or a repo and the all-projects install, never share a board or a database. Locks on
   accounts stay per user, so two installs cannot run the same login past its limit at once.
5. **Two servers at once.** Each `ssf serve` needs its own port for the web pages; pick a free
   one and print it when the configured one is taken.
6. **Setup.** `ssf setup` run inside a git repo asks whether to set up this repo alone or all
   projects, and writes to the matching place. One command, not two.
7. **No overseer or secretary** in a repo on its own; they exist to span projects. This is
   already how a config without them behaves.
8. **What is left out for now:** a board made of the repo's plain issues and labels (the GitHub
   board engine needs a Projects board today). The web board covers a single repo until someone
   asks for it.

The first two items change the same code as Phase 1 item 1, so they are designed together even
if the rest lands later.

## Order and size

| Step | Phases | Size | Blocks a first release |
|---|---|---|---|
| A | 1, and 2 items 1 to 4 | 1 to 2 days | yes |
| B | 3 | 1 day | yes |
| C | 4 | 1 day, plus whatever Windows turns up | yes |
| D | 6 items 1 to 3, 7, 8 | 1 to 2 days | yes |
| E | 5, with a first release to TestPyPI | 1 day | yes |
| F | 10 | 2 to 3 days | no: deferred |
| G | 6 item 4, 9 | later | no |

Steps A to C fit on the `refactor` branch before it merges. The trial of the refactor itself (a
second install beside the live one) is unaffected and should still happen first: publishing a
release of code that has not run for real would be the wrong order.

## Decisions

Made on 2026-12-11:

- `pyproject.toml` moves to the repo root. Done.
- `ssf setup` offers a newcomer the web board, the web chat and `ssf serve` first.
- One repo on its own (Phase 10) is not in the first release. The owner runs one install for
  all projects and nothing done for newcomers may disturb it.

Still open:

1. Keep the name `simplesoftwarefactory` and the command `ssf`. (Both are free; recommended.)
2. Who creates the PyPI account and when. (Only the owner can.)
3. A docs website now or later. (Recommended: later.)
4. Which setups are called supported and which best effort.
5. launchd and Task Scheduler installers in the first release. (Recommended: no.)
