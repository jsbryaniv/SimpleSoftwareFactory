# Documentation
"""
Overseer

The platform's top-level agents: the overseer, one agent above every project's manager, and the optional
secretary, a copy of it for day-to-day admin. The overseer keeps track of every project's overall status, so the
owner can ask how things are going without asking each manager; it relays the owner's instructions to the
managers; and it sets up new projects. It never works cards itself, and the owner still talks to each manager for
a project's details.

A run starts when the owner writes in the agent's channel, when a manager answers its question, when a reminder is
due, and for the daily update and the monthly review:
1. The agent works in its own folder under the state directory (not a repo), where it keeps its own notes
   (notes.md) across runs, beside its persistent session.
2. Before each run the platform writes a digest of every project (digest.md): its team, its cards by status, its
   open pull requests, recent runs, and its manager's recent messages.
3. It runs with the machine's own access, like the managers. It changes any project's cards with the board
   command, relays instructions with its `tell-manager`, and sets up projects with the new-project command.
4. It ends with the managers' outcome file: a reply, posted in its channel under its name, and optionally a
   question it escalates to the owner.

Its questions to the managers are in `questions`, and its reminders in `reminders`. Its messages and posts are
stored under its name in place of a project's.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.projects import Member
    from simplesoftwarefactory.registry import ProjectEntry, Registry
    from simplesoftwarefactory.state.messages import OpenQuestion, PendingMessage
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.datatypes.cards import Board, Card
    from simplesoftwarefactory.datatypes.runs import AgentRun

# Regular imports
import json
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.agents.core import run_agent
from simplesoftwarefactory.board.core import load_board
from simplesoftwarefactory.board.rules import get_open_pull
from simplesoftwarefactory.forge.core import get_identity
from simplesoftwarefactory.state.alerts import add_alert, list_alerts
from simplesoftwarefactory.state.holds import PAUSE_ALL, list_pauses
from simplesoftwarefactory.state.owner_sessions import format_owner_holds, list_owner_holds
from simplesoftwarefactory.state.messages import MESSAGE_ANSWER, MESSAGE_RELAYED, MESSAGE_REMINDER, add_message
from simplesoftwarefactory.state.messages import list_open_questions, list_pending_messages, mark_messages_consumed
from simplesoftwarefactory.state.reminders import list_reminders
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_FAILED, TRIGGER_DAILY, TRIGGER_MESSAGE
from simplesoftwarefactory.state.runs import TRIGGER_MONTHLY, TRIGGER_REMINDER, list_runs
from simplesoftwarefactory.state.sessions import get_live_session
from simplesoftwarefactory.folders import STATE_DIR
from simplesoftwarefactory.dispatch.decide import get_card_member
from simplesoftwarefactory.dispatch.slots import LOCK_DIR, try_lock_top_agent
from simplesoftwarefactory.projects import ROLE_OVERSEER
from simplesoftwarefactory.roles.manager import BOARD_COMMAND, CHECK_COMMAND, OUTCOME_REPLIED, ManagerOutcome
from simplesoftwarefactory.roles.manager import parse_manager_outcome
from simplesoftwarefactory.roles.questions import QUESTION_QUOTE_CHARS, format_age
from simplesoftwarefactory.roles.reminders import format_reminder
from simplesoftwarefactory.roles.run import finish_member_run, get_identity_environment, hold_limited_run
from simplesoftwarefactory.roles.run import run_member, tell_limited
from simplesoftwarefactory.posts import KIND_MANAGER_REPLY, KIND_NEEDS_OWNER, KIND_OVERSEER_REPLY, get_channel_name
from simplesoftwarefactory.posts import get_report_style
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.settings import get_board_source, get_git_login
from simplesoftwarefactory.usage_limits import check_limit, clear_limit, format_reset, get_limit_since


# ------------------------------------
# --- Constants
# ------------------------------------

# The overseer's folder, and the notes, digest and outcome file in a top-level agent's folder
OVERSEER_DIR     = STATE_DIR / "overseer"
NOTES_RELATIVE   = Path("notes.md")
DIGEST_RELATIVE  = Path("digest.md")
OUTCOME_RELATIVE = Path(".cache/agent/overseer.json")

# The name a top-level agent's session is kept under, after its tool's name
SESSION_SUFFIX = ":overseer"

# The variable that names the top-level agent a run is for, so the board command knows who asks or tells, and the
# one that stops a run with only answers to pass on from asking
TOP_AGENT_VARIABLE = "SIMPLESF_TOP_AGENT"
NO_ASK_VARIABLE    = "SIMPLESF_NO_ASK"

# The platform's commands the overseer runs, besides the board command and the checks
NEW_PROJECT_COMMAND  = "simplesoftwarefactory.commands.new_project"
GRANT_ACCESS_COMMAND = "simplesoftwarefactory.commands.grant_access"
USAGE_REPORT_COMMAND = "simplesoftwarefactory.commands.usage_report"

# How much of each project the digest shows
DIGEST_TODO          = 5
DIGEST_DONE          = 5
DIGEST_RUN_HOURS     = 48
DIGEST_RUNS_READ     = 40
DIGEST_POSTS_READ    = 200
DIGEST_MANAGER_POSTS = 3
POST_PREVIEW_CHARS   = 600
RUN_DETAIL_CHARS     = 200

# The statuses the digest lists cards under, in order
DIGEST_ORDER = (Status.IN_PROGRESS, Status.REVIEW, Status.MERGE, Status.BLOCKED, Status.TODO, Status.DONE)

# The message that asks for the daily update (one per day, keyed by the date)
DAILY_UPDATE_TEXT = (
    "Daily update: post today's overview as a bullet list, one group per project, active projects first. Under each "
    "project: **Done** (what moved since yesterday), **Blocked** (anything stuck), **Needs you** (reviews and "
    "questions waiting on the owner) and **Next**. A few words per bullet, with a link to its card or pull request. "
    "Leave out a group with nothing in it."
)
DAILY_UPDATE_REF = "overseer-daily-{date}"

# The message that asks for the monthly review, on the first workday of each month (once per month, keyed by the
# month it is queued in). It reviews the month that just ended.
MONTHLY_REVIEW_TEXT = (
    "Monthly review: step back from the day-to-day and look at the month that just ended. For each project: what "
    "shipped, what stalled, and why (its board, recent runs and roadmap). Then usage by role for the month (run "
    f"the usage report, `-m {USAGE_REPORT_COMMAND}` with the Python you run the board command with) and anything "
    "unusual in it. Then proposals for the owner: pivots, projects to pause or prune, model promotions or "
    "demotions. End with anything waiting on the owner. Keep your post in your channel short, and write the full "
    "review to reviews/YYYY-MM.md in your folder, where YYYY-MM is the month reviewed."
)
MONTHLY_REVIEW_REF = "overseer-monthly-{month}"

# Added for the advisor: the same agent, asked for its best thinking on what the owner brings to it
ADVISOR_SECTION = """
# Your role: the advisor

You are the advisor: a copy of the overseer on the most capable model, for the hardest thinking. {owner} brings you
the decisions that need the most care. Think them through: weigh the options, give a recommendation with the reasons,
name the main alternative and what would change your mind. Keep it short. You take no card work yourself, and you hand
nothing over: you say what you think, and {owner} decides.

"""

# Added for the secretary: what to hand over to the overseer, and what never to
HANDOFF_SECTION = """
# Handing over

{overseer}, the overseer, is the bigger agent: it takes what is beyond routine admin. When a
message is beyond what you can decide, don't guess and don't pile on: say in your reply what you
are doing about it, and put one paragraph in "handoff" in your outcome file saying what
{overseer} should do and why. {overseer} gets it in its own queue, once; it is not sent to
{owner}. Leave "handoff" null when the matter is routine.
"""

# The message that starts a top-level agent's run
OVERSEER_TEMPLATE = """\
You are {name}, the overseer of {owner}'s projects. {owner} talks to you in #{channel}. Each
project has its own manager, in its own channel, who plans the
project with {owner} and runs its team of workers; {owner} still goes to the managers for a
project's details. Your job is the view across all of them:

- **Know where every project stands,** and answer {owner}'s questions about it: what moved, what is
  next, what is waiting on {owner}, what is stuck. Be specific, short and plain.
- **Relay {owner}'s instructions** to one manager or all of them (`tell-manager`), and say so.
- **Ask a manager** what the digest doesn't tell you (`ask-manager`); its answer comes back to
  you in a later run, and you pass it on to {owner}. One open question per project at a time.
- **Set up new projects:** talk the project through with {owner} until you know its purpose, what
  success looks like, its boundaries, and its first milestones, then set it up (below).
- **Never do project work yourself:** no cards, code or content of your own. You may change
  cards when {owner} asks, but normally a project's manager owns its board.

This run answers the messages below. It is unattended: it ends with an outcome file, and your
"reply" is posted in #{channel} under your name.

{advisor}{task}

# What you know

Read `{digest}` first: every project, its team, its cards by status, open pull requests, recent
runs, and its manager's recent messages (standups among them). Keep your own notes in
`{notes}`: decisions {owner} made with you, projects being set up, anything to remember next time.

# What you can do

You run with this machine's own access: the network, and the forge as the platform's account.

- **Any project's board** (named as in the digest):

      {cli} --project "NAME" list
      {cli} --project "NAME" show 12
      {cli} --project "NAME" tell-manager --text "..."   (relays to its manager and wakes it)
      {cli} --project "NAME" ask-manager --text "..."    (asks its manager; its answer
                                                           comes back to you in a new run)
      {cli} --project "NAME" reset-session --worker NAME [--reason "..."]
      {cli} --project "NAME" add / edit / move / ...      (see --help; rarely: managers own boards)

  If a worker's session is clearly broken (looping, failing on its first request, confused
  about which card it's on), reset it with `reset-session --worker NAME`.

- **Reminders for yourself** (check-ins, follow-ups). Use these, never a scheduler or scripts of
  your own:

      {cli} remind-overseer --at 2026-11-29T07:00:00-07:00 [--every 6h] [--until TIME] --text "..."
      {cli} reminders                     (what is set; --all includes past ones)
      {cli} cancel-reminder 3

  `--at` is ISO 8601 with an offset, or `now`; `--every` is `15m`, `6h`, `1d`, `1w`, ... A
  reminder comes to you as a message ("Reminder #3: ...") in the first cycle after it is due
  (cycles run every 15 minutes, at any hour). Cancel a repeating one when it is no longer
  needed, and say in your reply when you set or cancel one.

- **Pause or resume card work** when {owner} asks, for every project or one:

      {cli} pause [--project "NAME"] [--reason "..."]   (no --project: every project)
      {cli} resume [--project "NAME"]
      {cli} paused                                       (what is paused)

  A pause stops new worker runs and managers' own cards, and survives reboots; you, the
  managers' replies in their channels, your daily update and reminders, and the model health
  check keep running. Never stop the dispatcher's schedule or any service to pause: that would
  stop you too.

- **Verify a build or tests yourself:** run the project's checks with `{run_check}
  --project "NAME" --check NAME [--ref card/12-...]`; `--list` shows them. Projects declare
  their checks in `project/checks.toml`.

- **Set up a new project**, once you and {owner} have settled it. Write its charter to a file first
  (`project/charter.md` is the project's why: purpose, what success looks like, what agents may
  and may not do), then run:

      {new_project} --name "Garden Planner" --charter-file charter.md \\
          [--repo ada-lovelace/GardenPlanner] [--description "..."] \\
          [--manager-name Gardener] [--worker-name Sprout] [--worker-agent qwen_code] \\
          [--other-repo ada-lovelace/ada-lovelace.github.io]   (other repos its cards will change)

  It makes a private repo (or adopts an existing one with --repo), sets the repo up for the
  platform, commits the charter, adds the project to the platform (its channel appears within a
  minute), and prints what it did. Then add the first
  cards with the board command, in the card template the managers use (a summary, then
  Objectives, Context, Scope, Plan, Criteria, and a one-line done-when), and tell the new
  project's manager what {owner} wants with `tell-manager`.

- **Give the platform's account write access to one of {owner}'s repos**, which a card needs for
  work in another repo:

      {grant_access} --repo owner/name

  When the platform says its account needs write access to one of {owner}'s repos, grant it with
  that command ({owner} has allowed this) and tell {owner} in your reply.

# How to report

{report_style}

# Finish

Write `{outcome}` (create the folder if needed) as JSON in exactly this shape:

{{
  "reply": "What to tell {owner}.",
  "escalate": null
}}

"escalate" is null, or one short question for {owner}, which pings {owner}: one line with no
background, since {owner} reads it in a ping. Keep "reply" to the report style above.

# Boundaries

- Never spend money, publish or post anything, contact anyone, create accounts or accept terms.
- Don't delete anything that can't be recovered.
- Projects are set up only with the setup command, and only once {owner} has agreed to them.
"""

# The task section for the owner's messages
MESSAGES_SECTION = """\
# Messages

{messages}"""

# The task section for the managers' answers to the agent's questions
ANSWERS_SECTION = """\
# Answers from the managers

You asked these for {owner}. Pass each one on to {owner} in your reply: which project, the question,
and the answer, in a line or two. Don't ask the manager again in this run; if an answer raises
a new question, put it to {owner}.

{answers}"""


# ------------------------------------
# --- Classes
# ------------------------------------

# One run of a top-level agent and what it calls out to
@dataclass(frozen=True, kw_only=True)
class OverseerPass:
    """
    What one run of a top-level agent works with.

    --- Attributes ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    registry
        The platform: its projects, its top-level agents and its time limits.
    agent
        The top-level agent to run. None runs the overseer.
    run
        Runs an agent tool. Replaced in tests.
    lock_dir
        The folder the agent's lock is in.
    overseer_dir
        The overseer's folder; the secretary's sits beside it.
    """

    settings     : Settings
    connection   : sqlite3.Connection
    registry     : Registry
    agent        : Member | None = None
    run          : Callable[..., AgentRun] = run_agent
    lock_dir     : Path = LOCK_DIR
    overseer_dir : Path = OVERSEER_DIR


# ------------------------------------
# --- The digest
# ------------------------------------

# Describe one card for the digest
def format_digest_card(entry: ProjectEntry, card: Card) -> str:
    """
    Return a card as one phrase: its number and title, then who works it and what is set on it.

    --- Arguments ---
    entry
        The card's project, for who works it.
    card
        The card.
    --- Returns ---
        The phrase.
    """

    # Who works it, then what is set
    facts = [get_card_member(entry=entry, card=card).name]
    pull = get_open_pull(card=card)
    if pull is not None:
        facts.append(f"PR #{pull.number} {pull.url}")
    if card.start is not None:
        facts.append(f"starts {card.start}")
    if card.repeat is not None:
        facts.append(f"every {card.repeat}")
    if len(card.repos) > 0:
        facts.append("repos " + ", ".join(card.repos))
    if card.due is not None:
        facts.append(f"due {card.due}")
    number = f"#{card.number} " if card.number is not None else ""
    phrase = f"{number}{card.title} ({', '.join(facts)})"

    # Return output
    return phrase


# Describe one project for the digest
def format_project(
        entry: ProjectEntry,
        board: Board | None,
        *,
        runs: Sequence[RunRecord] = (),
        manager_posts: Sequence[str] = (),
        open_questions: Sequence[OpenQuestion] = (),
        now: datetime | None = None,
    ) -> str:
    """
    Return one project's part of the digest: its team, cards by status, recent runs and its manager's recent
    messages.

    --- Arguments ---
    entry
        The project.
    board
        Its cards, or None if its board could not be read.
    runs
        Its recent runs, newest first.
    manager_posts
        Its manager's recent messages, newest first.
    open_questions
        The questions its manager hasn't taken yet, oldest first.
    now
        The time, for the questions' ages. None reads the clock.
    --- Returns ---
        Markdown.
    """

    # Heading and team
    team = [f"{entry.manager.name} (manager)"]
    team += [f"{member.name} ({member.get_runtime()})" for member in entry.workers]
    team += [f"{member.name} (shared)" for member in entry.shared]
    lines = [
        f"## {entry.project.name} · {'active' if entry.active else 'paused'}",
        f"Channel #{get_channel_name(project_name=entry.project.name)} · Team: {', '.join(team)}",
        "",
    ]

    # Cards by status: the next few to do, and the last few done
    if board is None:
        lines.append("(its board could not be read)")
    else:
        for status in DIGEST_ORDER:
            cards = [card for card in board.cards if card.status == status]
            if status == Status.TODO:
                cards = cards[:DIGEST_TODO]
            if status == Status.DONE:
                cards = cards[-DIGEST_DONE:]
            items = [format_digest_card(entry, card) for card in cards]
            lines.append(f"- **{status}:** " + ("; ".join(items) if len(items) > 0 else "none"))
        n_backlog = len([card for card in board.cards if card.status == Status.BACKLOG])
        lines.append(f"- **Backlog:** {n_backlog} card{'s' if n_backlog != 1 else ''}")

    # Recent runs
    lines += ["", f"Runs in the last {DIGEST_RUN_HOURS} hours (newest first):"]
    for run in runs:
        detail = (run.summary or run.error or "").strip().replace("\n", " ")[:RUN_DETAIL_CHARS]
        model = f" on {run.model}" if run.model else ""
        who = f"{run.worker}{model} · " if run.worker else (f"{run.model} · " if run.model else "")
        lines.append(f"- {run.started_at[:16]} · {who}{run.card_title} · {run.outcome} · {detail}")
    if len(runs) == 0:
        lines.append("- none")

    # The manager's messages
    lines += ["", f"{entry.manager.name}'s recent messages (newest first):"]
    for post in manager_posts:
        lines += ["> " + post[:POST_PREVIEW_CHARS].replace("\n", "\n> "), ""]
    if len(manager_posts) == 0:
        lines.append("- none")

    # The questions still waiting for an answer
    if len(open_questions) > 0:
        when = now if now is not None else datetime.now(UTC)
        lines += ["", "Your open questions:"]
        for question in open_questions:
            age = format_age(question.received_at, now=when)
            quote = question.text.strip()[:QUESTION_QUOTE_CHARS]
            lines.append(f"- #{question.message_id} (asked {age} ago) {quote}")
    text = "\n".join(lines) + "\n"

    # Return output
    return text


# Build the digest of every project
def build_digest(settings: Settings, connection: sqlite3.Connection, registry: Registry, *, now: datetime) -> str:
    """
    Return the all-projects digest: what is paused, the reminders set, then each project, active ones first.
    Reads every project's board and the state store.

    --- Arguments ---
    settings
        Where the board is.
    connection
        Open state database.
    registry
        The platform's projects.
    now
        Time zone aware current time.
    --- Returns ---
        Markdown.
    """

    # What is paused, and the reminders set
    parts = [f"# Every project · {now.astimezone(UTC).isoformat(timespec='minutes')} UTC", ""]
    pauses = list_pauses(connection=connection)
    if len(pauses) > 0:
        parts += ["## Card work paused", ""]
        for row in pauses:
            scope = "Every project" if row["scope"] == PAUSE_ALL else row["scope"]
            reason = f": {row['reason']}" if row["reason"] else ""
            parts.append(f"- {scope}, since {row['since']}{reason}")
        parts.append("")
    holds = list_owner_holds(connection=connection)
    if len(holds) > 0:
        parts += ["## With the owner", ""]
        parts += format_owner_holds(holds, now=now)
        parts.append("")
    reminders = list_reminders(connection=connection)
    if len(reminders) > 0:
        parts += ["## Your reminders", ""]
        parts += [f"- {format_reminder(reminder, timezone=registry.dispatcher.timezone)}" for reminder in reminders]
        parts.append("")

    # One section per project, active ones first
    since = (now - timedelta(hours=DIGEST_RUN_HOURS)).astimezone(UTC).isoformat()
    posts = list_alerts(connection=connection, limit=DIGEST_POSTS_READ)
    for entry in sorted(registry.entries, key=lambda item: not item.active):
        project_name = entry.project.name
        repo = get_project_repo(entry.project)
        board = None
        if repo is not None:
            try:
                board = load_board(get_board_source(settings, repo=repo))
            except (OSError, ValueError, RuntimeError, ToolError):
                board = None
        runs = list_runs(connection=connection, project=project_name, limit=DIGEST_RUNS_READ)
        said = [row["text"] for row in posts if row["project"] == project_name and row["kind"] == KIND_MANAGER_REPLY]
        section = format_project(
            entry,
            board,
            runs=[run for run in runs if run.started_at >= since],
            manager_posts=said[:DIGEST_MANAGER_POSTS],
            open_questions=list_open_questions(connection=connection, project=project_name),
            now=now,
        )
        parts.append(section)
    digest = "\n".join(parts)

    # Return output
    return digest


# ------------------------------------
# --- The prompt
# ------------------------------------

# Build the message that starts a top-level agent's run
def build_overseer_prompt(
        name: str,
        owner: str,
        *,
        messages: Sequence[str] = (),
        answers: Sequence[str] = (),
        handoff_to: str | None = None,
        is_advisor: bool = False,
        python: str = "python",
    ) -> str:
    """
    Return a top-level agent's task message for its waiting messages and the managers' answers.

    --- Arguments ---
    name
        The agent's name.
    owner
        How the agent names the person it works for.
    messages
        The messages to answer.
    answers
        The managers' answers to pass on.
    handoff_to
        The agent it hands over to: the overseer, for the secretary. None leaves the section on handing over out.
    python
        The Python that runs the platform's commands.
    --- Returns ---
        The prompt.
    """

    # The task: answers to pass on, then messages to answer
    tasks = []
    if len(answers) > 0:
        tasks.append(ANSWERS_SECTION.format(owner=owner, answers="\n\n".join(answer.strip() for answer in answers)))
    if len(messages) > 0:
        tasks.append(MESSAGES_SECTION.format(messages="\n\n".join(message.strip() for message in messages)))

    # Fill in the template
    prompt = OVERSEER_TEMPLATE.format(
        name=name,
        owner=owner,
        advisor=ADVISOR_SECTION.format(owner=owner) if is_advisor else "",
        report_style=get_report_style(owner=owner),
        channel=get_channel_name(project_name=name),
        task="\n\n".join(tasks),
        digest=DIGEST_RELATIVE,
        notes=NOTES_RELATIVE,
        cli=f"{python} -m {BOARD_COMMAND}",
        run_check=f"{python} -m {CHECK_COMMAND}",
        new_project=f"{python} -m {NEW_PROJECT_COMMAND}",
        grant_access=f"{python} -m {GRANT_ACCESS_COMMAND}",
        outcome=OUTCOME_RELATIVE,
    )
    if handoff_to is not None:
        prompt += HANDOFF_SECTION.format(overseer=handoff_to, owner=owner)

    # Return output
    return prompt


# Say what started a run, from the messages it works on
def get_overseer_trigger(messages: Sequence[PendingMessage]) -> str:
    """
    Return what started a top-level agent's run: the daily update, the monthly review, a due reminder, or else a
    message (the owner's or a manager's answer).

    --- Arguments ---
    messages
        The messages the run works on.
    --- Returns ---
        One of the TRIGGER_* kinds.
    """

    # The scheduled requests come first
    trigger = TRIGGER_MESSAGE
    if any(message.text == DAILY_UPDATE_TEXT for message in messages):
        trigger = TRIGGER_DAILY
    elif any(message.text == MONTHLY_REVIEW_TEXT for message in messages):
        trigger = TRIGGER_MONTHLY
    elif any(message.kind == MESSAGE_REMINDER for message in messages):
        trigger = TRIGGER_REMINDER

    # Return output
    return trigger


# ------------------------------------
# --- The two top-level agents
# ------------------------------------

# Tell the overseer from the secretary
def is_overseer(registry: Registry, member: Member) -> bool:
    """Return True if the member is the platform's overseer (or the platform has none to tell it from)."""
    return registry.overseer is None or member.name == registry.overseer.name


# Tell the advisor, a copy of the overseer on the most capable model, from the others
def is_advisor(registry: Registry, member: Member) -> bool:
    """Return True if the member is the platform's advisor."""
    return registry.advisor is not None and member.name == registry.advisor.name


# Tell the secretary, the only top agent that hands work over to the overseer
def hands_over(registry: Registry, member: Member) -> bool:
    """Return True if the member is the platform's secretary, which passes what is beyond routine admin on."""
    return registry.secretary is not None and member.name == registry.secretary.name


# Name the session a top-level agent's run resumes
def get_session_key(registry: Registry, member: Member) -> str:
    """
    Return the name a top-level agent's session is kept under. The secretary's has its own, so the two never
    share a session.

    --- Arguments ---
    registry
        The platform, for which agent is the overseer.
    member
        The top-level agent.
    --- Returns ---
        The session's name.
    """

    # The overseer's is the plain one
    session_key = member.agent + SESSION_SUFFIX
    if not is_overseer(registry, member):
        session_key += f":{member.name.lower()}"

    # Return output
    return session_key


# Find the folder a top-level agent works in
def get_top_agent_folder(registry: Registry, member: Member, *, overseer_dir: Path = OVERSEER_DIR) -> Path:
    """
    Return a top-level agent's folder, where its notes, digest and outcome file are.

    --- Arguments ---
    registry
        The platform, for which agent is the overseer.
    member
        The top-level agent.
    overseer_dir
        The overseer's folder.
    --- Returns ---
        The overseer's folder, or the secretary's beside it.
    """

    # The secretary's sits beside the overseer's
    folder = overseer_dir if is_overseer(registry, member) else overseer_dir.parent / member.name.lower()

    # Return output
    return folder


# Queue the secretary's hand-over for the overseer
def hand_over(
        connection: sqlite3.Connection,
        registry: Registry,
        member: Member,
        outcome: ManagerOutcome,
        *,
        run_id: int,
    ) -> bool:
    """
    Queue what the secretary hands over for the overseer to act on, once per run. The overseer's own hand-over is
    ignored, so the two never pass work back and forth. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its overseer.
    member
        The top-level agent whose run ended.
    outcome
        What the run reported.
    run_id
        The run, so its hand-over is queued once.
    --- Returns ---
        True if it was queued just now.
    """

    # Only the secretary hands over, and only to an overseer
    if outcome.handoff is None or registry.overseer is None or not hands_over(registry, member):
        return False

    # Queue it for the overseer
    message_id = add_message(
        connection,
        registry.overseer.name,
        f"From {member.name}, handing over: {outcome.handoff}",
        kind=MESSAGE_RELAYED,
        source_ref=f"handoff:{member.name}:{run_id}",
    )
    is_queued = message_id is not None

    # Return output
    return is_queued


# ------------------------------------
# --- One run
# ------------------------------------

# Run a top-level agent on its waiting messages, with its lock held
def oversee_once(work: OverseerPass, member: Member) -> str:
    """
    One run of a top-level agent, with its lock held: write the digest, run the agent on its waiting messages,
    and post its reply and any escalation. Writes to the agent's folder and the state store.

    --- Arguments ---
    work
        The run.
    member
        The top-level agent.
    --- Returns ---
        One line saying what happened, for logs.
    """

    # Anything to answer?
    connection, registry = work.connection, work.registry
    timezone = registry.dispatcher.timezone
    messages = list_pending_messages(connection=connection, project=member.name)
    if len(messages) == 0:
        return f"{member.name}: no messages"

    # Its account on a usage limit: wait for the reset, which everyone on the account shares
    account = member.get_account()
    until = check_limit(connection=connection, account=account, now=datetime.now(UTC))
    if until is not None:
        tell_limited(
            connection,
            member.name,
            until,
            timezone,
            messages=messages,
            since=get_limit_since(connection=connection, account=account),
            speaker=member.name,
        )
        when = format_reset(until=until, now=datetime.now(UTC), timezone=timezone)
        return f"{member.name}: waits for its usage limit, until {when}"

    # Its folder, its notes and the digest
    folder = get_top_agent_folder(registry, member, overseer_dir=work.overseer_dir)
    outcome_path = folder / OUTCOME_RELATIVE
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    outcome_path.unlink(missing_ok=True)
    if not (folder / NOTES_RELATIVE).exists():
        (folder / NOTES_RELATIVE).write_text(f"# {member.name}'s notes\n")
    digest = build_digest(work.settings, connection, registry, now=datetime.now(UTC))
    (folder / DIGEST_RELATIVE).write_text(digest)

    # The task message: answers to pass on, and messages to answer
    answers = [message.text for message in messages if message.kind == MESSAGE_ANSWER]
    others = [message.text for message in messages if message.kind != MESSAGE_ANSWER]
    has_handoff = registry.overseer is not None and hands_over(registry, member)
    prompt = build_overseer_prompt(
        member.name,
        registry.owner,
        messages=others,
        answers=answers,
        handoff_to=registry.overseer.name if registry.overseer is not None and has_handoff else None,
        is_advisor=is_advisor(registry, member),
        python=sys.executable,
    )
    if member.instructions != "":
        prompt += f"\n# Your own instructions\n\n{member.instructions}\n"

    # Its commits are the platform's; the board command knows who runs it, and a run with only answers to pass
    # on can't ask a manager anything
    login = get_git_login(work.settings)
    environment = get_identity_environment(get_identity(work.settings.forge), role=ROLE_OVERSEER)
    environment[TOP_AGENT_VARIABLE] = member.name
    if len(others) == 0:
        environment[NO_ASK_VARIABLE] = "1"

    # Run the agent in its own session, with the machine's access
    session_key = get_session_key(registry, member)
    member_run = run_member(
        connection,
        member,
        folder,
        prompt,
        project_name=member.name,
        session_key=session_key,
        session=get_live_session(connection=connection, project=member.name, agent=session_key),
        card_id=MANAGER_RUN_CARD,
        card_title="Overseer",
        trigger_kind=get_overseer_trigger(messages),
        timeout_seconds=registry.dispatcher.run_time_limit_minutes * 60.0,
        timezone=timezone,
        is_sandboxed=False,
        forge_token=login.token if login is not None else None,
        environment=environment,
        run=work.run,
    )
    run_id = member_run.run_id

    # A usage limit: keep the messages queued for the next cycles, and say so once
    if member_run.agent.is_limited:
        hold_limited_run(
            connection,
            member_run,
            account,
            project_name=member.name,
            timezone=timezone,
            messages=messages,
            speaker=member.name,
        )
        return f"{member.name}: run #{run_id} hit the usage limit; messages kept"
    clear_limit(connection=connection, account=account)

    # Read the outcome and record the run
    outcome = None
    error = member_run.agent.error
    if error is None:
        try:
            outcome = parse_manager_outcome(json.loads(outcome_path.read_text()))
        except (OSError, ValueError) as caught:
            error = f"Run finished without a valid outcome: {caught}"
    finish_member_run(
        connection,
        member_run,
        outcome_name=OUTCOME_REPLIED if outcome is not None else OUTCOME_FAILED,
        summary=outcome.reply if outcome is not None else None,
        error=error,
    )
    mark_messages_consumed(connection=connection, message_ids=[message.message_id for message in messages])

    # A failed run says so in the agent's channel
    if outcome is None:
        add_alert(
            connection,
            member.name,
            KIND_OVERSEER_REPLY,
            f"Sorry, I couldn't finish that: {error}",
            speaker=member.name,
        )
        return f"{member.name}: run #{run_id} failed: {error}"

    # Post the reply, pass the secretary's hand-over to the overseer, and ping the owner for an escalation
    add_alert(connection, member.name, KIND_OVERSEER_REPLY, outcome.reply, speaker=member.name)
    is_handed = hand_over(connection, registry, member, outcome, run_id=run_id)
    if outcome.escalate is not None:
        add_alert(connection, member.name, KIND_NEEDS_OWNER, f"{member.name} asks: {outcome.escalate}")

    # Summarize
    line = f"{member.name}: run #{run_id} replied"
    line += "; escalated" if outcome.escalate is not None else ""
    line += "; handed over" if is_handed else ""

    # Return output
    return line


# Run a top-level agent once
def run_overseer(work: OverseerPass) -> str:
    """
    One run of a top-level agent (the overseer, unless the run names the secretary): answer its waiting messages,
    and post the reply and any escalation. One run per agent at a time. Writes to the agent's folder and the
    state store.

    --- Arguments ---
    work
        The run: the platform and what it calls out to.
    --- Returns ---
        One line saying what happened, for logs.
    """

    # Take the agent's lock, if the platform has an overseer
    member = work.agent if work.agent is not None else work.registry.overseer
    if member is None:
        return "the platform has no overseer"
    lock_file = try_lock_top_agent(member.name, lock_dir=work.lock_dir)
    if lock_file is None:
        return f"{member.name}: already running"

    # Run, then let go of the lock
    try:
        line = oversee_once(work, member)
    finally:
        lock_file.close()

    # Return output
    return line


# ------------------------------------
# --- Scheduled requests
# ------------------------------------

# Queue the daily update, once a day
def request_daily_update(connection: sqlite3.Connection, registry: Registry, *, now: datetime) -> bool:
    """
    Queue today's daily update, for the secretary when there is one (else the overseer). Writes to the state
    store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its top-level agents and time zone.
    now
        Time zone aware current time.
    --- Returns ---
        True if it was queued just now.
    """

    # Nobody to ask without a top-level agent
    reader = registry.daily_agent()
    if reader is None:
        return False

    # One per local day
    local = now.astimezone(ZoneInfo(registry.dispatcher.timezone))
    message_id = add_message(
        connection,
        reader.name,
        DAILY_UPDATE_TEXT,
        source_ref=DAILY_UPDATE_REF.format(date=local.date()),
    )
    is_queued = message_id is not None

    # Return output
    return is_queued


# Find the first workday of a month
def get_first_workday(year: int, month: int) -> date:
    """
    Return the first weekday (Monday to Friday) of a month. Holidays are not known.

    --- Arguments ---
    year
        The year.
    month
        The month, 1 to 12.
    --- Returns ---
        The day.
    """

    # Step past a weekend
    day = date(year, month, 1)
    while day.weekday() >= 5:
        day += timedelta(days=1)

    # Return output
    return day


# Queue the overseer's monthly review on the first workday of each month, once
def request_monthly_review(connection: sqlite3.Connection, registry: Registry, *, now: datetime) -> bool:
    """
    Queue the monthly review for the overseer if today is the first workday of the month in the dispatcher's time
    zone. The review is always the overseer's, whichever agents exist. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its overseer and time zone.
    now
        Time zone aware current time.
    --- Returns ---
        True if it was queued just now.
    """

    # Only on the first workday, and only with an overseer
    local = now.astimezone(ZoneInfo(registry.dispatcher.timezone))
    if registry.overseer is None or local.date() != get_first_workday(local.year, local.month):
        return False

    # One per month
    message_id = add_message(
        connection,
        registry.overseer.name,
        MONTHLY_REVIEW_TEXT,
        source_ref=MONTHLY_REVIEW_REF.format(month=f"{local.year:04d}-{local.month:02d}"),
    )
    is_queued = message_id is not None

    # Return output
    return is_queued


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs a scripted agent with a memory board and forge and a temporary state store."""

    # Import test tools
    import tempfile
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.holds import set_pause
    from simplesoftwarefactory.state.messages import OpenQuestion, PendingMessage
    from simplesoftwarefactory.state.reminders import add_reminder
    from simplesoftwarefactory.state.runs import OUTCOME_LIMITED
    from simplesoftwarefactory.agents.engines.memory import MemoryAgent, MemoryStep
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import Board, BoardSource, Card, PullRef, PullState
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.datatypes.runs import AgentRun
    from simplesoftwarefactory.roles.run import ROLE_VARIABLE

    # One project's part of the digest: team, cards by status, runs and manager messages
    entry = ProjectEntry(
        project=Project(name="Bird Notes", folder=Path("/tmp/x"), board_number=7, owner="Ada", repo="ada/facts"),
        active=True,
        daily_cap=1,
        manager=Member(name="Birdwatcher", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Scribbler", agent=AGENT_QWEN_CODE)],
    )
    cards = [
        Card(
            card_id="I_1",
            title="December 8, 2026",
            status=Status.REVIEW,
            number=13,
            done_when="x",
            pulls=(PullRef(number=14, state=PullState.OPEN, url="u14"),),
        ),
        Card(
            card_id="I_2",
            title="Daily fact",
            status=Status.TODO,
            done_when="x",
            start="2026-12-01T07:00:00-07:00",
            repeat="1d",
        ),
    ]
    board = Board(source=BoardSource(engine="memory"), title="Facts", cards=cards)
    text = format_project(entry, board, manager_posts=["**Weekly standup**\nAll good."])
    assert text.startswith("## Bird Notes · active")
    assert "Team: Birdwatcher (manager), Scribbler (qwen_code on local)" in text
    assert "**Review:** #13 December 8, 2026 (Scribbler, PR #14 u14)" in text
    assert "starts 2026-12-01T07:00:00-07:00, every 1d" in text
    assert "> **Weekly standup**\n> All good." in text and "- **Backlog:** 0 cards" in text
    assert "(its board could not be read)" in format_project(entry, None)

    # The digest lists the open questions with their age
    asked = OpenQuestion(message_id=12, project="Bird Notes", text="Ready?", received_at="2026-11-25T13:20:00+00:00")
    noon = datetime(2026, 11, 25, 14, 0, tzinfo=UTC)
    text_open = format_project(entry, None, open_questions=[asked], now=noon)
    assert "Your open questions:\n- #12 (asked 40 min ago) Ready?" in text_open
    assert "Your open questions" not in text

    # The prompt carries the messages, the channel and the platform's commands
    prompt = build_overseer_prompt("Overseer", "Ada", messages=["Ada: how is everything?"])
    assert prompt.startswith("You are Overseer") and "#overseer" in prompt
    assert "Ada: how is everything?" in prompt and f"python -m {NEW_PROJECT_COMMAND} --name" in prompt
    assert "tell-manager" in prompt and "ask-manager" in prompt
    assert "reset it with `reset-session --worker NAME`" in prompt
    assert f"python -m {CHECK_COMMAND}" in prompt and "project/checks.toml" in prompt
    assert f"python -m {GRANT_ACCESS_COMMAND} --repo owner/name" in prompt and "--other-repo" in prompt
    assert f'python -m {BOARD_COMMAND} --project "NAME" list' in prompt
    assert "# Messages" in prompt and "# Answers from the managers" not in prompt

    # The prompt names no chat, forge or agent product: those belong to the engines
    for product in ("Discord", "GitHub", "Claude", "crontab"):
        assert product not in prompt, product
        assert product not in MONTHLY_REVIEW_TEXT + DAILY_UPDATE_TEXT, product

    # Answers to pass on get their own section; with only answers there are no messages
    prompt_answers = build_overseer_prompt("Overseer", "Ada", answers=["Birdwatcher (Bird Notes) answers: Yes."])
    assert "# Answers from the managers" in prompt_answers and "# Messages" not in prompt_answers
    assert "Birdwatcher (Bird Notes) answers: Yes." in prompt_answers

    # The handing-over section is in the secretary's prompt, and not the overseer's
    prompt_secretary = build_overseer_prompt("Secretary", "Ada", messages=["Hi"], handoff_to="Overseer")
    assert "# Handing over" in prompt_secretary and "Overseer, the overseer" in prompt_secretary
    assert "# Handing over" not in prompt
    assert "# Your role: the advisor" not in prompt
    prompt_advisor = build_overseer_prompt("Advisor", "Ada", messages=["Hi"], is_advisor=True)
    assert "# Your role: the advisor" in prompt_advisor and "Ada decides" in prompt_advisor
    assert "Ada decides" not in prompt
    assert "# Handing over" not in prompt_advisor
    assert "# How to report" in prompt and "Report to Ada as a short bullet list" in prompt
    assert "Daily update: post today's overview as a bullet list" in DAILY_UPDATE_TEXT

    # A run is classed by what it works on: the daily update, a reminder, else a message
    def make_pending(text_pending: str, kind: str | None) -> PendingMessage:
        return PendingMessage(message_id=1, text=text_pending, card_item_id=None, kind=kind)
    assert get_overseer_trigger([make_pending("Hi", None)]) == TRIGGER_MESSAGE
    assert get_overseer_trigger([make_pending("Hi", MESSAGE_ANSWER)]) == TRIGGER_MESSAGE
    assert get_overseer_trigger([make_pending("Due", MESSAGE_REMINDER)]) == TRIGGER_REMINDER
    assert get_overseer_trigger([make_pending(DAILY_UPDATE_TEXT, None)]) == TRIGGER_DAILY
    assert get_overseer_trigger([make_pending(MONTHLY_REVIEW_TEXT, None)]) == TRIGGER_MONTHLY

    # The platform: an overseer alone, and one with a secretary
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    overseer = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    secretary = Member(name="Secretary", agent=AGENT_CLAUDE_CODE, model="haiku", instructions="Be brief.")
    registry = Registry(dispatcher=dispatcher, entries=[entry], overseer=overseer, owner="Ada")
    registry_pair = Registry(
        dispatcher=dispatcher,
        entries=[entry],
        overseer=overseer,
        secretary=secretary,
        owner="Ada",
    )
    advisor = Member(name="Advisor", agent=AGENT_CLAUDE_CODE, model="fable", effort="high")
    registry_advisor = Registry(
        dispatcher=dispatcher,
        entries=[entry],
        overseer=overseer,
        secretary=secretary,
        advisor=advisor,
        owner="Ada",
    )
    assert get_session_key(registry_advisor, advisor) == AGENT_CLAUDE_CODE + SESSION_SUFFIX + ":advisor"
    assert get_top_agent_folder(registry_advisor, advisor) == OVERSEER_DIR.parent / "advisor"
    assert [agent.name for agent in registry_advisor.top_agents()] == ["Overseer", "Secretary", "Advisor"]

    # The secretary has its own session and folder; the overseer's stay as they were
    assert get_session_key(registry_pair, overseer) == AGENT_CLAUDE_CODE + SESSION_SUFFIX
    assert get_session_key(registry_pair, secretary) == AGENT_CLAUDE_CODE + SESSION_SUFFIX + ":secretary"
    assert get_top_agent_folder(registry_pair, overseer) == OVERSEER_DIR
    assert get_top_agent_folder(registry_pair, secretary) == OVERSEER_DIR.parent / "secretary"

    # The daily update is queued once a day, and the monthly review once on the first workday of the month.
    # 2027-01-01 is a Friday; 2027-05-01 a Saturday, so 05-03 is the first workday; 2027-08-01 a Sunday.
    assert get_first_workday(2027, 1) == date(2027, 1, 1)
    assert get_first_workday(2027, 5) == date(2027, 5, 3)
    assert get_first_workday(2027, 8) == date(2027, 8, 2)
    with tempfile.TemporaryDirectory() as folder_text:
        connection = open_state(db_path=Path(folder_text) / "state.db")
        assert request_daily_update(connection, registry, now=noon)
        assert not request_daily_update(connection, registry, now=noon + timedelta(hours=2))
        assert request_daily_update(connection, registry, now=noon + timedelta(days=1))
        def queue_monthly(year: int, month: int, day: int) -> bool:
            return request_monthly_review(connection, registry, now=datetime(year, month, day, 14, 0, tzinfo=UTC))
        assert queue_monthly(2027, 1, 1) and not queue_monthly(2027, 1, 1)
        assert not queue_monthly(2027, 1, 2)
        assert not queue_monthly(2027, 5, 1) and not queue_monthly(2027, 5, 2)
        assert queue_monthly(2027, 5, 3) and not queue_monthly(2027, 5, 3)
        assert not queue_monthly(2027, 8, 1) and queue_monthly(2027, 8, 2)
        waiting = list_pending_messages(connection=connection, project="Overseer")
        assert len([each for each in waiting if each.text == MONTHLY_REVIEW_TEXT]) == 3
        connection.close()

    # With a secretary the daily update is the secretary's, and a hand-over reaches the overseer once
    with tempfile.TemporaryDirectory() as folder_text:
        connection = open_state(db_path=Path(folder_text) / "state.db")
        assert request_daily_update(connection, registry_pair, now=noon)
        assert not request_daily_update(connection, registry_pair, now=noon)
        waiting = list_pending_messages(connection=connection, project="Secretary")
        assert [each.text for each in waiting] == [DAILY_UPDATE_TEXT]
        assert list_pending_messages(connection=connection, project="Overseer") == []
        handed = ManagerOutcome(reply="Passing it on.", escalate=None, handoff="The Acme invoice needs a decision.")
        assert hand_over(connection, registry_pair, secretary, handed, run_id=5)
        assert not hand_over(connection, registry_pair, secretary, handed, run_id=5)
        waiting = list_pending_messages(connection=connection, project="Overseer")
        assert [each.text for each in waiting] == ["From Secretary, handing over: The Acme invoice needs a decision."]
        assert not hand_over(connection, registry_pair, overseer, handed, run_id=6)
        routine = ManagerOutcome(reply="Fine.", escalate=None)
        assert not hand_over(connection, registry_pair, secretary, routine, run_id=7)
        connection.close()

    # Whole runs: a memory board and forge, and a scripted agent
    script = MemoryAgent()
    def run_scripted(folder_run: Path, prompt_run: str, *, engine: str, **options: object) -> AgentRun:
        return run_agent(folder_run, prompt_run, engine="memory", store=script, **options)  # type: ignore[arg-type]
    def make_step(payload: Dict[str, Any]) -> MemoryStep:
        return MemoryStep(files={str(OUTCOME_RELATIVE): json.dumps(payload)})
    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        settings = Settings(
            board=BoardSource(engine="memory", options={OPTION_STORE: MemoryBoard(cards=cards)}),
            forge=ForgeSource(engine="memory", options={OPTION_FORGE_STORE: MemoryForge()}),
            chat=ChatSource(engine="memory"),
            checks="local",
        )
        connection = open_state(db_path=root / "state.db")
        def make_pass(platform: Registry, agent: Member | None = None) -> OverseerPass:
            work = OverseerPass(
                settings=settings,
                connection=connection,
                registry=platform,
                agent=agent,
                run=run_scripted,
                lock_dir=root / "locks",
                overseer_dir=root / "overseer",
            )
            return work
        def list_posts() -> List[Tuple[str, str, str | None, str]]:
            rows = list_unsent_alerts(connection=connection)
            return [(row["project"], row["kind"], row["speaker"], row["text"]) for row in rows]

        # Nothing waiting: no run; no overseer: nothing to run
        assert run_overseer(make_pass(registry)) == "Overseer: no messages"
        nobody = Registry(dispatcher=dispatcher, entries=[entry])
        assert run_overseer(make_pass(nobody)) == "the platform has no overseer"
        assert len(script.calls) == 0

        # The owner's message: the digest is written, the agent runs with the machine's access as the overseer,
        # and its reply and escalation are posted under its name
        set_pause(connection=connection, scope="Bird Notes", reason="pruning")
        add_reminder(connection=connection, text="Standup check", at=datetime.now(UTC) + timedelta(days=1))
        add_message(connection, "Overseer", "Ada: how is everything?")
        script.steps.append(make_step({"reply": "All moving.", "escalate": "Renew the domain?"}))
        assert run_overseer(make_pass(registry)) == "Overseer: run #1 replied; escalated"
        digest = (root / "overseer" / DIGEST_RELATIVE).read_text()
        assert digest.startswith("# Every project · ") and "## Bird Notes · active" in digest
        assert "- Bird Notes, since " in digest and ": pruning" in digest
        assert "## Your reminders" in digest and "Standup check" in digest
        assert "**Review:** #13 December 8, 2026" in digest
        assert (root / "overseer" / NOTES_RELATIVE).read_text() == "# Overseer's notes\n"
        call = script.calls[-1]
        assert call.folder == root / "overseer" and not call.is_sandboxed and call.session_ref is None
        assert "Ada: how is everything?" in call.prompt and "# Handing over" not in call.prompt
        assert call.environment is not None
        assert call.environment[ROLE_VARIABLE] == ROLE_OVERSEER and call.environment[TOP_AGENT_VARIABLE] == "Overseer"
        assert NO_ASK_VARIABLE not in call.environment and "GIT_AUTHOR_NAME" in call.environment
        assert list_posts() == [
            ("Overseer", KIND_OVERSEER_REPLY, "Overseer", "All moving."),
            ("Overseer", KIND_NEEDS_OWNER, None, "Overseer asks: Renew the domain?"),
        ]
        assert list_pending_messages(connection=connection, project="Overseer") == []
        run_first = list_runs(connection=connection, project="Overseer")[0]
        assert (run_first.outcome, run_first.summary, run_first.worker) == (OUTCOME_REPLIED, "All moving.", "Overseer")

        # A run with only answers to pass on resumes the session, and may not ask a manager
        add_message(connection, "Overseer", "Birdwatcher (Bird Notes) answers: Yes.", kind=MESSAGE_ANSWER, reply_to=3)
        script.steps.append(make_step({"reply": "Birdwatcher says yes.", "escalate": None}))
        assert run_overseer(make_pass(registry)) == "Overseer: run #2 replied"
        call = script.calls[-1]
        assert call.session_ref is not None and call.environment is not None
        assert call.environment[NO_ASK_VARIABLE] == "1"
        assert "# Answers from the managers" in call.prompt and "# Messages" not in call.prompt

        # A run without a valid outcome says so, and its messages are not asked again
        add_message(connection, "Overseer", "Ada: and now?")
        script.steps.append(MemoryStep())
        line = run_overseer(make_pass(registry))
        assert line.startswith("Overseer: run #3 failed: Run finished without a valid outcome")
        assert list_posts()[-1][3].startswith("Sorry, I couldn't finish that: Run finished without a valid outcome")
        assert list_pending_messages(connection=connection, project="Overseer") == []
        assert list_runs(connection=connection, project="Overseer")[0].outcome == OUTCOME_FAILED

        # The secretary runs like the overseer, in its own folder and session, and its hand-over goes to the overseer
        add_message(connection, "Secretary", "Ada: the Acme invoice came.")
        script.steps.append(make_step({"reply": "Passing it on.", "escalate": None, "handoff": "Decide on Acme."}))
        line = run_overseer(make_pass(registry_pair, secretary))
        assert line == "Secretary: run #4 replied; handed over"
        call = script.calls[-1]
        assert call.folder == root / "secretary" and call.session_ref is None and call.model == "haiku"
        assert "# Handing over" in call.prompt and call.prompt.endswith("# Your own instructions\n\nBe brief.\n")
        assert call.environment is not None and call.environment[TOP_AGENT_VARIABLE] == "Secretary"
        assert list_posts()[-1] == ("Secretary", KIND_OVERSEER_REPLY, "Secretary", "Passing it on.")
        waiting = list_pending_messages(connection=connection, project="Overseer")
        assert [each.text for each in waiting] == ["From Secretary, handing over: Decide on Acme."]

        # The advisor is a copy of the overseer on Fable at high effort: its own folder and session, and it hands
        # nothing over, so the overseer's queue is as it was
        before_advisor = len(list_pending_messages(connection=connection, project="Overseer"))
        add_message(connection, "Advisor", "Ada: should we split the Acme account?")
        script.steps.append(make_step({"reply": "Split it. Two accounts are easier to audit.", "escalate": None,
                                       "handoff": "Decide on Acme."}))
        line = run_overseer(make_pass(registry_advisor, advisor))
        assert line.startswith("Advisor: run #") and "replied" in line and "handed over" not in line
        call = script.calls[-1]
        assert call.model == "fable" and call.effort == "high" and call.session_ref is None
        assert call.folder == root / "advisor" and "# Your role: the advisor" in call.prompt
        assert "# Handing over" not in call.prompt
        reply_text = "Split it. Two accounts are easier to audit."
        assert list_posts()[-1] == ("Advisor", KIND_OVERSEER_REPLY, "Advisor", reply_text)
        assert len(list_pending_messages(connection=connection, project="Overseer")) == before_advisor

        # A usage limit keeps the messages queued, says so once, and holds the next run without starting it
        script.steps.append(MemoryStep(run=AgentRun(is_limited=True, error="You've hit your limit")))
        line = run_overseer(make_pass(registry_pair))
        assert line == "Overseer: run #6 hit the usage limit; messages kept"
        assert list_runs(connection=connection, project="Overseer")[0].outcome == OUTCOME_LIMITED
        assert len(list_pending_messages(connection=connection, project="Overseer")) == 1
        n_calls = len(script.calls)
        assert run_overseer(make_pass(registry_pair)).startswith("Overseer: waits for its usage limit, until ")
        assert len(script.calls) == n_calls

        # One run per agent at a time
        lock_file = try_lock_top_agent("Overseer", lock_dir=root / "locks")
        assert lock_file is not None
        assert run_overseer(make_pass(registry_pair)) == "Overseer: already running"
        lock_file.close()
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
