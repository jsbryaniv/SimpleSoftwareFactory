# Documentation
"""
Kiro Agent Engine

Runs the Kiro CLI (`kiro-cli`) once on a task, without anyone at the keyboard: `kiro-cli chat --no-interactive` with
the task on standard input, every tool pre-approved, and its events read as JSON lines. A contained run (a worker's)
adds `--sandbox`, so Kiro refuses to start without its own command sandbox. A run is billed to whoever is signed in
(`kiro-cli login`), or to an API key when its account has one (KIRO_API_KEY; Kiro prefers a stored login over the key,
so sign out to use one).

Kiro keeps its sessions itself, by folder. The engine reads the session's ID from the run's events and resumes it by
that ID next time; a run whose events name none starts a new session each time, and the card's progress note carries
the work across. Kiro reports no token counts, so a run's usage is left empty.

Written from Kiro's documentation (https://kiro.dev/docs/cli/headless/), for the 3.x CLI.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from pathlib import Path
    from typing import Callable, Dict, List, Mapping
    from simplesoftwarefactory.accounts import Account
    from simplesoftwarefactory.datatypes.runs import AgentRun

# Regular imports
import os
import re
import json
import subprocess

# Local imports
from simplesoftwarefactory.agents.base import AgentRunResult
from simplesoftwarefactory.agents.results import convert_result
from simplesoftwarefactory.accounts import BILLING_API, hold_account_slot, read_secret


# ------------------------------------
# --- Constants
# ------------------------------------

# Command that starts the Kiro CLI
KIRO_COMMAND = "kiro-cli"

# The environment variables a run's credentials go in
KEY_VARIABLE    = "KIRO_API_KEY"
TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")

# The event that ends a failed run, and the field a session's ID is in
EVENT_RUN_ERROR = "runError"
FIELD_SESSION   = "sessionId"

# What Kiro's words look like when a session can't be resumed, a usage limit is reached, or the context is full
SESSION_MISSING_PATTERN = re.compile(r"session.{0,60}(not found|no such|does not exist|unknown)", re.IGNORECASE)
LIMIT_PATTERN           = re.compile(r"usage limit|quota|limit (was |has been )?(reached|exceeded)", re.IGNORECASE)
CONTEXT_PATTERN         = re.compile(r"context window", re.IGNORECASE)

# Most characters of Kiro's own words kept in an error
ERROR_SNIPPET_LENGTH = 500


# ------------------------------------
# --- Functions
# ------------------------------------

# Build the command line of one run
def build_command(*, session_ref: str | None, model: str | None, is_sandboxed: bool) -> List[str]:
    """
    Return the command line that runs Kiro once on the task it reads from standard input.

    --- Arguments ---
    session_ref
        The session to resume, or None to start one.
    model
        The model to use, or None for Kiro's own default.
    is_sandboxed
        True to require Kiro's command sandbox.
    --- Returns ---
        The program and its arguments.
    """

    # Assemble the arguments
    command = [KIRO_COMMAND, "chat", "--v3", "--no-interactive", "--trust-all-tools", "--trust-workspace"]
    command += ["--output-format", "stream-json"]
    if is_sandboxed:
        command.append("--sandbox")
    if model is not None:
        command += ["--model", model]
    if session_ref is not None:
        command += ["--resume-id", session_ref]

    # Return output
    return command


# Build the environment of one run
def build_environment(
        environment: Mapping[str, str],
        *,
        api_key: str | None,
        forge_token: str | None,
    ) -> Dict[str, str]:
    """
    Return the environment a run starts in: the given one, with only the credentials this run is meant to have.

    --- Arguments ---
    environment
        The environment to start from.
    api_key
        The Kiro API key the run is billed to, or None to use the stored login.
    forge_token
        A forge token for a run that acts on the forge, or None.
    --- Returns ---
        The environment for the run.
    """

    # Start without any inherited key, so only the account decides who pays
    environment_run = {name: value for name, value in environment.items() if name != KEY_VARIABLE}
    if api_key is not None:
        environment_run[KEY_VARIABLE] = api_key
    if forge_token is not None:
        for name in TOKEN_VARIABLES:
            environment_run[name] = forge_token

    # Return output
    return environment_run


# Read what a finished run says about itself
def parse_result(
        *,
        returncode: int,
        stdout: str,
        stderr: str,
        session_requested: str | None,
        model: str | None,
    ) -> AgentRunResult:
    """
    Turn Kiro's exit code and output into a run result.

    --- Arguments ---
    returncode
        The process's exit code: 0 for a finished run.
    stdout
        Its events, one JSON object per line; other lines are kept as plain words.
    stderr
        Its warnings and errors.
    session_requested
        The session the run was asked to resume, or None.
    model
        The model the run was asked to use, or None.
    --- Returns ---
        The result: the session used, and any error with what kind it is.
    """

    # Read the events: the session's ID wherever one is named, and the error that ended a failed run
    session_ref = None
    message_error = None
    words = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            words.append(line)
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            data = {}
        session_found = event.get(FIELD_SESSION) or data.get(FIELD_SESSION)
        if isinstance(session_found, str) and session_found != "":
            session_ref = session_found
        if event.get("type") == EVENT_RUN_ERROR:
            message_error = str(data.get("message") or event.get("message") or "")

    # A finished run keeps the session it used
    if returncode == 0:
        return AgentRunResult(
            session_ref=session_ref or session_requested,
            error=None,
            session_lost=False,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
            model=model,
        )

    # A failed run says why in its last event, else in its own words
    detail = message_error or stderr.strip() or "\n".join(words).strip() or "no output"
    detail = detail[-ERROR_SNIPPET_LENGTH:]
    is_session_lost = session_requested is not None and SESSION_MISSING_PATTERN.search(detail) is not None
    result = AgentRunResult(
        session_ref=None if is_session_lost else session_ref or session_requested,
        error=f"{KIRO_COMMAND} exited with code {returncode}: {detail}",
        session_lost=is_session_lost,
        input_tokens=None,
        output_tokens=None,
        cost_usd=None,
        limited=LIMIT_PATTERN.search(detail) is not None,
        context_full=not is_session_lost and CONTEXT_PATTERN.search(detail) is not None,
        model=model,
    )

    # Return output
    return result


# Run Kiro once, as the agents router calls it
def run_agent_kiro(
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
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> AgentRun:
    """
    Run the Kiro CLI once on a task. Starts a process that may edit the folder.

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
        The model to use, or None for Kiro's own default.
    account
        The account that pays: an api account's key is given to the run. None uses the stored login.
    compact_at
        Not used: Kiro compacts its sessions itself.
    is_sandboxed
        True to require Kiro's command sandbox, as workers do. False runs with the machine's access.
    forge_token
        A forge token for an uncontained run, so it can act on the forge.
    timezone
        The time zone a usage limit's reset time is read in.
    environment
        Variables to add to the agent's environment, or None.
    run
        Runs the command. Replaced in tests.
    --- Returns ---
        What happened, in the shared run type.
    """

    # An api account's key, from the .env
    api_key = None
    if account is not None and account.billing == BILLING_API:
        api_key = read_secret(account=account)
        if api_key is None:
            missing = AgentRunResult(
                session_ref=session_ref,
                error=f"The {account.name} account's key ({account.key}) isn't in the .env.",
                session_lost=False,
                input_tokens=None,
                output_tokens=None,
                cost_usd=None,
                model=model,
            )
            return convert_result(result=missing, timezone=timezone)

    # Run it once the account has a free slot; a run past its time limit is stopped and resumed later
    def run_once() -> AgentRunResult:
        try:
            completed = run(
                build_command(session_ref=session_ref, model=model, is_sandboxed=is_sandboxed),
                cwd=folder,
                input=prompt,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                env=build_environment(
                    {**os.environ, **(environment or {})},
                    api_key=api_key,
                    forge_token=forge_token,
                ),
            )
        except subprocess.TimeoutExpired:
            return AgentRunResult(
                session_ref=session_ref,
                error=f"Run stopped after the {timeout_seconds:.0f} second time limit",
                session_lost=False,
                input_tokens=None,
                output_tokens=None,
                cost_usd=None,
                timed_out=True,
                model=model,
            )
        except OSError as error:
            return AgentRunResult(
                session_ref=session_ref,
                error=f"Could not start {KIRO_COMMAND}: {error}",
                session_lost=False,
                input_tokens=None,
                output_tokens=None,
                cost_usd=None,
                model=model,
            )
        parsed = parse_result(
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            session_requested=session_ref,
            model=model,
        )
        return parsed
    if account is None:
        result = run_once()
    else:
        with hold_account_slot(account):
            result = run_once()
    agent_run = convert_result(result=result, timezone=timezone)

    # Return output
    return agent_run


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Never starts Kiro: the command runner is replaced."""

    # Import test tools
    from pathlib import Path

    # The command asks for one unattended run; a contained one requires the sandbox, a resumed one names its session
    command = build_command(session_ref=None, model=None, is_sandboxed=True)
    assert command[:4] == ["kiro-cli", "chat", "--v3", "--no-interactive"]
    assert "--trust-all-tools" in command and "--sandbox" in command and "--resume-id" not in command
    command = build_command(session_ref="s-1", model="claude-sonnet-4.6", is_sandboxed=False)
    assert "--sandbox" not in command and command[-4:] == ["--model", "claude-sonnet-4.6", "--resume-id", "s-1"]

    # Only this run's credentials reach it
    inherited = {"PATH": "/bin", KEY_VARIABLE: "ksk_inherited"}
    assert build_environment(inherited, api_key=None, forge_token=None) == {"PATH": "/bin"}
    credentialed = build_environment(inherited, api_key="ksk_own", forge_token="t-1")
    assert credentialed == {"PATH": "/bin", KEY_VARIABLE: "ksk_own", "GH_TOKEN": "t-1", "GITHUB_TOKEN": "t-1"}

    # A finished run keeps the session its events name, or the one it resumed
    events = '{"type":"text","data":{"sessionId":"s-9","text":"Done."}}\nplain words\n'
    done = parse_result(returncode=0, stdout=events, stderr="", session_requested=None, model="m")
    assert (done.session_ref, done.error, done.model) == ("s-9", None, "m")
    quiet = parse_result(returncode=0, stdout="", stderr="", session_requested="s-1", model=None)
    assert quiet.session_ref == "s-1" and quiet.error is None

    # A failed run says why, and what kind of failure it was
    def fail(message: str, *, session_requested: str | None = "s-1") -> AgentRunResult:
        event = json.dumps({"type": "runError", "data": {"sessionId": "s-1", "stage": "x", "message": message}})
        failed = parse_result(returncode=1, stdout=event, stderr="", session_requested=session_requested, model=None)
        return failed
    lost = fail("Session s-1 was not found")
    assert lost.session_lost and lost.session_ref is None and "exited with code 1" in (lost.error or "")
    assert not fail("Session s-1 was not found", session_requested=None).session_lost
    assert fail("Monthly usage limit reached").limited and not fail("Tool failed").limited
    assert fail("The prompt does not fit the model's context window").context_full
    plain = parse_result(returncode=4, stdout="", stderr="agent unavailable", session_requested=None, model=None)
    assert plain.error == "kiro-cli exited with code 4: agent unavailable" and plain.session_ref is None

    # A run hands Kiro the task on standard input, in the folder, and returns the shared run type
    calls: List[Dict[str, object]] = []
    def run_recorded(
            command: List[str],
            *,
            cwd: Path,
            input: str,  # noqa: A002
            capture_output: bool,
            text: bool,
            timeout: float,
            env: Dict[str, str],
        ) -> subprocess.CompletedProcess[str]:
        calls.append({"command": command, "cwd": cwd, "input": input, "env": env})
        assert capture_output and text and timeout == 60.0
        return subprocess.CompletedProcess(args=command, returncode=0, stdout=events, stderr="")
    agent_run = run_agent_kiro(
        Path("/work/garden"),
        "Plant the tulips.",
        session_ref=None,
        timeout_seconds=60.0,
        model=None,
        account=None,
        compact_at=None,
        is_sandboxed=True,
        forge_token=None,
        timezone="UTC",
        environment={"SIMPLESF_ROLE": "worker"},
        run=run_recorded,
    )
    assert (agent_run.session_ref, agent_run.error) == ("s-9", None)
    assert calls[0]["input"] == "Plant the tulips." and calls[0]["cwd"] == Path("/work/garden")
    assert isinstance(calls[0]["env"], dict) and calls[0]["env"]["SIMPLESF_ROLE"] == "worker"

    # A run past its time limit keeps its session for later; a missing program is an error, not an exception
    def run_slow(command: List[str], **options: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=command, timeout=60.0)
    def run_missing(command: List[str], **options: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(command[0])
    def run_with(runner: Callable[..., subprocess.CompletedProcess[str]]) -> AgentRun:
        result = run_agent_kiro(
            Path("/work/garden"),
            "Go on.",
            session_ref="s-9",
            timeout_seconds=60.0,
            model=None,
            account=None,
            compact_at=None,
            is_sandboxed=False,
            forge_token=None,
            timezone="UTC",
            environment=None,
            run=runner,
        )
        return result
    slow = run_with(run_slow)
    assert slow.is_timed_out and slow.session_ref == "s-9"
    assert "Could not start kiro-cli" in (run_with(run_missing).error or "")

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
