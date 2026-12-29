# Setting it up

## The short way: one repo

With git, a GitHub token and an agent tool (such as Claude Code) logged in, install the code
(step 1 below), then in any repo of yours:

```bash
simplesf init       # the first time, asks about you and your tools; then makes this repo a project
simplesf doctor     # checks everything, says how to fix it
simplesf serve      # works this project's cards until you stop it
```

`simplesf init` offers a board and a chat page the platform serves itself
(`http://127.0.0.1:8765/board` and `http://127.0.0.1:8765/`), and acts on GitHub as you. It
writes two things: your own config, once, and `.simplesf/project.toml` in the repo, which you commit.
Run it in another repo and that project joins the first; `simplesf serve --all` then works them all.

The rest of this page is the full setup, for a machine that works your projects around the clock.

## The full setup

From nothing to a first card worked, in about an hour. You need:

This is the default setup; [Other setups](#other-setups-choosing-the-tools) below covers running
without a second GitHub account, GitHub Projects, Discord, Docker, systemd or Claude Code.

- **A Linux machine that stays on,** with systemd (user services), Docker, git, the GitHub CLI
  (`gh`) and [uv](https://docs.astral.sh/uv/) (which brings Python 3.12 if the system's is
  older). The services, the workers' containers and the checks run there.
- **Claude Code** on that machine, logged in (`claude`, then `/login`) with the subscription or API
  account the agents will use.
- **Two GitHub accounts:** yours, which owns the repos and the board, and a separate one for the
  bot, so agents never act as you and you can cut them off by revoking one token.
- **A Discord account,** for the private server the agents talk to you in.
- Optional: **an NVIDIA GPU** for a local model, with Qwen Code for its workers.

## 1. Install the code

```bash
git clone https://github.com/jsbryaniv/SimpleSoftwareFactory.git ~/Code/SimpleSoftwareFactory
cd ~/Code/SimpleSoftwareFactory
uv venv --python 3.12 --seed .venv      # --seed adds pip, which self-update uses
.venv/bin/pip install -e ".[dev]"
```

Activate the environment (`source .venv/bin/activate`) so `simplesf` is on your path, or write
`.venv/bin/simplesf` each time.
The install adds one `simplesf` command, used throughout this page; `simplesf` alone lists what it can do.

## 2. GitHub

1. **The bot's account.** Sign up a second GitHub account for the bot (a "machine user"). On it,
   make a classic personal access token (Settings → Developer settings → Tokens (classic)) with
   the **repo**, **project** and **workflow** scopes, and nothing more.
2. **Your `gh` login.** On the machine, run `gh auth login` as yourself (not the bot), with the
   `project` scope (`gh auth refresh -s project`). New projects' repos are created with it.
3. **The board.** On your account, make a new project (Projects → New project → Board). Note its
   number from its URL (`github.com/users/YOU/projects/N`). Add one text field named
   **Done when** (the field menu → New field → Text). The platform adds the rest of its fields
   (Worker, Start, Repeat, Due, Repos, Base branch) and statuses itself.
4. **Give the bot the board:** the board's settings → Manage access → add the bot's account
   with **Write**.

## 3. Discord

1. Make a new server for yourself (it stays private: nobody else needs to be in it).
2. In the [Developer Portal](https://discord.com/developers/applications), make a new
   application, then under **Bot**: reset and copy its token, and turn on the **Message Content
   Intent**.
3. Under **OAuth2 → URL Generator**, choose the `bot` scope and the permissions **View
   Channels, Manage Channels, Manage Webhooks, Send Messages, Manage Messages, Read Message
   History and Add Reactions**. Open the URL and add the bot to your server.
4. In your server, set the server's notifications to @mentions only. Once the bot has made
   `#needs-you`, set that channel to notify on all messages, so only pings buzz.

## 4. The config

```bash
simplesf setup
```

It asks for your name, where the cards and the chat are (answer `github` and `discord` for this
setup), your GitHub login, the board's number, whether the platform has its own GitHub account
(yes, here), your time zone and working hours, whether you want an overseer, and the two tokens.
It writes your config in the per-user config folder (`~/.config/simplesoftwarefactory` on Linux;
`simplesf config path` prints it):

| File | Holds |
|---|---|
| `config.toml` | You, the tools, working hours, defaults, a local model server, accounts, and the list of projects |
| `.env` | The tokens and any API keys: never committed. Environment variables of the same names work too |

A project's own settings (its name, team and daily cap) are not here but in its repo, in
`.simplesf/project.toml`. `simplesf config` shows every setting in effect and which file it came from, and
every setting is explained in [config.example/](../config.example/). If you say yes to git, the
config's folder is a git repo of its own: push it to a private repo of yours to keep its history, and the
platform pulls it each cycle and commits its own edits there (`.env` stays out).

Then check everything:

```bash
simplesf doctor
```

It says what is wrong and how to fix it. Projects come in step 6, so a project check can wait.

## 5. Start the services

```bash
simplesf install-services
sudo loginctl enable-linger $USER     # keep them running when you are logged out
```

This installs systemd user services: the dispatcher's timer (a cycle every 15 minutes), the board
sync timer (`simplesf-sync`, every 2 minutes, which keeps pull request approvals and merges on the
board quickly), the Discord bridge, the platform's own pages (`simplesf-pages`, the review pages), a
SearXNG search server for local workers, the checks proxy, and the local model server if
`config.toml` has one. Their names start with `simplesf-`. Check them with
`systemctl --user list-timers`, `journalctl --user -u simplesf-discord` and
`simplesf dispatch status`, which also lists what is paused, since when and why. The bot makes its Discord
channels on its first connection.

## 6. A first project

Write a short charter: why the project exists, what success looks like, and what agents may and
may not do. Then:

```bash
simplesf new-project --name "Garden Planner" --charter-file charter.md
```

It creates a private repo on your account (or adopts one with `--repo you/name`), invites the bot
with Write, adds the labels and the review workflow, writes the charter and a README, clones your
checkout to `~/Code/GardenPlanner` with its `.simplesf/project.toml`, and adds the folder to your
config's projects. For a repo that already exists, run `simplesf init` inside your checkout instead. With an overseer, you
can instead describe the project to her in `#overseer` and she runs it for you.

Talk to the project's manager in its Discord channel: tell it what you want first, and it writes
the cards. Or add one yourself:

```bash
simplesf board --project "Garden Planner" add --title "Hello" \
    --done-when "The README says hello." --status "To Do"
```

Within 15 minutes (during working hours) a worker picks it up, and a pull request arrives for
you to review in `#needs-you`.

## Other setups: choosing the tools

The steps above are the default: GitHub Projects, Discord, Claude Code, Docker and systemd. Each
job can be done by another tool, chosen under `[engines]` in `config.toml`
([config.example/](../config.example/) shows every key). The pieces are independent: change only
what you need.

**No second GitHub account.** Put your own token in `.env` as `GITHUB_TOKEN` and set
`single_login = true` under `[github]`. The platform then acts as you: it never invites a bot or
changes a repo's settings. GitHub won't let you approve your own pull request, so to approve an
`owner-review` card, move it to **Merge** on the board; the manager merges it from there.

**GitHub Enterprise.** Set `host = "github.example.com"` under `[github]`.

**A repo you can't create or administer.** Clone it yourself and run `simplesf init` in it. Nothing is
created or configured on the forge. Set `branch` in its `.simplesf/project.toml` if cards should start
from a branch other than the default. If you would rather not add a file to the repo, write the
project out in your own `config.toml` instead, as [config.example/](../config.example/) shows.

**A second, separate factory on one machine,** for example to keep work and personal projects
apart: `simplesf --config ~/work/config.toml setup`, then use `--config` (or `SIMPLESF_CONFIG`) with every
command. It keeps its own board, history and locks in the `state` folder beside its config.

**No GitHub Projects.** `board = "web"` gives you a board the platform hosts itself, at
`http://127.0.0.1:8765/board`: a column per status, and a form to add, edit, move and close cards.

**No Discord.** `chat = "web"` gives you a chat page the platform hosts itself, at
`http://127.0.0.1:8765/`, with a channel per project. Both pages listen on this machine only. To
reach them from another machine, set `host = "0.0.0.0"` under `[web]` and put `WEB_PASSWORD` in
`.env`; the password travels unencrypted, so keep that to a network you trust.

**No Docker.** `checks = "local"` runs a project's builds and tests as plain processes on the
machine, with nothing confining them.

**No systemd (Windows, macOS).** Skip step 5 and keep one terminal open with:

```bash
simplesf serve --all
```

It runs the board sync every 2 minutes, a cycle every 15, the chat bridge and the platform's own
pages, and writes their output to the logs folder it names. Run it or the services, not both.

**Kiro in place of Claude Code.** Install the [Kiro CLI](https://kiro.dev/docs/cli/), run
`kiro-cli login`, and set `agent = "kiro"` on the members that should use it: workers through
`[defaults] worker_agent = "kiro"`, a manager with `manager = { name = "...", agent = "kiro" }`,
an overseer the same way. Sandboxed members (workers) need Kiro's own command sandbox to start.
The Kiro engine was written from Kiro's documentation and has not been run against a real
install yet: expect to adjust it.

After changing any of these, run `simplesf doctor`: it checks the tools your choices need, and
nothing else.

## Reviewing from your phone

Finished work that waits for you has a review page: slides with screenshots, and an Approve and a
Revise button. The ping in `#needs-you` links to it, and `/reviews` lists every review. The pages
are served on the machine the platform runs on, at `http://127.0.0.1:8765` unless `[web]` says
otherwise, so out of the box the links open on that machine only.

The same server has the platform's app, starting at `/home`: what needs you across every project,
the figures and costs, and a tile per project. A bar across the top leads to every project
(`/projects`), the reviews (`/reviews`), all activity (`/activity`) and every agent (`/team`).
Each project has a page with tabs for its overview, board, team, charter, activity and reviews,
and each card has a page with its text, runs, pull requests and review versions. These pages only
read. The
boards on them are copies, read again every five minutes, and each says when it was read; cards
are changed on the board itself.

Whoever can open a review page can approve the work, so do not put the pages on the public
internet. The simplest private way to reach them from a phone is [Tailscale](https://tailscale.com),
a private network between your own devices:

1. Install Tailscale on the platform's machine and on your phone, and sign both in to the same
   account. This is the only sign-in; pages then open without one.
2. On the platform's machine, publish the pages to your own devices over HTTPS:

   ```bash
   sudo tailscale serve --bg 8765
   tailscale serve status              # shows the address, such as https://my-machine.my-tailnet.ts.net
   ```

3. Tell the platform that address, so the links in your pings use it. In `config.toml`:

   ```toml
   [web]
   url = "https://my-machine.my-tailnet.ts.net"
   ```

Leave `host` at `127.0.0.1`: Tailscale reaches the pages on the machine itself, and nothing else
on the network can. Use `tailscale serve`, not `tailscale funnel`, which would publish the pages
to everyone.

Approve moves the card to Merge for its manager, the same as moving it yourself. Revise hands
your note to the card's worker and moves the card back to In Progress. A card you already
decided another way (on the board, or on its pull request) is refused with a line saying where it
is.

## Optional: a local model

To run workers on your own GPU for free, add a `[model_server]` to `config.toml` (see
config.example/), download its model file into `model_dir`, set `[defaults] worker_agent =
"qwen_code"` (or `agent = "qwen_code"` on single workers), install Qwen Code
(`npm install -g @qwen-code/qwen-code`), and rerun `simplesf install-services`. Measure the
context window your GPU holds (load the server with a candidate `context`, check `nvidia-smi`,
leave some headroom).

## Optional: voice notes

Send a Discord voice message to an agent (in #overseer, #secretary or a project channel) and it
is transcribed on this machine with Whisper, handed to the agent as `(voice) <words>`, and the
reply comes back as text with a spoken clip made here with Piper (the first part of a long reply).
No speech leaves the machine, and no paid speech API is used.

1. Install the voice packages on this machine: `.venv/bin/pip install -e ".[voice]"`.
2. Get a Piper voice (an `.onnx` file and its `.json`) from the Piper voices on Hugging Face,
   and put its path in `tts_model`. Without a `tts_model` you still get transcription, but no
   spoken replies.
3. Add a `[voice]` table to `config.toml` (see `config.example/`), for example
   `whisper_model = "small"`, `whisper_device = "cpu"`, `whisper_compute = "int8"`, and
   `tts_model = "/home/you/voices/en_US-lessac-medium.onnx"`. `large-v3-turbo` on the GPU
   (`whisper_device = "cuda"`, `whisper_compute = "int8_float16"`) is better if the GPU has the
   room beside the local model server: check `nvidia-smi` with the model server running.
4. Rerun `simplesf install-services`. It starts `simplesf-speech`, a local server on
   `127.0.0.1:<port>` (8190 by default). Check it with `curl http://127.0.0.1:8190/health`.

If a voice note can't be transcribed, the bridge says so in the channel and asks for it to be
typed. Without a `[voice]` table, voice notes get the same message.

To try it: send a short voice note to #overseer. The Overseer's reply should appear as text with a
voice clip attached, and `journalctl --user -u simplesf-speech` should show nothing but the requests.

## Optional: updating itself

With `self_update = true` under `[dispatcher]`, each cycle brings the code up to date with its
origin's main branch, deploying only if the tests pass. Turn it on only for a copy whose origin
you control (your own fork), since every push to that branch then runs on your machine. After a
deploy it restarts the chat bridge and the pages, so they run the new code too; both drop for a
few seconds.

The tests need the `dev` extras (pytest and ruff), which the install step above includes
(`pip install -e ".[dev]"`). If an environment was built without them, self-update installs
them itself before testing, so a missing pytest doesn't stop deploys. If the tests cannot run at
all (no runner after that, a timeout, or a failed install), the new commit is not deployed, the
running commit stays, the problem is raised once as an alert with its reason, and the commit is
retried each cycle. Only a commit whose tests run and fail is marked as failed and skipped.

When `pyproject.toml` changed, the cycle also reinstalls the package. It uses the venv's pip, or
uv when the venv has no pip (a venv made by uv), and it keeps the extras the install has: `dev`,
and `voice` when the speech packages are there. A reinstall that the installer rejects is a
failing commit: it is rolled back and marked failed, like a failing test. A reinstall that cannot
run at all (no pip and no uv on the service's PATH, or the installer cannot start) is reported as
a problem, and the commit is retried each cycle.

## Optional: backups

The state database and the reviews (every decision, every version of every deck) live only in
the state folder on this machine. A copy made on a timer keeps them safe if that disk fails. With
a `[backup]` table in config.toml, the install adds a daily timer (`simplesf-backup`):

```toml
[backup]
folder = "/path/to/a/folder/on/another/disk"   # required, absolute; each copy is one folder in it
keep = 7                                       # optional: the newest copies kept (default 7)
```

Each copy is `simplesf-backup-YYYYMMDD-HHMMSS` in that folder, holding `state.db` (taken with
SQLite's backup API, so it is consistent while the platform runs) and `reviews/`. Older copies
beyond `keep` are removed. Without a `[backup]` folder nothing is copied, and the timer is not
installed. Make a copy now with `simplesf backup`.

Where the folder is (another disk, another machine, a private repo, a bucket) is up to you. A
copy on the same disk does not protect against that disk failing.

To restore a copy (tried in the test suite on a clean state folder; do it again after a disk
failure):

1. Stop the platform: `systemctl --user stop simplesf-dispatch.timer simplesf-sync.timer simplesf-discord.service simplesf-pages.service`.
2. Move the live state aside, rather than deleting it: `mv ~/.local/state/simplesoftwarefactory/state.db ~/.local/state/simplesoftwarefactory/state.db.old`,
   and the same for `reviews` if it is there.
3. Copy the backup in: `cp /path/to/folder/simplesf-backup-.../state.db ~/.local/state/simplesoftwarefactory/state.db`, and
   `cp -r /path/to/folder/simplesf-backup-.../reviews ~/.local/state/simplesoftwarefactory/reviews`.
4. Start the platform again: `systemctl --user start simplesf-dispatch.timer simplesf-sync.timer simplesf-discord.service simplesf-pages.service`.

A copy holds the store as it was when it was made: anything written after that is missing from
it, and the next copy includes it.

## Optional: working in a worker's session by hand

To move from factory mode to hands-on coding without losing the thread, take a Claude Code worker's
live session for yourself, work in its checkout in VS Code, then give it back. The worker carries on
in the same session and is shown what you did.

1. Open it: `simplesf open WORKER` (add `--project NAME` if two projects have a worker of that name).
   It refuses while a run of that worker is going, so wait for the run to finish and try again. Otherwise it:
   - stops the dispatcher starting any run of that worker until you hand it back (its cards stay where they are);
   - opens the worker's checkout in VS Code with `code`, when `code` is on PATH;
   - prints the session ID and the resume line, `cd <folder> && claude --resume <id>`, which you can run in
     the VS Code terminal to carry on the same session. With no live session, the next run starts a fresh one.
2. Work in the checkout as you would any repo. Commit to the worker's branch; those commits are yours.
3. Hand it back: `simplesf hand-back WORKER` (with `--project NAME` if needed). The worker's next run gets one
   note, once: that you worked in its session and the subject lines of your commits. If the resume gave the
   session a new ID, the live session becomes the newest one in the checkout's Claude Code folder.

A hold you leave on is never released by the platform. From a day on, the overseer's digest flags it, and
`simplesf hand-back` clears it.

The session's transcripts are read from Claude Code's own folder (`~/.claude/projects/`), named after the
checkout's path with every non-alphanumeric character turned into a dash. Claude Code owns that layout;
if it changes, the live session stays as it was and nothing else breaks.

You can do the same from the project page: on its Team tab, each Claude Code or Qwen Code worker has
**Open in VS Code**, which takes the hold and opens the checkout in VS Code on this machine, and, while the
owner has it, **Hand back**. The resume line is shown under the buttons to copy into a terminal. The buttons
work only from a browser on the machine itself, at `http://127.0.0.1:<port>`. Not from the Tailscale (`ts.net`)
address: a request that a proxy or tunnel passes on carries forwarding headers (`X-Forwarded-*`, `Forwarded`, or
`Tailscale-*`), and the platform refuses the buttons for it with a 403, changing nothing. On a phone the page still
shows the worker's session and the resume line to copy, and the buttons say to open the page on the machine itself. A hold past a day is marked on the page and in the digest.

A Qwen Code worker's session lives in its container, not on the host, so its resume line is a `docker run -it`
command: the same container its runs use (the checkout at `/work`, the same home, network and model key), with
`qwen --resume <id>`. Run it in VS Code's terminal, from any folder. It is interactive, so Qwen Code asks before
it runs tools. The line carries no tokens from the platform's environment, since it is printed for you to run.
Hand back as above; the next Qwen run is shown your commits the same way.
