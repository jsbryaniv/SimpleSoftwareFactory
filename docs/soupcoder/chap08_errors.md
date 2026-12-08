
# Soup Coder — Errors

Back to the [overview](chap01_overview.md).

Errors are designed for fast debugging and predictable failure. This chapter covers both how errors are raised and
handled in code, and where in a program validation belongs.


## Raising errors

### Raise a specific exception with a clear message

Validate inputs and state with an explicit `raise` of the most specific exception that fits, such as `ValueError` or
`TypeError`. The message says what failed, the value that caused it, and what was expected, so the error points
straight at its cause without a debugger. Error messages are written inline, next to the check they belong to.

*Avoid:*

```python
# Validate discount range
if discount < 0 or discount > 1:
    raise Exception("bad discount")
```

*Prefer:*

```python
# Validate discount range
if discount < 0 or discount > 1:
    raise ValueError(f"discount must be in [0, 1], got {discount}")
```

*Checked by: review*

### Never use `assert` for validation in library code

`assert` is not a check in production code. Python skips every `assert` when run with optimizations (`python -O`),
and a bare `AssertionError` says nothing about what was expected. In `src/` and `scripts/`, validate with an explicit
`raise`.

*Avoid:*

```python
# Validate discount range
assert 0 <= discount <= 1
```

*Prefer:*

```python
# Validate discount range
if discount < 0 or discount > 1:
    raise ValueError(f"discount must be in [0, 1], got {discount}")
```

*Checked by: review*

### Use `assert` in tests

In tests, `assert` is preferred: it is shorter and clearer, and pytest shows the compared values when it fails.

```python
# Check the vector has unit length
assert np.isclose(np.linalg.norm(x_normalized), 1.0)
```

*Checked by: review*

### Let Python raise its own errors

Do not add checks that only repeat a failure Python would raise anyway. When a function's contract already fixes the
type or shape of its input, rely on the natural error from the operation itself, such as the `KeyError` from a
missing key or the `TypeError` from adding a string to a number. Extra checks of this kind add code without adding
clarity.

*Avoid:*

```python
# Look up the book
if isbn not in books_by_isbn:
    raise KeyError(f"no book with ISBN {isbn}")
book = books_by_isbn[isbn]
```

*Prefer:*

```python
# Look up the book
book = books_by_isbn[isbn]
```

Add an explicit check only when the natural error would be unclear or would come too late, far from the cause.

*Checked by: review*


## Handling errors

### Never fall back silently

Access data strictly, so that missing or invalid data fails at once. Use `mapping[key]`, not `mapping.get(key)`: a
missing key from `.get` becomes `None`, which travels on and fails somewhere unrelated, or never fails at all. Use
`.get` only when a missing key is an intended, documented case, and say what happens then.

*Avoid:*

```python
# Look up the book
book = books_by_isbn.get(isbn)
```

*Prefer:*

```python
# Look up the book
book = books_by_isbn[isbn]
```

*Checked by: review*

### Never swallow an error

A failure must stay visible. Never catch an exception and do nothing, never catch everything with a bare `except:` or
`except Exception:`, and never return a default success value after a critical failure. Catch only the specific
exception you can actually handle, and handle it.

*Avoid:*

```python
# Read the cached forecast
try:
    forecast = load_forecast(path=path_forecast)
except Exception:
    pass
```

*Prefer:*

```python
# Read the cached forecast, or compute it when there is none
try:
    forecast = load_forecast(path=path_forecast)
except FileNotFoundError:
    forecast = compute_forecast(readings=readings)
```

*Checked by: ruff (`E722`, `S110`, `BLE001`)*

### Chain an error raised from another

When code catches one exception and raises another, raise it `from` the original, so the traceback shows both and the
root cause is never lost.

```python
# Parse the config file
try:
    config = parse_config(text=text)
except KeyError as error:
    raise ValueError(f"config at {path_config} is missing a field") from error
```

*Checked by: ruff (`B904`)*


## Where to validate

### Fail fast, fail loud

Errors surface the moment invalid input or invalid state appears. Never defer a failure you already know about, and
never continue running in a corrupted state. An immediate local failure is far easier to debug than a strange result
downstream.

*Checked by: review*

### Validate at the boundaries, trust inside

Validate thoroughly where data enters the program: external input, files, user configuration and API responses.
Inside well-typed internal code, trust the contracts that the types and the boundary checks already establish, and let
Python enforce them. Core logic stays clean, and validation sits where the real risk is.

*Checked by: review*

### Keep validation clear and close to its assumption

A check belongs next to the code that relies on it, and only where it adds real clarity. Do not stack pre-checks "just
in case" at the top of every function. Simple, direct failure is better than defensive code that hides what the
function actually does.

*Checked by: review*

### Test the failure modes

Errors are part of a function's contract. Docstrings are short reminders and do not list the errors a function
raises, so the tests show them instead: each expected failure has a representative test case. When a failure matters
to users of a major function, its entry in the [inventory](chap09_docs.md) mentions it.

```python
# Check that an empty vector is rejected
with pytest.raises(ValueError):
    normalize(x=np.zeros(3))
```

*Checked by: review*


## Summary

Validate with an explicit `raise` of a specific exception and a message that says what failed, the value and what was
expected; keep `assert` for tests. Rely on Python's own errors where they are clear. Access data strictly, never
swallow an error, and chain errors raised from others. Validate at the boundaries, fail at once, and test every
expected failure.
