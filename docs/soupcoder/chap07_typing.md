
# Soup Coder — Typing

Back to the [overview](chap01_overview.md).

Types are required everywhere in this codebase. They tell a reader what a value is without tracing where it came
from, and they let the type checker and the IDE catch mistakes and rename symbols safely. This chapter covers how types
are written.


## Writing types

### Type every function and attribute

All code has explicit type hints for every function argument, every return value and every class attribute, private
functions included. An untyped function is invisible to the type checker: a wrong argument passes silently, and the
IDE cannot follow its values through a rename.

*Checked by: mypy (`disallow_untyped_defs`) and ruff (`ANN`)*

### Use capitalized `typing` generics

Write container types with the capitalized generics from `typing`, such as `List[int]`, `Dict[str, int]` and
`Tuple[str, ...]`, never the lowercase built-ins `list[int]` and `dict[str, int]`. The capital letter sets a type apart
from a call to the container's constructor, so `List[str]` in a signature never reads like `list(names)` in a body.
`Any`, `Dict` and `List` are always imported under `TYPE_CHECKING` (see [Chapter 4](chap04_structure_files.md)).

*Avoid:*

```python
# Group orders by the customer who placed them
def group_orders(orders: list[Order]) -> dict[str, list[Order]]:
    ...
```

*Prefer:*

```python
# Group orders by the customer who placed them
def group_orders(orders: List[Order]) -> Dict[str, List[Order]]:
    ...
```

*Checked by: review*

### Write optional values as `X | None`

A value that may be missing is written `X | None`, never `Optional[X]`, and a value of several types is written
`A | B`, never `Union[A, B]`. The `|` form takes less space, reads left to right, and keeps nested types readable.

*Avoid:*

```python
# Pick the device to run on
def get_device(name: Optional[str]) -> Union[str, Device]:
    ...
```

*Prefer:*

```python
# Pick the device to run on
def get_device(name: str | None) -> str | Device:
    ...
```

*Checked by: ruff (`UP007`, `UP045`)*

### Name repeated or complex types with an alias

When a type is long or repeated across a module, give it an alias with a name that says what it means. The alias
should name a concept, not just shorten the text. An alias runs when the module loads, so the file imports the
`typing` names it uses as regular imports (see [Chapter 4](chap04_structure_files.md)).

```python
# Regular imports
from typing import Dict, List

# Types for station data
Series      = List[float]
TempsByHour = Dict[int, float]
```

*Checked by: ruff (`TC004`) and review*


## Choosing types

### Type structured data as a class

Internal structured data is a dataclass or typed class, not a dictionary (see [Chapter 6](chap06_classes.md)). When
dictionary-shaped data cannot be avoided, describe its keys with a `TypedDict` rather than a broad `Dict[str, Any]`,
so the type checker still knows each key's type. A plain `Dict` is for truly dynamic schemas, request and response
payloads, and external data passed through unchanged.

*Checked by: review*

### Use `Any` only when a real type is impractical

`Any` turns off type checking for everything it touches, so it is a last resort, used only when a real type is
genuinely impractical. Each use carries a short reason on the same line. When you cannot work out the right type, ask
rather than reaching for `Any`.

```python
# Open a connection to the shop database
def connect_database(url: str, **options: Any) -> Connection:  # noqa: ANN401  driver takes arbitrary options
    ...
```

*Checked by: ruff (`ANN401`) and review*


## Runtime

### Don't rely on hints at runtime

Type hints are for the type checker, the reader and the IDE. Python does not enforce them when the code runs, so a hint
is never a substitute for validation. When a value must be checked at runtime, such as input arriving at a boundary,
check it with an explicit `raise` (see [Chapter 8](chap08_errors.md)).

*Checked by: review*


## Summary

Every function and attribute is typed. Containers use the capitalized `typing` generics, optional values are written
`X | None`, and repeated or complex types get a meaningful alias. Structured data is typed as a class or `TypedDict`,
`Any` is a rare, justified exception, and hints are never mistaken for runtime checks.
