
# Soup Coder — General Code

Back to the [overview](chap01_overview.md).

This chapter covers the rules that apply to every line of code: how code is split into blocks and commented, how it is
laid out on the page, how functions are called, how strings are handled, and how things are named.


## Blocks and comments

### Split code into logical blocks

Every function body is a series of logical blocks, each one a single conceptual step, separated by blank lines. A
reader scanning the code should see at once where one step ends and the next begins. Avoid long, uninterrupted runs of
code, and avoid scattered lines that break the flow of a step.

*Checked by: review*

### Put a comment above every block

Every block gets a one-line comment directly above it that says what the block does. A block may hold several lines,
and the comment covers all of them. A block of a single line still gets its comment, even when the operation looks
obvious. Reading only the comments should tell the whole story of a function. Skipping the comment on an "obvious"
block is tempting, but it breaks that story, and it leaves every writer to decide what counts as obvious.

*Avoid:*

```python
# Split rows into train and validation sets
def split_rows(x: np.ndarray, frac_train: float) -> Tuple[np.ndarray, np.ndarray]:
    """..."""

    rng   = np.random.default_rng(seed=0)
    order = rng.permutation(len(x))
    x     = x[order]

    n_train = int(len(x) * frac_train)
    x_train = x[:n_train]
    x_valid = x[n_train:]

    return x_train, x_valid
```

*Prefer:*

```python
# Split rows into train and validation sets
def split_rows(x: np.ndarray, frac_train: float) -> Tuple[np.ndarray, np.ndarray]:
    """..."""

    # Shuffle rows
    rng   = np.random.default_rng(seed=0)
    order = rng.permutation(len(x))
    x     = x[order]

    # Split at the train fraction
    n_train = int(len(x) * frac_train)
    x_train = x[:n_train]
    x_valid = x[n_train:]

    # Return output
    return x_train, x_valid
```

*Checked by: review*

### Keep comment hats under 70 characters

The one-line comment above a block or a function, its comment hat, is at most 70 characters. A hat is read while
scanning, so it names the step in a few words and nothing more. When a step needs more explanation, it goes in the
docstring, never onto a second comment line.

*Avoid:*

```python
# Preprocessing: keep the active stations, pair them up, and compute every pair's distance
```

*Prefer:*

```python
# Measure the distance between every pair of active stations
```

*Checked by: review*

### Let the comment carry the clarity

Once the comment above a block says clearly what it does and why, the code beneath it may be as compact or as complex
as the task needs. Deep nesting, dense comprehensions and ternaries are all allowed. Several related lines can stack in
one block under one comment. The comment documents the block, and the code below it documents itself.

```python
# Measure the distance between every pair of active stations
stations  = [station for station in stations_all if station.is_active]
pairs     = [(a, b) for a in stations for b in stations if a.id != b.id]
distances = [compute_distance(a=a.location, b=b.location) for a, b in pairs]
```

When the reason for the complexity is not obvious, the comment says why it is needed.

*Checked by: review*

### Use inline comments sparingly

A trailing comment on a line is for clarification the block comment cannot give, such as the meaning of a magic offset
or the shape of a result. Do not restate what the line plainly does.

```python
# Split at the train fraction
n_train = int(len(x) * frac_train)
x_train = x[:n_train]    # rows were shuffled at load time
x_valid = x[n_train:]
```

*Checked by: review*

### Use section comments for large regions

A section comment separates larger regions of a file, each holding several related blocks or functions. Use them
sparingly: the more a file has, the less each one says.

```python
# ------------------------------------
# --- Data Processing
# ------------------------------------
```

*Checked by: review*


## Layout

### Keep lines under 120 characters

No line may be longer than 120 characters, and most lines should stay under 100. Descriptive names and keyword
arguments make lines long by design, so a short limit would force constant wrapping, which hurts scanning more than a
long line does.

*Checked by: ruff (`E501`)*

### Align related lines

Align consecutive assignments, dict entries and trailing comments, so the eye can read names and values as columns.
A blank line or a comment ends an aligned group, so each block aligns on its own.

```python
# Training settings
lr_start   = 1e-4
lr_final   = 1e-6
batch_size = 16

# Weight of each split
weight_by_split = {
    Split.TRAIN : 0.8,
    Split.VALID : 0.1,
    Split.TEST  : 0.1,
}
```

Skip alignment for a block when one name is much longer than the rest (roughly 10 or more characters), so the short
lines don't end up with huge gaps.

```python
# Warmup settings
lr = 1e-4
n_epochs = 3
n_steps_warmup_per_epoch = 500
```

*Checked by: review*

### Never space keyword arguments

Write a keyword argument as `name=value`, with no spaces around the `=`, and never align keyword arguments. This keeps
every use of a parameter searchable as the exact text `name=`. Aligning them is tempting when everything else is
aligned, but it breaks that search.

*Avoid:*

```python
# Build the model
model = build_model(
    n_layers   = 4,
    dim_hidden = 256,
)
```

*Prefer:*

```python
# Build the model
model = build_model(
    n_layers=4,
    dim_hidden=256,
)
```

*Checked by: ruff (`E251`)*

### Keep a call on one line, or one argument per line

A call that fits on one line stays on one line. A call too long for one line puts each argument on its own line, with a
trailing comma after the last one and the closing parenthesis on its own line. Never pack several arguments onto each
wrapped line. With one argument per line, every argument is visible at a glance, adding or removing one changes exactly
one line, and a search for `dropout=` lands on one line.

*Avoid:*

```python
# Build the model
model = build_model(n_layers=4, dim_hidden=256,
                    dropout=0.1, activation=Activation.GELU)
```

*Prefer:*

```python
# Build the model
model = build_model(
    n_layers=4,
    dim_hidden=256,
    dropout=0.1,
    activation=Activation.GELU,
)
```

Function definitions follow the same rule, with one difference in indentation. The parameters are indented twice, and
the closing `) -> ReturnType:` is indented once, so it lines up with the function body. The parameters then stand
apart from the code, and the closing line marks where the body begins.

```python
# Build the shared model
def build_model(
        n_layers: int,
        dim_hidden: int,
        dropout: float,
        activation: Activation,
    ) -> Model:
    """..."""

    # Stack the layers
    ...
```

Splitting a call that would fit on one line is an optional judgement call, for example when it has many arguments.

*Checked by: ruff (`COM812`) and review*

### Break long conditions one term per line

A condition with many terms lists them one per line inside parentheses, with the operator at the start of each line.
Reading down the left edge then shows how each term joins the rest, which matters most when `and` and `or` mix.

```python
# Lend only to members in good standing
if (
    member.is_active
    and not member.has_overdue_loans
    and n_loans < MAX_LOANS
):
    ...
```

*Checked by: review*


## Calls

### Call functions with keyword arguments

When a call passes more than one argument, name each one. A call with keywords reads correctly without opening the
signature, survives a reordering of the parameters, and is updated by the IDE when a parameter is renamed. Positional
arguments are unstable to changes in the signature, especially when several share a type.

*Avoid:*

```python
# Scale features before training
x_scaled = scale_vector(x_raw, 2.0)
```

*Prefer:*

```python
# Scale features before training
x_scaled = scale_vector(x=x_raw, factor=2.0)
```

A library function's first argument may stay positional when it is the obvious subject of the call and the library
expects it that way, as in `np.linalg.norm(x, axis=1)` or `len(orders)`.

*Checked by: review*


## Strings and data

### Use constants for strings that index or build paths

In core `src/` code, a string used to index into something or to build a path is a named constant, defined once and
imported wherever it is used. A misspelled string key or file name still runs, and fails silently somewhere else. A
constant turns the same mistake into a name the linter catches and the IDE can rename.

*Avoid:*

```python
# Locate the cached readings and the weather API key
path_readings = join_path(dir_root, "cache", "readings.csv")
api_key       = os.environ["WEATHER_API_KEY"]
```

*Prefer:*

```python
# Locate the cached readings and the weather API key
path_readings = join_path(dir_root, DIR_CACHE, FILE_READINGS)
api_key       = os.environ[ENV_WEATHER_API_KEY]
```

Strings that only a person reads stay inline: print statements and error messages. Top-level scripts and tests may use
string literals when that is faster.

*Checked by: review*

### Use an enum for a fixed set of values

In `src/`, a value drawn from a fixed set is an enum member, not a string literal. A misspelled literal compares as
`False` and the code moves on, while a misspelled enum member fails immediately, autocompletes in the IDE, and renames
everywhere at once.

*Avoid:*

```python
# Collect the orders that are ready to ship
if order.status == "paid":
    orders_ready.append(order)
```

*Prefer:*

```python
# Collect the orders that are ready to ship
if order.status == OrderStatus.PAID:
    orders_ready.append(order)
```

Values that belong to one particular dataset or problem, such as its column names, never live in `src/` at all. See
[Chapter 11](chap11_library_code.md).

*Checked by: review*

### Use attributes instead of string keys

For internal structured data, use typed objects with attributes, not dictionaries with string keys. `forecast.high` is
checked by the type checker, autocompletes, and renames with the IDE; `forecast["high"]` does none of these.
Reserve dictionaries for schemas that are truly dynamic and for data at system boundaries, such as file contents and
API payloads, and avoid passing raw `Dict[str, Any]` through core logic when the structure is known. See
[Chapter 6](chap06_classes.md) for dataclasses.

*Avoid:*

```python
# Read the forecast's high temperature
temp_high = forecast["high"]
```

*Prefer:*

```python
# Read the forecast's high temperature
temp_high = forecast.high
```

*Checked by: review*


## Naming

### Follow PEP 8 casing

Names follow the standard Python casing, so a name's kind is visible from its shape.

- Variables and functions: `lowercase_snake_case`
- Classes: `CapWords`
- Constants: `UPPERCASE_SNAKE_CASE`
- Private names: a leading underscore, as in `_cache` or `_InternalState`
- Modules and files: short `lowercase_snake_case`

*Checked by: ruff (`N801`, `N802`, `N806`)*

### Order words from largest scope to smallest

A name with several words goes from the largest scope to the smallest: `data_train` and `data_test`, not `train_data`
and `test_data`. Related names then start with the same word and line up when read down a column.

*Avoid:*

```python
train_data = ...
test_data  = ...
```

*Prefer:*

```python
data_train = ...
data_test  = ...
```

*Checked by: review*

### Pair opposite names with equal length

When two names form a pair, choose words of the same length where possible, so the pair aligns without padding. Many
opposite pairs in the world happen to have the same number of letters.

```python
t_start  = ...
t_final  = ...

f_load   = ...
f_save   = ...

x_source = ...
x_target = ...
```

*Checked by: review*

### Start booleans with `is_`, `has_` or `should_`

A boolean's name starts with `is_`, `has_` or `should_`, so it reads as true or false before you reach the `if`.

```python
is_cached    = ...
has_children = ...
should_retry = ...
```

*Checked by: review*

### Name mappings `value_by_key`

A dictionary is named for its values and its keys, as `value_by_key`, so the name says what you get back and what you
look it up with.

*Avoid:*

```python
price_dict     = ...
product_prices = ...
```

*Prefer:*

```python
price_by_product = ...
```

*Checked by: review*

### Choose the verb by what the function does

A function's leading verb says what kind of work it does, so a caller knows whether a call touches the disk or is safe
to repeat without opening it.

- `load_` and `save_` read or write files
- `compute_` is a pure calculation with no side effects
- `build_` constructs a new object
- `get_` is a cheap lookup that does no real work

*Checked by: review*

### Add units only when units can be confused

Leave units out of names by default. Add a unit as the last word only when more than one unit for the same quantity is
in play, such as Celsius and Fahrenheit in the same module: `temp_c` and `temp_f`.

*Checked by: review*

### Avoid unclear abbreviations

Use full words unless an abbreviation is standard or clear from context, such as `n_` for a count or `lr` for a
learning rate. Single-letter names are for well-understood local uses only, such as `i` for a loop index or `x` for
generic data.

*Checked by: review*


## Summary

Code is split into blocks, and every block has a comment, so reading the comments alone tells the story. Related lines
align into columns, calls stay on one line or put one argument per line, and keyword arguments are always written
`name=value`. Strings that index or build paths are constants, fixed sets of values are enums, and structured data uses
attributes. Names follow PEP 8, order their words from largest scope to smallest, and say what kind of thing they are.
