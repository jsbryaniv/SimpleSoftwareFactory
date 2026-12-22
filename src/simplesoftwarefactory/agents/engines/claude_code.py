# Documentation
"""
Claude Code Agent

Runs Claude Code unattended on one task, and reports the result in the agent-neutral
AgentRunResult. This is the only module in the platform that knows about Claude.

A run is `claude -p --output-format json`, started inside the project folder, with the task
message on stdin and `--resume <session id>` when the project has a live session. A new session
gets its ID up front (`--session-id`), so even a run stopped by the time limit can be resumed.

Unattended safety (no one can answer permission prompts):
- Permission mode "dontAsk": anything not pre-approved is refused instead of prompting.
- File edits are pre-approved only inside the project folder.
- Shell commands run in Claude Code's sandbox: writes only inside the project folder (and the
  temp directory), known secret locations are unreadable, and the network reaches only package
  registries (PACKAGE_DOMAINS), so a worker can install its project's dependencies in its own
  copy of the repo.
- Web access goes through Claude Code's own WebSearch and WebFetch tools.
- Billing follows the member's account (accounts.py). On the subscription, ANTHROPIC_API_KEY is
  removed from the environment so runs use the Claude login, never API billing by accident. On
  an "api" account, the account's key (read from the .env by name) is passed as
  ANTHROPIC_API_KEY, which Claude Code then bills instead of the login.

Compaction: when the launcher passes compact_at (workers), the run's environment sets
CLAUDE_AUTOCOMPACT_PCT_OVERRIDE (a whole percentage, 1-100) so Claude Code compacts the session
at that fraction of its context window instead of near the top (the window less 13,000 tokens,
which also stays the ceiling). Checked against Claude Code 2.1.326. Managers pass none.

Failure detection: a timeout, a non-zero exit, unreadable output, or a result Claude marks as an
error (including usage limits) all come back as an error. A session that cannot be resumed is
flagged so the launcher can retire it. A usage limit ("You've hit your 5-hour limit", "Usage limit
reached") is also flagged, so the card waits for the reset instead of counting as failed.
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
from dataclasses import replace
import uuid
import subprocess
from pathlib import Path

# Local imports
from simplesoftwarefactory.settings import CONFIG_DIR
from simplesoftwarefactory.agents.base import AgentRunResult
from simplesoftwarefactory.agents.results import convert_result
from simplesoftwarefactory.accounts import BILLING_API, Account, hold_account_slot, read_secret


# ------------------------------------
# --- Constants
# ------------------------------------

# Command that starts Claude Code
CLAUDE_COMMAND = "claude"

# Environment variables removed before starting Claude Code
ENV_REMOVED = (
    "ANTHROPIC_API_KEY",  # Would switch billing from the subscription to the API
    "CLAUDECODE",         # Marks a parent Claude Code session; the run must stand alone
    "GITHUB_TOKEN",       # GitHub credentials: agents never act on GitHub themselves
    "GH_TOKEN",
)

# Paths the agent's shell may never read (each project's own .env is added per run)
SECRET_PATHS = [
    "~/.ssh",
    "~/.aws",
    "~/.netrc",
    "~/.config/gh",
    str(CONFIG_DIR / ".env"),
]

# The only hosts a worker's shell may reach: package registries and the downloads they use
PACKAGE_DOMAINS = [
    "pypi.org", "files.pythonhosted.org",                   # pip, uv
    "registry.npmjs.org",                                   # npm
    "github.com", "objects.githubusercontent.com",          # uv's Pythons, release downloads
    "cdn.playwright.dev", "playwright.download.prss.microsoft.com",  # Playwright's browsers
]

# Text Claude Code prints when a session ID cannot be resumed
SESSION_MISSING_MARKER = "No conversation found"

# How Claude Code words an account that cannot run now (lowercase): a usage limit, e.g. "You've hit your 5-hour
# limit", or a sign-in that ran out, e.g. "Failed to authenticate: this login reached its time limit". Nothing was
# worked either way, so the run waits instead of failing
LIMIT_PATTERN = re.compile(r"hit your .{0,40}limit|usage limit|failed to authenticate|not logged in")

# Characters of stderr or output kept in error messages
ERROR_SNIPPET_LENGTH = 500

# The variable that sets Claude Code's auto-compaction threshold, in percent of the window
COMPACT_VARIABLE = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"


# ------------------------------------
# --- Command building (pure)
# ------------------------------------

# Build the settings that make an unattended run safe
def build_unattended_settings(folder: Path) -> Dict[str, Any]:
    """
    Return the Claude Code settings for an unattended run.

    Secrets are hidden twice: from the shell by the sandbox, and from Claude Code's own file
    tools by deny rules ("//" starts an absolute path in a rule). That covers the platform's
    .env and the project's own .env.

    --- Arguments ---
    folder
        The project folder the run works in.
    --- Returns ---
        Settings JSON, passed with --settings. Untyped because it is Claude Code's schema.
    """

    # Secret files: the platform's .env (in its config folder) and the project's own
    env_files = [CONFIG_DIR / ".env", folder / ".env"]
    deny_rules = []
    for env_file in env_files:
        deny_rules += [f"Read(/{env_file})", f"Edit(/{env_file})"]

    # Assemble settings
    settings = {
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "filesystem": {"denyRead": [*SECRET_PATHS, str(folder / ".env")]},
            "network": {"allowedDomains": PACKAGE_DOMAINS},
        },
        "permissions": {
            "allow": [
                # The agent's own folder, by absolute path ("//..."): "./**" follows the shell's
                # working directory, so after a `cd` into a cross-repo copy (.repos/...) the
                # outcome file in the folder was refused
                f"Edit(/{folder.resolve()}/**)",
                "Bash",
                "WebSearch",
                "WebFetch",
            ],
            "deny": deny_rules,
        },
    }

    # Return output
    return settings


# Build the command line for one run
def build_command(
    session_ref: str | None,
    folder: Path,
    *,
    unrestricted: bool = False,
    new_session_ref: str | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> List[str]:
    """
    Return the Claude Code command line for one unattended run. The task goes on stdin.

    --- Arguments ---
    session_ref
        Session ID to resume, or None to start a new session.
    folder
        The project folder the run works in.
    unrestricted
        False for a worker: sandboxed, with only the allowed tools. True for a manager: the
        permissions of a regular Claude Code session, with no sandbox, in auto mode so that
        Claude Code's own safety check still screens each action.
    new_session_ref
        The ID to give a new session (when session_ref is None), so it is known up front.
    model
        The model to run on, also when resuming (the session continues on it), or None for
        Claude Code's default.
    effort
        How hard to think (--effort), also when resuming, or None for Claude Code's default.
    --- Returns ---
        The command and its arguments.
    """

    # Base command
    command = [CLAUDE_COMMAND, "--print", "--output-format", "json"]
    if unrestricted:
        command += ["--permission-mode", "auto"]
    else:
        command += [
            "--permission-mode", "dontAsk",
            "--settings", json.dumps(build_unattended_settings(folder=folder)),
        ]

    # Choose the model (a resumed session continues on it)
    if model is not None:
        command += ["--model", model]

    # Choose how hard it thinks (on a resumed session too, so the level holds)
    if effort is not None:
        command += ["--effort", effort]

    # Resume when there is a session, else name the new one
    if session_ref is not None:
        command += ["--resume", session_ref]
    elif new_session_ref is not None:
        command += ["--session-id", new_session_ref]

    # Return output
    return command


# Build the environment for one run
def build_environment(
    environment: Dict[str, str],
    *,
    github_token: str | None = None,
    compact_at: float | None = None,
    api_key: str | None = None,
) -> Dict[str, str]:
    """
    Return a copy of the environment without the variables in ENV_REMOVED, optionally giving
    the run GitHub credentials (a manager acts on GitHub as the bot), an early compaction
    threshold (a worker), and an API key (a member on an api account).

    --- Arguments ---
    environment
        The current environment, such as dict(os.environ).
    github_token
        If given, set as GH_TOKEN and GITHUB_TOKEN, which `gh` (and git through gh's credential
        helper) use instead of any stored login.
    compact_at
        If given, the fraction of the context window at which the session is compacted, set as
        COMPACT_VARIABLE in whole percent (at least 1). If not, any inherited value is removed,
        so only the launcher decides.
    api_key
        If given, set as ANTHROPIC_API_KEY, so the run is billed to that API account.
    --- Returns ---
        The environment for the run.
    """

    # Copy without removed variables
    environment_run = {
        name: value for name, value in environment.items() if name not in ENV_REMOVED
    }
    if github_token is not None:
        environment_run["GH_TOKEN"] = github_token
        environment_run["GITHUB_TOKEN"] = github_token
    environment_run.pop(COMPACT_VARIABLE, None)
    if compact_at is not None:
        environment_run[COMPACT_VARIABLE] = str(max(1, min(100, round(compact_at * 100))))
    if api_key is not None:
        environment_run["ANTHROPIC_API_KEY"] = api_key

    # Return output
    return environment_run


# ------------------------------------
# --- Result parsing (pure)
# ------------------------------------

# Turn Claude Code's exit code and output into an AgentRunResult
def parse_cli_result(
    returncode: int,
    stdout: str,
    stderr: str,
    *,
    session_requested: str | None,
    model_requested: str | None = None,
) -> AgentRunResult:
    """
    Interpret one finished Claude Code process.

    --- Arguments ---
    returncode
        Process exit code.
    stdout
        Standard output: one JSON result object when the run got that far.
    stderr
        Standard error.
    session_requested
        The session ID the run tried to resume, if any.
    model_requested
        The model the run asked for (--model): a full ID or an alias such as "haiku".
    --- Returns ---
        The agent-neutral result. error is None only for a clean, non-error result.
    """

    # Detect a session that cannot be resumed
    session_lost = session_requested is not None and SESSION_MISSING_MARKER in (stdout + stderr)

    # Decode the JSON result
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        payload = None
    if not isinstance(payload, dict):
        error = (
            f"Claude Code exited with code {returncode} without a JSON result. "
            f"stderr: {stderr.strip()[-ERROR_SNIPPET_LENGTH:]}"
        )
        return AgentRunResult(
            session_ref=None,
            error=error,
            session_lost=session_lost,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
        )

    # Read usage (all input token kinds count as input)
    usage = payload["usage"] if "usage" in payload else {}
    input_kinds = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    input_tokens = sum(int(usage[kind]) for kind in input_kinds if kind in usage) if usage else None
    output_tokens = int(usage["output_tokens"]) if "output_tokens" in usage else None
    fresh_input_tokens = int(usage["input_tokens"]) if "input_tokens" in usage else None
    cache_write_tokens = (int(usage["cache_creation_input_tokens"])
                          if "cache_creation_input_tokens" in usage else None)
    cache_read_tokens = (int(usage["cache_read_input_tokens"])
                         if "cache_read_input_tokens" in usage else None)
    cost_usd = float(payload["total_cost_usd"]) if "total_cost_usd" in payload else None

    # Decide whether the run errored
    error = None
    is_error = bool(payload["is_error"]) if "is_error" in payload else False
    subtype = payload["subtype"] if "subtype" in payload else None
    if returncode != 0 or is_error or subtype != "success":
        result_text = str(payload["result"]) if "result" in payload else ""
        error = (
            f"Claude Code reported an error (exit {returncode}, subtype {subtype}): "
            f"{result_text.strip()[-ERROR_SNIPPET_LENGTH:]}"
        )

    # The model it ran on, from its usage report. On a resumed session the report covers the
    # whole session, earlier runs on other models included (an overseer moved
    # to Haiku went on reporting Opus), so the model asked for wins when the report
    # names it; otherwise the one that did the most work (subagents may use others)
    model_usage = payload.get("modelUsage")
    model_used = None
    if isinstance(model_usage, dict) and len(model_usage) > 0:
        def weight(name: str) -> float:
            usage_one = model_usage[name] if isinstance(model_usage[name], dict) else {}
            return float(usage_one.get("outputTokens", 0) or 0)
        def matches(name: str) -> bool:
            return model_requested is not None and (
                name == model_requested or name.startswith(f"claude-{model_requested}-"))
        candidates = [name for name in model_usage if matches(name)] or list(model_usage)
        model_used = max(candidates, key=weight)

    # Assemble result
    limited = error is not None and LIMIT_PATTERN.search((error + stderr).lower()) is not None
    result = AgentRunResult(
        session_ref=payload["session_id"] if "session_id" in payload else None,
        error=error,
        session_lost=session_lost,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd,
        limited=limited,
        model=model_used,
        fresh_input_tokens=fresh_input_tokens,
        cache_write_tokens=cache_write_tokens,
        cache_read_tokens=cache_read_tokens,
    )

    # Return output
    return result


# ------------------------------------
# --- Running
# ------------------------------------

# Run Claude Code once on a task, in turn if its account caps runs at once
def run_agent(
    folder: Path,
    prompt: str,
    session_ref: str | None,
    timeout_seconds: float,
    *,
    unrestricted: bool = False,
    github_token: str | None = None,
    compact_at: float | None = None,
    model: str | None = None,
    effort: str | None = None,
    account: Account | None = None,
    environment: Mapping[str, str] | None = None,
) -> AgentRunResult:
    """Run Claude Code (see _run_agent) once the account has a free run slot
    (accounts.hold_account_slot; the Claude subscription has no cap)."""
    if account is None:
        return _run_agent(folder, prompt, session_ref, timeout_seconds, unrestricted=unrestricted,
                          github_token=github_token, compact_at=compact_at, model=model, effort=effort,
                          environment=environment)
    with hold_account_slot(account):
        return _run_agent(folder, prompt, session_ref, timeout_seconds, unrestricted=unrestricted,
                          github_token=github_token, compact_at=compact_at, model=model, effort=effort,
                          account=account, environment=environment)


# Run Claude Code once on a task
def _run_agent(
    folder: Path,
    prompt: str,
    session_ref: str | None,
    timeout_seconds: float,
    *,
    unrestricted: bool = False,
    github_token: str | None = None,
    compact_at: float | None = None,
    model: str | None = None,
    effort: str | None = None,
    account: Account | None = None,
    environment: Mapping[str, str] | None = None,
) -> AgentRunResult:
    """
    Run Claude Code unattended in a project folder. Starts a process that may edit the folder.
    Workers run sandboxed (the defaults); managers run unrestricted with the bot's token.

    --- Arguments ---
    folder
        Project folder; the run starts there and may only write there.
    prompt
        The task message.
    session_ref
        Session ID to resume, or None for a new session.
    timeout_seconds
        The run is stopped after this long and reported as timed out, its session resumable.
    unrestricted
        Run with a regular session's permissions instead of the sandbox (managers).
    github_token
        GitHub token to give the run (managers: the bot's).
    compact_at
        Fraction of the context window at which the session is compacted (workers), or None for
        Claude Code's own default (managers).
    model
        The model to run on, or None for Claude Code's default.
    effort
        How hard to think, or None for Claude Code's default.
    account
        The account to bill; None (or a subscription) means the Claude login.
    --- Returns ---
        The agent-neutral result.
    """

    # An api account's key, from the .env
    api_key = None
    if account is not None and account.billing == BILLING_API:
        api_key = read_secret(account=account)
        if api_key is None:
            return AgentRunResult(session_ref=None, error=(
                f"The {account.name} account's key ({account.key}) isn't in the .env."),
                session_lost=False, input_tokens=None, output_tokens=None, cost_usd=None,
                model=model)

    # Start the process (a new session's ID is chosen now, so it is known even on a timeout)
    session_used = session_ref if session_ref is not None else str(uuid.uuid4())
    try:
        completed = subprocess.run(
            build_command(session_ref=session_ref, folder=folder, unrestricted=unrestricted,
                          new_session_ref=session_used, model=model, effort=effort),
            cwd=folder,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=build_environment(environment={**os.environ, **(environment or {})}, github_token=github_token,
                                  compact_at=compact_at, api_key=api_key),
        )
    except subprocess.TimeoutExpired:
        return AgentRunResult(
            session_ref=session_used,
            error=f"Run stopped after the {timeout_seconds:.0f} second time limit",
            session_lost=False,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
            timed_out=True,
            model=model,
        )

    # Interpret the result
    result = parse_cli_result(
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        session_requested=session_ref,
        model_requested=model,
    )

    # Report the model asked for when Claude Code didn't say which it used
    if result.model is None:
        result = replace(result, model=model)

    # Return output
    return result


# Run Claude Code once, as the agents router calls it
def run_agent_claude_code(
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
    Run Claude Code once on a task.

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
    """Module-level smoke test. Runs offline: no Claude Code process is started."""

    # Resuming adds --resume; settings are valid JSON with the sandbox on
    folder = Path("/home/ada/Code/Facts")
    command = build_command(session_ref="abc", folder=folder)
    assert command[-2:] == ["--resume", "abc"]
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["sandbox"]["enabled"] is True
    assert "--resume" not in build_command(session_ref=None, folder=folder)

    # A model is passed on every run, resumed ones included; none means the CLI's default
    command_model = build_command(session_ref="abc", folder=folder, model="sonnet")
    assert command_model[command_model.index("--model") + 1] == "sonnet"
    assert command_model[-2:] == ["--resume", "abc"]
    assert "--model" not in build_command(session_ref="abc", folder=folder)

    # The effort is passed on new and resumed sessions alike, and only when set
    command_effort = build_command(session_ref=None, folder=folder, model="fable", effort="high",
                                   new_session_ref="s-hard")
    assert command_effort[command_effort.index("--model") + 1] == "fable"
    assert command_effort[command_effort.index("--effort") + 1] == "high"
    resumed_effort = build_command(session_ref="abc", folder=folder, effort="max")
    assert resumed_effort[resumed_effort.index("--resume") + 1] == "abc"
    assert resumed_effort[resumed_effort.index("--effort") + 1] == "max"
    assert "--effort" not in build_command(session_ref="abc", folder=folder)
    command_new = build_command(session_ref=None, folder=folder, new_session_ref="s-new")
    assert command_new[-2:] == ["--session-id", "s-new"]

    # Edits are allowed in the agent's folder by absolute path, whatever the shell's directory
    # (resolved, since some systems keep /home behind a link)
    assert f"Edit(/{folder.resolve()}/**)" in settings["permissions"]["allow"]
    assert "Edit(./**)" not in settings["permissions"]["allow"]

    # The project's own .env is hidden from the shell and from the file tools
    assert "/home/ada/Code/Facts/.env" in settings["sandbox"]["filesystem"]["denyRead"]
    assert "Read(//home/ada/Code/Facts/.env)" in settings["permissions"]["deny"]

    # The shell reaches package registries, and nothing else
    assert "pypi.org" in settings["sandbox"]["network"]["allowedDomains"]

    # A manager runs in auto mode with no sandbox settings
    command_manager = build_command(session_ref=None, folder=folder, unrestricted=True)
    assert command_manager[-2:] == ["--permission-mode", "auto"]
    assert "--settings" not in command_manager

    # The API key and GitHub tokens never reach the run
    environment_parent = {"ANTHROPIC_API_KEY": "sk-x", "GITHUB_TOKEN": "g", "PATH": "/bin"}
    environment = build_environment(environment=environment_parent)
    assert environment == {"PATH": "/bin"}

    # A manager gets the bot's token instead of any inherited one
    environment_manager = build_environment(environment=environment_parent, github_token="bot")
    assert build_environment(environment=environment_parent, api_key="sk-acme")[
        "ANTHROPIC_API_KEY"] == "sk-acme"
    assert environment_manager == {"PATH": "/bin", "GH_TOKEN": "bot", "GITHUB_TOKEN": "bot"}

    # A worker compacts early, in whole percent; without compact_at no inherited value is kept
    assert build_environment(environment={}, compact_at=0.7) == {COMPACT_VARIABLE: "70"}
    assert build_environment(environment={}, compact_at=0.25) == {COMPACT_VARIABLE: "25"}
    assert build_environment(environment={COMPACT_VARIABLE: "20"}) == {}

    # A clean result carries session and usage
    stdout_ok = json.dumps({
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": "s-1",
        "total_cost_usd": 0.05,
        "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 20},
    })
    result = parse_cli_result(returncode=0, stdout=stdout_ok, stderr="", session_requested=None)
    assert result.error is None and result.session_ref == "s-1"
    assert result.input_tokens == 100 and result.output_tokens == 20
    assert (result.fresh_input_tokens, result.cache_write_tokens,
            result.cache_read_tokens) == (10, None, 90)

    # The model used is read from the usage report: the one that did the most work
    stdout_models = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                "session_id": "s-2", "modelUsage": {
                                    "claude-haiku-5-5": {"outputTokens": 900},
                                    "claude-opus-5-5": {"outputTokens": 12}}})
    result_models = parse_cli_result(returncode=0, stdout=stdout_models, stderr="",
                                     session_requested=None)
    assert result_models.model == "claude-haiku-5-5" and result.model is None

    # A resumed session's report covers earlier runs too: the model asked for wins if named
    stdout_resumed = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                 "session_id": "s-3", "modelUsage": {
                                     "claude-opus-5-5": {"outputTokens": 5000},
                                     "claude-haiku-5-5": {"outputTokens": 40}}})
    for requested, expected in (("haiku", "claude-haiku-5-5"), ("claude-haiku-5-5",
                                "claude-haiku-5-5"), (None, "claude-opus-5-5"),
                                ("sonnet", "claude-opus-5-5")):
        result_resumed = parse_cli_result(returncode=0, stdout=stdout_resumed, stderr="",
                                          session_requested="s-3", model_requested=requested)
        assert result_resumed.model == expected, (requested, result_resumed.model)

    # A usage limit is an error, even with exit code 0
    stdout_limit = json.dumps({
        "type": "result",
        "subtype": "success",
        "is_error": True,
        "session_id": "s-1",
        "result": "Usage limit reached",
    })
    result_limit = parse_cli_result(
        returncode=0,
        stdout=stdout_limit,
        stderr="",
        session_requested="s-1",
    )
    assert result_limit.error is not None and "Usage limit" in result_limit.error
    assert result_limit.limited and not result.limited
    stdout_hours = json.dumps({"subtype": "success", "is_error": True,
                               "result": "You've hit your 5-hour limit · resets 12:20pm"})
    result_hours = parse_cli_result(returncode=1, stdout=stdout_hours, stderr="",
                                    session_requested=None)
    assert result_hours.limited

    # A sign-in that ran out is a wait too, so what was asked is kept
    stdout_signed_out = json.dumps({"subtype": "success", "is_error": True, "result": (
        "Failed to authenticate: this login reached its time limit and cannot be renewed. Run `claude auth login`")})
    assert parse_cli_result(returncode=1, stdout=stdout_signed_out, stderr="", session_requested=None).limited

    # A session that cannot be resumed is flagged
    result_lost = parse_cli_result(
        returncode=1,
        stdout="",
        stderr="No conversation found with session ID: s-9",
        session_requested="s-9",
    )
    assert result_lost.session_lost and result_lost.error is not None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
