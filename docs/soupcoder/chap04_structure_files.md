
# Soup Coder — File Structure

Back to the [overview](chap01_overview.md).

This chapter covers the outline every Python file follows. Every file has the same four parts, in this order:

1. File documentation
2. Imports
3. Logic: constants, data structures, functions and classes
4. A test or a main entry point, when the file has one (see the last section)

Because every module has the same shape, a reader always knows where to look, and every file can be run and tested on
its own.

`__init__.py` files are the exception. They follow none of this outline: they are empty, or hold only a short
docstring. In `scripts/`, an `__init__.py` never re-exports names; a script imports a name directly from the module
that defines it.


## File documentation

### Start every file with a header docstring

Every file begins with a `# Documentation` comment followed by a docstring that describes the file. The docstring
opens with a title of a few words, then a short description of the file's role in the project and how it achieves it.
It is a high-level summary, not a line-by-line explanation, so a reader scanning the codebase understands at once what
the file is for and how it fits in.

```python
# Documentation
"""
I/O Functions

This module contains functions for reading and writing data in various formats (CSV, JSON, databases, etc.).
"""
```

A simple file needs only a sentence. A file whose purpose is not obvious explains the problem it solves and the
approach it takes:

```python
# Documentation
"""
Unset / Missing Attribute Helpers

This file creates a framework for handling unset values during class initialization.

The problem it solves is classes with two initialization periods: one where the object is created, and another where
its attributes are populated. During the first period we want to tell apart attributes that are intentionally left
unset from those that are missing, without setting them to None or some other sentinel that could break type checking.

The solution is a special object, Unset, used as the value of attributes that are intentionally left unset, plus two
functions: unset() to create one and is_unset(x) to check for one.
"""
```

Include examples only when the file's purpose cannot be understood without them.

*Checked by: ruff (`D100`) and review*


## Imports

### Group imports into three labeled sections

Imports come in three sections, always in this order, each under its header comment written exactly as shown:

- **Annotation imports**: `from __future__ import annotations`, then everything used only in type hints, inside the
  `if TYPE_CHECKING:` block, starting with the `typing` names.
- **Regular imports**: the standard library and third-party packages.
- **Local imports**: names from within the project.

```python
# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List
    from torch import Tensor

# Regular imports
import os
import numpy as np
import matplotlib.pyplot as plt
from pandas import DataFrame

# Local imports
from myproject.utils.io import load_json
from myproject.forecast.forecaster import Forecaster
```

The header comments make the sections scannable. Leave a blank line between sections and none inside a section.
Within each section, put `import module` lines before `from module import name` lines. Within each of those groups,
optionally order the lines from shortest to longest, so the block has a stable visual shape.

*Checked by: review*

### Use the same annotation section in every file

Every file's annotation section has the same three parts. `from __future__ import annotations` comes first, so that
annotations are never evaluated at runtime and may name things that exist only for the type checker. Then
`from typing import TYPE_CHECKING` on its own. Then the `if TYPE_CHECKING:` block, which always imports the fixed
minimum `Any, Dict, List` from `typing`, plus any other `typing` names the file uses in annotations.

```python
# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List
```

Inside the block, the `typing` names are used only by the type checker, which is all most files need. A file that
also uses a `typing` name at runtime imports it explicitly for that file (see the next rules), so the general section
never hides a runtime dependency.

*Avoid:*

```python
# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING, Any, Dict, List
if TYPE_CHECKING:
    pass
```

*Checked by: ruff (`I002`) and review*

### Import heavy or circular names under `TYPE_CHECKING`

Besides the `typing` names, the `if TYPE_CHECKING:` block holds two kinds of imports only: heavy imports that a file
uses only in type hints, such as `torch` in a file that never builds a tensor, and project classes that would create
an import cycle, such as a higher-level class named in a lower-level module's signature. Everything else is a regular
or local import.

```python
# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List
    from myproject.forecast.forecaster import Forecaster
```

*Checked by: review*

### Import a `typing` name at runtime only when the file needs it

A name imported under `TYPE_CHECKING` does not exist when the code runs, so any line that uses it outside an
annotation raises `NameError` when the module loads. That covers type aliases such as `Series = List[float]`,
`cast(...)`, `TypeVar`, and base classes such as `TypedDict`, `Protocol` and `NamedTuple`. One case fails silently
instead: a dataclass reads `ClassVar` at runtime, and without a regular import it treats a `ClassVar` attribute as an
ordinary field. A file that uses a `typing` name in any of these ways imports it again as a regular import, which
shows at a glance that this file uses `typing` at runtime. The annotation section stays the same as in every other
file.

*Avoid:*

```python
# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List

# Types for station data
Series = List[float]
```

*Prefer:*

```python
# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List

# Regular imports
from typing import List

# Types for station data
Series = List[float]
```

*Checked by: ruff (`TC004`) and review*

### Import the names you use

Import the functions and classes a file uses by name, as in `from myproject.utils.io import load_json`. Calls then stay
short, the import block lists exactly what the file depends on, and a search for `load_json` finds its definition,
every import and every call.

Libraries with a standard alias are the exception: import them as modules under the alias every Python reader
expects, such as `import numpy as np`, `import pandas as pd` and `import matplotlib.pyplot as plt`.

*Checked by: ruff (`ICN001`) and review*

### Alias a name only to resolve a conflict

Never import a name under a different name, unless two imports share a name. Then the alias keeps the original name
and adds a suffix naming its source, as in `load_json_myproject`, so a search for `load_json` still finds the call. An
alias that renames a function gives it two names, and a search for one misses every use of the other.

*Avoid:*

```python
# Local imports
from myproject.utils.io import load_json as read
```

*Prefer:*

```python
# Regular imports
from other_library import load_json

# Local imports
from myproject.utils.io import load_json as load_json_myproject
```

*Checked by: review*


## Logic

### Run no code at import time

All executable logic lives inside functions or classes. The top level of a file holds only definitions: constants,
configuration, dataclasses and other fixed metadata. Importing a module must never touch a database, read a file,
print or start work, because every module that imports it would then do so too, and tests could not import it safely.
When setup is truly needed, put it in a function called from the `__main__` guard.

This rule applies to `src/`. A module in `scripts/` may run setup at import time, such as loading the `.env` file or
building a registry that every script imports, since it is the application rather than the library.

*Avoid:*

```python
# Load the shop's price list
PRICE_LIST = load_json(path=PATH_PRICE_LIST)
```

*Prefer:*

```python
# Path to the shop's price list
PATH_PRICE_LIST = join_path(DIR_DATA, FILE_PRICE_LIST)
```

*Checked by: review*

### Order a file from lowest level to highest

Within the logic section, definitions go in this order when a file has them:

1. Constants and configuration
2. Data structures, such as dataclasses and enums
3. Core functions and classes
4. Public API functions, such as the orchestrators that wrap the core logic with I/O

A reader then meets each name before anything that uses it, and the file reads from building blocks up to the entry
points. Functions are split by responsibility, never into single-use helpers (see [Chapter 5](chap05_functions.md)).

*Checked by: review*


## Test or main entry point

### End every file with a test or a main

Every file except the simplest ends with either a test or a main entry point, under its own section comment, followed
by the `__main__` guard. A file in `src/` ends with a test. A script ends with `main`. Only a file of a few lines with
nothing worth testing may skip both.

In `scripts/`, only a file that is run directly ends with `main`. A module that other scripts import and that is never
run on its own, such as a registry of configuration or a set of functions shared by several scripts, ends with
neither.

The test is the file's documentation. It shows how the module is used, so a reader learns the module's purpose and API
by reading it, and a passing test means that documentation is current. Write it as an example first and a check
second.

Tests of system-wide behavior that span many modules may live in a dedicated test folder, but every file still ends
with its own test.

*Checked by: review*

### Use the test template

A library file ends with this template. `test_file` runs under pytest, and also runs directly with `python file.py`,
where the closing `print` confirms success.

```python
# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # ... test logic here ...

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
```

*Checked by: review*

### Use the main template

A script ends with this template. `main` holds the script's work, and the guard runs it when the script is executed.

```python
# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # ... main logic here ...

    # Done
    print(f"Finished executing {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
```

*Checked by: review*

### Keep tests out of scripts

A script never has a test. Running the script is its test, and any logic worth testing on its own belongs in the
`src/` function the script calls, where it is tested.

*Checked by: review*


## Summary

Every file follows the same four-part outline: a header docstring, imports in three labeled sections, the logic
ordered from lowest level to highest, and a test or main entry point at the bottom. The annotation section is the same
in every file. Names are imported directly, aliased only to resolve a conflict, and nothing in `src/` runs at import
time. A `src/` file ends with a test that doubles as its documentation; a script that is run directly ends with
`main`, and never has a test.
