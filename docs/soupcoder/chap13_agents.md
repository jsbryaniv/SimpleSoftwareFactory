
# Soup Coder — Agent Files

Back to the [overview](chap01_overview.md).

This chapter covers the files written for AI agents: the root `AGENTS.md` that a session agent reads at the start of
every session, the journal where agents record what they decided and found, and the instructions for task agents in
`agents/`. Agents read these files, but humans maintain them, so they follow the same three goals as the code.

An agent file that agents keep adding to grows until it is useless: it costs context in every session, buries the
rules that matter, and eventually gets truncated. The rules below keep agent files small by separating what is true
now, which lives in the agent file, `docs/` and this guide, from what happened along the way, which lives in the
journal.


## The root agent file

### Keep `AGENTS.md` as an entry point

The root `AGENTS.md` is a quick entry point to the project for a session agent, not a manual. It says what the project
is, lists the rules an agent must always follow, and links to where everything else lives: the
[docs hub](chap09_docs.md), the inventory and this guide. Every line of it is loaded into every session, so a line
that is only sometimes useful costs more than it gives.

*Checked by: review*

### Keep `AGENTS.md` under 150 lines

The root `AGENTS.md` is at most 150 lines, and should aim for about 100. Longer files take more context in every
session, and agents follow them less reliably, because the important rules are diluted by the rest. Past a certain
size, tools truncate the file, and the agent never sees its end. When the file nears the limit, cut before adding.

*Checked by: review*

### Give `AGENTS.md` the same sections every time

`AGENTS.md` opens with one or two sentences on what the project is, followed by links to the docs hub, the inventory
and this guide. Then come these sections, in this order, leaving out any that would be empty:

- **Workflow**: rules for how an agent works in this repo, such as when it may commit or run slow tests.
- **Commands**: the few commands an agent runs, each with a short note on what it does.
- **Gotchas**: project-specific traps that an agent cannot easily learn from reading the code.
- **Journal**: a link to the journal's landing page, `docs/journal/README.md`.

```markdown
# Agents

This project runs a library's lending service: the catalog, member accounts, loans and late fees. Start with the
[docs home](docs/README.md) and the [inventory](docs/inventory.md). Code follows the
[Soup Coder](docs/soupcoder/chap01_overview.md) style guide.

## Workflow

- Never commit unless told to. Finishing a task is not the same as being asked to commit it.
- Never run the integration tests unless asked: they start a local database and take minutes. `ruff check` and `mypy`
  are fine.

## Commands

- `python -m scripts.seed_catalog --dir-data data/sample`: load the sample catalog into a local database.

## Gotchas

- The sample catalog in `data/sample/` is committed; never regenerate it. See [Catalog](docs/features/catalog.md).

## Journal

Record decisions, findings and measurements in the [journal](docs/journal/README.md), not in this file.
```

*Checked by: review*

### Link to the docs instead of repeating them

Anything `docs/` or this guide already says is linked from `AGENTS.md`, never written into it. A fact written in two
places drifts in one of them, and the agent cannot tell which copy is current. Folder layouts never appear in
`AGENTS.md` at all, since the agent can list the folders itself.

*Avoid:*

```markdown
## Project Structure

src/package/
├── catalog/      # Book, search, ISBN lookup
├── loans/        # Loan, due dates, late fees
└── members/      # Member, accounts, loan limits
```

*Prefer:*

```markdown
The major objects and functions are listed in the [inventory](docs/inventory.md).
```

*Checked by: review*

### Write each rule as one short bullet

Each rule in `AGENTS.md` is a single bullet of one or two sentences, stating what to do. The reason behind a rule, its
history and the measurements that justify it belong in a feature doc or the journal, linked from the bullet when an
agent needs them.

*Avoid:*

```markdown
- Never use a book's title as its identifier. Titles repeat across editions (412 of 9,800 titles in the sample catalog
  appear more than once, one of them 14 times), which merged different editions into one record and one loan
  history. The ISBN is also what members scan at the desk, so it always matches the barcode on the book.
```

*Prefer:*

```markdown
- Identify a book by its ISBN, never its title. See [Catalog](docs/features/catalog.md).
```

*Checked by: review*

### Edit `AGENTS.md` by replacing, not appending

An agent changes `AGENTS.md` only when a rule, a command or an entry point changes, never to record what it did. When a
rule changes, rewrite or delete the old bullet rather than adding a new one beside it. When the code's structure
changes, update the doc that describes it, not `AGENTS.md`. Removing a stale rule is maintenance, just as much as
adding a new one.

*Checked by: review*

### Add a nested agent file only when a folder has its own rules

Tools load an `AGENTS.md` found in a subfolder automatically, so a nested agent file costs context just like the root
one. Add one only when a folder has rules that differ from the rest of the project, keep it under 50 lines, and never
repeat the root file in it.

*Checked by: review*


## The journal

### Record decisions and findings in `docs/journal/`

What agents decided, tried, measured and found goes in the journal, `docs/journal/`, never in `AGENTS.md` or the docs.
The journal has one file per month, named by year and month, such as `docs/journal/2026-10.md`, so no single file grows
without limit. Agents may write to it whenever they judge an entry worth keeping. It is not loaded into a session by
default: an agent reads the recent months, or searches the folder, when it needs the history.

```
docs/journal/
├── README.md     # landing page linking every month
├── 2026-09.md
└── 2026-10.md
```

*Checked by: review*

### Link to the journal through its landing page

`docs/journal/README.md` is the journal's landing page: one line on what the journal is, then a link to every month's
file, newest first. Everything else that points at the journal, such as the docs hub and `AGENTS.md`, links to the
landing page, never to one month's file, which goes stale as soon as the next month starts. Each month's file opens
with links back to the landing page and the docs hub. Starting a new month means creating its file and adding it to
the top of the landing page's list.

```markdown
# Journal

Back to the [docs home](../README.md).

Dated decisions, findings and measurements, one file per month, newest first.

- [2026-10](2026-10.md)
- [2026-09](2026-09.md)
```

*Checked by: review*

### Write short, dated entries at the bottom

Each entry is added at the bottom of the month's file, under a heading with its date and a short title. It says what
was done or found, why, and links to any file or doc that changed, in a few lines and never more than about 10.

```markdown
## 2026-10-30 — Forecasts cached by station and hour

Forecasts were recomputed on every request, about 1.8 s each, so the station map took 40 s to load. Caching each
forecast by station and hour brings a map load under 2 s; a forecast is recomputed when a new hour starts.
Changed: `get_forecast` reads the cache first. Documented in [Forecasting](../features/forecasting.md).
```

*Checked by: review*

### Never edit old journal entries

The journal is append-only. A finding that turns out wrong is corrected by a new entry that says so and links to the
old one, so the history stays true to what was known at each point.

*Checked by: review*

### Promote lasting changes out of the journal

The journal records history; it is never the source of truth for how the project works now. When an entry changes
something lasting, such as a rule, a design decision or how a feature is used, update the place that holds it:
`AGENTS.md`, a doc or this guide. The entry then links to that change. A reader who wants current rules never has to
read the journal.

*Checked by: review*


## Task agents

### Keep agent instructions in `agents/`

Instructions for task agents, the ones launched from the command line to do one job without a human, live in
`agents/` at the project root, one folder per agent. They never go in a hidden tool folder such as `.kiro/`. In
`agents/`, they are visible, edited like any other project file, and work with any agent tool.

```
agents/
└── soupcoder/
    ├── instructions.md       # what the agent is and what it does
    ├── check_docstrings.py   # a script only this agent uses
    └── review_docs.md        # sub-instructions it reads when a step needs them
```

*Checked by: review*

### Name the instructions `instructions.md`, never `AGENTS.md`

An agent's main instruction file is `agents/<name>/instructions.md`. Many tools load every `AGENTS.md` they find,
subfolders included, so a task agent's instructions named that way would be pulled into every session as if they were
project rules. Nothing loads `instructions.md` on its own: the agent is launched by pointing the agent tool at it.

*Checked by: review*

### Write instructions in a fixed order

Every instruction file has the same parts, in this order:

1. The agent's name, as the title.
2. One or two sentences: "You are a… Your job is to…"
3. **Context**: where the agent fits in the bigger picture.
4. **Input**: what it takes in.
5. **Steps**: what to do, as numbered steps with just enough detail to do the job.
6. **Output**: what the result looks like, or what the task looks like when it is done.
7. **Constraints**: limits and notes, at the bottom.

```markdown
# Soup Coder Reviewer

You are a code style reviewer. Your job is to bring one Python file in line with the Soup Coder style guide without
changing what the code does.

## Context

The project follows the Soup Coder style guide in `docs/soupcoder/`. Other agents and humans edit the code in
parallel, so you change only the file you are given.

## Input

- The path of one Python file.

## Steps

1. Read `docs/soupcoder/chap01_overview.md`, then the chapters that apply to the file.
2. Run `ruff check` and `mypy` on the file, and fix what they report.
3. Apply each rule marked *Checked by: review*, one block at a time.
4. Run `python agents/soupcoder/check_docstrings.py` on the file, and fix every docstring it flags.
5. Run `ruff check` and `mypy` again.

## Output

The file, edited in place, and a short report listing each rule you could not apply and why.

## Constraints

- Never change behavior, saved file formats or public names.
- Never edit any file other than the one you were given.
```

*Checked by: review*

### Keep instructions under 200 lines

An instruction file is at most 200 lines. A task agent reads it once per run, so it can afford more than `AGENTS.md`,
but a long file still buries its steps. When a step needs more detail, move it into a sibling file in the agent's
folder, and have the step name that file by path.

*Checked by: review*

### Put an agent's scripts beside its instructions

A script that only one agent uses lives in that agent's folder, next to its instructions. Prefer a script over an
instruction for any check that can be done deterministically, such as comparing docstrings with signatures: a script
gives the same answer every time, and an agent does not. The scripts follow this guide like any other Python file.

*Checked by: review*


## Summary

The root `AGENTS.md` is an entry point of at most 150 lines: a short description, links to the docs and this guide,
and short bullets for workflow, commands and gotchas. It links instead of repeating, leaves out history, and is edited
by replacing rather than appending. What agents decide and find goes in monthly, append-only files in
`docs/journal/`, and anything lasting is promoted into `AGENTS.md`, a doc or this guide. Task agents live in
`agents/<name>/`, with an `instructions.md` of at most 200 lines in a fixed order and their own scripts beside it.
