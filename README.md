# SimpleSoftwareFactory

Agents that carry your projects forward on their own. Each project gets a small team of AI
agents (a manager you talk to, and workers that do the cards) that work through its cards on a
GitHub Projects board, deliver every change as a pull request, and talk to you on Discord only
when something needs you.

It runs on one Linux machine of yours, using Claude Code (on your subscription or API key) and,
optionally, a local model on your own GPU through Qwen Code.

Those are the defaults, not requirements. Each job has interchangeable engines: the board can be
one the platform hosts itself, so can the chat, checks can run without Docker, agents can run on
the Kiro CLI, one GitHub login is enough, and a single `serve` command replaces the services on
Windows or macOS. See [Other setups](docs/setup.md#other-setups-choosing-the-tools).

## How it works

- **The board is the plan.** All your projects share one GitHub Projects board, a swimlane each.
  A card is an issue in the project's repo, with a **Done when** line. The top To Do card is
  always the next one worked.
- **A dispatcher, not an agent, decides what runs.** Every 15 minutes during your working hours
  it picks each project's next card and hands it to the worker it is assigned to, within daily
  caps and a limit on runs at once.
- **Workers do the cards,** each in its own copy of the repo, sandboxed: a Claude Code worker in
  Claude Code's sandbox, a local-model worker in a Docker container with no credentials. Each run
  ends with an outcome (done, progress, blocked, or a question for you), and the platform pushes
  its work as a bot account.
- **Work arrives as a pull request.** Your manager merges finished work when it is clean and
  tested. You review only major changes: a card labeled `owner-review` waits for you to merge it.
  Comment on a pull request and the worker revises it; label a card `auto-merge` to have the
  platform merge it at once.
- **You review from a slide deck, not from the code.** Work that waits for you comes with a
  review page the platform hosts: a few slides your manager makes, with screenshots of what
  changed, the decisions made and what was not tested, and an Approve and a Revise button. It is
  made for a phone. The pull request is one link away when you want the code. Each card's review
  keeps one link, and every version presented there stays readable.
- **One app shows everything.** The home page leads with what needs you, the week's figures and
  costs, and every project. Each project has a page with its board, team, charter, activity and
  reviews, each card has a page with its runs and review history, and every agent is on one
  roster.
- **Each project's manager** is who you talk to, in the project's Discord channel, at any hour.
  It plans with you, keeps the board right, assigns cards, and answers the workers' questions so
  you don't have to.
- **An optional overseer** above the managers tracks every project, posts a daily update,
  relays your instructions, and sets up new projects. An optional **secretary** is a cheaper copy
  of it for day-to-day admin (on Haiku by default), in its own channel. An optional **advisor** is a
  copy of the overseer on Fable at high effort, for the hardest decisions, in `#advisor`.
- **You hear only what needs you:** reviews, questions, blocked cards and failures ping you in
  `#needs-you`; everything else is quiet.

[docs/design.md](docs/design.md) explains it all in detail.

## Setting it up

The quickest start is one repo, with the board and chat the platform serves itself. You need git,
a GitHub token, and an agent tool such as Claude Code, logged in.

```bash
git clone https://github.com/jsbryaniv/SimpleSoftwareFactory.git && cd SimpleSoftwareFactory
uv venv --python 3.12 --seed .venv && .venv/bin/pip install -e ".[dev]"
source .venv/bin/activate

cd ~/Code/MyRepo
simplesf init       # the first time, asks about you and your tools; then makes this repo a project
simplesf doctor     # checks everything, says how to fix it
simplesf serve      # works this project's cards; the board is at http://127.0.0.1:8765/board
```

Run `simplesf init` in a second repo and it joins the first: `simplesf serve --all` (or the Linux services,
`simplesf install-services`) then works every project from one place, with nothing to merge.

The full setup, on a Linux machine that stays on with a GitHub Projects board, Discord, a second
GitHub account for the bot, Docker and systemd, is in [docs/setup.md](docs/setup.md).

## Configuration

Settings belong either to you or to a project:

- **Yours** are in one file, `config.toml`, in your per-user config folder (`simplesf config path` says
  where): you, the board and chat tools, working hours, accounts, and the list of projects.
  Tokens sit beside it in `.env`, or in environment variables.
- **A project's** are in its repo, in `.simplesf/project.toml`, committed with it: its name, team and
  daily cap. It holds no secrets, so a teammate who clones the repo gets the team and supplies
  their own logins.

`simplesf config` shows every setting in effect and the file it came from.
[config.example/](config.example/) has a working sample of both files with every setting
explained. Each team member can choose its tool (`claude_code`, `qwen_code` or `kiro`), its model,
and how it is paid for (`subscription`, `api` or `local`). Left out, everyone runs on Claude Code:
managers and the overseer on Opus, workers on Haiku.

`simplesf --config FILE` (or `SIMPLESF_CONFIG`) runs a second, separate factory on the same machine, which
keeps its own state.

## Everyday use

```bash
simplesf dispatch status                               # next card per project, recent alerts
simplesf board list                                    # inside a project's repo
simplesf board --project "Garden Planner" list         # from anywhere
simplesf board --help                                  # add, move, edit, link, close ...
simplesf board pause                                   # stop card work; resume undoes it
simplesf run-check --check tests                       # one of a project's checks
simplesf usage-report                                  # what each project costs
```

Mostly, though, you talk to the managers in the chat and decide the reviews that reach you.

## Layout

- `pyproject.toml`: the package's metadata and the settings of its tools
- `src/simplesoftwarefactory/`: the Python package
- `scripts/`: one-line wrappers that run the same commands as `simplesf` straight from a clone
  (`python scripts/dispatch.py status` is `simplesf dispatch status`)
- `config.example/`: a sample `config.toml`, project file and `.env`
- `docs/`: the design, the setup guide, how to contribute, and the plans

## Development

```bash
.venv/bin/python -m pytest     # every module's test_file()
.venv/bin/ruff check src scripts
.venv/bin/pyright
```

Issues and pull requests are welcome. [docs/contributing.md](docs/contributing.md) says how to
change the code: the checks, the [SoupCoder](https://github.com/jsbryaniv/SoupCoder) style, and
how a merged change goes live.

## License

MIT: see [LICENSE](LICENSE).
