
# Soup Coder — Functions

Back to the [overview](chap01_overview.md).

Functions are the primary building block of this codebase. This chapter covers both how a single function is written
and how functions are designed and split.


## Writing a function

### Put a comment hat above every function

Every function has a one-line comment directly above its definition saying what it does, at most 70 characters. The
hats make a file scannable: reading only them gives the list of what the file can do.

```python
# Compute normalized feature vector
def compute_feature_vector(x: np.ndarray) -> np.ndarray:
    ...
```

*Checked by: review*

### Annotate every argument and the return type

Every function declares the type of each argument and the type it returns, including private functions and functions
that return `None`. The signature then tells a reader what goes in and what comes out without reading the body, and
the type checker catches a wrong argument at the call site before the code ever runs.

```python
# Scale a vector by a constant factor
def scale_vector(x: np.ndarray, factor: float) -> np.ndarray:
    ...
```

*Checked by: mypy (`disallow_untyped_defs`) and ruff (`ANN`)*

### Lay out a long signature with double-indented parameters

A signature that fits on one line stays on one line. A longer one puts each parameter on its own line, indented twice,
with a trailing comma, and closes with `) -> ReturnType:` indented once, in line with the body. See
[Chapter 2](chap02_general_code.md) for the full rule.

```python
# Build the shared model
def build_model(
        n_layers: int,
        dim_hidden: int,
        dropout: float,
    ) -> Model:
    """..."""

    # Stack the layers
    ...
```

*Checked by: ruff (`COM812`) and review*

### Never use a mutable default

A default value is created once, when the function is defined, not each time it is called. A default of `[]` or `{}`
is therefore shared by every call, so items appended in one call show up in the next. Default to `None` and create the
container inside the function.

*Avoid:*

```python
# Append tags to a list
def append_tags(tags: List[str] = []) -> List[str]:
    ...
```

*Prefer:*

```python
# Append tags to a list
def append_tags(tags: List[str] | None = None) -> List[str]:
    """..."""

    # Start a new list when none is given
    if tags is None:
        tags = []

    ...
```

*Checked by: ruff (`B006`)*

### Make options keyword-only

Arguments that tune or configure a function come after a `*`, so callers must name them. The call site then reads
correctly on its own, and adding or reordering options never breaks an existing call. The data a function works on
stays before the `*`.

```python
# Smooth a signal with a moving average
def smooth_signal(
        x: np.ndarray,
        *,
        window_size: int = 5,
        is_normalized: bool = True,
    ) -> np.ndarray:
    ...
```

*Checked by: review*

### Name the options a caller needs to see

Options a caller normally uses are explicit parameters, so they autocomplete, type-check and rename with the IDE.
`**kwargs` is allowed only for advanced options that are rarely used, typically ones passed straight through to a
library. A misspelled key in `**kwargs` passes the type checker and fails only at runtime, if at all.

*Avoid:*

```python
# Train a model
def train(paths: List[str], **options: Any) -> Model:
    ...
```

*Prefer:*

```python
# Train a model
def train(paths: List[str], *, lr: float, n_epochs: int) -> Model:
    ...
```

*Checked by: review*

### Write the docstring as a short reminder

Every function has a docstring directly under its signature. The docstring is a concise reminder of what the function
does, what its arguments are and what it returns, read at a glance in the code or in a hover tooltip. It is not
thorough documentation. The full explanation of a major function, with a paragraph on what it does and a sentence for
each argument, lives in the [inventory](chap09_docs.md) in `docs/`.

The docstring has up to three parts:

- A summary line of at most 70 characters, optionally followed by a short note when the behavior is not obvious.
- `--- Arguments ---`, then each argument's name on its own line, with its description indented beneath it.
- `--- Returns ---`, then a description of the output, indented to the same column as the argument descriptions.

Every description is a single line of at most 70 characters. Every description starts in the same column whatever the
length of the argument's name, so the docstring reads as a tidy list. Leave out what the signature or the docs already
say: no types, no defaults and no list of errors raised. Leave out an empty section, such as Arguments for a function
with no arguments or Returns for one that returns `None`, and never list `self` or `cls`. Put no blank line between
sections, and exactly one blank line between the docstring and the first block of the body.

The argument names repeat the signature, so the Soup Coder check before every PR flags any docstring whose arguments
no longer match it.

*Avoid:*

```python
# Resample station readings to a fixed interval
def resample_readings(readings: List[Reading], *, interval_minutes: int = 60) -> List[Reading]:
    """
    Average a station's readings into evenly spaced time buckets.

    Parameters
    ----------
    readings : List[Reading]
        Readings from one station, in time order.
    interval_minutes : int
        Width of each time bucket in minutes. Defaults to 60.

    Returns
    -------
    List[Reading]
        One averaged reading per bucket.

    Raises
    ------
    ValueError
        If `interval_minutes` is not positive.
    """
```

*Prefer:*

```python
# Resample station readings to a fixed interval
def resample_readings(readings: List[Reading], *, interval_minutes: int = 60) -> List[Reading]:
    """
    Average a station's readings into evenly spaced time buckets.

    --- Arguments ---
    readings
        Readings from one station, in time order.
    interval_minutes
        Width of each time bucket in minutes.
    --- Returns ---
        One averaged reading per bucket.
    """

    # Group readings into buckets
    ...
```

A function that returns nothing has no Returns section:

```python
# Save an order to disk
def save_order(order: Order, path: str) -> None:
    """
    Write the order and its line items as one JSON file.

    --- Arguments ---
    order
        Order to write.
    path
        File to write to.
    """
```

*Checked by: ruff (`D103`) and review*

### Comment every block of the body

The body is a series of logical blocks, each under a comment hat, as described in
[Chapter 2](chap02_general_code.md). Keep argument handling, core logic and output formatting in separate blocks.

```python
# Prepare cleaned input
...

# Run core transformation
...

# Return output
...
```

*Checked by: review*


## Returning

### End a function on returns at the same depth

A function's returns all come at its end, and they line up. It ends in one of two ways:

- **One return:** every branch sets the output variable, and a single `return` at the body's base indentation
  returns it.
- **An `if`/`else` that returns in every branch:** each branch, including the `else`, ends in its own `return`, so all
  the returns sit at the same depth.

What is never allowed is a `return` inside an `if` while the other path falls through to a `return` at a different
depth. The `else` is then only implied, and a reader has to trace the indentation to see that the last line runs only
when the `if` did not. A `return` nested inside a `with`, `try` or loop as the function's last line has the same
problem: the exit sits at a different depth from the body it ends. A `return` in the middle of the logic is never
allowed either.

*Avoid:*

```python
# Read a cached forecast, or compute a fresh one
def get_forecast(path_forecast: str, readings: List[Reading]) -> Forecast:
    """..."""

    # Use the cache when it exists
    if exists(path=path_forecast):
        forecast = load_forecast(path=path_forecast)
        return forecast

    # Compute a fresh forecast
    forecast = compute_forecast(readings=readings)
    return forecast
```

```python
# Load the price list
def load_prices(path: str) -> Dict[str, float]:
    """..."""

    # Read the file
    with open(path) as file:
        prices = json.load(file)
        return prices
```

*Prefer:*

```python
# Read a cached forecast, or compute a fresh one
def get_forecast(path_forecast: str, readings: List[Reading]) -> Forecast:
    """..."""

    # Use the cache when it exists, or compute a fresh forecast
    if exists(path=path_forecast):
        forecast = load_forecast(path=path_forecast)
        return forecast
    else:
        forecast = compute_forecast(readings=readings)
        return forecast
```

```python
# Pick the device to run on
def get_device(name: str | None) -> str:
    """..."""

    # Use the requested device, or the GPU when one exists
    if name is not None:
        device = name
    elif torch.cuda.is_available():
        device = "cuda"
    else:
        device = "cpu"

    # Return output
    return device
```

*Checked by: review*

### Route edge cases at the top

The one exception is a quick router for edge cases at the very top of a function, before any of its logic, which may
return early. It is seen before anything else and hides nothing that comes after it. Raising an error on bad input at
the top is not a return, and is always allowed.

```python
# Normalize each row of a matrix
def normalize_rows(x: np.ndarray) -> np.ndarray:
    """..."""

    # Nothing to normalize
    if x.size == 0:
        return x

    # Divide each row by its norm
    norms        = np.linalg.norm(x, axis=1, keepdims=True)
    x_normalized = x / norms

    # Return output
    return x_normalized
```

*Checked by: review*

### Return a named variable

Assign the result to a well-named variable and return that variable, never an expression. The name tells the reader
what the function produced, and the line gives a place to set a breakpoint and inspect the value.

*Avoid:*

```python
# Return output
return score_raw + offset
```

*Prefer:*

```python
# Compute adjusted score
score_adjusted = score_raw + offset

# Return output
return score_adjusted
```

*Checked by: review*

### Keep trivial functions compact

A function whose whole body fits on one short line, under 100 characters, may skip the blocks and the full docstring:
a one-line docstring and an inline return are enough.

```python
# Add one to the input
def add_one(x: int) -> int:
    """Add one to the input."""
    return x + 1
```

Standard dunder methods such as `__init__` and `__repr__` need no docstring, and private functions may use a short
docstring when their behavior is obvious.

*Checked by: review*


## Designing functions

### Give every function clear inputs and outputs

A function's inputs are its typed arguments, and its output is its typed return value. Its output keeps the same type
and shape on every normal path. Avoid hidden contracts, such as an argument that must have been prepared a certain way
or a global the function quietly reads. A reader should know what goes in and what comes out from the signature alone.

*Checked by: review*

### Split functions by responsibility

Each function has one responsibility. In practice, the split is mostly between core logic and data I/O, and sometimes
between the core logic and its pre- or post-processing. When reusable code mixes responsibilities, the top-level
function becomes an orchestrator: it does the I/O and calls the core function, which runs and can be tested without
any files.

```python
# Compute the late fee owed on each overdue loan
def compute_late_fees(loans: List[Loan], today: date) -> List[float]:
    """..."""

    # Keep loans past their due date
    loans_overdue = [loan for loan in loans if loan.date_due < today]

    # Charge a fee for each day overdue
    fees = [FEE_PER_DAY * (today - loan.date_due).days for loan in loans_overdue]

    # Return output
    return fees


# Load the library's loans and compute their late fees
def bill_overdue_loans(dir_data: str, today: date) -> List[float]:
    """..."""

    # Load loans from disk
    path_loans = join_path(dir_data, FILE_LOANS)
    loans      = load_loans(path=path_loans)

    # Compute the fees
    fees = compute_late_fees(loans=loans, today=today)

    # Return output
    return fees
```

`compute_late_fees` is not a helper, even if only `bill_overdue_loans` calls it today. It stands on its own as the
core logic.

*Checked by: review*

### Never write a single-use helper

Never pull a block out into its own function only because it is a separate step. The block comment already names the
step, and a helper used in one place makes the reader jump around the file to follow one task. A function earns its
own definition by being a separate responsibility or by being reused.

*Avoid:*

```python
# Compute the late fee owed on each overdue loan
def compute_late_fees(loans: List[Loan], today: date) -> List[float]:
    """..."""

    # Keep overdue loans, then charge each one
    loans_overdue = _keep_overdue_loans(loans=loans, today=today)
    fees          = _charge_each(loans=loans_overdue, today=today)

    # Return output
    return fees
```

*Prefer:* the `compute_late_fees` above, with each step as a commented block.

*Checked by: review*

### Split modes into separate functions

Never give a function an argument that switches it between different behaviors or output types, such as
`mode="train"` or a boolean that picks between two workflows. Each caller would have to know which combination of
arguments gives which result, and the return type would depend on a value instead of the signature. Put the shared
logic in one base function, and give each behavior its own thin function that calls it.

*Avoid:*

```python
# Run the model in the given mode
def run_model(model: Model, batch: Batch, mode: str) -> Loss | Predictions:
    ...
```

*Prefer:*

```python
# Compute model outputs for a batch
def compute_outputs(model: Model, batch: Batch) -> Outputs:
    ...


# Compute the training loss for a batch
def compute_loss(model: Model, batch: Batch) -> Loss:
    ...


# Predict labels for a batch
def predict(model: Model, batch: Batch) -> Predictions:
    ...
```

*Checked by: review*

### Avoid mutation and side effects

Prefer pure functions. Do not modify an input argument, and do not write to globals, files or external systems as a
hidden side effect. Return a new value instead of changing one in place. When mutation or a side effect is truly
needed, say so in the docstring and keep it in one clearly named place, such as a `save_` function.

*Checked by: review*

### Fail fast on invalid input

Check assumptions early, and raise a clear error the moment an input is invalid, rather than letting bad state travel
into later code. The error message says what failed and why. See [Chapter 8](chap08_errors.md).

*Checked by: review*


## Summary

Every function has a comment hat, full type annotations, a short reminder docstring and a body of commented blocks.
Options are keyword-only and named, defaults are never mutable, and the function ends on named variables returned at
the same depth, after at most a quick edge-case router at the top. Functions are split by responsibility, mainly core
logic apart from I/O, never into single-use helpers, and never controlled by mode flags.
