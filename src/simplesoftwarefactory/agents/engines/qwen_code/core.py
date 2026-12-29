# Documentation
"""
Qwen Code Agent

Runs Qwen Code unattended on one task and reports the result in the agent-neutral
AgentRunResult, like agents/claude_code.py does for Claude. Qwen Code is only the tool: the
member's account (accounts.py) says where its model comes from:
- "local": a model server the owner runs (such as this machine's [model_server],
  local_model.py), free per run;
- "subscription": the owner's Qwen Plus plan, through their own Qwen Code sign-in on this
  machine (~/.qwen, accounts.QWEN_PLUS_CREDENTIALS). It is copied into the member's Qwen Code home
  before each run, and back after if Qwen Code renewed it, so there is only ever one sign-in;
- "api": any OpenAI-style API (such as Alibaba's), with its key from the .env.
Local and API accounts are both an OpenAI-style server with a known context window, so Qwen
Code gets the same provider settings for either; only the address and key differ.

A worker's run is one Docker container (qwen_code.Dockerfile) started on the project folder:
`qwen --yolo -o stream-json` (one JSON event per line, so a stray line cannot hide the result),
with the task message on stdin and `--resume <session id>` when the project has a live session.
Qwen Code's home (sessions, settings) lives in the platform's state directory, one per project,
so sessions survive between runs; the last run's raw output is kept there for diagnosis. Qwen
Code's own memory and skill features are off: the card's progress note is the worker's memory.
Its settings cap each reply (MAX_REPLY_TOKENS) and, when the launcher passes compact_at, make
Qwen Code compact the session at that fraction of the context window
(context.autoCompactThreshold, Qwen Code 0.28.4), so a long session doesn't overflow.

Unattended safety comes from the container, not from Qwen Code's permission prompts (it
approves every tool, "yolo"):
- It sees only the project folder (mounted at /work) and its own home. The project's .env is
  covered by an empty file, and no credentials are passed in: it cannot push, post, or log in
  anywhere. The dispatcher commits and pushes from outside, as for every agent.
- It has the internet, for research and package installs, plus the local model server
  (simplesf-local-model) and the platform's search server (simplesf-search, used through the `search`
  command) on the simplesf-local Docker network. Both run as services (commands/install_services.py).
- It runs as the owner's user, so files it writes stay theirs.

A manager's run (unrestricted, with the bot's GitHub token) runs Qwen Code on the machine itself,
as Claude Code managers do, since a manager drives the platform's board and check commands and
GitHub: QWEN_HOME points Qwen Code at the manager's own home, and the model is reached through
the host's address (Account.get_host_url). Qwen Code must be installed on the host for this.

Failure detection: a timeout, a non-zero exit, unreadable output, or a result Qwen Code marks as
an error all come back as an error. A model server that cannot be reached, or an account out of
quota, is flagged as `limited`: nothing was worked, so the card waits instead of failing. A
session that cannot be resumed is flagged so the launcher can retire it. A session that outgrew
the model's context is flagged as `context_full`: it is retired, and the card retried once in a
fresh session.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from simplesoftwarefactory.datatypes.runs import AgentRun
    from typing import Any, Dict, List, Mapping

# Regular imports
import os
import re
import json
import uuid
import shutil
import hashlib
import tempfile
import subprocess
from pathlib import Path
from dataclasses import replace

# Local imports
from simplesoftwarefactory.folders import STATE_DIR
from simplesoftwarefactory.agents.base import AgentRunResult
from simplesoftwarefactory.agents.results import convert_result
from simplesoftwarefactory.accounts import AGENT_QWEN_CODE, BILLING_SUBSCRIPTION
from simplesoftwarefactory.accounts import get_fallback_account
from simplesoftwarefactory.accounts import QWEN_PLUS_CREDENTIALS, Account, get_builtin_accounts
from simplesoftwarefactory.accounts import hold_account_slot, read_secret


# ------------------------------------
# --- Constants
# ------------------------------------

# The Docker network local workers join, and the search container on it (the local model
# server's container joins it too: local_model.py)
NETWORK          = "simplesf-local"
SEARCH_CONTAINER = "simplesf-search"

# The variable a run's model key is passed in (a local server ignores it, but Qwen Code wants one)
KEY_VARIABLE = "SIMPLESF_MODEL_KEY"

# Qwen Code's Qwen Plus sign-in file, in its home's .qwen folder (Qwen Code 0.28.4)
CREDENTIALS_NAME = QWEN_PLUS_CREDENTIALS.name

# Qwen Code's name for signing in with a Qwen subscription (Qwen Code 0.28.4)
SUBSCRIPTION_AUTH = "qwen-subscription"

# Qwen Code on the machine itself, for managers (installed with npm)
HOST_COMMAND = "qwen"

# The longest single reply Qwen may write, so a repetition loop can't fill the context.
# Qwen Code 0.28.4 reads it from generationConfig.samplingParams.max_tokens and
# otherwise allows 32,000 for a model it doesn't know; each other sampling value still falls back
# on its own. 8,192 tokens is about 30 KB of code, room for any one file write.
MAX_REPLY_TOKENS = 8192

# The search server, as workers' containers reach it
SEARCH_URL = f"http://{SEARCH_CONTAINER}:8080"

# The worker image: its definition and the files it is built from
IMAGE_NAME    = "simplesf-qwen-worker"
DOCKERFILE    = Path(__file__).with_name("qwen_code.Dockerfile")
SEARCH_SCRIPT = Path(__file__).with_name("qwen_code_search.py")

# Where each project's Qwen Code home lives
HOME_ROOT = STATE_DIR / "qwen"

# Seconds allowed for building the image (the first run only) and for stopping a container
BUILD_TIMEOUT_SECONDS = 900
STOP_GRACE_SECONDS    = 120

# Environment passed into the container: commits the agent makes are the bot's
ENV_PASSED = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")

# Exit code Qwen Code uses when its own wall-clock limit (--max-wall-time) runs out
WALL_TIME_EXIT_CODE = 55

# Text Qwen Code prints when a session ID cannot be resumed
SESSION_MISSING_MARKER = "No saved session found"

# How an unreachable model server or an account out of quota shows up (lowercase): nothing was
# worked, so wait and retry. The quota wording is general until Qwen Plus's own is seen.
UNREACHABLE_PATTERN = re.compile(
    r"econnrefused|enotfound|eai_again|fetch failed|connection error|getaddrinfo"
    r"|socket hang up|status code 50[234]|\b50[234]\b.{0,40}(gateway|unavailable)"
    r"|quota|rate limit|too many requests|\b429\b|usage limit|used up your .{0,30}credits",
)

# How a full context shows up: Qwen Code refusing to send a prompt over its hard limit even after
# compressing, or the server rejecting one longer than its window (vLLM's
# "maximum context length", llama.cpp's "exceeds the available context size"). Qwen Code
# 0.28.4's hard limit is contextWindowSize - 23,000: a 20,000-token reserve for writing the
# compression summary plus a 3,000-token buffer (computeThresholds), fixed in its code and not
# changed by any setting. It compresses earlier, at contextWindowSize - 33,000.
CONTEXT_FULL_PATTERN = re.compile(
    r"context is too large to send|maximum context length is"
    r"|exceeds the available context size|exceed_context_size", re.IGNORECASE,
)

# Characters of stderr or output kept in error messages
ERROR_SNIPPET_LENGTH = 500

# Added to Qwen Code's system prompt on the machine itself (managers)
HOST_APPEND = """\
You are running unattended on the platform's machine: no one can answer prompts in the terminal,
so never wait for input. You have the shell, git and the GitHub CLI (gh) as the platform's bot.
"""

# Added to Qwen Code's system prompt: what this container offers
SYSTEM_APPEND = """\
You are running unattended inside a container that holds one project folder (/work).
- Web: search with the `search "query"` shell command, and read pages with the web_fetch tool.
- Packages: you have the internet, so install what the project needs (uv, pip, npm) as usual.
- You have no credentials. Do not try to push, open pull requests, or log in anywhere; the
  platform commits and pushes your work after the run.
"""


# ------------------------------------
# --- Setup
# ------------------------------------

# Return the image tag for the current Dockerfile and search script
def get_image_tag() -> str:
    """Return the worker image's tag, which changes whenever its files change."""
    digest = hashlib.sha256(DOCKERFILE.read_bytes() + SEARCH_SCRIPT.read_bytes()).hexdigest()
    return f"{IMAGE_NAME}:{digest[:12]}"


# Build the worker image if this version is missing
def build_image() -> str | None:
    """Build the worker image once per version. Return error text, or None."""

    # Already built
    tag = get_image_tag()
    present = subprocess.run(["docker", "image", "inspect", tag], capture_output=True, text=True)
    if present.returncode == 0:
        return None

    # Build from a folder holding just the two files
    with tempfile.TemporaryDirectory() as context:
        shutil.copy(DOCKERFILE, Path(context) / DOCKERFILE.name)
        shutil.copy(SEARCH_SCRIPT, Path(context) / SEARCH_SCRIPT.name)
        built = subprocess.run(
            ["docker", "build", "-q", "-t", tag, "-f", str(Path(context) / DOCKERFILE.name),
             "--build-arg", f"UID={os.getuid()}", "--build-arg", f"GID={os.getgid()}", context],
            capture_output=True, text=True, timeout=BUILD_TIMEOUT_SECONDS,
        )
    if built.returncode != 0:
        return f"Could not build the worker image: {built.stderr.strip()[-ERROR_SNIPPET_LENGTH:]}"
    return None


# The account a run uses when none is given (callers always give one; tests may not)
def get_default_account() -> Account:
    """Return the account a run uses when none is given: a local server at the default
    address (accounts.get_fallback_account)."""
    return get_fallback_account(tool=AGENT_QWEN_CODE)


# Name the model a run uses
def get_model_id(account: Account, model: str | None) -> str | None:
    """Return the model a run asks for: the member's, else its account's (a local server's
    served name or default), else None."""
    return model or account.model


# Build Qwen Code's settings
def build_settings(
    compact_at: float | None = None,
    *,
    account: Account | None = None,
    model: str | None = None,
    on_host: bool = False,
) -> Dict[str, Any]:
    """
    Return Qwen Code's settings for an account: no telemetry or memory, and, if compact_at is
    given, auto-compaction at that fraction of the context window. Qwen Code 0.28.4 reads it from
    context.autoCompactThreshold (above 0, at most 1; its own default is 0.85, and it may compact
    earlier on a small window to leave room for the summary). The older
    model.chatCompression.contextPercentageThreshold is silently ignored.

    For a local or API account, Qwen Code talks to an OpenAI-style server with its real context
    window and a reply cap, at the address a container reaches (or the host's, when on_host).
    For Qwen Plus, it signs in with the owner's sign-in file and asks for the member's model,
    else the account's (accounts.QWEN_PLUS_MODEL).
    """
    account = account if account is not None else get_default_account()
    model_id = get_model_id(account=account, model=model)
    settings: Dict[str, Any] = {
        "privacy": {"usageStatisticsEnabled": False},
        "telemetry": {"enabled": False},
        "memory": {"enableManagedAutoMemory": False, "enableManagedAutoDream": False,
                   "enableAutoSkill": False},
    }
    if account.billing == BILLING_SUBSCRIPTION:
        settings["security"] = {"auth": {"selectedType": SUBSCRIPTION_AUTH}}
        if model_id is not None:
            settings["model"] = {"name": model_id}
    else:
        settings["security"] = {"auth": {"selectedType": "openai"}}
        settings["model"] = {"name": model_id}
        settings["modelProviders"] = {"openai": [{
            "id": model_id,
            "name": account.describe(),
            "baseUrl": account.get_host_url() if on_host else account.url,
            "envKey": KEY_VARIABLE,
            "generationConfig": {"contextWindowSize": account.context,
                                 "samplingParams": {"max_tokens": MAX_REPLY_TOKENS}},
        }]}
    if compact_at is not None:
        settings["context"] = {"autoCompactThreshold": compact_at}
    return settings


# Name a folder for Qwen Code's home and container: its parent and its own name, since a
# worker's copy of a repo is workers/<project>/<worker>
def get_folder_slug(folder: Path) -> str:
    """Return a lowercase name for a folder, unique across projects and workers."""
    return re.sub(r"[^a-z0-9]+", "-", f"{folder.parent.name}-{folder.name}".lower()).strip("-")


# Prepare a member's Qwen Code home
def get_home_path(folder: Path, root: Path = HOME_ROOT) -> Path:
    """Return the Qwen Code home a worker folder uses. prepare_home makes it."""
    return root / get_folder_slug(folder=folder)


def prepare_home(
    folder: Path,
    compact_at: float | None = None,
    root: Path = HOME_ROOT,
    *,
    account: Account | None = None,
    model: str | None = None,
    on_host: bool = False,
) -> Path:
    """Create the Qwen Code home for a member's folder, with current settings. Return its path."""
    home = get_home_path(folder=folder, root=root)
    (home / ".qwen").mkdir(parents=True, exist_ok=True)
    settings = build_settings(compact_at=compact_at, account=account, model=model,
                              on_host=on_host)
    (home / ".qwen" / "settings.json").write_text(json.dumps(settings, indent=2) + "\n")
    return home


# Copy the Qwen Plus sign-in into a home, or a refreshed one back
def sync_credentials(home: Path, *, back: bool, shared: Path = QWEN_PLUS_CREDENTIALS) -> bool:
    """
    Before a run (back=False), copy the shared Qwen Plus sign-in into the home if the home has
    none or an older one; after it (back=True), copy the home's back if Qwen Code refreshed it.
    Return True if a file was copied.
    """
    own = home / ".qwen" / CREDENTIALS_NAME
    source, target = (own, shared) if back else (shared, own)
    if not source.exists():
        return False
    if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return True


# Return the container name for a project folder
def get_container_name(folder: Path) -> str:
    """Return the run's container name, one per worker folder."""
    return f"simplesf-worker-{get_folder_slug(folder=folder)}"


# The container a worker's Qwen Code runs in, and the owner's session in it: the folder at /work, the home, the network
def build_container_arguments(
    folder: Path,
    home: Path,
    *,
    environment: Dict[str, str],
    key: str,
    flags: List[str],
    name_suffix: str = "",
) -> List[str]:
    """
    Return the `docker run` arguments up to the image: the flags given (-i for a run, -it for an owner's terminal),
    the container's name, the folder at /work, the home at /home/worker, the network, the model key, the search
    address, the .env covered, and the platform's variables that are passed on from the environment.
    """
    command = [
        "docker", "run", *flags, "--rm", "--name", get_container_name(folder=folder) + name_suffix,
        "--network", NETWORK,
        "-v", f"{folder}:/work", "-v", f"{home}:/home/worker",
        "-e", f"{KEY_VARIABLE}={key}", "-e", f"SIMPLESF_SEARCH_URL={SEARCH_URL}",
    ]
    if (folder / ".env").exists():
        command += ["-v", "/dev/null:/work/.env:ro"]
    for name in ENV_PASSED:
        if name in environment:
            command += ["-e", f"{name}={environment[name]}"]
    return command


# Build the docker command for an owner's interactive session in a worker's container
def build_interactive_command(folder: Path, home: Path, session_ref: str | None, *, key: str = "local") -> List[str]:
    """
    Build the `docker run -it` command that opens a worker's Qwen Code session by hand, in the same container its runs
    use (the folder at /work, the same home, network and model key), resuming the session when given one. It takes no
    variables from the platform's environment, since its line is printed for the owner to run and must hold no token.
    Qwen Code runs with its own approvals here, not --yolo: the owner is at the keyboard.
    """
    command = build_container_arguments(folder, home, environment={}, key=key, flags=["-it"], name_suffix="-owner")
    command += [get_image_tag(), "qwen"]
    if session_ref is not None:
        command += ["--resume", session_ref]
    return command


# Build the docker command for one run
def build_command(
    folder: Path,
    home: Path,
    session_ref: str | None,
    timeout_seconds: float,
    *,
    environment: Dict[str, str],
    new_session_ref: str | None = None,
    key: str = "local",
) -> List[str]:
    """
    Build the `docker run` command for one unattended run. The task comes on stdin.

    --- Arguments ---
    folder
        Absolute path of the project folder, mounted at /work.
    home
        The project's Qwen Code home, mounted at /home/worker.
    session_ref
        Session ID to resume, or None for a new session.
    timeout_seconds
        Qwen Code's own wall-clock limit for the run.
    new_session_ref
        The ID to give a new session (when session_ref is None), so it is known up front.
    environment
        The current environment; the bot's git identity is passed on from it.
    key
        The model server's key (a local server ignores it).
    --- Returns ---
        Command arguments.
    """

    # Container: the folder, the home, the network, and the .env covered
    command = build_container_arguments(folder, home, environment=environment, key=key, flags=["-i"])

    # Qwen Code, headless
    command += [
        get_image_tag(), "qwen", "--yolo", "-o", "stream-json",
        "--max-wall-time", f"{int(timeout_seconds)}s",
        "--append-system-prompt", SYSTEM_APPEND,
    ]
    if session_ref is not None:
        command += ["--resume", session_ref]
    elif new_session_ref is not None:
        command += ["--session-id", new_session_ref]

    # Return output
    return command


# Build the command and environment for a run on the machine itself (managers)
def build_host_command(
    home: Path,
    session_ref: str | None,
    timeout_seconds: float,
    *,
    environment: Dict[str, str],
    new_session_ref: str | None = None,
    key: str = "local",
    github_token: str | None = None,
) -> tuple[List[str], Dict[str, str]]:
    """
    Return the command and environment for an unrestricted run of Qwen Code on the host, in the
    folder it is started in: its own home (QWEN_HOME), the model key, and the bot's GitHub token.
    """
    command = [HOST_COMMAND, "--yolo", "-o", "stream-json",
               "--max-wall-time", f"{int(timeout_seconds)}s",
               "--append-system-prompt", HOST_APPEND]
    if session_ref is not None:
        command += ["--resume", session_ref]
    elif new_session_ref is not None:
        command += ["--session-id", new_session_ref]
    environment_run = {name: value for name, value in environment.items()
                       if name not in ("GH_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY")}
    environment_run.update({"QWEN_HOME": str(home / ".qwen"), KEY_VARIABLE: key})
    if github_token is not None:
        environment_run["GH_TOKEN"] = github_token
        environment_run["GITHUB_TOKEN"] = github_token
    return command, environment_run


# ------------------------------------
# --- Result parsing (pure)
# ------------------------------------

# Turn Qwen Code's exit code and output into an AgentRunResult
def parse_cli_result(
    returncode: int,
    stdout: str,
    stderr: str,
    *,
    session_requested: str | None,
    session_used: str | None = None,
) -> AgentRunResult:
    """
    Interpret one finished Qwen Code container.

    --- Arguments ---
    returncode
        Process exit code (WALL_TIME_EXIT_CODE means Qwen Code's own time limit ran out).
    stdout
        Standard output: one JSON event per line, ending in a result when the run got that far.
    stderr
        Standard error.
    session_requested
        The session ID the run tried to resume, if any.
    session_used
        The session the run used (resumed or newly named), reported when the output has none.
    --- Returns ---
        The agent-neutral result. error is None only for a clean, non-error result.
    """

    # Detect a lost session and a run stopped by its time limit
    session_lost = session_requested is not None and SESSION_MISSING_MARKER in (stdout + stderr)
    timed_out = returncode == WALL_TIME_EXIT_CODE

    # Find the result event (lines that are not JSON are skipped)
    results = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            results.append(event)
    if len(results) == 0:
        error = (
            f"Qwen Code exited with code {returncode} without a result. "
            f"stderr: {stderr.strip()[-ERROR_SNIPPET_LENGTH:]}"
        )
        limited = not timed_out \
            and UNREACHABLE_PATTERN.search((stdout + stderr).lower()) is not None
        context_full = not timed_out and not limited \
            and CONTEXT_FULL_PATTERN.search(stdout + stderr) is not None
        if context_full:
            error = f"Context full: the session no longer fits the model's context. {error}"
        return AgentRunResult(
            session_ref=session_used, error=error, session_lost=session_lost, input_tokens=None,
            output_tokens=None, cost_usd=None, timed_out=timed_out, limited=limited,
            context_full=context_full,
        )
    payload = results[-1]

    # Read usage (all input token kinds count as input); local runs cost nothing
    usage = payload.get("usage") or {}
    input_kinds = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    input_tokens = sum(int(usage[kind]) for kind in input_kinds if kind in usage) if usage else None
    output_tokens = int(usage["output_tokens"]) if "output_tokens" in usage else None

    # Decide whether the run errored
    error = None
    if returncode != 0 or payload.get("is_error") or payload.get("subtype") != "success":
        result_text = str(payload.get("result") or payload.get("error") or "")
        error = (
            f"Qwen Code reported an error (exit {returncode}, subtype "
            f"{payload.get('subtype')}): {result_text.strip()[-ERROR_SNIPPET_LENGTH:]}"
        )
    limited = error is not None and not timed_out and UNREACHABLE_PATTERN.search(
        (error + stderr).lower()) is not None

    # A full context is its own kind of failure: the session can't go on, a fresh one may
    context_full = error is not None and not timed_out and not limited \
        and CONTEXT_FULL_PATTERN.search(error + stderr) is not None
    if context_full:
        error = f"Context full: the session no longer fits the model's context. {error}"

    # Assemble result
    result = AgentRunResult(
        session_ref=payload.get("session_id") or session_used,
        error=error,
        session_lost=session_lost,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=0.0,
        limited=limited,
        timed_out=timed_out,
        context_full=context_full,
    )

    # Return output
    return result


# ------------------------------------
# --- Running
# ------------------------------------

# Run Qwen Code once on a task, naming its account and model in the result
def run_agent(
    folder: Path,
    prompt: str,
    session_ref: str | None,
    timeout: float,
    *,
    compact_at: float | None = None,
    model: str | None = None,
    account: Account | None = None,
    unrestricted: bool = False,
    github_token: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> AgentRunResult:
    """Run Qwen Code (see _run_agent) on the account (default: the local model), once it has a
    free run slot (accounts.hold_account_slot: Qwen Plus allows one run at a time), and name the
    run's model for the run log as "<account>:<model>"."""
    account = account if account is not None else get_default_account()
    with hold_account_slot(account):
        result = _run_agent(folder=folder, prompt=prompt, session_ref=session_ref,
                            timeout=timeout, compact_at=compact_at, account=account, model=model,
                            unrestricted=unrestricted, github_token=github_token,
                            environment=environment)
    model_id = get_model_id(account=account, model=model) or "default"
    return replace(result, model=f"{account.name}:{model_id}")


# Run Qwen Code once on a task
def _run_agent(
    folder: Path,
    prompt: str,
    session_ref: str | None,
    timeout: float,
    *,
    compact_at: float | None = None,
    account: Account,
    model: str | None = None,
    unrestricted: bool = False,
    github_token: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> AgentRunResult:
    """
    Run Qwen Code unattended on one task and report the result: a worker in its container
    (building the worker image on first use), a manager (unrestricted) on the host. Writes the
    member's Qwen Code home, and changes files in the folder (whatever the agent does).

    --- Arguments ---
    folder
        Absolute path of the project folder.
    prompt
        The task message.
    session_ref
        Session ID to resume, or None for a new session.
    timeout
        Hard time limit for the run, in seconds.
    compact_at
        Fraction of the context window at which Qwen Code compacts the session, or None for
        Qwen Code's own default.
    account
        Where the model comes from (accounts.py).
    model
        The model to ask for, or None for the account's own.
    unrestricted
        True for a manager: run on the host, with the bot's GitHub token.
    github_token
        The bot's GitHub token, for an unrestricted run.
    --- Returns ---
        The agent-neutral result.
    """

    # The account's key, and for Qwen Plus its sign-in
    def failed(error: str) -> AgentRunResult:
        return AgentRunResult(session_ref=None, error=error, session_lost=False,
                              input_tokens=None, output_tokens=None, cost_usd=None)
    key = read_secret(account=account) or "local"
    if account.key is not None and key == "local":
        return failed(f"The {account.name} account's key ({account.key}) isn't in the .env.")
    home = prepare_home(folder=folder, compact_at=compact_at, account=account, model=model,
                        on_host=unrestricted)
    if account.billing == BILLING_SUBSCRIPTION:
        sync_credentials(home=home, back=False)
        if not (home / ".qwen" / CREDENTIALS_NAME).exists():
            return failed(f"Qwen Plus isn't signed in on this machine: no sign-in file at "
                          f"{QWEN_PLUS_CREDENTIALS} (run qwen there, then /auth).")
    session_used = session_ref if session_ref is not None else str(uuid.uuid4())

    # A manager runs on the host; a worker in a fresh container (a leftover one removed first)
    name = get_container_name(folder=folder)
    if unrestricted:
        command, environment_run = build_host_command(
            home=home, session_ref=session_ref, timeout_seconds=timeout,
            environment={**os.environ, **(environment or {})}, new_session_ref=session_used, key=key,
            github_token=github_token)
    else:
        error = build_image()
        if error is not None:
            return failed(error)
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        command = build_command(folder=folder, home=home, session_ref=session_ref,
                                timeout_seconds=timeout,
                                environment={**os.environ, **(environment or {})},
                                new_session_ref=session_used, key=key)
        environment_run = None
    try:
        completed = subprocess.run(command, input=prompt, capture_output=True, text=True,
                                   timeout=timeout + STOP_GRACE_SECONDS, env=environment_run,
                                   cwd=folder if unrestricted else None)
    except FileNotFoundError:
        return failed(f"Qwen Code ({HOST_COMMAND}) isn't installed on this machine.")
    except subprocess.TimeoutExpired:
        if not unrestricted:
            subprocess.run(["docker", "kill", name], capture_output=True)
        return AgentRunResult(session_ref=session_used,
                              error=f"Run stopped after the {timeout:.0f} second time limit",
                              session_lost=False, input_tokens=None, output_tokens=None,
                              cost_usd=None, timed_out=True)
    finally:
        if account.billing == BILLING_SUBSCRIPTION:
            sync_credentials(home=home, back=True)

    # Keep the raw output for diagnosis, then return the result
    (home / "last-run.jsonl").write_text(completed.stdout)
    (home / "last-run.err").write_text(completed.stderr)
    result = parse_cli_result(returncode=completed.returncode, stdout=completed.stdout,
                              stderr=completed.stderr, session_requested=session_ref,
                              session_used=session_used)
    return result


# Run Qwen Code once, as the agents router calls it
def run_agent_qwen_code(
        folder: Path,
        prompt: str,
        *,
        session_ref: str | None,
        timeout_seconds: float,
        model: str | None,
        account: Account | None,
        compact_at: float | None,
        is_sandboxed: bool,
        forge_token: str | None,
        timezone: str,
        environment: Mapping[str, str] | None,
    ) -> AgentRun:
    """
    Run Qwen Code once on a task.

    --- Arguments ---
    folder
        The folder the agent works in.
    prompt
        The task.
    session_ref
        The session to resume, or None to start one.
    timeout_seconds
        The run's time limit.
    model
        The model to use, or None for the account's default.
    account
        The account that pays, or None for the tool's default.
    compact_at
        The fraction of the context window at which the session is compacted.
    is_sandboxed
        True to run contained, as workers do. False runs with the machine's access.
    forge_token
        A forge token for an uncontained run, so it can act on the forge.
    timezone
        The time zone a usage limit's reset time is read in.
    environment
        Variables to add to the agent's environment, or None.
    --- Returns ---
        What happened, in the shared run type.
    """

    # Run the tool and fit its result to the shared type
    result = run_agent(
        folder,
        prompt,
        session_ref,
        timeout_seconds,
        unrestricted=not is_sandboxed,
        github_token=forge_token,
        compact_at=compact_at,
        model=model,
        account=account,
        environment=environment,
    )
    run = convert_result(result=result, timezone=timezone)

    # Return output
    return run


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Offline: checks the command and parsing, not Docker."""

    # The command mounts the folder, covers .env, passes the bot's identity, and resumes
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        (folder / ".env").write_text("SECRET=1\n")
        command = build_command(folder=folder, home=Path("/tmp/home"), session_ref="s-1",
                                timeout_seconds=1200,
                                environment={"GIT_AUTHOR_NAME": "bot", "GH_TOKEN": "x"})
        assert f"{folder}:/work" in command and "/dev/null:/work/.env:ro" in command
        assert "GIT_AUTHOR_NAME=bot" in command and not any("GH_TOKEN" in a for a in command)
        assert command[-2:] == ["--resume", "s-1"] and "1200s" in command
        assert command[command.index("--network") + 1] == NETWORK

    # Workers of different projects never share a home or a container
    folder_a = Path("/state/workers/bird-notes/worker")
    folder_b = Path("/state/workers/garden-planner/worker")
    assert get_folder_slug(folder=folder_a) == "bird-notes-worker"
    assert get_container_name(folder=folder_a) != get_container_name(folder=folder_b)

    # The settings point at the local model with its real context, from the container or host
    local = get_default_account()
    assert build_settings()["memory"]["enableManagedAutoMemory"] is False
    provider = build_settings()["modelProviders"]["openai"][0]
    assert provider["baseUrl"] == local.url and provider["id"] == local.model
    assert provider["generationConfig"]["contextWindowSize"] == local.context
    assert provider["generationConfig"]["samplingParams"] == {"max_tokens": MAX_REPLY_TOKENS}
    assert provider["envKey"] == KEY_VARIABLE
    assert "context" not in build_settings()
    host_provider = build_settings(on_host=True)["modelProviders"]["openai"][0]
    assert host_provider["baseUrl"] == local.get_host_url()

    # Qwen Plus signs in with the owner's file, on qwen4-max unless the member names another
    plus = get_builtin_accounts()["qwen-plus"]
    settings_plus = build_settings(account=plus)
    assert settings_plus["security"]["auth"]["selectedType"] == SUBSCRIPTION_AUTH
    assert "modelProviders" not in settings_plus
    assert settings_plus["model"]["name"] == "qwen4-max"
    assert build_settings(account=plus, model="qwen3.8-flash")["model"]["name"] == (
        "qwen3.8-flash")

    # The sign-in is copied in when newer, and back only when Qwen Code refreshed it
    import time
    with tempfile.TemporaryDirectory() as root_text:
        shared = Path(root_text) / "shared" / CREDENTIALS_NAME
        home_plus = Path(root_text) / "home"
        assert not sync_credentials(home=home_plus, back=False, shared=shared)
        shared.parent.mkdir()
        shared.write_text("v1")
        assert sync_credentials(home=home_plus, back=False, shared=shared)
        assert not sync_credentials(home=home_plus, back=False, shared=shared)
        assert not sync_credentials(home=home_plus, back=True, shared=shared)
        time.sleep(0.01)
        (home_plus / ".qwen" / CREDENTIALS_NAME).write_text("v2")
        assert sync_credentials(home=home_plus, back=True, shared=shared)
        assert shared.read_text() == "v2"

    # A manager runs on the host in its own home, with the bot's token and nothing else's
    command_host, environment_host = build_host_command(
        home=Path("/h"), session_ref=None, timeout_seconds=60, new_session_ref="s-m",
        environment={"PATH": "/bin", "GH_TOKEN": "mine", "ANTHROPIC_API_KEY": "sk"},
        github_token="bot")
    assert command_host[0] == HOST_COMMAND and command_host[-2:] == ["--session-id", "s-m"]
    assert environment_host["QWEN_HOME"] == "/h/.qwen" and environment_host["GH_TOKEN"] == "bot"
    assert "ANTHROPIC_API_KEY" not in environment_host

    # The generated settings file carries the compaction threshold and the reply cap
    with tempfile.TemporaryDirectory() as root_text:
        home = prepare_home(folder=Path("/state/workers/garden-planner/tinker"), compact_at=0.5,
                            root=Path(root_text))
        written = json.loads((home / ".qwen" / "settings.json").read_text())
        assert written["context"] == {"autoCompactThreshold": 0.5}
        written_provider = written["modelProviders"]["openai"][0]
        assert written_provider["generationConfig"]["samplingParams"]["max_tokens"] == (
            MAX_REPLY_TOKENS)

    # A clean result, found among other events and stray text
    stdout_ok = "\n".join([
        json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}),
        "not json",
        json.dumps({"type": "result", "subtype": "success", "is_error": False,
                    "session_id": "s-1", "result": "Done.",
                    "usage": {"input_tokens": 1000, "output_tokens": 50}}),
        json.dumps({"type": "system", "subtype": "memory_saved"}),
    ])
    result = parse_cli_result(returncode=0, stdout=stdout_ok, stderr="", session_requested=None)
    assert result.error is None and result.session_ref == "s-1" and result.cost_usd == 0.0
    assert result.input_tokens == 1000 and not result.limited

    # An account out of quota is a wait too
    stdout_quota = json.dumps({"type": "result", "subtype": "error_during_execution",
                               "is_error": True, "session_id": "s-4",
                               "result": "[API Error: 429 Free allocated quota exceeded.]"})
    assert parse_cli_result(returncode=1, stdout=stdout_quota, stderr="",
                            session_requested=None).limited

    # So is a plan out of credits
    stdout_credits = json.dumps({"type": "result", "subtype": "error_during_execution",
                                 "is_error": True, "session_id": "s-5",
                                 "result": "[API Error: You've used up your weekly credits. Your credits are "
                                           "expected to reset in 1 day and 20 hours.]"})
    assert parse_cli_result(returncode=1, stdout=stdout_credits, stderr="",
                            session_requested=None).limited

    # The model server down is a wait, not a failure
    stdout_down = json.dumps({"type": "result", "subtype": "error_during_execution",
                              "is_error": True, "session_id": "s-2",
                              "result": "Connection error: fetch failed (ECONNREFUSED)"})
    result_down = parse_cli_result(returncode=1, stdout=stdout_down, stderr="",
                                   session_requested=None)
    assert result_down.error is not None and result_down.limited

    # A session that cannot be resumed is flagged
    result_lost = parse_cli_result(
        returncode=1, stdout="",
        stderr="No saved session found with ID s-9. Run `qwen --resume` without an ID ...",
        session_requested="s-9",
    )
    assert result_lost.session_lost and result_lost.error is not None and not result_lost.limited

    # Qwen Code's own time limit is a timeout, with the session kept for resuming
    result_slow = parse_cli_result(returncode=WALL_TIME_EXIT_CODE, stdout="", stderr="",
                                   session_requested=None, session_used="s-new")
    assert result_slow.timed_out and result_slow.session_ref == "s-new"
    assert not result_slow.limited

    # A full context (a real run's error) is its own kind, not a plain failure or a wait
    stdout_full = json.dumps({"type": "result", "subtype": "error_during_execution",
                              "is_error": True, "session_id": "s-3", "result": {"message": (
                                  "[API Error: Context is too large to send safely after automatic"
                                  " compression. Estimated prompt tokens: 45730; hard limit: "
                                  "42536; compression status: COMPRESSED. Start a new session or "
                                  "reduce the resumed history before continuing.]")}})
    result_full = parse_cli_result(returncode=1, stdout=stdout_full, stderr="",
                                   session_requested="s-3")
    assert result_full.context_full and result_full.error is not None
    assert result_full.error.startswith("Context full") and "hard limit: 42536" in result_full.error
    assert not result_full.limited and not result_full.timed_out
    assert not result_down.context_full and not result_lost.context_full

    # So is vLLM refusing a prompt over --max-model-len, even with no result event
    result_vllm = parse_cli_result(
        returncode=1, stdout="",
        stderr="400 This model's maximum context length is 65536 tokens. However, you requested",
        session_requested=None,
    )
    assert result_vllm.context_full and not result_vllm.limited

    # A new session is named up front
    command_new = build_command(folder=Path("/tmp/p"), home=Path("/tmp/h"), session_ref=None,
                                timeout_seconds=60, environment={}, new_session_ref="s-new")
    assert command_new[-2:] == ["--session-id", "s-new"]

    # The owner's terminal line uses the same container as the runs (folder, home, network, key) but is interactive,
    # resumes the session by id, and carries no variables from the platform's environment
    line = build_interactive_command(folder=Path("/tmp/p"), home=Path("/tmp/h"), session_ref="s-1")
    assert line[:3] == ["docker", "run", "-it"] and "-i" not in line[:3]
    assert "/tmp/p:/work" in line and "/tmp/h:/home/worker" in line and "--network" in line
    assert line[-2:] == ["--resume", "s-1"] and "qwen" in line and "--yolo" not in line
    assert not any(part.startswith("GITHUB_TOKEN") or part.startswith("GH_TOKEN") for part in line)
    assert build_interactive_command(folder=Path("/tmp/p"), home=Path("/tmp/h"), session_ref=None)[-1] == "qwen"
    homes = Path("/tmp/homes")
    assert get_home_path(Path("/tmp/p"), root=homes) == homes / get_folder_slug(Path("/tmp/p"))

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
