
# Soup Coder — Project Structure

Back to the [overview](chap01_overview.md).

This chapter covers the top-level layout of a repository: where reusable code, scripts and configuration live, and
what goes in each. Documentation, including `README.md` and `docs/`, has its own chapter,
[Chapter 9](chap09_docs.md).


## Top-level layout

### Structure every project as a Python package

Every project is structured like an installable Python package, even when it is never published. This keeps the code
modular, reusable, and easy to install, test and extend, and it means a project can become a real pip package later
without being reorganized.

A project starts from this foundation, and adds directories only when it needs them:

```
project/
├── README.md
├── pyproject.toml
├── .env-example
├── .gitignore
├── .env
├── .venv/
├── AGENTS.md
├── agents/
├── docs/
├── scripts/
└── src/
    └── package_name/
```

`AGENTS.md` is the entry point for session agents, and `agents/` holds the instructions for task agents. Both are
covered in [Chapter 13](chap13_agents.md).

*Checked by: review*


## Code

### Put reusable code in `src/`

All reusable code lives under `src/`, organized as a real package intended for installation and reuse. Code in `src/`
is modular, importable, and independent of any one-off execution context. If logic is worth keeping, testing or
reusing, it belongs in `src/`.

*Checked by: review*

### Organize `src/` by responsibility

Inside the package, code is grouped into submodules by responsibility, each with one clear conceptual role. Modules are
arranged so that imports flow in one direction: lower-level modules never import higher-level ones, and cycles are not
allowed, except for annotation-only imports. General utilities sit at the bottom, and domain logic builds on top of
them.

```
src/
└── package_name/
    ├── utils/    # general-purpose utilities, imported by everything
    ├── data/     # data processing and transformations
    └── model/    # domain logic and modeling
```

*Checked by: review*

### Keep `src/` general

Code in `src/` is a library, and `scripts/` applies it to a particular problem. Library code may speak its domain,
but each dataset's paths and columns, and each problem's schema and settings, live in scripts and are passed in.
[Chapter 11](chap11_library_code.md) covers what stays out of `src/` in full.

*Checked by: review*

### Keep scripts thin

`scripts/` holds the entry points that are run directly: data processing, batch jobs, maintenance tasks, manual
utilities and development helpers. A script parses its configuration or arguments, calls reusable functions from
`src/`, and coordinates their execution. Core logic does not go in a script unless it is truly one-off and not worth
reusing.

Scripts are held to the guide's styling only, not its enforcement: no linting, type checking or tests run on them
(see [Chapter 1](chap01_overview.md)). The template below therefore checks `src/` alone.

*Checked by: review*

### Make `scripts/` importable when scripts share configuration

When several scripts need the same configuration, such as registries, schemas or run settings, `scripts/` gets an
empty `__init__.py` in each of its folders, so that scripts can import from one another. It is not a package in its
own right: nothing is installed from it, and its `__init__.py` files hold nothing but at most a docstring, never
re-exports. The shared configuration lives in one module, and every script that needs it imports it directly from
that module instead of keeping its own copy. Scripts run as modules from the project root, as in
`python -m scripts.train`, so that imports from `scripts` resolve.

```
scripts/
├── __init__.py
├── config.py      # registries shared by every script
├── train.py
└── evaluate.py
```

```python
# Local imports
from scripts.config import DISCOUNT_HOLIDAY_SALE
```

`scripts/` holds problem-specific configuration only. Reusable logic still belongs in `src/`.

*Checked by: review*


## Configuration and environment

### Centralize configuration in `pyproject.toml`

`pyproject.toml` is the single configuration file for the project. It holds the project metadata, dependencies,
optional dependency groups, build system, and the configuration of linters, type checkers and related tools. Do not
split configuration across many separate files when `pyproject.toml` can hold it.

*Checked by: review*

### Start `pyproject.toml` from the template

Every project starts its `pyproject.toml` from the template below. The template is the configuration that each
rule's *Checked by* line assumes: a rule said to be checked by ruff or mypy is checked only when the project's
configuration matches it. When a rule's check line changes, the template changes with it.

The template does four things the defaults do not:

- **It collects colocated tests.** By default pytest only collects files named `test_*.py`, so the test at the bottom
  of every file never runs. The template has pytest collect every Python file under `src/`.
- **It enables exactly the ruff codes the check lines name.** Enabling a whole family of rules would turn on rules
  that contradict the guide, such as docstring rules that expect NumPy's underlined sections. The one addition is
  `F`, ruff's baseline bug checks for undefined names and similar mistakes, which every project should run.
- **It fits the guide's other rules.** It ignores unused imports, since the fixed `typing` imports are often unused.
  It names `from __future__ import annotations` as a required import, which is what makes ruff enforce it. It turns
  on preview mode for the named preview rules only, which `E251` needs, so that no other preview rule switches on.
- **It keeps every tool's cache in `.cache/`.** pytest, ruff and mypy each write a cache folder at the project root by
  default. The template sends them to `.cache/pytest`, `.cache/ruff` and `.cache/mypy`, so the root holds one cache
  folder, which the GitHub Python `.gitignore` already ignores. Python's own `__pycache__` folders cannot be moved
  from `pyproject.toml` and stay beside the code.

The template itself follows the guide: blocks under comment hats, section comments and aligned values.

```toml
# ------------------------------------
# --- Project
# ------------------------------------

# Name and version the package
[project]
name            = "myproject"
version         = "0.1.0"
requires-python = ">=3.11"
dependencies    = []

# Tools needed only for development
[project.optional-dependencies]
dev = ["mypy", "pytest", "ruff"]

# Build the package with setuptools
[build-system]
requires      = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

# Find the package under src/
[tool.setuptools.packages.find]
where = ["src"]

# ------------------------------------
# --- Tests
# ------------------------------------

# Collect the test at the bottom of every file
[tool.pytest.ini_options]
cache_dir        = ".cache/pytest"
testpaths        = ["src"]
python_files     = ["*.py"]
python_functions = ["test_*"]

# ------------------------------------
# --- Linting
# ------------------------------------

# Lint src/ only, with lines up to 120 characters
[tool.ruff]
cache-dir   = ".cache/ruff"
include     = ["src/**/*.py"]
line-length = 120

# Enable exactly the codes the guide's check lines name
[tool.ruff.lint]
preview                = true    # needed for E251
explicit-preview-rules = true    # only the preview rules named below
select = [
    "F",                                # baseline bug checks
    "E501", "E251", "COM812",           # ch2 layout
    "N801", "N802", "N806",             # ch2 casing
    "I002", "ICN001",                   # ch4 imports
    "D100", "D101", "D103",             # ch4-6 docstrings present
    "ANN",                              # ch5-7 annotations
    "B006", "RUF008",                   # ch5-6 mutable defaults
    "UP007", "UP045",                   # ch7 X | None
    "E722", "S110", "BLE001", "B904",   # ch8 errors
    "TC004",                            # ch4, ch7 runtime typing imports
    "PLW0603",                          # ch11 mutable globals
]
ignore = [
    "F401",    # the fixed typing imports are often unused
]

# Require the future import in every file
[tool.ruff.lint.isort]
required-imports = ["from __future__ import annotations"]

# ------------------------------------
# --- Type Checking
# ------------------------------------

# Require full annotations and real types from imports
[tool.mypy]
cache_dir              = ".cache/mypy"
files                  = ["src"]
mypy_path              = "src"
disallow_untyped_defs  = true
ignore_missing_imports = false
follow_untyped_imports = true
warn_return_any        = false
```

Fill in the project's name, dependencies and any per-module mypy overrides for badly typed libraries. Add a ruff code
only together with the rule whose check line names it.

*Checked by: review*

### Give each project its own `.venv`

Each project keeps its own virtual environment in `.venv/` at the project root, so its dependencies never mix with
another project's. Always create it with `python -m venv .venv`.

*Checked by: review*

### Document environment variables in `.env-example`

When a project needs environment variables, they are set in `.env` and documented in `.env-example`. `.env` holds real
values, often secrets, so it is always listed in `.gitignore` and never committed. `.env-example` is committed and
lists every variable the project reads, so a contributor can copy it to `.env` and know exactly which values to fill
in.

*Checked by: review*

### Start `.gitignore` from the GitHub Python template

`.gitignore` is copied from the standard GitHub Python template. Project-specific rules go at the bottom, together, in
one section with this header, so they are never scattered through the template:

```
# ------------------------------------
# --- Custom Ignores
# ------------------------------------
```

*Checked by: review*


## Summary

Every project is structured as an installable Python package. Reusable, problem-agnostic code lives in `src/`,
organized by responsibility with imports flowing one way. Thin scripts in `scripts/` hold the problem-specific
registries and call into `src/`; when scripts share configuration, `scripts/` becomes a package of its own.
`pyproject.toml` holds all configuration, `.env-example` documents the environment, and `.gitignore` follows the GitHub
template with custom rules grouped at the bottom.
