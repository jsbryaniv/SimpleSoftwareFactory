# Documentation
"""
Overseer

The platform's overseer: one agent above every project's manager. She keeps track of every
project's overall status, so the owner can ask her how things are going without asking each
manager; she relays the owner's instructions to the managers; and she sets up new projects. She
never works cards herself, and the owner still talks to each manager for a project's details.

An overseer run starts when the owner writes in her Discord channel (#overseer), and once each
morning for her daily update:
1. She works in her own folder under the state directory (not a repo), where she keeps her own
   notes (notes.md) across runs, beside her persistent session.
2. Before each run the platform writes a digest of every project (digest.md): its team, its
   cards by status, its open pull requests, recent runs, and its manager's recent messages.
3. She runs with the permissions of a regular Claude Code session, with GitHub as the bot, like
   the managers. She changes any project's cards with scripts/board_cli.py, relays instructions
   with its `tell-manager` command, and sets up projects with scripts/new_project.py.
4. She ends with the managers' outcome file: a reply, posted in her channel under her name, and
   optionally a question she escalates to the owner, which pings #needs-you.
5. She can ask a manager a question (`ask-manager`, through ask_manager below). The manager's
   answer comes back to her as a message, which starts another run, and she passes it on to
   The owner in her reply. Loops are stopped here: a manager can't ask, a run with only answers to
   pass on can't ask, each project has one open question at a time and a few a day, and a
   question unanswered for an hour gets her one "not answered yet" notice.

6. She keeps her own reminders (check-ins, follow-ups) with the board command's
   `remind-overseer`, `reminders` and `cancel-reminder` (set_reminder below). The dispatcher's
   cycle fires each due reminder once (fire_reminders), as a message marked as a reminder,
   which starts her run like one from the owner. A repeating one comes back every interval until its
   end or until it is cancelled; a missed cycle fires it once, not once per missed time.

Her messages and posts are stored under her name in place of a project's.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import List
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.projects import Member
    from simplesoftwarefactory.registry import ProjectEntry, Registry

# Regular imports
import os
import sys
import json
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import date, datetime, timedelta, UTC

# Local imports
from simplesoftwarefactory.state.alerts import add_alert, list_alerts, list_unsent_alerts
from simplesoftwarefactory.state.holds import PAUSE_ALL, list_pauses
from simplesoftwarefactory.state.messages import MESSAGE_ANSWER, MESSAGE_QUESTION, MESSAGE_RELAYED, MESSAGE_REMINDER
from simplesoftwarefactory.state.messages import OpenQuestion, PendingMessage, add_message, count_questions_since
from simplesoftwarefactory.state.messages import get_question_asker, list_open_questions, list_pending_messages
from simplesoftwarefactory.state.messages import mark_messages_consumed
from simplesoftwarefactory.state.reminders import Reminder, add_reminder, cancel_reminder, get_reminder
from simplesoftwarefactory.state.reminders import list_due_reminders, list_reminders, mark_reminder_fired
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_FAILED, OUTCOME_LIMITED, RunFinish, RunRecord
from simplesoftwarefactory.state.runs import TRIGGER_DAILY, TRIGGER_MESSAGE, TRIGGER_MONTHLY, TRIGGER_REMINDER
from simplesoftwarefactory.state.runs import finish_run, list_runs, start_run
from simplesoftwarefactory.state.sessions import get_live_session, retire_session, save_session
from simplesoftwarefactory.state.store import STATE_HOME, open_state
from simplesoftwarefactory import usage_limits
from simplesoftwarefactory.settings import REPO_ROOT
from simplesoftwarefactory.outcome import OutcomeError
from simplesoftwarefactory.git_sync import get_github_repo
from simplesoftwarefactory.board.engines.github_projects.api import Board, STATUS_BACKLOG, STATUS_DONE, STATUS_TODO
from simplesoftwarefactory.board.engines.github_projects.api import load_board
from simplesoftwarefactory.board.engines.github_projects.api import get_open_pull
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_MERGE
from simplesoftwarefactory.posts import KIND_MANAGER_REPLY, KIND_NEEDS_OWNER, KIND_OVERSEER_REPLY
from simplesoftwarefactory.posts import KIND_ASKED, get_channel_name
from simplesoftwarefactory.dispatcher import fetch_commit_author, get_card_member, try_lock_project
from simplesoftwarefactory.manager import MANAGER_RUNNERS, OUTCOME_REPLIED, tell_limited
from simplesoftwarefactory.manager import QUESTION_QUOTE_CHARS, ROLE_MANAGER, ROLE_VARIABLE
from simplesoftwarefactory.manager import ManagerOutcome, parse_manager_outcome
from simplesoftwarefactory.schedule import format_time, get_next_start, parse_interval, parse_time


# ------------------------------------
# --- Constants
# ------------------------------------

# Her folder, her notes, the digest and her outcome file
OVERSEER_DIR     = STATE_HOME / "simplesoftwarefactory" / "overseer"
NOTES_RELATIVE   = Path("notes.md")
DIGEST_RELATIVE  = Path("digest.md")
OUTCOME_RELATIVE = Path(".cache/agent/overseer.json")

# The session key her session is stored under
SESSION_SUFFIX = ":overseer"

# The environment variable that names the top agent a run is for (the overseer, or the secretary),
# so the board command knows who is asking or telling
TOP_AGENT_VARIABLE = "SSF_TOP_AGENT"

# The platform's commands she runs
BOARD_CLI   = REPO_ROOT / "scripts" / "board_cli.py"
NEW_PROJECT = REPO_ROOT / "scripts" / "new_project.py"
RUN_CHECK   = REPO_ROOT / "scripts" / "run_check.py"
GRANT_ACCESS = REPO_ROOT / "scripts" / "grant_access.py"

# How much of each project the digest shows
DIGEST_TODO = 5
DIGEST_DONE = 5
DIGEST_RUN_HOURS = 48
DIGEST_MANAGER_POSTS = 3
POST_PREVIEW = 600

# Who runs the board command, and the variable that stops a run with only answers from asking
ROLE_OVERSEER   = "overseer"
NO_ASK_VARIABLE = "SSF_NO_ASK"

# The shortest interval a reminder may repeat at (the dispatcher's cycle)
REMINDER_MIN_EVERY = timedelta(minutes=15)

# How far in the past a reminder may be set (a typo, not a wish to fire now)
REMINDER_PAST_GRACE = timedelta(minutes=5)

# Limits on her questions to each project's manager
MAX_OPEN_QUESTIONS  = 1
QUESTIONS_PER_DAY   = 5
QUESTION_LATE_AFTER = timedelta(hours=1)

# The message that asks for her daily update (one per day, keyed by the date)
DAILY_UPDATE_TEXT = (
    "Daily update: post today's overview of every project: what moved since "
    "yesterday, what is next, what is waiting on the owner (reviews and questions), and anything "
    "stuck. Keep it short: a line or two per project, active projects first."
)
DAILY_UPDATE_REF = "overseer-daily-{date}"

# The message that asks for her monthly review, on the first workday of each month (once per
# month, keyed by the month it is queued in). It reviews the month that just ended.
MONTHLY_REVIEW_TEXT = (
    "Monthly review: step back from the day-to-day and look at the month that just ended. For "
    "each project: what shipped, what stalled, and why (its board, recent runs and roadmap). Then "
    "usage by role for the month (run scripts/usage_report.py) and anything unusual in it. Then "
    "proposals for Shep: pivots, projects to pause or prune, model promotions or demotions. End "
    "with anything waiting on Shep. Keep your post in #overseer short, and write the full review "
    "to reviews/YYYY-MM.md in your folder, where YYYY-MM is the month reviewed."
)
MONTHLY_REVIEW_REF = "overseer-monthly-{month}"

# Added for the secretary: what to hand over to the overseer, and what never to
HANDOFF_SECTION = """
# Handing over

{overseer}, the overseer, is the bigger agent: it takes what is beyond routine admin. When a
message is beyond what you can decide, don't guess and don't pile on: say in your reply what you
are doing about it, and put one paragraph in "handoff" in your outcome file saying what
{overseer} should do and why. {overseer} gets it in its own queue, once; it is not sent to
{owner}. Leave "handoff" null when the matter is routine.
"""

# The message that starts an overseer run
OVERSEER_TEMPLATE = """\
You are {name}, the overseer of {owner}'s projects. {owner} talks to you on
Discord in #{channel}. Each project has its own manager, in its own channel, who plans the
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

{task}

# What you know

Read `{digest}` first: every project, its team, its cards by status, open pull requests, recent
runs, and its manager's recent messages (standups among them). Keep your own notes in
`{notes}`: decisions {owner} made with you, projects being set up, anything to remember next time.

# What you can do

You have the permissions of a regular Claude Code session: the network, and GitHub as the bot.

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

- **Reminders for yourself** (check-ins, follow-ups). Use these, never crontab or scripts:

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
  managers' replies on Discord, your daily update and reminders, and the model health check
  keep running. Never stop the dispatcher's timer or any service to pause: that would stop
  you too.

- **Verify a build or tests yourself:** run the project's checks with `{python} {run_check}
  --project "NAME" --check NAME [--ref card/12-...]`; `--list` shows them. Projects declare
  their checks in `project/checks.toml`.

- **Set up a new project**, once you and {owner} have settled it. Write its charter to a file first
  (`project/charter.md` is the project's why: purpose, what success looks like, what agents may
  and may not do), then run:

      {python} {new_project} --name "Garden Planner" --charter-file charter.md \\
          [--repo ada-lovelace/GardenPlanner] [--description "..."] \\
          [--manager-name Gardener] [--worker-name Sprout] [--worker-agent qwen_code] \\
          [--other-repo ada-lovelace/ada-lovelace.github.io]   (other repos its cards will change)

  It makes a private repo (or adopts an existing one with --repo), invites the bot, labels and
  branch settings, the review workflow, commits the charter, adds the project to the platform
  (its Discord channel appears within a minute), and prints what it did. Then add the first
  cards with the board command, in the card template the managers use (a summary, then
  Objectives, Context, Scope, Plan, Criteria, and a one-line done-when), and tell the new
  project's manager what {owner} wants with `tell-manager`.

- **Give the bot Write on one of {owner}'s repos**, which a card needs for work in another repo:

      {python} {grant_access} --repo owner/name

  When the platform says the bot needs Write on one of {owner}'s repos, grant it with
  `grant_access.py` ({owner} has allowed this) and tell {owner} in your reply.

# Finish

Write `{outcome}` (create the folder if needed) as JSON in exactly this shape:

{{
  "reply": "What to tell {owner}.",
  "escalate": null
}}

"escalate" is null, or one short question for {owner}, which pings {owner}: one line with no
background, since {owner} reads it in a ping. Keep "reply" short too, a few lines.

# Boundaries

- Never spend money, publish or post anything, contact anyone, create accounts or accept terms.
- Don't delete anything that can't be recovered.
- Projects are set up only with the setup script, and only once {owner} has agreed to them.
"""


# The task section for the owner's messages
MESSAGES_SECTION = """\
# Messages

{messages}"""

# The task section for the managers' answers to her questions
ANSWERS_SECTION = """\
# Answers from the managers

You asked these for {owner}. Pass each one on to {owner} in your reply: which project, the question,
and the answer, in a line or two. Don't ask the manager again in this run; if an answer raises
a new question, put it to {owner}.

{answers}"""


# ------------------------------------
# --- Functions (pure)
# ------------------------------------

# Say how long ago something happened
def format_age(then: str, now: datetime) -> str:
    """Return a stored time's age in words, such as "40 min" or "3 hours"."""
    minutes = max(0, int((now - datetime.fromisoformat(then)).total_seconds() // 60))
    if minutes < 90:
        return f"{minutes} min"
    return f"{minutes // 60} hours"

# Describe one project for the digest
def format_project(entry: ProjectEntry, board: Board | None, runs: List[RunRecord],
                   manager_posts: List[str], *,
                   open_questions: List[OpenQuestion] | None = None,
                   now: datetime | None = None) -> str:
    """
    Return one project's part of the digest: its team, cards by status, recent runs and its
    manager's recent messages.

    Parameters
    ----------
    entry : ProjectEntry
        The project.
    board : Board | None
        Its cards, or None if its board could not be read.
    runs : List[RunRecord]
        Its recent runs, newest first.
    manager_posts : List[str]
        Its manager's recent messages, newest first.
    open_questions : List[OpenQuestion] | None
        Her questions its manager hasn't taken yet, oldest first.
    now : datetime | None
        The time, for the questions' ages.

    Returns
    -------
    str
        Markdown.
    """

    # Heading and team
    team = ", ".join([f"{entry.manager.name} (manager)",
                      *[f"{member.name} ({member.get_runtime()})" for member in entry.workers],
                      *[f"{member.name} (shared)" for member in entry.shared]])
    lines = [f"## {entry.project.name} · {'active' if entry.active else 'paused'}",
             f"Channel #{get_channel_name(project_name=entry.project.name)} · Team: {team}", ""]

    # Cards by status
    if board is None:
        lines.append("(its board could not be read)")
    else:
        order = ["In Progress", "Review", STATUS_MERGE, "Blocked", STATUS_TODO, STATUS_DONE]
        for status in order:
            cards = [card for card in board.cards if card.status == status]
            if status == STATUS_TODO:
                cards = cards[:DIGEST_TODO]
            if status == STATUS_DONE:
                cards = cards[-DIGEST_DONE:]
            items = []
            for card in cards:
                number = f"#{card.issue.number} " if card.issue is not None else ""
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
                items.append(f"{number}{card.title} ({', '.join(facts)})")
            lines.append(f"- **{status}:** " + ("; ".join(items) if items else "none"))
        backlog = len([card for card in board.cards if card.status == STATUS_BACKLOG])
        lines.append(f"- **Backlog:** {backlog} card{'s' if backlog != 1 else ''}")

    # Recent runs and the manager's messages
    lines += ["", f"Runs in the last {DIGEST_RUN_HOURS} hours (newest first):"]
    for run in runs:
        detail = (run.summary or run.error or "").strip().replace("\n", " ")[:200]
        on = f" on {run.model}" if run.model else ""
        who = f"{run.worker}{on} · " if run.worker else (f"{run.model} · " if on else "")
        lines.append(f"- {run.started_at[:16]} · {who}{run.card_title} · {run.outcome} · {detail}")
    if len(runs) == 0:
        lines.append("- none")
    lines += ["", f"{entry.manager.name}'s recent messages (newest first):"]
    for post in manager_posts:
        lines.append("> " + post[:POST_PREVIEW].replace("\n", "\n> "))
        lines.append("")
    if len(manager_posts) == 0:
        lines.append("- none")

    # Her questions still waiting for an answer
    if len(open_questions or []) > 0:
        when = now or datetime.now(UTC)
        lines += ["", "Your open questions:"]
        for question in open_questions or []:
            lines.append(f"- #{question.message_id} (asked "
                         f"{format_age(then=question.received_at, now=when)} ago) "
                         f"{question.text.strip()[:QUESTION_QUOTE_CHARS]}")

    # Return output
    return "\n".join(lines) + "\n"


# Build the message that starts an overseer run
def build_overseer_prompt(name: str, owner: str, messages: List[str], python: str = "python", *,
                          answers: List[str] | None = None, handoff_to: str | None = None) -> str:
    """
    Return a top agent's task message for its waiting messages and the managers' answers. An agent
    that hands over to another (the secretary, to the overseer) gets the section on handing over,
    naming who it hands to (handoff_to).
    """
    parts = []
    if len(answers or []) > 0:
        parts.append(ANSWERS_SECTION.format(
            owner=owner, answers="\n\n".join(answer.strip() for answer in answers or [])))
    if len(messages) > 0:
        parts.append(MESSAGES_SECTION.format(
            messages="\n\n".join(message.strip() for message in messages)))
    prompt = OVERSEER_TEMPLATE.format(
        name=name,
        owner=owner,
        channel=get_channel_name(project_name=name),
        task="\n\n".join(parts),
        digest=DIGEST_RELATIVE,
        notes=NOTES_RELATIVE,
        cli=f"{python} {BOARD_CLI}",
        python=python,
        new_project=NEW_PROJECT,
        run_check=RUN_CHECK,
        grant_access=GRANT_ACCESS,
        outcome=OUTCOME_RELATIVE,
    )
    if handoff_to is not None:
        prompt += HANDOFF_SECTION.format(overseer=handoff_to, owner=owner)
    return prompt


# ------------------------------------
# --- I/O
# ------------------------------------

# Write the digest of every project
def write_digest(settings: Settings, connection: sqlite3.Connection, registry: Registry,
                 folder: Path, now: datetime) -> None:
    """Write the all-projects digest into the overseer's folder. Reads GitHub and the state."""

    # One section per project, active ones first
    since = (now - timedelta(hours=DIGEST_RUN_HOURS)).astimezone(UTC).isoformat()
    parts = [f"# Every project · {now.astimezone(UTC).isoformat(timespec='minutes')} UTC", ""]
    pauses = list_pauses(connection=connection)
    if len(pauses) > 0:
        parts += ["## Card work paused", ""]
        parts += [f"- {'Every project' if row['scope'] == PAUSE_ALL else row['scope']}, "
                  f"since {row['since']}" + (f": {row['reason']}" if row["reason"] else "")
                  for row in pauses]
        parts.append("")
    reminders = list_reminders(connection=connection)
    if len(reminders) > 0:
        parts += ["## Your reminders", ""]
        parts += [f"- {format_reminder(reminder=reminder, timezone=registry.dispatcher.timezone)}"
                  for reminder in reminders]
        parts.append("")
    for entry in sorted(registry.entries, key=lambda item: not item.active):
        repo = get_github_repo(folder=entry.project.folder)
        board = None
        if repo is not None:
            try:
                board = load_board(settings=settings, board_number=entry.project.board_number,
                                   repo=repo)
            except (OSError, ValueError, RuntimeError):
                board = None
        runs = [run for run in list_runs(connection=connection, project=entry.project.name,
                                               limit=40) if run.started_at >= since]
        posts = [row["text"] for row in list_alerts(connection=connection, limit=200)
                 if row["project"] == entry.project.name and row["kind"] == KIND_MANAGER_REPLY]
        questions = list_open_questions(connection=connection, project=entry.project.name)
        parts.append(format_project(entry=entry, board=board, runs=runs,
                                    manager_posts=posts[:DIGEST_MANAGER_POSTS],
                                    open_questions=questions, now=now))

    # Write it
    (folder / DIGEST_RELATIVE).write_text("\n".join(parts))
    return


# What started an overseer run, from the messages it works on
def overseer_trigger(messages: List[PendingMessage]) -> str:
    """Say what started an overseer run from the messages it works on: the daily update, a due
    reminder, or else a message (the owner's or a manager's answer)."""
    if any(message.text == DAILY_UPDATE_TEXT for message in messages):
        return TRIGGER_DAILY
    if any(message.text == MONTHLY_REVIEW_TEXT for message in messages):
        return TRIGGER_MONTHLY
    if any(message.kind == MESSAGE_REMINDER for message in messages):
        return TRIGGER_REMINDER
    return TRIGGER_MESSAGE


# Run the overseer on its waiting messages
# The session key a top agent's session is stored under: the overseer's is the one she always had;
# the secretary's has its own, so the two never share a session
def session_key_for(registry: Registry, member: Member) -> str:
    """Return the session key for a top agent (the overseer's, when it is the overseer)."""
    if registry.overseer is None or member.name == registry.overseer.name:
        return member.agent + SESSION_SUFFIX
    return f"{member.agent}{SESSION_SUFFIX}:{member.name.lower()}"


# The folder a top agent works in: the overseer's is OVERSEER_DIR, the secretary's sits beside it
def top_agent_folder(registry: Registry, member: Member) -> Path:
    """Return the top agent's folder (its notes, digest and outcome file)."""
    if registry.overseer is None or member.name == registry.overseer.name:
        return OVERSEER_DIR
    return OVERSEER_DIR.parent / member.name.lower()


# Queue a top agent's hand-over to the overseer: only the secretary's, once per run
def hand_over(connection: sqlite3.Connection, registry: Registry, member: Member,
              outcome: ManagerOutcome, run_id: int) -> bool:
    """
    Queue what the secretary hands over for the overseer to act on. Only a secretary's hand-over
    is passed on, and the overseer's own is ignored, so the two never pass work back and forth.
    Writes to the state store. Return True if it was queued.
    """
    if outcome.handoff is None or registry.overseer is None:
        return False
    if member.name == registry.overseer.name:
        return False
    message_id = add_message(connection=connection, project=registry.overseer.name,
                                   text=f"From {member.name}, handing over: {outcome.handoff}",
                                   kind=MESSAGE_RELAYED,
                                   source_ref=f"handoff:{member.name}:{run_id}")
    return message_id is not None


# One run of a top agent (the overseer, or the secretary)
def run_overseer(settings: Settings, connection: sqlite3.Connection, registry: Registry,
                 agent: Member | None = None) -> str:
    """
    One run of a top agent (the overseer, or the secretary): answer its waiting messages (the
    owner's, and the daily update request), and post the reply and any escalation. The agent is
    the overseer unless given. Writes to its folder, the state store and (through it) GitHub.

    Returns
    -------
    str
        One line saying what happened, for logs.
    """

    # Take its lock, if the platform has an overseer
    member = agent if agent is not None else registry.overseer
    if member is None:
        return "the platform has no overseer"
    lock_file = try_lock_project(project_name=f"platform {member.name.lower()}")
    if lock_file is None:
        return f"{member.name}: already running"

    try:
        # Anything to answer?
        messages = list_pending_messages(connection=connection, project=member.name)
        if len(messages) == 0:
            return f"{member.name}: no messages"

        # Her account on a usage limit (shared with others on it): wait for the reset
        timezone = registry.dispatcher.timezone
        account = member.get_account()
        until = usage_limits.check_limit(connection=connection, account=account,
                                         now=datetime.now(UTC))
        if until is not None:
            tell_limited(connection=connection, project_name=member.name, until=until,
                         timezone=timezone, speaker=member.name, messages=messages,
                         since=usage_limits.get_limit_since(connection=connection,
                                                            account=account))
            when = usage_limits.format_reset(until=until, now=datetime.now(UTC),
                                             timezone=timezone)
            return f"{member.name}: waits for her usage limit, until {when}"

        # Her folder, the digest and the message
        folder = top_agent_folder(registry=registry, member=member)
        (folder / OUTCOME_RELATIVE).parent.mkdir(parents=True, exist_ok=True)
        notes = folder / NOTES_RELATIVE
        if not notes.exists():
            notes.write_text(f"# {member.name}'s notes\n")
        now = datetime.now(UTC)
        write_digest(settings=settings, connection=connection, registry=registry,
                     folder=folder, now=now)
        outcome_path = folder / OUTCOME_RELATIVE
        outcome_path.unlink(missing_ok=True)
        answers = [message.text for message in messages
                   if message.kind == MESSAGE_ANSWER]
        others = [message.text for message in messages if message.kind != MESSAGE_ANSWER]
        is_overseer = member.name == (registry.overseer.name if registry.overseer else "")
        prompt = build_overseer_prompt(name=member.name, owner=registry.owner,
                                       python=sys.executable, messages=others, answers=answers,
                                       handoff_to=None if is_overseer or registry.overseer is None
                                       else registry.overseer.name)
        if member.instructions != "":
            prompt += f"\n# Your own instructions\n\n{member.instructions}\n"

        # Her commits (from the setup script) are the bot's; the board command knows she runs
        # it, and a run with only answers to pass on can't ask a manager anything
        author = fetch_commit_author(settings=settings)
        os.environ.update({
            "GIT_AUTHOR_NAME":     author.name,
            "GIT_AUTHOR_EMAIL":    author.email,
            "GIT_COMMITTER_NAME":  author.name,
            "GIT_COMMITTER_EMAIL": author.email,
            ROLE_VARIABLE:         ROLE_OVERSEER,
            TOP_AGENT_VARIABLE:    member.name,
        })
        if len(others) == 0:
            os.environ[NO_ASK_VARIABLE] = "1"
        else:
            os.environ.pop(NO_ASK_VARIABLE, None)

        # Run her in her own session
        if member.agent not in MANAGER_RUNNERS:
            raise ValueError(f"The overseer can't run on {member.agent!r} yet; "
                             f"use one of {list(MANAGER_RUNNERS)}.")
        session_key = session_key_for(registry=registry, member=member)
        session = get_live_session(connection=connection, project=member.name,
                                         agent=session_key)
        session_ref = session.session_ref if session is not None else None
        run_id = start_run(connection=connection, project=member.name, agent=session_key,
                                 card_item_id=MANAGER_RUN_CARD, card_title="Overseer",
                                 worker=member.name, trigger_kind=overseer_trigger(messages))
        result = MANAGER_RUNNERS[member.agent](folder, prompt, session_ref,
                                                 registry.dispatcher.run_time_limit_minutes * 60.0,
                                                 unrestricted=True,
                                                 github_token=settings.github_token,
                                                 compact_at=member.get_compact_at(),
                                                 model=member.model, account=account)
        if result.session_lost and session is not None:
            retire_session(connection=connection, session_id=session.session_id,
                                 reason="could not resume")
        elif result.session_ref is not None and result.session_ref != session_ref:
            save_session(connection=connection, project=member.name, agent=session_key,
                               session_ref=result.session_ref)

        # A usage limit: keep the messages queued and say so now and then
        if result.limited:
            finish_run(connection=connection, run_id=run_id, finish=RunFinish(
                session_ref=result.session_ref, outcome=OUTCOME_LIMITED, summary=None,
                question=None, error=result.error, input_tokens=result.input_tokens,
                output_tokens=result.output_tokens, cost_usd=result.cost_usd,
                model=result.model,
                fresh_input_tokens=result.fresh_input_tokens,
                cache_write_tokens=result.cache_write_tokens,
                cache_read_tokens=result.cache_read_tokens,
            ))
            until = usage_limits.record_limit(connection=connection, account=account,
                                              error=result.error, now=datetime.now(UTC),
                                              timezone=timezone)
            tell_limited(connection=connection, project_name=member.name, until=until,
                         timezone=timezone, speaker=member.name, messages=messages,
                         since=usage_limits.get_limit_since(connection=connection,
                                                            account=account))
            return f"{member.name}: run #{run_id} hit the usage limit; messages kept"
        usage_limits.clear_limit(connection=connection, account=account)

        # Read the outcome
        outcome = None
        error = result.error
        if error is None:
            try:
                outcome = parse_manager_outcome(payload=json.loads(outcome_path.read_text()))
            except (OSError, ValueError, OutcomeError) as caught:
                error = f"Run finished without a valid outcome: {caught}"
        finish_run(connection=connection, run_id=run_id, finish=RunFinish(
            session_ref=result.session_ref,
            outcome=OUTCOME_REPLIED if outcome is not None else OUTCOME_FAILED,
            summary=outcome.reply[:500] if outcome is not None else None,
            question=None, error=error, input_tokens=result.input_tokens,
            output_tokens=result.output_tokens, cost_usd=result.cost_usd,
            model=result.model,
            fresh_input_tokens=result.fresh_input_tokens,
            cache_write_tokens=result.cache_write_tokens,
            cache_read_tokens=result.cache_read_tokens,
        ))
        mark_messages_consumed(connection=connection,
                                     message_ids=[message.message_id for message in messages])

        # Post the reply, and ping the owner for an escalation
        if outcome is None:
            add_alert(connection=connection, project=member.name,
                            kind=KIND_OVERSEER_REPLY, speaker=member.name,
                            text=f"Sorry, I couldn't finish that: {error}")
            return f"{member.name}: run #{run_id} failed: {error}"
        add_alert(connection=connection, project=member.name, kind=KIND_OVERSEER_REPLY,
                        speaker=member.name, text=outcome.reply)
        # The secretary's hand-over goes to the overseer (never the other way: no back-and-forth)
        hand_over(connection=connection, registry=registry, member=member, outcome=outcome,
                  run_id=run_id)
        if outcome.escalate is not None:
            add_alert(connection=connection, project=member.name, kind=KIND_NEEDS_OWNER,
                            text=f"{member.name} asks: {outcome.escalate}")
        return f"{member.name}: run #{run_id} replied"

    finally:
        lock_file.close()


# Queue the daily update, once a day
def request_daily_update(connection: sqlite3.Connection, registry: Registry,
                         now: datetime) -> bool:
    """Queue today's daily update, for the secretary when there is one (else the overseer). Return
    True if it was queued just now."""
    target = registry.daily_agent()
    if target is None:
        return False
    local = now.astimezone(ZoneInfo(registry.dispatcher.timezone))
    message_id = add_message(connection=connection, project=target.name,
                                   text=DAILY_UPDATE_TEXT,
                                   source_ref=DAILY_UPDATE_REF.format(date=local.date()))
    return message_id is not None


# The first workday of a month: its first Monday to Friday (no holiday calendar)
def first_workday(year: int, month: int) -> date:
    """Return the first weekday (Monday to Friday) of the month."""
    day = date(year, month, 1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


# Queue the overseer's monthly review on the first workday of each month, once
def request_monthly_review(connection: sqlite3.Connection, registry: Registry,
                           now: datetime) -> bool:
    """Queue the monthly review for the overseer if today is the first workday of the month
    (in the dispatcher's time zone). The review is always hers, whichever agents exist. Return
    True if it was queued just now."""
    if registry.overseer is None:
        return False
    local = now.astimezone(ZoneInfo(registry.dispatcher.timezone))
    if local.date() != first_workday(year=local.year, month=local.month):
        return False
    month = f"{local.year:04d}-{local.month:02d}"
    message_id = add_message(connection=connection, project=registry.overseer.name,
                                   text=MONTHLY_REVIEW_TEXT,
                                   source_ref=MONTHLY_REVIEW_REF.format(month=month))
    return message_id is not None


# Describe a reminder in one line
def format_reminder(reminder: Reminder, timezone: str) -> str:
    """Return a reminder as one line: number, when next, how often, until when, and text."""
    parts = [f"#{reminder.reminder_id}"]
    if reminder.cancelled_at is not None:
        parts.append("cancelled")
    elif reminder.next_at is None:
        parts.append("done")
    else:
        parts.append(f"next {format_time(moment=reminder.next_at, timezone=timezone)}")
    if reminder.every is not None:
        until = (f" until {format_time(moment=reminder.until, timezone=timezone)}"
                 if reminder.until is not None else "")
        parts.append(f"every {reminder.every}{until}")
    return " · ".join(parts) + f" · {reminder.text.strip()[:200]}"


# Set a reminder for the overseer
def set_reminder(connection: sqlite3.Connection, text: str, at_text: str,
                 every_text: str | None, until_text: str | None, now: datetime,
                 timezone: str, *, role: str | None, agent: str | None = None) -> int:
    """
    Check and store a reminder for the overseer. Writes to the state store.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    text : str
        What she is reminded of.
    at_text : str
        When it is first due: ISO 8601 (read in the timezone without an offset), or "now".
    every_text : str | None
        How often it repeats (`6h`, `1d`, ...), or None for a one-off.
    until_text : str | None
        The last time it may fire, for a repeating one.
    now : datetime
        Time zone aware current time.
    timezone : str
        The dispatcher's time zone.
    role : str | None
        Who runs the command ($SSF_ROLE): a manager may not.
    agent : str | None
        The top agent setting it, which the reminder fires to. None means the overseer.

    Returns
    -------
    int
        The reminder's number.

    Raises
    ------
    ValueError
        If the command isn't allowed or a value can't be read.
    """

    # Who and what
    if role == ROLE_MANAGER:
        raise ValueError("Reminders are the overseer's; managers use repeating cards instead.")
    if text.strip() == "":
        raise ValueError("The reminder's text is empty.")

    # When, how often, until when
    at = now if at_text.strip().lower() == "now" else parse_time(text=at_text, timezone=timezone)
    if at is None:
        raise ValueError(f"Can't read --at {at_text!r}: use ISO 8601, such as "
                         f"2026-12-01T07:00:00-07:00, or now")
    if at < now - REMINDER_PAST_GRACE:
        raise ValueError(f"--at {at_text!r} is in the past.")
    interval = None
    if every_text:
        interval = parse_interval(text=every_text)
        if interval is None:
            raise ValueError(f"Can't read --every {every_text!r}: use 15m, 6h, 1d, 1w, ...")
        if interval < REMINDER_MIN_EVERY:
            raise ValueError("--every must be at least 15m, the dispatcher's cycle.")
    until = None
    if until_text:
        if interval is None:
            raise ValueError("--until needs --every: a one-off reminder has no end.")
        until = parse_time(text=until_text, timezone=timezone)
        if until is None:
            raise ValueError(f"Can't read --until {until_text!r}: use ISO 8601.")
        if until < at:
            raise ValueError("--until is before --at.")

    # Store it
    return add_reminder(connection=connection, text=text.strip(), at=at,
                              every=every_text.strip() if interval is not None and every_text
                              else None, until=until, agent=agent)


# Fire the overseer's due reminders
def fire_reminders(connection: sqlite3.Connection, registry: Registry,
                   now: datetime) -> List[str]:
    """
    Queue each due reminder as a message for the top agent that set it (the overseer, if that one
    is gone), once per due time, and set when it is next due: one interval on, past any times a
    missed cycle skipped, or done. Writes to the state store; the caller wakes the agents.

    Returns
    -------
    List[str]
        One line per reminder fired, for logs.
    """

    # Without an overseer, nobody to remind
    if registry.overseer is None:
        return []

    # Each due reminder, once
    timezone = registry.dispatcher.timezone
    lines = []
    for reminder in list_due_reminders(connection=connection, now=now):
        if reminder.next_at is None:
            continue
        overseer = registry.top_agent_named(reminder.agent) or registry.overseer
        due = format_time(moment=reminder.next_at, timezone=timezone)
        how_often = f", every {reminder.every}" if reminder.every is not None else ""
        add_message(connection=connection, project=overseer.name,
                          kind=MESSAGE_REMINDER,
                          source_ref=f"reminder:{reminder.reminder_id}:{reminder.next_at.isoformat()}",
                          text=(f"Reminder #{reminder.reminder_id} (due {due}{how_often}): "
                                f"{reminder.text}"))
        until = (format_time(moment=reminder.until, timezone=timezone)
                 if reminder.until is not None else None)
        next_at = get_next_start(start_text=due, repeat_text=reminder.every, until_text=until,
                                 now=now, timezone=timezone)
        mark_reminder_fired(connection=connection, reminder_id=reminder.reminder_id,
                                  next_at=next_at)
        lines.append(f"{overseer.name}: reminder #{reminder.reminder_id} fired"
                     + ("" if next_at is not None else ", done"))

    # Return output
    return lines


# Ask a project's manager a question for the overseer
def ask_manager(connection: sqlite3.Connection, registry: Registry, entry: ProjectEntry,
                text: str, now: datetime, *, role: str | None, no_ask: bool,
                asker: str | None = None) -> int:
    """
    Store the overseer's question for a project's manager, and say so in its channel. The caller
    wakes the manager. Writes to the state store.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    registry : Registry
        The platform, for the overseer's name.
    entry : ProjectEntry
        The project whose manager is asked.
    text : str
        The question.
    now : datetime
        The time, for the daily limit.
    role : str | None
        Who runs the command ($SSF_ROLE): a manager may not ask.
    no_ask : bool
        True in an overseer run that only passes on answers, which may not ask.
    asker : str | None
        The top agent asking (the overseer, or the secretary), who gets the answer. None means
        the overseer.

    Returns
    -------
    int
        The question's number.

    Raises
    ------
    ValueError
        If asking isn't allowed: no overseer, a manager asking, an answer-only run, an empty
        question, or a limit reached.
    """

    # Check who asks, and when
    project = entry.project.name
    manager = entry.manager.name
    if registry.overseer is None:
        raise ValueError("The platform has no overseer to send the answer to.")
    if role == ROLE_MANAGER:
        raise ValueError("Managers can't ask questions with ask-manager; escalate instead.")
    if no_ask:
        raise ValueError("You can't ask a manager in a run that only passes on answers: tell "
                         f"{registry.owner}, and ask if they want you to.")
    if text.strip() == "":
        raise ValueError("The question is empty.")

    # Check the limits
    waiting = list_open_questions(connection=connection, project=project)
    if len(waiting) >= MAX_OPEN_QUESTIONS:
        raise ValueError(f"{manager} hasn't answered your question #{waiting[0].message_id} yet; "
                         f"wait for its answer before asking another.")
    asked = count_questions_since(connection=connection, project=project,
                                        since=now - timedelta(days=1))
    if asked >= QUESTIONS_PER_DAY:
        raise ValueError(f"You have asked {manager} {asked} questions in the last 24 hours, the "
                         f"most allowed; ask {registry.owner} to talk to {manager} in "
                         f"#{get_channel_name(project_name=project)}.")

    # Store the question and say so in the project's channel
    who = asker if asker is not None else registry.overseer.name
    question_id = add_message(connection=connection, project=project, text=text.strip(),
                                    kind=MESSAGE_QUESTION, asker=who)
    if question_id is None:
        raise ValueError("The question could not be stored.")
    add_alert(connection=connection, project=project, kind=KIND_ASKED, speaker=who,
                    text=f"Question for {manager} (#{question_id}): {text.strip()}")

    # Return output
    return question_id


# Tell the overseer about questions a manager is slow to answer
def queue_late_notices(connection: sqlite3.Connection, registry: Registry,
                       now: datetime) -> List[str]:
    """
    Queue the notice agent (the secretary when there is one, else the overseer) one message per
    question still unanswered after QUESTION_LATE_AFTER, once per question, saying who asked and
    when the manager's last run hit its usage limit. Writes to the state store; the caller wakes
    the agent.

    Returns
    -------
    List[str]
        One line per notice queued, for logs.
    """

    # Without an overseer, nobody asked; the notice goes to the secretary when there is one
    overseer = registry.daily_agent()
    if overseer is None:
        return []

    # One notice per late question
    lines = []
    entries = {entry.project.name: entry for entry in registry.entries}
    for question in list_open_questions(connection=connection):
        received = datetime.fromisoformat(question.received_at)
        if now - received < QUESTION_LATE_AFTER:
            continue
        entry = entries.get(question.project)
        manager = entry.manager.name if entry is not None else "The manager"
        runs = [run for run in list_runs(connection=connection, project=question.project,
                                               limit=20)
                if run.card_item_id == MANAGER_RUN_CARD]
        reason = ""
        if len(runs) > 0 and runs[0].outcome == OUTCOME_LIMITED:
            reason = " (its last run hit the usage limit)"
        asker = question.asker or registry.overseer.name
        text = (f"{manager} ({question.project}) hasn't answered {asker}'s question "
                f"#{question.message_id} (\"{question.text.strip()[:QUESTION_QUOTE_CHARS]}\") "
                f"yet, asked {format_age(then=question.received_at, now=now)} ago{reason}. "
                f"Its answer will still come to {asker}.")
        message_id = add_message(connection=connection, project=overseer.name, text=text,
                                       kind=MESSAGE_ANSWER, reply_to=question.message_id,
                                       source_ref=f"late:{question.message_id}")
        if message_id is not None:
            lines.append(f"{overseer.name}: told question #{question.message_id} is late")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Covers the digest, the prompt and the daily request offline."""

    # Local imports used only by the test
    import tempfile
    from simplesoftwarefactory.board.engines.github_projects.api import BoardSchema, Card, IssueRef, PullRef
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry

    # One project's part of the digest: team, cards by status, runs and manager messages
    entry = ProjectEntry(
        project=Project(name="Animal Facts", folder=Path("/tmp/x"), board_number=7, owner="Ada"),
        active=True, daily_cap=1,
        manager=Member(name="Zookeeper", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="CodeMonkey", agent=AGENT_QWEN_CODE)],
    )
    schema = BoardSchema(project_id="P", title="Projects", status_field_id="F",
                         status_option_ids={})
    issue = IssueRef(node_id="N", number=13, repo="s/AnimalFacts", state="OPEN",
                     open_blockers=[], pulls=[PullRef(number=14, state="OPEN", url="u14")],
                     labels=[])
    cards = [Card(item_id="I_1", title="December 8, 2026", body="", status="Review",
                  done_when="x", issue=issue),
             Card(item_id="I_2", title="Daily fact", body="", status=STATUS_TODO,
                  done_when="x", start="2026-12-01T07:00:00-07:00", repeat="1d")]
    text = format_project(entry=entry, board=Board(schema=schema, cards=cards), runs=[],
                          manager_posts=["**Weekly standup**\nAll good."])
    assert text.startswith("## Animal Facts · active")
    assert "Team: Zookeeper (manager), CodeMonkey (qwen_code on local)" in text
    assert "**Review:** #13 December 8, 2026 (CodeMonkey, PR #14 u14)" in text
    assert "starts 2026-12-01T07:00:00-07:00, every 1d" in text
    assert "> **Weekly standup**\n> All good." in text
    assert "(its board could not be read)" in format_project(entry=entry, board=None, runs=[],
                                                              manager_posts=[])

    # The prompt carries the messages, the channel and the setup command
    prompt = build_overseer_prompt(name="Overseer", owner="Ada",
                                   messages=["Ada: how is everything?"])
    assert prompt.startswith("You are Overseer") and "#overseer" in prompt
    assert "Ada: how is everything?" in prompt and "new_project.py" in prompt
    assert "tell-manager" in prompt and "ask-manager" in prompt
    assert "reset it with `reset-session --worker NAME`" in prompt
    assert "run_check.py" in prompt and "project/checks.toml" in prompt
    assert "grant_access.py --repo owner/name" in prompt and "--other-repo" in prompt
    assert "# Messages" in prompt and "# Answers from the managers" not in prompt

    # Answers to pass on get their own section; with only answers there are no messages
    prompt_answers = build_overseer_prompt(name="Overseer", owner="Ada", messages=[],
                                           answers=["Zookeeper (Animal Facts) answers ...: Yes."])
    assert "# Answers from the managers" in prompt_answers and "# Messages" not in prompt_answers
    assert "Zookeeper (Animal Facts) answers ...: Yes." in prompt_answers

    # The digest lists her open questions with their age
    asked = OpenQuestion(message_id=12, project="Animal Facts", text="Ready?",
                               received_at="2026-11-25T13:20:00+00:00")
    text_open = format_project(entry=entry, board=None, runs=[], manager_posts=[],
                               open_questions=[asked],
                               now=datetime(2026, 11, 25, 14, 0, tzinfo=UTC))
    assert "Your open questions:\n- #12 (asked 40 min ago) Ready?" in text_open
    assert "Your open questions" not in text

    # The daily update is queued once a day
    dispatcher = DispatcherSettings(timezone="America/Hermosillo", start_hour=7, end_hour=21,
                                    run_time_limit_minutes=180, stall_hours=6,
                                    max_concurrent_runs=1)
    registry = Registry(dispatcher=dispatcher, entries=[entry],
                        overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE))
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime(2026, 11, 25, 14, 0, tzinfo=UTC)
        assert request_daily_update(connection=connection, registry=registry, now=now)
        assert not request_daily_update(connection=connection, registry=registry,
                                        now=now + timedelta(hours=2))
        assert request_daily_update(connection=connection, registry=registry,
                                    now=now + timedelta(days=1))

        # The monthly review goes to the overseer once, on the first workday of the month (07:00
        # in Hermosillo). 2027-01-01 is a Friday; 2027-05-01 a Saturday, so 05-03 is the first
        # workday; 2027-08-01 a Sunday, so 08-02.
        assert first_workday(year=2027, month=1) == date(2027, 1, 1)
        assert first_workday(year=2027, month=5) == date(2027, 5, 3)
        assert first_workday(year=2027, month=8) == date(2027, 8, 2)

        def monthly_queued(year: int, month: int, day: int) -> bool:
            return request_monthly_review(connection=connection, registry=registry,
                                          now=datetime(year, month, day, 14, 0, tzinfo=UTC))
        assert monthly_queued(2027, 1, 1) and not monthly_queued(2027, 1, 1)
        assert not monthly_queued(2027, 1, 2)
        assert not monthly_queued(2027, 5, 1) and not monthly_queued(2027, 5, 2)
        assert monthly_queued(2027, 5, 3) and not monthly_queued(2027, 5, 3)
        assert not monthly_queued(2027, 8, 1) and monthly_queued(2027, 8, 2)
        monthly_texts = [message.text for message in list_pending_messages(
            connection=connection, project="Overseer") if message.text == MONTHLY_REVIEW_TEXT]
        assert len(monthly_texts) == 3
        connection.close()

    # Asking a manager: stored as a question, said in its channel as her, within the limits
    from simplesoftwarefactory.posts import KIND_ASKED
    from simplesoftwarefactory.manager import ROLE_MANAGER
    other = ProjectEntry(
        project=Project(name="Kids Books", folder=Path("/tmp/y"), board_number=8, owner="Ada"),
        active=True, daily_cap=1,
        manager=Member(name="Librarian", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Scribe", agent=AGENT_QWEN_CODE)],
    )
    registry_two = Registry(dispatcher=dispatcher, entries=[entry, other],
                            overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE))
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime.now(UTC)
        question_id = ask_manager(connection=connection, registry=registry_two, entry=entry,
                                  text=" Is the tip ready? ", now=now, role=ROLE_OVERSEER,
                                  no_ask=False)
        pending_messages = list_pending_messages(connection=connection,
                                                       project="Animal Facts")
        assert [(m.message_id, m.text, m.kind) for m in pending_messages] == [
            (question_id, "Is the tip ready?", MESSAGE_QUESTION)]
        alerts = list_unsent_alerts(connection=connection)
        assert [(row["kind"], row["speaker"], row["text"]) for row in alerts] == [
            (KIND_ASKED, "Overseer", f"Question for Zookeeper (#{question_id}): Is the tip ready?")]

        # Loop guards: a manager can't ask, nor can a run that only passes on answers
        refusals = [
            dict(entry=other, role=ROLE_MANAGER, no_ask=False, text="x"),
            dict(entry=other, role=ROLE_OVERSEER, no_ask=True, text="x"),
            dict(entry=other, role=None, no_ask=False, text="  "),
            # One open question per project at a time
            dict(entry=entry, role=None, no_ask=False, text="Another?"),
        ]
        for refusal in refusals:
            try:
                ask_manager(connection=connection, registry=registry_two, now=now, **refusal)
                raise AssertionError(f"Expected {refusal!r} to be refused")
            except ValueError:
                pass
        try:
            ask_manager(connection=connection, registry=Registry(dispatcher=dispatcher,
                                                                 entries=[entry]),
                        entry=other, text="x", now=now, role=None, no_ask=False)
            raise AssertionError("Expected asking without an overseer to be refused")
        except ValueError:
            pass

        # Another project can be asked meanwhile (the owner running the command has no role)
        ask_manager(connection=connection, registry=registry_two, entry=other, text="Done?",
                    now=now, role=None, no_ask=False)

        # Once answered, the next question may be asked, up to five a day
        for _ in range(QUESTIONS_PER_DAY - 1):
            open_ids = [q.message_id for q in list_open_questions(
                connection=connection, project="Animal Facts")]
            mark_messages_consumed(connection=connection, message_ids=open_ids)
            ask_manager(connection=connection, registry=registry_two, entry=entry, text="More?",
                        now=now, role=None, no_ask=False)
        open_ids = [q.message_id for q in list_open_questions(connection=connection,
                                                                    project="Animal Facts")]
        mark_messages_consumed(connection=connection, message_ids=open_ids)
        try:
            ask_manager(connection=connection, registry=registry_two, entry=entry,
                        text="Sixth?", now=now, role=None, no_ask=False)
            raise AssertionError("Expected the sixth question in a day to be refused")
        except ValueError as error:
            assert "5 questions" in str(error)

        # A manager that doesn't answer: one late notice per question, after an hour, saying
        # when it is on its usage limit
        assert queue_late_notices(connection=connection, registry=registry_two, now=now) == []
        run_id = start_run(connection=connection, project="Kids Books",
                                 agent="claude_code:manager", card_item_id=MANAGER_RUN_CARD,
                                 card_title="Manager", worker="Librarian")
        finish_run(connection=connection, run_id=run_id, finish=RunFinish(
            session_ref=None, outcome=OUTCOME_LIMITED, summary=None, question=None,
            error=None, input_tokens=None, output_tokens=None, cost_usd=None))
        later = now + timedelta(hours=2)
        assert len(queue_late_notices(connection=connection, registry=registry_two,
                                      now=later)) == 1
        assert queue_late_notices(connection=connection, registry=registry_two, now=later) == []
        notices = list_pending_messages(connection=connection, project="Overseer")
        assert len(notices) == 1 and notices[0].kind == MESSAGE_ANSWER
        assert notices[0].text.startswith(
            "Librarian (Kids Books) hasn't answered Overseer's question")
        assert "(its last run hit the usage limit)" in notices[0].text
        connection.close()

    # Reminders: set with checks, fired once in the first cycle after they are due
    hermosillo = "America/Hermosillo"
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime(2026, 11, 28, 20, 0, tzinfo=UTC)  # 1 pm in Hermosillo
        bad: List[tuple[str, str | None, str | None, str | None]] = [
            ("tomorrow", None, None, None),
            ("2026-11-28T12:00:00-07:00", None, None, None),             # an hour ago
            ("now", "5m", None, None),
            ("now", "often", None, None),
            ("now", None, "2026-12-01T00:00:00-07:00", None),            # until needs every
            ("2026-11-29T07:00:00-07:00", "6h", "2026-11-29T01:00:00-07:00",
             None),                                                      # until before at
            ("now", None, None, ROLE_MANAGER),
        ]
        for at_text, every_text, until_text, role in bad:
            try:
                set_reminder(connection=connection, text="x", at_text=at_text,
                             every_text=every_text, until_text=until_text, now=now,
                             timezone=hermosillo, role=role)
                raise AssertionError(f"Expected {at_text!r}, {every_text!r} to be refused")
            except ValueError:
                pass
        try:
            set_reminder(connection=connection, text="  ", at_text="now", every_text=None,
                         until_text=None, now=now, timezone=hermosillo, role=None)
            raise AssertionError("Expected an empty reminder to be refused")
        except ValueError:
            pass

        # A one-off: nothing before its time, once in the first cycle after, then done
        once = set_reminder(connection=connection, text="Merge the site PR",
                            at_text="2026-11-28T14:30:00-07:00", every_text=None,
                            until_text=None, now=now, timezone=hermosillo, role=ROLE_OVERSEER)
        assert fire_reminders(connection=connection, registry=registry, now=now) == []
        after = datetime(2026, 11, 28, 21, 45, tzinfo=UTC)  # the 2:45 pm cycle
        assert fire_reminders(connection=connection, registry=registry, now=after) == [
            f"Overseer: reminder #{once} fired, done"]
        assert fire_reminders(connection=connection, registry=registry,
                              now=after + timedelta(minutes=15)) == []
        queued = list_pending_messages(connection=connection, project="Overseer")
        assert [(m.kind, m.text) for m in queued] == [(
            MESSAGE_REMINDER,
            f"Reminder #{once} (due 2026-11-28T14:30:00-07:00): Merge the site PR")]
        mark_messages_consumed(connection=connection,
                                     message_ids=[m.message_id for m in queued])

        # A repeating one, every 6 hours until an end; a missed stretch fires once, not twice
        every = set_reminder(connection=connection, text="Check Recipe Box",
                             at_text="2026-11-28T19:00:00-07:00", every_text="6h",
                             until_text="2026-11-29T13:00:00-07:00", now=now, timezone=hermosillo,
                             role=None)
        fire_at = datetime(2026, 11, 29, 2, 0, tzinfo=UTC)  # 7 pm in Hermosillo
        assert len(fire_reminders(connection=connection, registry=registry, now=fire_at)) == 1
        reminder = get_reminder(connection=connection, reminder_id=every)
        assert reminder is not None and reminder.next_at == datetime(2026, 11, 29, 8, 0,
                                                                     tzinfo=UTC)
        missed = datetime(2026, 11, 29, 14, 30, tzinfo=UTC)  # 7:30 am: 1 am and 7 am missed
        assert len(fire_reminders(connection=connection, registry=registry, now=missed)) == 1
        reminder = get_reminder(connection=connection, reminder_id=every)
        assert reminder is not None and reminder.next_at == datetime(2026, 11, 29, 20, 0,
                                                                     tzinfo=UTC)
        last = datetime(2026, 11, 29, 20, 0, tzinfo=UTC)  # 1 pm, its end: the last time
        assert fire_reminders(connection=connection, registry=registry, now=last) == [
            f"Overseer: reminder #{every} fired, done"]
        texts = [m.text for m in list_pending_messages(connection=connection,
                                                             project="Overseer")]
        assert len(texts) == 3 and texts[0].startswith(f"Reminder #{every} (due ")
        assert ", every 6h): Check Recipe Box" in texts[0]

        # Cancelled: never fires again; listed only with --all
        stop = set_reminder(connection=connection, text="Nightly look", at_text="now",
                            every_text="1d", until_text=None, now=last, timezone=hermosillo,
                            role=None)
        assert cancel_reminder(connection=connection, reminder_id=stop)
        assert fire_reminders(connection=connection, registry=registry,
                              now=last + timedelta(days=3)) == []
        assert list_reminders(connection=connection) == []
        listed = [format_reminder(reminder=r, timezone=hermosillo)
                  for r in list_reminders(connection=connection, include_done=True)]
        assert listed[0] == f"#{stop} · cancelled · every 1d · Nightly look"
        assert listed[-1] == f"#{once} · done · Merge the site PR"

        # A pending one is listed with its next time, and is in her digest
        soon = set_reminder(connection=connection, text="Standup check", now=last,
                            at_text="2026-11-30T07:00:00-07:00", every_text="1w",
                            until_text=None, timezone=hermosillo, role=None)
        line = format_reminder(reminder=list_reminders(connection=connection)[0],
                               timezone=hermosillo)
        assert line == f"#{soon} · next 2026-11-30T07:00:00-07:00 · every 1w · Standup check"

        # No overseer: nothing fires
        no_overseer = Registry(dispatcher=dispatcher, entries=[entry])
        assert fire_reminders(connection=connection, registry=no_overseer,
                              now=datetime(2026, 12, 1, tzinfo=UTC)) == []
        connection.close()

    # A run is classed by what it works on: the daily update, a reminder, else a message
    def pending(text: str, kind: str | None) -> PendingMessage:
        return PendingMessage(message_id=1, text=text, card_item_id=None, kind=kind)
    assert overseer_trigger([pending("Hi", None)]) == TRIGGER_MESSAGE
    assert overseer_trigger([pending("Hi", MESSAGE_ANSWER)]) == TRIGGER_MESSAGE
    assert overseer_trigger([pending("Due", MESSAGE_REMINDER)]) == TRIGGER_REMINDER
    assert overseer_trigger([pending(DAILY_UPDATE_TEXT, None)]) == TRIGGER_DAILY
    assert overseer_trigger([pending(MONTHLY_REVIEW_TEXT, None)]) == TRIGGER_MONTHLY

    # The secretary is a second top agent: her own session, folder, daily update, reminders and
    # questions; the overseer's stay as they were; a hand-over goes from the secretary to her only
    import tempfile as tempfile_secretary
    overseer_member = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    secretary_member = Member(name="Secretary", agent=AGENT_CLAUDE_CODE, model="haiku")
    registry_pair = Registry(dispatcher=registry_two.dispatcher, entries=registry_two.entries,
                             overseer=overseer_member, secretary=secretary_member)
    assert session_key_for(registry=registry_pair, member=overseer_member) == (
        AGENT_CLAUDE_CODE + SESSION_SUFFIX)
    assert session_key_for(registry=registry_pair, member=secretary_member) == (
        AGENT_CLAUDE_CODE + SESSION_SUFFIX + ":secretary")
    assert top_agent_folder(registry=registry_pair, member=overseer_member) == OVERSEER_DIR
    assert top_agent_folder(registry=registry_pair, member=secretary_member) == (
        OVERSEER_DIR.parent / "secretary")
    with tempfile_secretary.TemporaryDirectory() as folder_secretary:
        connection = open_state(db_path=Path(folder_secretary) / "state.db")
        now_secretary = datetime.now(UTC)

        # The daily update goes to the secretary, once a day, and not to the overseer
        assert request_daily_update(connection=connection, registry=registry_pair,
                                    now=now_secretary)
        assert not request_daily_update(connection=connection, registry=registry_pair,
                                        now=now_secretary)
        secretary_queue = list_pending_messages(connection=connection, project="Secretary")
        assert [m.text for m in secretary_queue] == [DAILY_UPDATE_TEXT]
        assert list_pending_messages(connection=connection, project="Overseer") == []

        # A reminder fires to the top agent that set it; one with no agent goes to the overseer
        add_reminder(connection=connection, text="Pay the rent",
                           at=now_secretary - timedelta(minutes=1), agent="Secretary")
        add_reminder(connection=connection, text="Check the mail",
                           at=now_secretary - timedelta(minutes=1))
        fired = fire_reminders(connection=connection, registry=registry_pair, now=now_secretary)
        assert len(fired) == 2
        reminded = [m.text.split(": ", 1)[1] for m in list_pending_messages(
            connection=connection, project="Secretary") if m.kind == MESSAGE_REMINDER]
        assert reminded == ["Pay the rent"]
        assert [m.text.split(": ", 1)[1] for m in list_pending_messages(
            connection=connection, project="Overseer") if m.kind == MESSAGE_REMINDER] == [
            "Check the mail"]

        # A question the secretary asks is hers to be answered, and the overseer's count is hers too
        question = ask_manager(connection=connection, registry=registry_pair, entry=entry,
                               text="Is the seed order in?", now=now_secretary, role=None,
                               no_ask=False, asker="Secretary")
        assert list_open_questions(connection=connection)[0].asker == "Secretary"
        assert get_question_asker(connection=connection, message_id=question) == "Secretary"
        connection.close()

    # A hand-over is the secretary's to make: it reaches the overseer, once; the overseer's own is
    # ignored; no hand-over, nothing
    with tempfile_secretary.TemporaryDirectory() as folder_handoff:
        connection = open_state(db_path=Path(folder_handoff) / "state.db")
        handed = ManagerOutcome(reply="Passing it on.", escalate=None,
                                handoff="The Acme invoice needs a decision.")
        assert hand_over(connection=connection, registry=registry_pair, member=secretary_member,
                         outcome=handed, run_id=5)
        assert not hand_over(connection=connection, registry=registry_pair,
                             member=secretary_member, outcome=handed, run_id=5)
        overseer_queue = list_pending_messages(connection=connection, project="Overseer")
        assert [m.text for m in overseer_queue] == [
            "From Secretary, handing over: The Acme invoice needs a decision."]
        assert not hand_over(connection=connection, registry=registry_pair, member=overseer_member,
                             outcome=handed, run_id=6)
        assert not hand_over(connection=connection, registry=registry_pair,
                             member=secretary_member, outcome=ManagerOutcome(
                                 reply="Fine.", escalate=None), run_id=7)
        connection.close()

    # The handing-over section is in the secretary's prompt, and not the overseer's
    prompt_secretary = build_overseer_prompt(name="Secretary", owner="Ada", messages=["Hi"],
                                             handoff_to="Overseer")
    assert "# Handing over" in prompt_secretary and "Overseer, the overseer" in prompt_secretary
    assert "# Handing over" not in build_overseer_prompt(name="Overseer", owner="Ada",
                                                         messages=["Hi"])

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
