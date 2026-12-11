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
- **Each project's manager** is who you talk to, in the project's Discord channel, at any hour.
  It plans with you, keeps the board right, assigns cards, and answers the workers' questions so
  you don't have to.
- **An optional overseer** above the managers tracks every project, posts a daily update,
  relays your instructions, and sets up new projects. An optional **secretary** is a cheaper copy
  of it for day-to-day admin (on Haiku by default), in its own channel.
- **You hear only what needs you:** reviews, questions, blocked cards and failures ping you in
  `#needs-you`; everything else is quiet.

[docs/design.md](docs/design.md) explains it all in detail.

## Setting it up

You need a Linux machine that stays on (systemd, Docker, git, `gh`, uv), Claude Code,
a second GitHub account for the bot, and a Discord server of your own.
[docs/setup.md](docs/setup.md) walks through it step by step; in short:

```bash
git clone https://github.com/jsbryaniv/SimpleSoftwareFactory.git && cd SimpleSoftwareFactory
uv venv --python 3.12 --seed .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python scripts/setup.py              # writes the config folder
.venv/bin/python scripts/doctor.py             # checks everything, says how to fix it
.venv/bin/python scripts/install_services.py   # the dispatcher, Discord bridge and helpers
.venv/bin/python scripts/new_project.py --name "Garden Planner" --charter-file charter.md
```

## Configuration

Everything about your setup lives in one folder, `config/` beside the code (or the folder in
`SSF_CONFIG`), kept out of this repo:

- `platform.toml`: you, the board, working hours, defaults, a local model server, accounts;
- `projects.toml`: the projects and their teams;
- `.env`: tokens and API keys.

[config.example/](config.example/) has a working sample with every setting explained. Each
team member can choose its tool (`claude_code`, `qwen_code` or `kiro`), its model, and how it is paid
for (`subscription`, `api` or `local`). Left out, everyone runs on Claude Code: managers and the
overseer on Opus, workers on Haiku.

## Everyday use

```bash
python scripts/dispatch.py status                          # next card per project, recent alerts
python scripts/board_cli.py --project "Garden Planner" list
python scripts/board_cli.py --project "Garden Planner" --help   # add, move, edit, link, close ...
python scripts/board_cli.py pause                          # stop card work; resume undoes it
python scripts/run_check.py --project "Garden Planner" --check tests   # a project's checks
python scripts/usage_report.py                             # what each project costs
```

Mostly, though, you talk to the managers in Discord and review pull requests.

## Layout

- `pyproject.toml`: the package's metadata and the settings of its tools
- `internal/src/simplesoftwarefactory/`: the Python package
- `scripts/`: the commands above, each a one-line wrapper around a module in the package's
  `commands/`. Installing the package also puts one `ssf` command on the path that runs any of
  them (`ssf dispatch status`, `ssf board --project "Garden Planner" list`); `ssf` alone lists them
- `config.example/`: a sample config folder
- `docs/`: the design, the setup guide, and the plans

## Development

```bash
.venv/bin/python -m pytest     # every module's test_file()
.venv/bin/ruff check internal scripts
.venv/bin/pyright
```

Issues and pull requests are welcome. The code follows the [SoupCoder](https://github.com/jsbryaniv/SoupCoder) style guide,
and every module ends with a `test_file()` that runs offline.

## License

MIT: see [LICENSE](LICENSE).
