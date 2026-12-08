
# Soup Coder — Classes

Back to the [overview](chap01_overview.md).

Classes model structured state with clear invariants. This chapter covers both how a single class is written and how
classes are designed.


## Writing a class

### Put a comment hat above every class

Every class has a one-line comment directly above it saying what the class represents, at most 70 characters, so its
intent is visible when scanning a file.

```python
# Hold normalized model configuration values
class ModelConfig:
    ...
```

*Checked by: review*

### Write the docstring as a short reminder

Every class has a docstring in the same short format as a function's (see [Chapter 5](chap05_functions.md)): a concise
reminder of what the class is, with its full documentation in the [inventory](chap09_docs.md) in `docs/`. It opens
with a summary line of at most 70 characters, then `--- Arguments ---` for the constructor's arguments and
`--- Attributes ---` for the important stored fields. Each name sits on its own line, with a one-line description of at
most 70 characters indented beneath it. There are no types and no list of errors raised.

```python
# Map tokens to integer ids
class Vocabulary:
    """
    Two-way mapping between tokens and integer ids.

    --- Arguments ---
    tokens
        Distinct tokens, in id order.
    --- Attributes ---
    tokens
        Token of each id.
    id_by_token
        Id of each token.
    """

    ...
```

A dataclass's fields are its constructor arguments, so a dataclass has only an Attributes section. A small data-only
dataclass may use a one-line docstring. Standard dunder methods need no docstring, and private methods may use a short
one when their behavior is obvious.

*Checked by: ruff (`D101`) and review*

### Type every attribute and method

Every constructor parameter, stored attribute, method argument and method return is typed. Declare the key stored
fields as annotations at the top of the class body, so a reader sees the object's whole state in one place without
reading `__init__`.

```python
# Represent a bounded interval
class Interval:
    lower: float
    upper: float

    # Store the bounds
    def __init__(self, lower: float, upper: float) -> None:
        ...

    # Compute the interval's width
    def width(self) -> float:
        ...
```

*Checked by: mypy (`disallow_untyped_defs`) and ruff (`ANN`)*

### Keep `__init__` to initialization

The constructor establishes a valid object and does nothing else. It validates the object's invariants, either itself
or by calling a validation method, and sets its state explicitly. It never does heavy I/O, network calls or long
workflows, and never changes anything outside the object. When construction needs expensive setup, such as loading
from disk, put that in a `@classmethod` factory, such as `Model.load(path)`.

*Checked by: review*

### Never use a mutable default

A constructor never takes `[]`, `{}` or another mutable value as a default, for the same reason as in functions: the
default is shared by every instance. Default to `None` and create the container in `__init__`. In a dataclass, use
`field(default_factory=list)`.

*Avoid:*

```python
# Track feature flags for a run
class RunState:
    def __init__(self, flags: List[str] = []) -> None:
        ...
```

*Prefer:*

```python
# Track feature flags for a run
class RunState:
    def __init__(self, flags: List[str] | None = None) -> None:

        # Start a new list when none is given
        if flags is None:
            flags = []

        # Store state
        self.flags = flags
```

*Checked by: ruff (`B006`, `RUF008`)*

### Use `Unset` for deferred initialization

Some classes are built in stages: the object is created first, and some attributes are filled in later. Represent an
attribute that is intentionally not yet set with `Unset`, never with `None` when `None` is also a valid value. See the
[`Unset` motif](chap10_motifs.md).

*Checked by: review*

### Choose the method kind on purpose

An instance method, taking `self`, is the default for behavior that depends on the object's state. A `@classmethod` is
for alternate constructors and behavior tied to the class itself. A `@staticmethod` is rare, used only for logic that
belongs to the class but needs no state. If a static method would be useful outside the class, make it a module-level
function instead.

*Checked by: review*

### Write method bodies like function bodies

A method follows every rule for function bodies in [Chapter 5](chap05_functions.md): a comment hat above it, commented
blocks, and returns only at the end, at the same depth. A method that grows large is split the same way a function is,
by responsibility, never into single-use helper methods.

*Checked by: review*

### Use `@property` only for cheap, predictable access

A property is for a read-only value computed from the object's state, or for a controlled write that enforces an
invariant. Reading a property should feel like reading an attribute, so a property never hides expensive work or side
effects. When the work is expensive, make it a method whose name says so, such as `compute_summary()`.

*Checked by: review*

### Keep the public surface small

Mark every implementation detail with a leading underscore. Public members form the supported API, and private members
may change at any time. Expose internal state directly only when it is safe and stable, and add a public member only
when a caller needs it.

*Checked by: review*

### Implement dunder methods only for standard behavior

Implement a dunder method only when it gives the behavior Python readers expect. The common cases are `__repr__` for
debugging output, `__eq__` for value comparison when it makes sense, and `__len__`, `__iter__` and `__contains__` for
container-like classes. Never implement a dunder method for a clever shortcut.

*Checked by: review*


## Dataclasses

### Use a dataclass for structured data

Use `@dataclass` for a class that mainly stores typed fields, and use it for internal structured data instead of a
dictionary with string keys. A dataclass gets `__init__`, `__repr__` and comparison for free, and its fields are
checked by the type checker and renamed by the IDE. Simple validation goes in `__post_init__`. Avoid Pydantic: use a
standard-library dataclass instead.

A dataclass is the wrong choice when construction is complex, when the object's lifecycle needs managing, or when its
behavior matters more than its stored state. Use a plain class then.

A dictionary is still right when the schema is truly dynamic at runtime, at system boundaries such as file contents and
request or response payloads, and for external data that should pass through unchanged.

*Checked by: review*

### Make every dataclass keyword-only

Every dataclass uses `kw_only=True`, so every construction names its fields. Renaming a field then updates every
construction through the IDE, and reordering fields can never silently put a value in the wrong field, which
positional construction allows whenever two fields share a type.

*Avoid:*

```python
# Hold one reading from a weather station
@dataclass
class Reading:
    """A station's temperature and humidity at one moment."""

    temp: float
    humidity: float

reading = Reading(21.5, 0.6)
```

*Prefer:*

```python
# Hold one reading from a weather station
@dataclass(kw_only=True)
class Reading:
    """A station's temperature and humidity at one moment."""

    temp: float
    humidity: float

reading = Reading(temp=21.5, humidity=0.6)
```

*Checked by: review*

### Freeze a dataclass only when it never changes

Use `frozen=True` for objects that must never change after they are created, such as configuration. A frozen object
raises an error on any attempt to change a field, which stops code from quietly changing an object that other code
shares. Do not freeze by default, since freezing rules out objects that are built in stages.

```python
# Hold the settings for one training run
@dataclass(kw_only=True, frozen=True)
class TrainConfig:
    """Settings for one training run."""

    lr: float
    n_epochs: int
```

*Checked by: review*


## Designing classes

### Classes model state; functions model workflows

A class represents structured state and its invariants. Multi-step workflows and orchestration are functions. Do not
use a class as the default container for a procedural pipeline.

*Checked by: review*

### One class, one concept

Each class models one coherent concept. A class that mixes configuration, execution, I/O and reporting has several
reasons to change and is hard to test. When responsibilities diverge, split the class into several, or move the
workflow into functions.

*Checked by: review*

### Keep invariants true for the whole lifecycle

A class keeps its state valid from construction to the end of its life. Validate assumptions in the constructor, check
them in every method that changes state, and never let a partly valid state escape through the public API. When a
method may break an invariant on purpose, its docstring says so.

*Checked by: review*

### Prefer composition over deep inheritance

Build objects out of smaller objects rather than deep class hierarchies. Use inheritance only for a true subtype
relationship, keep it shallow and explicit, and avoid base classes whose subclasses must override methods in an
unwritten order. Behavior that subclasses share like a utility belongs in a module-level function or a composed object.

*Checked by: review*

### Make mutation explicit

Prefer immutable objects where practical. When an object must change, keep the change in clearly named methods, say in
each docstring that it mutates the object, and never let an ordinary state method write to a file or an external
system. A method that does I/O says so in its name, such as `save()`.

*Checked by: review*

### Fail fast on invalid state

Construction and methods raise a clear error the moment an assumption is violated. Do not coerce invalid input into a
valid-looking state. The message says what failed and why, so the error points at its cause. See
[Chapter 8](chap08_errors.md).

*Checked by: review*

### Test the class contract

A class's test shows its contract, and doubles as its documentation. At minimum it shows valid construction and typical
use, that the invariants hold through state changes, and the errors raised for invalid input or invalid state changes.

*Checked by: review*


## Summary

Every class has a comment hat, a short reminder docstring and typed attributes and methods. Constructors only
initialize, never take mutable defaults, and leave expensive setup to factory classmethods. Structured data is a
keyword-only dataclass, frozen only when it never changes. A class models one concept and its invariants, built by
composition, with a small public surface, while workflows stay in functions.
