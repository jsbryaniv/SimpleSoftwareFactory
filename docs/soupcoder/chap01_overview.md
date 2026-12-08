
# Soup Coder — Overview


## Introduction

Soup Coder is a coding standard for Python projects. In a repository that adopts it, it is the source of truth for how
code is written, laid out and documented, so that the codebase stays consistent, readable and easy to maintain.

It covers how code should be structured at every level:
- Project organization
- File structure
- Function and class design
- Typing, errors and documentation


## The three goals

Every rule in this guide exists to serve at least one of three goals.

- **Glance.** A human can scan the code and tell what it does and whether it looks right, without reading every line.
- **Edit.** A change touches few places, and the places it touches are obvious.
- **Tooling.** Linters, the type checker and the IDE can see the code well enough to catch bugs early and rename
  symbols safely.

When a rule seems arbitrary, it should be possible to say which of these goals it serves. A rule that serves none of
them does not belong in the guide.


## How this guide is organized

The guide is split into chapters, each covering one area of the code:

1. [Overview](chap01_overview.md): goals, principles and how the guide works
2. [General Code](chap02_general_code.md): layout, alignment, naming, comments and strings
3. [Project Structure](chap03_structure_project.md): the top-level layout of a repository
4. [File Structure](chap04_structure_files.md): the outline every file follows, including imports and templates
5. [Functions](chap05_functions.md): writing and designing functions
6. [Classes](chap06_classes.md): writing and designing classes and dataclasses
7. [Typing](chap07_typing.md): how types are written
8. [Errors](chap08_errors.md): raising and handling errors
9. [Docs](chap09_docs.md): writing the project documentation in `docs/`
10. [Motifs](chap10_motifs.md): preferred solutions to recurring design problems
11. [Library Code](chap11_library_code.md): keeping `src/` general and free of side effects
12. [Other Languages](chap12_other_languages.md): carrying these rules beyond Python
13. [Agent Files](chap13_agents.md): `AGENTS.md`, the journal, and task agents in `agents/`

Templates, the standard scaffolds to copy when starting new code, live in the chapter they belong to. Motifs are added
only when a real case calls for one; the guide does not invent rules for patterns it has not met yet.


## How a rule is written

From Chapter 2 onward, every rule follows the same shape so that rules are easy to find and easy to skim.

- The heading states the rule.
- The first sentence restates it in full.
- The next sentences explain why the rule exists.
- An example shows the rule followed. When the mistake is tempting or not obvious, a bad example marked *Avoid* comes
  first, then the good example marked *Prefer*, so the good example reads as the fix.
- A final italic line says what checks the rule: a tool and its rule code, or review.

Here is a rule written in this shape:

> ### Never use a mutable default
>
> A default value is created once, when the function is defined, not each time it is called. A default of `[]` or `{}`
> is therefore shared by every call, so items appended in one call show up in the next. Default to `None` and create the
> container inside the function.
>
> ```python
> # Append tags to a list, creating one if none is given
> def append_tags(tags: List[str] | None = None) -> List[str]:
>     ...
> ```
>
> *Checked by: ruff (`B006`)*

The *Checked by* line tells you which rules a tool already enforces, so you can stop watching for them by eye, and which
rules only a reviewer can catch. The principles in this chapter have no check line, since they are checked through the
rules that follow from them.

### The guide is the authority

Tools are configured to match the guide, never the other way around. When a tool's default contradicts a rule, that
tool rule is turned off. For example, this guide keeps aligned assignments, so the formatting rules that strip
alignment are off. The *Checked by* line names only what does check a rule, never what has been turned off. The one
exception is a formatter in another language that cannot be configured; see [Chapter 12](chap12_other_languages.md).

Every *Checked by* line assumes the project's tools are configured with the `pyproject.toml` template in
[Chapter 3](chap03_structure_project.md). The template and the check lines change together.

### When rules conflict

The three goals usually agree, but not always. There is no fixed ranking between them. When two rules pull in
different directions, settle it case by case with best judgement. The guide tries to cover the specific cases that come
up, so that judgement is needed as rarely as possible.

### Breaking a rule on purpose

Sometimes code has to break a rule knowingly. Mark it on the same line with the tool's marker and a reason of a few
words, never a sentence, so the next reader can tell whether the exception is still needed.

```python
# Open a connection to the shop database
def connect_database(url: str, **options: Any) -> Connection:  # noqa: ANN401  driver takes arbitrary options
    ...
```

A rule checked only by review has no tool marker, so it gets a plain comment instead:

```python
# Exception: arguments in the order the paper writes the formula
loss = compute_divergence(p, q)
```


## Scope

The guide covers:
- Python code in `src/`, in full
- Python code in `scripts/`, for readability only (see below)
- The files that ship with it: `pyproject.toml`, `README.md` and `.env-example`
- Everything in `docs/`
- Agent files: the root `AGENTS.md` and everything in `agents/`

### Scripts are held to readability, not enforcement

Scripts are in flux, and a script sometimes has to be rough for a while. So `scripts/` is exempt from the guide's
enforcement: no linting or type checking runs on it, and scripts have no tests, because running a script is its test.
Scripts may also do what library code may not: load a `.env` file, run setup at import time, and hold
problem-specific values. See [Chapter 11](chap11_library_code.md).

What does apply is the guide's styling. When a script is cleaned up, it gets the same visual treatment as library
code: comment hats over blocks and functions, aligned lines, the file outline, clear names and short docstrings, so
that it reads well. Cleaning up a script is something done on request, not something checked before every merge.

[Chapter 12](chap12_other_languages.md) explains how to carry the rules over to other languages where they apply.


## Philosophy

### Clarity is the highest priority

Code should be easy to read and understand on the first pass.
Prefer explicit, step-by-step implementations over clever shortcuts.
Use descriptive names for variables, functions and modules.
Be verbose about every action; *you cannot be too pedantic* and *redundancy is good*.

Clarity comes first from structure. Every block of code has a comment above it saying what the block does, so that
reading only the comments tells the whole story of a function. Once that comment is accurate, the code beneath it may
be as compact or as deeply nested as the task needs. A dense comprehension, a five-level loop or a stack of related
lines is fine when the comment above it says clearly what it does and why. The comment documents the block, and the
code below it documents itself.

### Aesthetics matter

Code should not only be correct, but also visually organized and easy to scan.

- Align related lines where it helps the eye: consecutive assignments, dict entries, trailing comments
- Group related lines into clear logical blocks
- Use whitespace intentionally to separate concepts
- Avoid cluttered code: long runs of lines with no blank lines and no comments

Well-formatted code reduces cognitive load and makes structure immediately apparent.

### Redundancy in code, brevity in docs

Redundancy is good in code: explicit steps, named intermediate values, and a comment over every block, even where the
code could speak for itself. A docstring repeats the names of a function's arguments so that a reader sees them in a
hover tooltip, and the Soup Coder check run before every PR flags any docstring that no longer matches its signature.
Docstrings stay short all the same: each is a concise reminder, not full documentation.

In `docs/` the opposite holds: less is more. Project documentation sits far from the code, where nothing keeps a
repeated fact in sync, and long documents go unread. Docs explain only the top-level picture and the most important
details.

### Colocation of code, tests and documentation

Related code, tests and documentation live together.

Tests are colocated with the code they test, in the same file, rather than in a separate test directory. Tests should
be written so that they double as documentation: a reader should understand a module's purpose and API by reading its
test, and a passing test means that documentation is up to date.

The code is the documentation of its own implementation. How a function works and how it handles edge cases are shown
by its code and block comments, where they change together with it. Its docstring is a concise reminder of what the
function does, what its arguments are and what it returns. The thorough documentation of the major functions and
objects lives in `docs/`.

Some things no single file can say. The project's `docs/` folder covers them: how the project is used, an inventory of
the major functions and objects, and the few high-level design decisions developers need to know. It never repeats
what the code already shows. See [Chapter 9](chap09_docs.md).

### Function-first framework

The codebase is structured as a library of well-defined functions.

Functions should:
- Have clear inputs and outputs
- Have a single, well-defined responsibility
- Be reusable and composable

Avoid hidden state and implicit behavior. Prefer pure or near-pure functions when possible.

### One responsibility, one function

Each function has one responsibility. Split functions by responsibility, not by step. In practice this mostly means
keeping core logic apart from data I/O, and sometimes keeping pre- and post-processing apart from the core logic. When
reusable code mixes responsibilities, the top-level function becomes an orchestrator that calls the lower ones.

The steps inside a responsibility stay inside its function, each labeled by its block comment.
**Single-use helper functions are forbidden.** Pulling a block out into its own function only because it is a separate
step forces the reader to jump around the file to follow one task, and the block comment already names the step.

A function produced by the responsibility split is not a helper, even when only its orchestrator calls it today. It
stands on its own: the core logic runs and can be tested without any I/O.

### Objects hold data, not behavior

Objects represent structured state with identity, not workflows.
Use classes when data has a clear structure, maintains invariants, or benefits from a stable interface (e.g. indexing
or caching). Avoid using classes to hide multi-step processing.

Methods are for behavior intrinsic to the object: representation, validation, container access, or domain-standard
updates like `model.fit`. The notable exception is a class whose stored data exists solely to support one behavior,
like the parameters of a model. Such a class is a structured namespace for its parameters, and its methods are the main
interface for using them. Even then, the class must not become a catch-all for unrelated functionality or state.

Objects hold data, functions perform logic. Avoid mixing these responsibilities.

### Clear hierarchy of modules

Modules form a clear, directed hierarchy, and imports flow in one direction.
Lower-level modules never depend on higher-level modules.
Cyclic dependencies are not allowed, except for annotation-only imports, which may reference higher-level modules when
necessary.

### `src/` is a library, `scripts/` is the application

Code in `src/` may speak its project's domain, but it makes no assumptions about the particular data it is applied
to, the machine it runs on or the process around it. A dataset's location, file names and columns, and the schema or
settings written for one problem, never live in `src/`. They belong in `scripts/`, which applies the library to a
particular problem. Library code also has no hidden side effects: it takes what it needs as arguments, and changes
nothing outside what it returns. See [Chapter 11](chap11_library_code.md).

### Fail loudly

Do not write overly robust code when you do not have to.
When something goes wrong, it should be immediately obvious, with a clear message about what failed.
Avoid silent failures, swallowed exceptions, and complex error handling that obscures the root cause.
Failing loudly makes bugs easy to find and fix, rather than letting them propagate unnoticed.

### Use industry standards

When a standard solution exists (libraries, patterns, conventions), prefer it over a custom implementation, unless
this guide decides otherwise. Do not reinvent common functionality without a strong reason.

### Every reference is visible to tools

Code should work well with linters, the type checker and the IDE. Follow standard conventions, be explicit about types,
and avoid patterns that hide code from tools, such as dynamic imports and metaprogramming. Write code clear and well
documented enough that AI tools can understand it and help with it.

In particular, every reference to a symbol should be one a tool can see. Then the IDE's Rename Symbol updates every use,
the type checker catches a misspelled name, and a search finds every occurrence. A reference tools cannot see breaks
silently when the symbol is renamed: a string key naming a field (`data["field"]`), `getattr` with a literal name, an
import alias that gives a function a second name. This is why the guide prefers attributes to string keys, constants to
literal paths, keyword arguments at every call, and keyword-only dataclasses.


## Conclusion

Many of these principles lead to heavier, more verbose code.
This is intentional and by design.
The goal is a codebase that is easy to read, understand and maintain, even when that means writing more lines or being
more explicit.
This keeps the codebase structured, predictable and scalable.
