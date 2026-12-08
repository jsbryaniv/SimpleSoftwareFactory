
# Soup Coder — Library Code

Back to the [overview](chap01_overview.md).

Code in `src/` is a library, and the code in `scripts/` is the application that uses it. A library may speak its
project's domain freely: a weather app's library is full of stations and readings. What it never does is assume the
particular data it is applied to, the machine it runs on or the process around it. It takes those as arguments, and
changes nothing outside what it returns. Everything specific to one dataset, one problem, one machine or one run
belongs to the application: scripts, tests and the test setup in `conftest.py`.

This chapter covers what stays out of `src/`. Most of it is fine, and often necessary, in a script.


## Generality

### Know the domain, not the dataset

Library code may name what the project is about, but it never hardcodes assumptions about one particular dataset it
is applied to: where the data lives, what its files are called, or which columns hold which values. Those belong to
the script that loads that dataset, and are passed in as arguments. A weather app's library can have a
`fit_humidity` function used across the code; it cannot have a loader that only works for one survey's files. The
test is simple: if adding a second dataset of the same kind would mean editing `src/`, an assumption has leaked in.

*Avoid:*

```python
# Load the readings from the 2024 harbor survey
def load_harbor_readings() -> List[Reading]:
    """..."""

    # Read the survey's file
    path  = join_path("data", "harbor_2024", "readings.csv")
    table = pd.read_csv(path)

    # Map the survey's column names onto readings
    readings = [Reading(temp=row["TEMP_C"], humidity=row["RH"]) for row in table.to_dict("records")]

    # Return output
    return readings
```

*Prefer:*

```python
# Load readings from a file, given which columns hold which values
def load_readings(path: str, *, column_temp: str, column_humidity: str) -> List[Reading]:
    ...
```

```python
# Load the 2024 harbor survey
readings = load_readings(
    path=PATH_HARBOR_2024,
    column_temp="TEMP_C",
    column_humidity="RH",
)
```

*Checked by: review*

### Keep each problem's schema and settings in `scripts/`

When library code is driven by a configuration object, such as a schema of fields to predict or the settings of a
run, the class that defines the configuration lives in `src/`, and each instance of it written for one problem lives
in `scripts/`. A schema for one problem in `src/` ties the general code to that problem, and the next problem's
schema then lands beside it, until `src/` holds a registry of every problem the code was ever used on.

*Avoid:*

```python
# src/myproject/schemas.py: the harbor survey's schema
SCHEMA_HARBOR = Schema(
    fields=[
        Field(name="temp", type=FieldType.FLOAT),
        Field(name="humidity", type=FieldType.FLOAT),
    ],
)
```

*Prefer:*

```python
# src/myproject/schema.py: what a schema is
@dataclass(kw_only=True)
class Schema:
    """The fields a model predicts."""

    fields: List[Field]
```

```python
# scripts/config.py: the harbor survey's schema
SCHEMA_HARBOR = Schema(
    fields=[
        Field(name="temp", type=FieldType.FLOAT),
        Field(name="humidity", type=FieldType.FLOAT),
    ],
)
```

*Checked by: review*

### Never import from `scripts/` in `src/`

Library code never imports from `scripts/`. Scripts import from `src/`, never the reverse, so the library works
without the application and can be installed on its own. A value `src/` needs from a script's registry is passed in as
an argument.

*Avoid:*

```python
# Local imports
from scripts.config import SCHEMA_HARBOR
```

*Checked by: review*

### Take machine and account names as arguments

Library code never hardcodes a name tied to one machine or one account, such as a storage bucket, a server address or
a folder on one person's computer. It takes them as arguments, or reads them from a named environment variable, so the
library works on any machine and in any account. The colocated tests are the exception: they may point at the
fixtures committed with the code.

*Avoid:*

```python
# Bucket holding the station archive
BUCKET_ARCHIVE = "acme-weather-prod"
```

*Prefer:*

```python
# Upload a station's readings to the archive
def upload_readings(readings: List[Reading], *, bucket: str) -> None:
    ...
```

*Checked by: review*


## The process around the library

### Never load a `.env` file in `src/`

Library code never calls `load_dotenv()`. Loading a `.env` file sets every variable in it without the code knowing
what they are, so a library that does it changes the environment of every program that imports it. Scripts load the
`.env` file, and so does `conftest.py`, which sets up the test run and is never imported by library code.

Reading an environment variable by name is fine in `src/`; many libraries are configured that way. Setting one is fine
when it is intentional: a named variable, set to a stated value, inside a function whose name and docstring say so.

*Avoid:*

```python
# Load settings from the environment
load_dotenv()
```

*Prefer:*

```python
# Read the weather API key
api_key = os.environ[ENV_WEATHER_API_KEY]
```

```python
# Make the model hub use only its local cache
def set_offline_mode() -> None:
    """Tell the model hub client to work without a network."""

    # Set the hub's offline flag
    os.environ[ENV_HUB_OFFLINE] = "1"
```

*Checked by: review*

### Never change process-wide settings

Library code never changes a setting that the whole process shares: the working directory, `sys.path`, the logging
configuration, warning filters, global random seeds, library-wide defaults such as a default numeric type, or the
behavior of a third-party library through monkeypatching. One call, or one import, would silently change the behavior
of every other part of the program. A script sets these for its own run, and library code takes what it needs, such as
a random generator, as an argument.

*Avoid:*

```python
# Shuffle the rows reproducibly
np.random.seed(0)
order = np.random.permutation(len(x))
```

*Prefer:*

```python
# Shuffle rows with the caller's random generator
order = rng.permutation(len(x))
```

*Checked by: review*

### Raise instead of exiting

Library code never calls `sys.exit()`. Exiting ends whatever program imported the library, including a test run or a
notebook, without giving the caller a chance to handle the problem. Raise an exception instead, and let the script
decide whether to exit.

*Avoid:*

```python
# Stop when there is nothing to forecast
if not readings:
    print("no readings")
    sys.exit(1)
```

*Prefer:*

```python
# Stop when there is nothing to forecast
if not readings:
    raise ValueError(f"no readings for station {station.name}")
```

*Checked by: review*

### Take arguments, not command lines

Library code never parses command-line arguments, reads `sys.argv` or asks for input with `input()`. A library is
called, not launched. Its functions take arguments, and a script parses the command line and passes the values in.

*Checked by: review*

### Print only when asked

Library code prints only behind a `verbose` argument, which is keyword-only and defaults to `False`. Printing is a side
effect the caller cannot otherwise turn off, and a library that prints fills every program's output with its progress.
The test at the bottom of a file is the exception: its closing `print` confirms a direct run.

*Avoid:*

```python
# Resample every station's readings
def resample_all(stations: List[Station]) -> List[Station]:
    """..."""

    # Resample each station
    for station in stations:
        print(f"Resampling {station.name}")
        ...
```

*Prefer:*

```python
# Resample every station's readings
def resample_all(stations: List[Station], *, verbose: bool = False) -> List[Station]:
    """..."""

    # Resample each station, reporting progress when asked
    for station in stations:
        if verbose:
            print(f"Resampling {station.name}")
        ...
```

*Checked by: review*


## State

### Never use mutable globals

A module-level variable is a constant: it is set once and never changed. Never store state that changes in a global,
in `src/` or in a script. A global counter, cache or registry is shared by everything in the process, so two runs in
one process, or two uses at once, silently mix their state. Put the state in an object, and pass the object to the
code that uses it.

This rules out the `global` keyword, appending to a module-level list or dict after import, registries that
decorators fill at import time, and "load once" caches kept in a module variable. A constant that holds a collection
uses an immutable type, such as a tuple or a frozenset, and is never changed. Two standard patterns stay allowed:
`logger = logging.getLogger(__name__)`, and `functools.lru_cache` on a pure function.

*Avoid:*

```python
# Running total of API spend
COST_TOTAL = 0.0

# Add the cost of one call to the running total
def track_cost(cost: float) -> None:
    global COST_TOTAL
    COST_TOTAL += cost
```

*Prefer:*

```python
# Track what one run spends on API calls
@dataclass(kw_only=True)
class CostTracker:
    """Running total of one run's API spend."""

    total: float = 0.0

    # Add the cost of one call
    def add(self, cost: float) -> None:
        """Add one call's cost to the total."""
        self.total += cost
```

```python
# Fetch the forecast, charging the call to this run
forecast = fetch_forecast(station=station, tracker=tracker)
```

*Checked by: ruff (`PLW0603`) and review*


## Summary

`src/` is a general library and `scripts/` is the application. Library code may speak its domain, but it assumes
nothing about the particular datasets it is applied to: their paths, file names and columns, and each problem's schema
and settings, live in scripts and are passed in. It takes machine and account names as arguments, and never imports
from `scripts/`. It reads environment
variables by name but never loads a `.env` file, and sets one only on purpose. It never changes process-wide
settings, exits, parses the command line, or prints unless asked through `verbose`. No module, in `src/` or a script,
keeps changing state in a global; state lives in objects that are passed to the code that uses them.
