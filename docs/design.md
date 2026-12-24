# SimpleSoftwareFactory: Design

How the platform works. The [README](../README.md) says how to set it up; this says what it
does and why. "You" is the owner: the person the agents work for, named by `owner` in
`config.toml`.

This describes the platform with its default tools: a GitHub Projects board, GitHub for the code,
Discord for chat, Claude Code for the agents and Docker for the checks. Each of those is an
engine that can be swapped (section 7); where another engine behaves differently, it says so
there.

## 1. Purpose

Agents carry your projects forward on their own. Each project has a team of agent sessions that
work through its cards on a GitHub Projects board, while you watch the board and hear from them on
Discord only when something needs you. There is no agent deciding when to work: a plain script
(the dispatcher) decides when to work and on what, and the agents do the work.

## 2. How a cycle works

1. **Wake.** The dispatcher runs every 15 minutes during working hours (`[dispatcher]` in
   `config.toml`). Each wake can first bring the machine's copy of the platform up to date with
   its main branch, deploying a new version only if its tests pass, and pulls the config folder
   if it is a git repo.
2. **Check.** For each active project, it skips the project if its worker is already running, if
   it has hit its daily run cap, or if there is nothing to do: no workable card and no message or
   pull request comment from you. Nothing pauses a whole project: a card in Review or Blocked only
   holds back cards that are linked as blocked by it.
3. **Pick.** It takes your waiting messages and pull request comments first, on the card they
   belong to; otherwise the card already In Progress; otherwise the top To Do card whose blockers
   are all closed, which it moves to In Progress. Backlog is never picked.
4. **Launch.** It resets the card's branch to match GitHub (creating it from the default branch
   for a new card), but never throws away work GitHub doesn't have: unpushed commits or changes are
   first pushed to the branch they are on (or, if that is the default branch, to a new `rescue/`
   branch, with a ping). If they can't be pushed, nothing is reset and the run is skipped with an
   alert. Before any of this, a start removes each empty `.git/*.lock` file in the worker's checkout
   and its cross-repo copies, when no process works there, and logs it: a run that ends before git
   writes a lock can leave one behind. A card's branch is checked out without an upstream, so the
   checkout never writes `.git/config`. A start that fails the same way three times in a row sends
   the manager one message with the error and when it began; nothing more until the error changes
   or a start works. Then it resumes the worker's session there and hands it the card.
5. **Work.** The worker works the card and ends the run with one outcome: done, progress (more to
   do), blocked with a reason, or needs_owner with a question. It may also suggest follow-ups:
   out-of-scope work worth doing later.
6. **Record.** The dispatcher commits any leftover changes as the bot and pushes the card's
   branch, including commits the agent made itself (agents cannot push from their sandbox). It
   does this after every run, whatever the outcome. On done it opens a pull request that closes the
   card's issue, and moves the card to Merge for its manager (to Review instead for an
   `owner-review` card); needs_owner keeps it In Progress while its question waits for an answer,
   a blocked or failed run moves it to Blocked, and progress stays In Progress. A card already
   approved (in Merge) stays there through its fixes: a done run puts it back in Merge, a progress
   run leaves it in Merge and tells the manager, and a blocked or failed run moves it to Blocked.
   A question on an approved card moves it out of Merge to In Progress, to wait for the answer.
   Whenever it opens a pull request, the card's
   description gets a first line linking its pull requests (`**Pull request: <url>**`, or
   `**Pull requests: <url> · <url>**` for several), so the card shows where to review. Every
   review pass keeps that line right for each Review, Merge and In Progress card, whoever opened
   its pull requests (any pull request GitHub links to the issue, such as "Closes #N"). A Review
   card with no pull request gets `**Waiting on <owner>: <what>** <link>` at its top instead, and
   an escalation writes its question there. It logs the run and posts to Discord. Finished work
   that waits for you in Review is handed to the project's manager to present: the manager writes
   a slide deck in `.cache/agent/review/` of its checkout (a `deck.json` and its images) and runs
   `present` for the card. The platform keeps the deck as a review page, framed by what it knows
   itself (the card, the worker's summary, the pull requests), and pings you with the page.
   Reviews are kept in the state folder, not in the repo. The manager can present any card in
   Review, so a card that never got a page gets one by asking its manager. A card's review keeps
   one address: presenting the card again adds a version there, and the earlier versions stay
   readable. Only the manager's `present` makes a version; a run that only resolved a conflict
   leaves a review you have not decided as it stands.
7. **Review.** On the review page, Approve moves the card to Merge and tells its manager; Revise
   hands your note to whoever does the card's work and moves the card to In Progress. The review
   decides and the card follows, whichever column it is in; a card that is already Done stays
   there and its manager is told. The pull request works as before: merging it moves the card to Done. Your comments on it wake the
   worker on the same card and branch, and its revision updates the pull request. Approving it
   (or moving an `owner-review` card to Merge yourself) moves the card to Merge, the manager's
   queue, and requesting changes moves it back to In Progress. Closing it unmerged moves the card to Blocked and pings you. A pull request that
   conflicts with its base is queued for its worker to merge the base in and resolve, one at a
   time, top of the board first. The board is live: a sync runs every 2 minutes (the
   `simplesf-sync` timer, `simplesf dispatch sync`), so an approval, merge, close or change request moves its
   card within about 2 minutes. The sync starts no worker. It and the cycle's review pass share a
   lock, so they never run at once. Every project shares one board, so the sync and the app read
   it once per pass for all projects (`load_boards`), never once per project: a board tool that
   counts requests runs out of them otherwise. The cycle reads each project's cards afresh as it
   reaches the project, because it runs for minutes and a sync may have moved cards meanwhile. A
   pass that the board's or the forge's rate limit stops is not a failure: it ends early, the next
   one carries on, and you are told once a day at most.

Workers never touch the board. All board changes go through the dispatcher or the manager, so the
board stays accurate even if a run crashes.

## 3. The board

- **One GitHub Projects board for every project,** owned by your account (`[github]` in
  `config.toml`). Its Kanban view has a column per status and a swimlane per project (grouped
  by repository); a project's cards are the board's issues in its repo. The board's README links
  each project's charter, roadmap, repo and Discord channel.
- **A bot moves the cards.** The platform acts as a separate GitHub machine account with Write
  access to the board and each project repo, so agents never use your credentials and you can cut
  them off by revoking one token.
- **Cards are issues** in the project's repo, so they can be linked ("blocked by") and closed by a
  pull request.
- **Statuses:** Backlog, To Do, In Progress, Review, Merge, Blocked, Done. Review means it is your
  turn: a major change labeled `owner-review`, a question to answer, or a merge that failed. Merge
  is the manager's queue: every finished card waits there, and the manager merges it (its pull
  requests in other repos too) once it is clean and its tests pass. An approved card stays in Merge
  while its worker fixes a conflict or a failing test. It leaves when it merges (Done), when its
  pull request is closed or its worker is blocked (Blocked), or when the owner asks for changes
  (In Progress). Blocked means the card can't
  move until something else happens: a failed run, a closed pull request, or a reason the agent
  gave.
- **The manager merges by default; you review only major changes.** A major change (a change of
  direction, money, accounts, publishing, security or sandbox rules, deleting data, the charter,
  or anything you asked to see) is labeled `owner-review`, and it waits in Review for you. The
  manager labels one when it writes the card, or later with `owner-review N on`.
- **`#needs-you` is for what you must act on:** a question or escalation from a manager, a card in
  Review, access the platform lacks, a card due soon, a usage limit, and a local model that is
  down. A run failure, a blocked or closed card, a stalled card, or a sync failure goes to the
  project's channel, where its manager handles it first; it reaches `#needs-you` only when the
  manager escalates it or the platform's limit (three wakes a day) sends it to you. "Running again"
  notices go to `#overseer`.
- **Work lands as a pull request,** so every change has a record. Almost any work, whether code, a
  post, a plan or research, can be a pull request. What can't be (publishing, spending, contacting
  anyone) is yours to do.
- **Your manager merges, unless a card says otherwise.** A finished card goes to Merge, and its
  manager merges it. A card labeled `auto-merge` has its own pull request merged by the platform as
  soon as it is done, with no manager step. The agent can still ask for your review (`review`
  in its outcome), and a card labeled `owner-review` waits for you. A merge GitHub refuses comes to
  you.
- **Software cards can name a base branch** (an optional board field) to branch from and merge
  into instead of the repo's default branch.
- **Cards can change other repos.** A card's optional **Repos** field lists other repos it works in
  (`owner/name`). The bot needs Write on each, checked when the card is added or edited, at project
  setup and before each run. Missing access on one of your repos goes to the Overseer (or the
  Secretary, when there is one), who grants it with your `gh` login (`simplesf grant-access`); anyone else's repo pings you. The platform
  clones each repo inside the worker's folder (`.repos/owner/name`), on a branch prefixed by the
  project, pushes it after every run, and on done opens a pull request there. Those are never
  merged automatically. The card follows all its pull requests, and its description links them
  on the first line (see step 6).
- **Backlog is deferred on purpose.** Nothing is pulled from it automatically: only you or a
  manager move a card out of it.
- **The top To Do card is always the next one worked.**
- **Cards can wait and repeat.** **Start** (ISO 8601 with an offset) holds a To Do card until then;
  **Repeat** (`1h`, `1d`, `1w`, ...) and **Repeat until** make it a series. A repeating card's next
  copy is made as soon as the card is picked up, so only one future copy exists at a time. Clear
  Repeat on the latest card to stop it.
- **Cards can have a deadline.** **Due** marks a real deadline: within `due_window_hours` of it,
  the card goes ahead of routine work for run slots, and you are pinged once a day if it isn't In
  Progress.
- **Each card is a milestone.** The worker splits it into sub-tasks on its own, so one card can
  take several runs. Every card has a **Done when** field, so the worker knows when it has
  finished.

## 4. The agents

Each project has a team: one manager and one or more workers, each with its own name and
persistent session, set in the project's file (`.simplesf/project.toml` in its repo) or its block in `config.toml`. Each member has an agent tool, an optional scope
(what it is for) and an optional instructions file (its skills and rules); a worker can be defined
once in a worker file and reused. The board's **Worker** field names who works each card; the
first worker takes cards nobody is assigned to.

- **Workers** are dispatched to work the cards assigned to them, one at a time each. Each works in
  its own copy of the repo, so workers never touch each other's files or your checkout. On a card
  whose repo is public, a worker is told not to name you, the machines or other projects in
  anything it writes there (code, commits, pull request text), since anyone can read it. A
  worker's context stays devoted to its card: the card, the charter and the plans.
- **The manager** is who you talk to, in the project's Discord channel, at any hour. It plans with
  you, runs the board so every worker always has the right next card, gives each card to the
  worker whose scope fits, and answers the workers' questions so you don't have to. Cards can be
  assigned to the manager too (planning, reviews, standups). It has the permissions of a regular
  Claude Code session, with Claude Code's auto-mode safety check as its gate. It works in its own
  checkout on the default branch and pushes there directly (keeping `project/roadmap.md`
  current), except a charter change, which comes to you as a pull request.
- **Workers stay contained.** A Claude Code worker runs in Claude Code's sandbox, whose network
  reaches only package registries; a Qwen Code worker runs in a Docker container with the
  internet but no credentials, so it cannot push, post or log in anywhere.
- **Real builds and tests run as checks the platform starts.** A worker's sandbox can't run
  Docker, so a project declares named checks in `project/checks.toml` (an image and a command
  each), always read from its default branch. The worker asks for one by name; the platform runs
  it in a locked-down container (no capabilities, resource limits, only the worker's folder, and
  no network or only package registries through an allowlisting proxy) and hands back the exit
  code and output. Anyone can run the same checks with `simplesf run-check`.
- **Workers suggest follow-ups; the manager decides** which become cards.

Every member:

- **Keeps one persistent session,** resumed by its ID. By default a worker keeps one long session
  across cards (`session = "long"`), compacted early (`compact_at`) to stay healthy; `session =
  "per_card"` starts fresh on every new card instead. Managers and the Overseer compact at a
  quarter of the window, since they run often.
- **Keeps written notes as its real memory.** Each card has a short progress note: sub-tasks done
  and left, and decisions made. Resuming a session is only a speed-up, so a fresh session can pick
  up from the charter and the note.
- **Is not tied to one agent.** Each agent tool sits in one module behind a single "run this card"
  function, and the outcome is reported in a file any agent can write. A member's `agent` picks
  its tool (`claude_code` or `qwen_code`), its `billing` how it is paid for (a `subscription`
  login, `api` keys, or a `local` model server), and its `model`. Accounts (`accounts.py`) are the
  named ways to pay: built in are the Claude subscription, Qwen Plus, and the local model server
  if `config.toml` has one; `[accounts.NAME]` tables add API keys (named, kept in `.env`) or
  other machines' servers. An account may cap its runs at once (`max_runs`).
- **Runs the cheapest model that works.** Left out, Claude workers run on Haiku and managers on
  Opus. The overseer is the exception: it runs on Opus, because it has to be smart, and it is one
  agent, so the cost is small. A `model` key in `config.toml` changes it. Promote a role only
  once it has been shown not to be good enough. Each run's model is in
  the run log and the digests, so a promotion can be judged.
- **Gets only what it needs:** the card, a pointer to the charter, and the plans. Not the whole
  board or history.
- **Follows the charter's boundaries** and asks before spending money, publishing, contacting
  anyone, creating accounts, deleting permanently, or changing a charter.

### Above the projects

- **The Overseer** is one optional agent above every project's manager, in her own Discord channel
  (`#overseer`). She keeps track of every project's status from a digest the platform writes, so
  you can ask her how things are going without asking each manager. She posts a daily update,
  and on the first weekday of each month (Monday to Friday, no holiday calendar) a monthly review
  of the month that just ended: what shipped and stalled in each project, usage by role, and
  proposals for you (pivots, projects to pause or prune, model changes). It is queued to her
  once a month, whichever other agents exist; the full review goes to `reviews/YYYY-MM.md` in her
  folder, and her post in `#overseer` stays short. She relays your instructions to the managers
  (`tell-manager`), asks them questions (`ask-manager`,
  with limits so the two can't loop), keeps her own reminders, and sets up new projects. She does
  no project work herself.
- **The Secretary** is an optional copy of the Overseer, with another name, in its own channel
  (`#secretary`), on its own session, notes and model (Haiku by default, `secretary = { name =
  "Secretary" }` in `config.toml`). It is for day-to-day admin: it gets the daily update and the
  platform's notices (missing repo access, late answers) in place of the Overseer, and it passes
  anything bigger to her with a hand-over, which is queued for her once and never sent back.
  Reminders fire to the agent that set them, and a manager's answer goes back to whoever asked.
  Without a secretary, nothing changes.
- **The Advisor** is an optional copy of the Overseer for the hardest decisions, in its own channel
  (`#advisor`), on its own session and notes, on Fable at high effort (`advisor = { name = "Advisor" }`
  in `config.toml`; its model and effort can be changed there). It answers what you send it, with a
  recommendation and the main alternative, and it hands nothing over. Any Claude Code member can set
  `effort` (low, medium, high, xhigh or max), which is passed as `--effort` on new and resumed sessions.
- **New projects are one command:** `simplesf new-project` creates a private repo (or adopts
  one), sets it up (the bot invited, labels, merged branches deleted, the review workflow, the
  charter, a README), makes your checkout, and adds the project to the config's list.
- **Shared workers** (`shared_workers` in `config.toml`) are defined once and are on every
  project's team.

## 5. Discord

| Message | Where | Ping? |
|---|---|---|
| Morning summary: done yesterday, next up, stuck | Each project's channel | No |
| Card moved | Project channel | No |
| Review ready, question, blocked, stalled or failed run | `#needs-you` | Yes |

- **The morning summary is built by the dispatcher** from the board and the run log, not written
  by an agent, so it costs nothing. It is a short bullet list grouped under Done yesterday, Blocked,
  Needs you and Next, each bullet a few words with a link to its card, and an empty group is left out.
  Every agent's report to you follows the same rule (`get_report_style` in `posts.py`).
  **Next** is the card the dispatcher would start next, by the dispatcher's own rule. When none can
  start, it says what the top To Do card waits on (a review, a blocker, or its start time). A project
  with nothing finished for three days or more, and something waiting, also gets a **Stalled** line
  with the reason.
- **Your messages in a project channel go to its manager** right away, at any hour. Its reply is
  posted back in the same channel.
- **Every post shows its speaker:** the manager, a worker, or "Platform", through webhooks on the
  one bot.
- **A worker's questions** are posted in the project channel under its name, and the manager
  answers them right below. The manager escalates only what is yours (money, publishing,
  accounts, the charter, direction or taste it can't infer): it moves the card to Review and
  pings you.
- **To talk to a worker,** reply to one of its messages.
- **A voice note is heard, not read.** It is transcribed on this machine (`speech.py`, with Whisper) and
  passed on as `(voice) <words>`, and a reply that answers it in the same channel is also sent
  with a spoken clip made here (Piper). Both need a `[voice]` table in `config.toml`; nothing leaves the
  machine.
- **One bot** posts for every project, in one private server. Channels are matched by name and
  the bot creates missing ones, so there are no channel IDs to configure.
- **Pings are short:** a headline, one line on what you must do, and a link.
- **#general is a broadcast.** A message from the server's owner in #general goes to every active
  project's manager as a card of the manager's own, at the top of To Do. It is worked, waits and
  is retried like any other card: a paused project leaves it in To Do, a usage limit holds it,
  and a failed run moves it to Blocked. The note that it was sent is posted in a thread on your
  message.
- **A manager's own card runs once per copy.** When its run ends, the platform records where the
  card goes (Done, Review or Blocked) before it touches the board. The move is then made, and retried
  on the next pass if the board refuses it or cannot be read. Such a card is never handed to the
  manager again: only the move is retried. A repeating card's next copy is a card of its own, so it
  is unaffected.

## 6. Guardrails

- **Fail loudly, per run.** A failed run moves its card to Blocked and is reported in `#needs-you`.
  Its work is still pushed. It also wakes the project's manager, which fixes and unblocks it,
  re-plans or splits it, or escalates it; a card wakes its manager at most three times a day.
- **A real success check.** A clean exit is not enough: a run with no outcome, a refusal or a
  broken session counts as a failure.
- **A usage limit is a wait, not a failure.** The card stays where it is, messages stay queued,
  and no run starts on that account until the reset time it reports. You hear about it once.
- **A broken model server is reported** once it has been down half an hour, and again when it is
  back.
- **Pausing is a switch, not a stopped timer.** `simplesf board pause [--project NAME]` stops new
  card work and survives reboots; the Overseer, Discord replies, code updates and the health
  check keep running.
- **One run per project at a time, and a limit across projects** (`max_concurrent_runs`). A card
  due soon goes first; then the project that has waited longest.
- **Runs finish their work.** The run time limit is only a safety net: a stopped run's work is
  pushed and the next run resumes it.
- **Stall check.** A card In Progress with no run going is reported.
- **Daily run cap per worker,** and no runs for a project with nothing to do.
- **Usage logged** for every run: its own cost, its tokens and what started it.
  `simplesf usage-report` breaks it down.

## 7. Components and engines

The package is `src/simplesoftwarefactory/`. Five jobs can each be done by more than one
tool. Each has a folder with a `core.py`, which holds the functions the rest of the platform calls,
and an `engines/` folder with one implementation per tool. `core.py` routes each call to the engine
the config chose (`[engines]` in `config.toml`); nothing outside an engine knows which tool is in
use. Every job also has a `memory` engine, which the tests run on.

| Job | Folder | Engines |
|---|---|---|
| The board | `board/` | `github_projects`; `web`, a board the platform hosts itself |
| The code and its reviews | `forge/` | `github` (github.com or an Enterprise server, with a bot account or with your own login alone) |
| The chat | `chat/` | `discord`; `web`, a chat page the platform hosts itself |
| The agents | `agents/` | `claude_code`, `qwen_code`, `kiro`, chosen per team member |
| The checks | `checks/` | `docker`, locked-down containers; `local`, plain processes |

Where engines differ in what you see:

- **The web board follows no pull requests,** and neither would most boards. The platform records
  each card's pull requests in its own state store and moves the card itself, so nothing changes
  for you except that the board shows no pull request link of its own.
- **With one GitHub login** (`single_login = true`), GitHub won't take your approval of a pull
  request the platform opened as you. Moving an `owner-review` card to Merge is the approval, on
  any board; a manager cannot make that move.
- **The local checks confine nothing.** The Docker checks run without network or credentials; the
  local ones run with the machine's access.
- **The web pages** (board and chat) are served by one small server on this machine, with an
  optional password.

### The app

Whatever the board and chat engines are, the same server has the platform's own app, which only
reads. Its pages are built on the server as plain HTML from one shared design (`page_shell.py`),
with no JavaScript framework, from one view of every project gathered per request
(`site_views.py`).

| Page | What it shows |
|---|---|
| `/home` | What needs you across every project, the week's figures (runs, cost, cards done) and each project at a glance (`home_pages.py`). |
| `/projects`, `/project/NAME` | Every project; then one project's overview, board, team, charter, activity and reviews (`project_pages.py`). |
| `/project/NAME/card/N` | One card: its text, runs, pull requests and review versions. |
| `/reviews`, `/review/KEY` | Every review; then one card's review, the only page that changes anything, with Approve and Revise (`review_pages.py`). |
| `/activity`, `/team` | What happened lately, and every agent with its tool and model. |

The boards shown are a copy the server refreshes every 5 minutes, and every 45 seconds until each board
has been read once (a boot can start the pages before the network is up), so the pages stay fast. A board
not read yet says so, rather than showing no cards, until its first read. Costs are what each agent reported
for its run.

The rest of the package:

| Part | What it does |
|---|---|
| `folders.py`, `settings.py`, `registry.py` | Where the config and state are, and reading them: `config.toml`, each project's `.simplesf/project.toml`, and `.env`. |
| `datatypes/` | What every engine speaks: cards, pull requests, messages, runs. |
| `dispatch/` | The cycle in section 2, in small steps: deciding, working a card, the review pass, notices, repeats. |
| `roles/` | The worker, manager, overseer and secretary, all on one run path (`run.py`): session, run log, outcome, usage limits. |
| `state/` | Local SQLite: sessions, the run log, the message queue, each card's pull requests, usage. |
| `commands/` | What you run, each as `python -m simplesoftwarefactory.commands.<name>`: `dispatch`, `board`, `serve`, `chat`, `pages`, `doctor`, `setup`, `new_project`, `prepare_repo`, `grant_access`, `run_check`, `usage_report`, `install_services`, `speech`. |
| `speech.py`, `commands/speech.py` | Local voice: Whisper transcribes a voice note and Piper speaks a reply, in one small server on 127.0.0.1 (`simplesf-speech`). Off without a `[voice]` table. |
| `utils/` | The function router, file locks, process control, the web pages' server. |

A sandboxed agent cannot read the config folder or hold a token. Workers never need to: the
platform acts on their outcome file. A manager with `sandbox = true` asks the platform to run the
board command and the checks for it, through a small client in its folder
(`roles/command_exchange.py`).

## 8. Repository layout

```
SimpleSoftwareFactory/
├── README.md
├── config.example/         # a sample config.toml, project.toml and .env.example
├── docs/
│   ├── design.md           # this file
│   ├── setup.md            # setting it up from scratch
│   └── plans/              # plans, and the record of finished ones
├── pyproject.toml          # the package's metadata and its tools' settings
├── scripts/                # one-line wrappers around the package's commands
└── src/simplesoftwarefactory/   # the Python package
```

Every managed project gets a `project/` folder with its charter, roadmap and progress notes.
