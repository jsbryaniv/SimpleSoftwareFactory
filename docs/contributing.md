# Working on SimpleSoftwareFactory

For anyone, person or agent, changing this code. [design.md](design.md) says what the platform
does and where each part lives; read it first. This file says how to change it.

## Before you open a pull request

Run all three from the repo's root. Each must pass.

```
python -m pytest -q
ruff check src scripts
pyright
```

They need the dev extras: `pip install -e ".[dev]"`.

## How a change goes live

An install with `self_update = true` deploys `main` by itself: within one cycle of a merge it
runs the tests on the new commit, switches to it only if they pass, and restarts its services.
A commit whose tests fail is rolled back and reported.

So the tests are the only gate between a merge and a running factory. A change without a test
is a change nothing checks: add or extend a test for what you change.

## The code

- **Style.** The code follows [SoupCoder](https://github.com/jsbryaniv/SoupCoder): a header
  docstring per file, a comment above each block, `--- Arguments ---` docstrings, and a
  `test_file()` at the bottom of every module, which pytest collects. Lines are 120 columns at
  most. Match the file you are in.
- **Engines.** The board, the forge, the chat, the agents and the checks each sit behind a
  `core.py` that routes to an engine. Nothing outside an engine imports one by name. Each has a
  `memory` engine, and tests run on those: a test never needs GitHub, Discord, Docker or a model.
- **One regular workflow.** Solve a problem in the path everything already takes. Do not add a
  setting, a flag or a second pathway for one case, and do not write code whose only job is to
  convert work that is in flight.
- **No clutter at the root.** No new config files there; tool settings go in `pyproject.toml`
  and tool caches under `.cache/`.

## The docs

A change in what the platform does changes the docs in the same pull request: the
[README](../README.md) for what a user sees first, [design.md](design.md) for how it works, and
[setup.md](setup.md) for how to run it. `docs/plans/` holds plans; a finished one says so at its
top.

## This repo is public

Nothing from any install goes in: no names, no projects, no config, no tokens, no run details,
no machine names. Examples use made-up projects.
