
# Soup Coder — Other Languages

Back to the [overview](chap01_overview.md).

The rules in this guide are written for Python, but most of them are about readability and tooling rather than
syntax. The three goals hold in every language: a reader can glance at the code and see what it does, a change touches
few places, and tools can see every reference. This chapter says which rules carry over to another language, and how.


## Carrying the rules over

### Apply the language-independent rules unchanged

These rules apply as written in any language:

- Logical blocks, each under a comment hat of at most 70 characters
- Alignment of related lines, and the 120-character line limit
- Names ordered from largest scope to smallest, booleans starting with `is_`, `has_` or `should_`, mappings named
  `value_by_key`, and the verb vocabulary (`load_`, `save_`, `compute_`, `build_`, `get_`)
- Returns only at the end of a function and at the same depth, with only an edge-case router at the top
- Functions split by responsibility, never into single-use helpers
- Constants for strings that index or build paths, and enums for fixed sets of values
- Fail loudly, with no silent fallbacks
- A header comment at the top of every file

*Checked by: review*

### Translate the rest to the language's equivalent

Some rules exist in every language but take a different form. Follow the rule through the language's standard
equivalent:

- Full typing becomes the language's strictest type checking, such as TypeScript's `strict` mode.
- Dataclasses become the language's records or structs.
- Short reminder docstrings become the language's standard doc comments, such as JSDoc or rustdoc, kept just as short.
- Keyword arguments become named arguments, or an options object where the language has no named arguments.
- The test at the bottom of a file becomes the language's own colocated test convention, such as a Rust
  `#[cfg(test)]` module.
- PEP 8 casing becomes the language's standard casing.

*Checked by: review*

### Leave the Python-only rules behind

A few rules exist only because of how Python works, and do not apply elsewhere: the annotation import section
(`from __future__ import annotations` and `if TYPE_CHECKING:`), capitalized `typing` generics, `kw_only=True`
dataclasses, and the `__main__` guard.

*Checked by: review*

### Let a formatter that cannot be configured decide layout

Some languages come with a standard formatter that cannot be told to keep this guide's layout, such as `gofmt` or
Prettier. In those languages only, the formatter wins on pure layout, meaning alignment and line wrapping, because
fighting it is not practical. The guide still decides everything else: blocks, comment hats, names, returns and
structure. This is the one exception to the guide being the authority over tools.

*Checked by: review*


## Config and script files

### Structure config and script files like code

YAML pipelines, shell scripts and TOML files follow the parts of the guide that make sense for them: logical blocks
under comment hats, section comments for large regions, and a constant or variable for any path or name used more than
once. The rest of the guide does not apply to them.

```bash
# Paths used by every step
DIR_READINGS="data/readings"
DIR_FORECASTS="data/forecasts"

# Download the latest station readings
python -m scripts.download_readings --dir-output "$DIR_READINGS"

# Build tomorrow's forecast
python -m scripts.build_forecast --dir-readings "$DIR_READINGS" --dir-output "$DIR_FORECASTS"
```

*Checked by: review*


## Adding a language

### Add language notes only when the project uses the language

The guide holds no rulebook for any language other than Python. When a project starts using a new language, add a
short section here for it, covering only the translations above that are not obvious. Don't write rules for a
language the project doesn't use.

*Checked by: review*


## Summary

Most of the guide carries over to any language unchanged. Typing, data structures, docstrings, named arguments, tests
and casing carry over as the language's own equivalent, and the Python-only import and dataclass rules are left
behind. Where a formatter cannot be configured, it decides layout and the guide decides everything else. Config and
script files keep blocks, comment hats and constants. A language gets its own notes only once the project uses it.
