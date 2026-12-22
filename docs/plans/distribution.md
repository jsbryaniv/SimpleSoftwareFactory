# Distribution plan

How SimpleSoftwareFactory goes from "clone the repo" to something a stranger can install, set up
and keep up to date in the way the Python community expects. Items marked **Decision** need the
owner's answer before the work starts; the answers given so far are under "Decisions" at the end.

## Progress

- [x] The `simplesf` command, with `--version`.
- [x] Phase 1, items 1 to 6: the code runs as an installed package. A wheel built from the branch,
      installed into a clean environment with no clone, ran `simplesf doctor` and `simplesf dispatch status`
      against a config in the per-user folder (macOS only so far).
- [x] Phase 2, items 1 to 5: `pyproject.toml` at the root with full metadata; Discord is an extra.
- [x] Phase 10: the config for one repo and for many ([config.md](config.md) says what was built
      and checked). `simplesf setup` offers the self-hosted board and chat first (Phase 3, item 4).
- [ ] Phase 1, item 7: the clean-install check as something that runs on every change (with
      Phase 4).
- [ ] Everything else.

The code itself then moved from `internal/src/` to `src/`, the standard layout, since `internal/`
held nothing else once `pyproject.toml` had left it.

What changed for an existing install when it moved to this layout:

1. Reinstall once with `pip install -e ".[dev]"` (the old `internal[dev]` path is gone).
2. Move the config: append `projects.toml` to the end of `platform.toml`, save the result as
   `config.toml` in the per-user folder (`simplesf config path` prints it), and move `.env` beside it.
   Any command says this when it finds the old files.
3. Rerun `simplesf install-services`.

The checks are now `pytest`, `ruff check src scripts` and `pyright` from the root. State and
services stay where they are on Linux. On macOS the state folder moves from `~/.local/state` to
`~/Library/Application Support`.

## The target

A new user, on Linux, macOS or Windows, does this and nothing else:

```
uv tool install simplesoftwarefactory      # or: pipx install simplesoftwarefactory
simplesf setup                                  # asks a few questions, writes the config
simplesf doctor                                 # says what is missing and how to fix it
simplesf serve                                  # runs it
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
| Command | `simplesf` exists | also `--version`, consistent help and exit codes |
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

1. **Config folder.** Use, in order: `SIMPLESF_CONFIG` if set; `config/` beside the code if the code is
   a clone (so today's installs do not move); otherwise the per-user config
   folder (`~/.config/simplesoftwarefactory` on Linux, `~/Library/Application Support/...` on
   macOS, `%APPDATA%\...` on Windows). The `platformdirs` library is the standard way to get
   these paths.
2. **State and logs.** Same treatment for the state folder, which today is `~/.local/state` even
   on Windows. Existing Linux installs resolve to the same path, so nothing moves.
3. **Files shipped with the package.** The review workflow file is found by a path through the
   repo; read it from inside the installed package (`importlib.resources`). `simplesf setup` should
   write the example config from templates inside the package, so `config.example/` does not have
   to exist on the user's disk.
4. **Self-update.** It runs `git pull` on the clone. Keep it for clones, where it is already off
   unless asked for. For an installed package, never update itself; `simplesf doctor` says when a
   newer release exists and names the upgrade command.
5. **Service installer.** The systemd units carry the clone's path. Write them from the running
   Python and the resolved config folder instead.
6. **Messages that name files in the repo.** Errors and help that say "see `config.example/`" or
   "run `scripts/setup.py`" should name `simplesf` commands and a docs URL.
7. **Proof.** A check that builds the wheel, installs it into a fresh environment away from the
   repo, and runs `simplesf setup`, `simplesf doctor` and one dispatch cycle on the in-memory engines.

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
4. **One source for the version**, shown by `simplesf --version` and in `simplesf doctor`.
5. **The names** (checked 2026-12-12). `simplesoftwarefactory` is free on PyPI, with or without
   hyphens. The command is `simplesf`, the same name as the project folder `.simplesf` and the
   `SIMPLESF_*` variables. Nothing on PyPI, Homebrew or npm is called `simplesf`. It was `ssf` at
   first, which only makes sense to someone who already knows what it stands for. A
   different project holds `software-factory` on PyPI, which is one more reason to keep the full
   name. A name is only held once something is published under it, so the first TestPyPI and
   PyPI upload should not wait long after the decision to release.
6. **Supported Python versions.** State them (3.12 and newer today) and test each one.

## Phase 3: The command line

The conventions most command-line tools follow (see clig.dev):

1. `simplesf --version`, and `simplesf` alone prints the commands (done).
2. Every command: `--help` with an example, errors on stderr, exit code 0 on success and non-zero
   on failure, no stack trace for an expected mistake such as a missing config.
3. **A missing config says what to do.** Any command run before `simplesf setup` should print one line
   naming `simplesf setup`, not a file-not-found error.
4. **`simplesf setup` leads with the easiest path.** **Decision:** which setup is the default for a
   newcomer. Recommended: the web board, the web chat, local checks and `simplesf serve`, which need
   only git, one forge token and an agent tool. GitHub Projects, Discord, Docker and the Linux
   services become choices the wizard offers, as they are in the config today.
5. `simplesf doctor` reports the version, the system, where the config and state folders are, and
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
   database. The state store needs numbered migrations that run on start. `simplesf doctor` should
   name any config key a release renamed or dropped and say what replaces it.
5. **What a release must not break.** Write down what counts as the public surface: the `simplesf`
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
3. Issue forms for a bug report (asks for `simplesf doctor` output) and a feature request, and a pull
   request template.
4. Repo description, topics and a social preview image, so it is findable.
5. **Decision: how much support to offer.** Say in the README which setups are supported (tested
   on every change) and which are best effort (written but not regularly run, such as Kiro).

## Phase 9: Running as a service on each system

`simplesf serve` works everywhere but stops when the terminal closes.

1. Linux: the systemd user units, already there.
2. macOS (launchd) and Windows (Task Scheduler): **Decision.** Recommended to leave out of the
   first release and document `simplesf serve` for both, then add them if people ask.

## Phase 10: Config for one repo and for many

The design is in [config.md](config.md): one user file, one file per project in its repo, and no
separate modes. It replaces the earlier "one repo on its own" phase, which was deferred over a
misunderstanding: both uses are wanted.

## Order and size

| Step | Phases | Size | Blocks a first release |
|---|---|---|---|
| A | 1, and 2 items 1 to 4 | 1 to 2 days | yes |
| B | 3 | 1 day | yes |
| C | 4 | 1 day, plus whatever Windows turns up | yes |
| D | 6 items 1 to 3, 7, 8 | 1 to 2 days | yes |
| E | 5, with a first release to TestPyPI | 1 day | yes |
| F | 10 | about a week | yes |
| G | 6 item 4, 9 | later | no |

Steps A to C fit on the `refactor` branch before it merges. The trial of the refactor itself (a
second install beside the live one) is unaffected and should still happen first: publishing a
release of code that has not run for real would be the wrong order.

## Decisions

Made on 2026-12-11:

- `pyproject.toml` moves to the repo root. Done.
- `simplesf setup` offers a newcomer the web board, the web chat and `simplesf serve` first.
- Config works for one repo and for every project on a machine (2026-12-11, see
  [config.md](config.md)). An earlier "no" to this was a misunderstanding.

Still open:

1. Keep the name `simplesoftwarefactory` and the command `simplesf`. (Both are free; recommended.)
2. Who creates the PyPI account and when. (Only the owner can.)
3. A docs website now or later. (Recommended: later.)
4. Which setups are called supported and which best effort.
5. launchd and Task Scheduler installers in the first release. (Recommended: no.)

## Long-term scope

After the config work, and not part of this plan: the platform as the maintainer of a live
application, not only a builder of new ones. It reads issues as they are filed, triages them
(duplicate, needs information, bug, request), turns the real ones into cards, and has agents
reproduce and fix bugs, with the same review and merge rules as any other card.

## Next: one application of the platform's own

The direction after an existing install moved to this version. Item 1 is built, read-only: see
"The app" in [design.md](../design.md). The rest is not started.

Today the owner works in three places: a hosted board, a hosted chat, and the platform's review
pages. The aim is one application the platform serves itself, where the owner sees each
project's board, chat, charter and reviews, and approves work, in one interface. The web board,
the web chat and the review pages already run on one server; what is missing is listed below.

1. **One interface.** A home page per project that joins its board, chat, charter and reviews,
   and a front page of everything that waits for the owner.
2. **Notifications.** The hosted chat pings the owner's phone today. The platform's own pages
   need a replacement (web push, or email) before the hosted chat can be dropped.
3. **Moving off the hosted board and chat.** A one-time import of an existing board's cards into
   the web board, and a decision on how cards relate to the forge's issues and pull requests
   once they are no longer issues themselves.
4. **A small always-on server.** The application, the dispatcher and the state on a cheap
   machine. Agents that need more than that machine has, such as a local model on a GPU, keep
   running elsewhere, so the dispatcher must be able to start a run on another machine. That
   split does not exist yet: everything runs on one machine today.
5. **Sign-in.** A server on the public internet needs real sign-in; one on a private network
   (the setup guide's phone instructions) does not.
