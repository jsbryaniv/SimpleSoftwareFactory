# Setting it up

From nothing to a first card worked, in about an hour. You need:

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
.venv/bin/pip install -e "internal[dev]"
```

Run every command below from this folder with `.venv/bin/python`, or activate the venv first.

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

## 4. The config folder

```bash
.venv/bin/python scripts/setup.py
```

It asks for your name, your GitHub login, the board's number, your time zone and working hours,
whether you want an overseer, and the two tokens, and writes the config folder: `config/` beside
the code (or the folder in `SSF_CONFIG`), holding:

| File | Holds |
|---|---|
| `platform.toml` | You, the board, working hours, defaults, a local model server, accounts |
| `projects.toml` | The projects and their teams |
| `.env` | The tokens and any API keys: never committed |

Every setting is explained in [config.example/](../config.example/). If you say yes to git, the
folder is a git repo of its own: push it to a private repo of yours to keep its history, and the
platform pulls it each cycle and commits its own edits there (`.env` stays out).

Then check everything:

```bash
.venv/bin/python scripts/doctor.py
```

It says what is wrong and how to fix it. Projects come in step 6, so a project check can wait.

## 5. Start the services

```bash
.venv/bin/python scripts/install_services.py
sudo loginctl enable-linger $USER     # keep them running when you are logged out
```

This installs systemd user services: the dispatcher's timer (a cycle every 15 minutes), the board
sync timer (`ssf-sync`, every 2 minutes, which keeps pull request approvals and merges on the
board quickly), the Discord bridge, a SearXNG search server for local workers, the checks proxy,
and the local model server if `platform.toml` has one. Their names start with `ssf-`. Check them with
`systemctl --user list-timers`, `journalctl --user -u ssf-discord` and
`.venv/bin/python scripts/dispatch.py status`. The bot makes its Discord channels on its first
connection.

## 6. A first project

Write a short charter: why the project exists, what success looks like, and what agents may and
may not do. Then:

```bash
.venv/bin/python scripts/new_project.py --name "Garden Planner" --charter-file charter.md
```

It creates a private repo on your account (or adopts one with `--repo you/name`), invites the bot
with Write, adds the labels and the review workflow, writes the charter and a README, clones your
checkout to `~/Code/GardenPlanner`, and adds the project to `projects.toml`. With an overseer, you
can instead describe the project to her in `#overseer` and she runs it for you.

Talk to the project's manager in its Discord channel: tell it what you want first, and it writes
the cards. Or add one yourself:

```bash
.venv/bin/python scripts/board_cli.py --project "Garden Planner" add --title "Hello" \
    --done-when "The README says hello." --status "To Do"
```

Within 15 minutes (during working hours) a worker picks it up, and a pull request arrives for
you to review in `#needs-you`.

## Optional: a local model

To run workers on your own GPU for free, add a `[model_server]` to `platform.toml` (see
config.example/), download its model file into `model_dir`, set `[defaults] worker_agent =
"qwen_code"` (or `agent = "qwen_code"` on single workers), install Qwen Code
(`npm install -g @qwen-code/qwen-code`), and rerun `scripts/install_services.py`. Measure the
context window your GPU holds (load the server with a candidate `context`, check `nvidia-smi`,
leave some headroom).

## Optional: voice notes

Send a Discord voice message to an agent (in #overseer, #secretary or a project channel) and it
is transcribed on this machine with Whisper, handed to the agent as `(voice) <words>`, and the
reply comes back as text with a spoken clip made here with Piper (the first part of a long reply).
No speech leaves the machine, and no paid speech API is used.

1. Install the voice packages on this machine: `.venv/bin/pip install -e "internal[voice]"`.
2. Get a Piper voice (an `.onnx` file and its `.json`) from the Piper voices on Hugging Face,
   and put its path in `tts_model`. Without a `tts_model` you still get transcription, but no
   spoken replies.
3. Add a `[voice]` table to `platform.toml` (see `config.example/`), for example
   `whisper_model = "small"`, `whisper_device = "cpu"`, `whisper_compute = "int8"`, and
   `tts_model = "/home/you/voices/en_US-lessac-medium.onnx"`. `large-v3-turbo` on the GPU
   (`whisper_device = "cuda"`, `whisper_compute = "int8_float16"`) is better if the GPU has the
   room beside the local model server: check `nvidia-smi` with the model server running.
4. Rerun `scripts/install_services.py`. It starts `ssf-speech`, a local server on
   `127.0.0.1:<port>` (8190 by default). Check it with `curl http://127.0.0.1:8190/health`.

If a voice note can't be transcribed, the bridge says so in the channel and asks for it to be
typed. Without a `[voice]` table, voice notes get the same message.

To try it: send a short voice note to #overseer. The Overseer's reply should appear as text with a
voice clip attached, and `journalctl --user -u ssf-speech` should show nothing but the requests.

## Optional: updating itself

With `self_update = true` under `[dispatcher]`, each cycle brings the code up to date with its
origin's main branch, deploying only if the tests pass. Turn it on only for a copy whose origin
you control (your own fork), since every push to that branch then runs on your machine.

The tests need the `dev` extras (pytest and ruff), which the install step above includes
(`pip install -e "internal[dev]"`). If an environment was built without them, self-update installs
them itself before testing, so a missing pytest doesn't stop deploys. If the tests cannot run at
all (no runner after that, a timeout, or a failed install), the new commit is not deployed, the
running commit stays, the problem is raised once as an alert with its reason, and the commit is
retried each cycle. Only a commit whose tests run and fail is marked as failed and skipped.
