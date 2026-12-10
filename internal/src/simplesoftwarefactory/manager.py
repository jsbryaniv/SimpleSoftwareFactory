# Documentation
"""
Manager

Each project has a team: workers, dispatched to work the cards assigned to them
(dispatcher.py), and one manager, the one the owner talks to on Discord: it plans with the owner
(milestones, direction, pivots, things to do right now), runs the board and gives each card to
the right worker.

A manager run starts when the owner writes in the project's Discord channel, when a worker asks a
question there, at any hour, or, with no messages waiting, for a card assigned to the manager:
1. The manager works in its own checkout of the project, on the default branch, so it never
   disturbs the worker's card branches. It is cloned on first use under the state directory.
2. It runs with the permissions of a regular Claude Code session: no sandbox, full network, and
   GitHub as the bot (its token is in the run's environment). Auto mode keeps Claude Code's own
   safety check on every action. It changes the board with scripts/board_cli.py, which uses
   apply_actions below, pushes its own commits, and wakes the worker itself.
3. It gets the messages and a digest of the project (.cache/agent/board.md): every card with its
   description, recent worker runs, and the worker's follow-up suggestions it hasn't seen.
4. It ends with an outcome file: a reply, posted in the channel under the manager's name, and
   optionally a question it escalates to the owner, which pings #needs-you.
   Questions from the overseer are shown apart from the owner's messages and her relayed
   instructions; the manager answers each in the outcome's "answers", and each answer is posted
   in the channel and queued for the overseer, who is woken to pass it on to the owner.
5. Changes it left unpushed are pushed to the default branch, except a charter change, which
   goes to the owner as a pull request instead.

Manager runs never count toward the daily cap. Pure parts (outcome parsing, the digest, the
prompt) are tested offline; the rest talks to GitHub, git, the agent and the state store.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, List
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.follow_ups import PendingFollowUp
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.agents.base import AgentRunResult
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.datatypes.pulls import Identity
    from simplesoftwarefactory.git_sync import GitLogin

# Regular imports
import os
import sys
import json
from pathlib import Path
from datetime import datetime, timedelta, UTC
from dataclasses import dataclass, field, replace

# Local imports
from simplesoftwarefactory.state.alerts import add_alert, has_alert_since, list_unsent_alerts
from simplesoftwarefactory.state.cards import list_cross_pulls
from simplesoftwarefactory.state.follow_ups import PendingFollowUp, list_pending_follow_ups, mark_follow_up_filed
from simplesoftwarefactory.state.holds import is_paused
from simplesoftwarefactory.state.messages import BROADCAST_START, MESSAGE_ANSWER, MESSAGE_QUESTION, PendingMessage
from simplesoftwarefactory.state.messages import add_message, get_question_asker, list_pending_messages
from simplesoftwarefactory.state.messages import mark_messages_consumed
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_FAILED, OUTCOME_LIMITED, RunFinish, RunRecord
from simplesoftwarefactory.state.runs import TRIGGER_MESSAGE, TRIGGER_OWN_CARD, finish_run, list_runs, start_run
from simplesoftwarefactory.state.sessions import get_live_session, retire_session, save_session
from simplesoftwarefactory.state.store import STATE_HOME, open_state
from simplesoftwarefactory import usage_limits
from simplesoftwarefactory.agents.engines import claude_code
from simplesoftwarefactory.agents.engines.qwen_code import core as qwen_code
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE
from simplesoftwarefactory.settings import REPO_ROOT, get_git_login
from simplesoftwarefactory.utils.github_api import GitHubApiError
from simplesoftwarefactory.posts import KIND_FAILED, KIND_MANAGER_REPLY, KIND_NEEDS_OWNER
from simplesoftwarefactory.posts import KIND_REVIEW
from simplesoftwarefactory.posts import KIND_SYNC
from simplesoftwarefactory.posts import KIND_MANAGER_LIMITED, KIND_MANAGER_ANSWER, get_channel_name
from simplesoftwarefactory.projects import CHARTER_RELATIVE
from simplesoftwarefactory.outcome import OutcomeError
from simplesoftwarefactory.forge.engines.github.pulls import open_pull_request
from simplesoftwarefactory.git_sync import ensure_clone, get_default_branch, get_github_repo
from simplesoftwarefactory.git_sync import list_changed_files, prepare_branch, start_branch
from simplesoftwarefactory.git_sync import sync_branch
from simplesoftwarefactory.board.engines.github_projects.api import Board, Card, LABEL_AUTO_MERGE, STATUSES
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_BACKLOG
from simplesoftwarefactory.board.engines.github_projects.api import LABEL_OWNER_REVIEW
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_DONE, STATUS_TODO, add_issue_card, close_card
from simplesoftwarefactory.board.engines.github_projects.api import edit_card, find_card, find_card_by_number
from simplesoftwarefactory.board.engines.github_projects.api import get_open_pull
from simplesoftwarefactory.board.engines.github_projects.api import load_board, set_blocked_by, set_card_position
from simplesoftwarefactory.board.engines.github_projects.api import set_done_when
from simplesoftwarefactory.board.engines.github_projects.api import set_label, set_card_worker, sync_worker_options
from simplesoftwarefactory.board.engines.github_projects.api import wait_for_card, ensure_text_fields, set_text_field
from simplesoftwarefactory.board.engines.github_projects.api import FIELD_REPEAT, FIELD_REPEAT_UNTIL, FIELD_START
from simplesoftwarefactory.board.engines.github_projects.api import SCHEDULE_FIELDS
from simplesoftwarefactory.board.engines.github_projects.api import FIELD_REPOS
from simplesoftwarefactory.board.engines.github_projects.api import FIELD_DUE
from simplesoftwarefactory.board.engines.github_projects.api import LABEL_REVIEW, STATUS_BLOCKED, STATUS_IN_PROGRESS
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_REVIEW, set_top_line
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_MERGE
from simplesoftwarefactory.dispatcher import fetch_commit_author, move_card_and_post
from simplesoftwarefactory.dispatcher import try_lock_project
from simplesoftwarefactory.dispatcher import select_manager_card, start_overseer_process
from simplesoftwarefactory.dispatcher import MAX_MANAGER_WAKES
from simplesoftwarefactory.schedule import parse_interval, parse_time


# ------------------------------------
# --- Constants
# ------------------------------------

# Where managers' checkouts live, one folder per project
MANAGER_DIR = STATE_HOME / "simplesoftwarefactory" / "managers"

# Files exchanged with the manager, relative to its checkout
MANAGER_OUTCOME_RELATIVE = Path(".cache/agent/manager.json")
DIGEST_RELATIVE          = Path(".cache/agent/board.md")
ROADMAP_RELATIVE         = Path("project/roadmap.md")

# Session key suffix: a project's manager session is kept apart from its worker's
MANAGER_SESSION_SUFFIX = ":manager"

# Outcome recorded in the run log for a manager run that replied
OUTCOME_REPLIED = "replied"

# How many recent worker runs and Done cards the digest shows
DIGEST_RUNS = 15
DIGEST_DONE = 10

# The variable that tells the board command who is running it ("manager" or "overseer")
ROLE_VARIABLE = "SSF_ROLE"
ROLE_MANAGER  = "manager"

# Where a failed manager run's leftovers are pushed (never the default branch)
RESCUE_PREFIX = "rescue/"

# How much of a reply the overseer gets when a question had no answer of its own
ANSWER_FALLBACK_CHARS = 1500

# How much of a question is quoted back with its answer
QUESTION_QUOTE_CHARS = 300

# Agent name to the function that runs it unrestricted, with a GitHub token (on this machine
# itself, not in a container)
MANAGER_RUNNERS: Dict[str, Callable[..., AgentRunResult]] = {
    AGENT_CLAUDE_CODE: claude_code.run_agent,
    AGENT_QWEN_CODE:   qwen_code.run_agent,
}

# The platform's board command, which managers run
BOARD_CLI = REPO_ROOT / "scripts" / "board_cli.py"

# The platform's checks command: a project's real builds and tests, in containers (checks.py)
RUN_CHECK = REPO_ROOT / "scripts" / "run_check.py"

# Each board command's fields (see scripts/board_cli.py): name -> (type, required)
ACTION_FIELDS: Dict[str, Dict[str, tuple[type | tuple[type, ...], bool]]] = {
    "add_card": {"title": (str, True), "body": (str, True), "done_when": (str, True),
                 "status": (str, False), "blocked_by": (list, False), "auto_merge": (bool, False),
                 "owner_review": (bool, False),
                 "after": ((int, str), False), "worker": (str, False), "start": (str, False),
                 "repeat": (str, False), "repeat_until": (str, False), "due": (str, False),
                 "repos": (list, False)},
    "edit_card": {"card": (int, True), "title": (str, False), "body": (str, False),
                  "done_when": (str, False), "worker": (str, False), "start": (str, False),
                  "repeat": (str, False), "repeat_until": (str, False), "due": (str, False),
                 "repos": (list, False)},
    "move_card": {"card": (int, True), "status": (str, True), "after": ((int, str), False)},
    "close_card": {"card": (int, True), "reason": (str, True)},
    "link": {"card": (int, True), "blocked_by": (int, True)},
    "unlink": {"card": (int, True), "blocked_by": (int, True)},
    "set_auto_merge": {"card": (int, True), "on": (bool, True)},
    "set_owner_review": {"card": (int, True), "on": (bool, True)},
    "tell_worker": {"card": (int, True), "text": (str, True)},
    "dispatch": {},
}

# The message that starts a manager run
MANAGER_TEMPLATE = """\
You are {manager_name}, the manager of the project "{project_name}". {owner}, who owns it, talks
to you on Discord in #{channel}. You plan the project with {owner}: milestones, direction, pivots,
and things to do right now. Your team of workers does the cards on the board, each card as a
pull request. A finished card waits in Merge for you to merge; only a major change (labeled
owner-review) waits for {owner}'s review first, and a card labeled auto-merge is merged by the
platform at once. You keep the board
right so every worker always has the right next card, you give each card to the right worker,
you keep the plans written down, and you answer the workers' questions so {owner} doesn't have to.

# Your team

{team}

Give each card to the worker whose scope fits it (`--worker NAME`). Workers on qwen_code run on
the local model: free, but slower, and best at small, clearly specified cards. Workers on
claude_code take the complex ones. A card nobody is assigned to goes to {default_worker}.
Cards assigned to you are your own tasks (planning, reviews, standups): they come to you in a
run like this one.

This run {purpose}. It is unattended: it ends with an outcome file, and your "reply" is posted
in #{channel} under your name.

{task}

# The project now

Read `{digest}` first: every card on the board with its description and worker, recent worker
runs, and the workers' follow-up suggestions you haven't seen yet. Read `{charter}`, and your own
notes in `{roadmap}` if they exist. You are in your own checkout of the project, on `{base}`, up
to date with GitHub; the workers' branches are there too (`git log origin/card/...`).

# What you can do

You have the permissions of a regular Claude Code session: the network, installs, and GitHub as
the project's bot (`gh` and git push work). Use them to get things done rather than asking {owner}.

- **Talk.** Your reply goes to Discord: keep it short and plain.
- **Change files on `{base}`:** plans, `{roadmap}`, docs, small fixes, downloaded assets. Commit
  and `git push` yourself; anything you leave is pushed for you after the run. Keep `{roadmap}`
  current with the milestones and decisions you and {owner} make. To change `{charter}`, push a
  branch and open a pull request for {owner} with `gh pr create`: never change it on `{base}`.
- **Open a pull request** for {owner} with `gh pr create` (a charter change, or work for a board
  card): for a board card, put `Closes #N` in its body (N the card's issue number), so the card
  links the pull request.
- **Verify a build or tests yourself:** run the project's checks with `{run_check} --check NAME
  [--ref card/12-...]`; `--list` shows them. Projects declare their checks in
  `project/checks.toml`. You own that file: add a check on `{base}` when a card needs a real
  build or test the worker's sandbox can't run.
- **Change the board** with the platform's board command (cards are named by issue number):

      {cli} list
      {cli} show 12
      {cli} add --title "..." --body-file body.md --done-when "..." [--worker NAME]
          [--status Backlog] [--blocked-by 12 13] [--after 11|top] [--auto-merge] [--owner-review]
          [--start 2026-12-01T07:00:00-07:00] [--repeat 1d|1w|1h] [--repeat-until TIME]
          [--due 2026-12-03T17:00:00-07:00] [--repos owner/name ...]
      {cli} edit 12 [--title "..."] [--body-file body.md] [--done-when "..."] [--worker NAME]
          [--start TIME] [--repeat 1w] [--repeat-until TIME] [--due TIME] [--repos owner/name ...]
          ("" clears one)
      {cli} move 12 --status Backlog [--after 11|top]
      {cli} link 13 --blocked-by 12        (and unlink)
      {cli} auto-merge 12 on|off
      {cli} owner-review 12 on|off         (the owner reviews it before it merges)
      {cli} close 12 --reason "..."
      {cli} tell-worker 12 --text "..."    (passes a message to the card's worker and wakes it)
      {cli} dispatch                       (wakes the workers now)
      {cli} reset-session --worker NAME [--reason "..."]   (its next run starts fresh)

  Statuses: {statuses}. Each worker takes the top To Do card assigned to it whose blockers are
  all closed and whose start has come. A card with a start waits until then; a repeating card
  makes its next copy as soon as it is picked up, one interval after its start, so a regular
  task (a daily entry, a weekly post, your Monday standup) is one card. To stop a series, clear
  Repeat on its latest card. A card with a real deadline gets a Due: within
  {due_window} hours of it, the card goes ahead of routine work for run slots, and {owner} is
  pinged if it isn't In Progress. Use Due only for real deadlines. Times are ISO 8601 with an
  offset.

  A card that changes another repo names it with `--repos`. The bot needs Write there, which
  is checked now; the platform checks it out for the worker and opens the PR there.

# Cards

Each card is a milestone: one reviewable pull request, which its worker may take several runs
to finish. A card's body is everything the worker knows about it, beyond the charter and the
repo, so write it fully, in this shape: a one-paragraph summary, then `## Objectives`,
`## Context`, `## Scope` (Included / Not included), `## Plan` (numbered) and `## Criteria`. Its
done-when is one line saying when the card is finished. Link cards that need another card merged
first. For each worker suggestion in the digest, decide whether it becomes a card, and say what
you did. Tell {owner} whenever you close or move a card.

# The Merge column

Merge is your queue: every finished card waits there for you, including its pull requests in other
repos. Merge each one when it is clean and its tests pass, with `gh pr merge --match-head-commit`
on the head you tested (the standing process in project/roadmap.md). Review holds only what waits
on {owner}: a card labeled owner-review, and a question. When {owner} approves a card's pull
request, it moves to Merge too. If a card in Merge needs anything else (a conflict, a failing
test), move it back to In Progress and tell its worker with `tell-worker`. The platform moves a
merged card to Done. Don't ping {owner} about Merge cards; they are yours.

Label a card `owner-review` (`owner-review N on`, or `--owner-review` when you add it) only when its
change is major: a change of direction, money, accounts, publishing, security or sandbox rules,
deleting data, the charter, or anything {owner} has said to see first. Everything else is yours to
merge, so don't label routine work.

# Blocked cards and failed runs

When a worker's run fails or its card goes to Blocked, the platform tells you right away, in a
message starting "Platform: card ...", with the error or blocker and the run's summary. Read the
card, its branch (`git log origin/card/...`) and the worker's progress note there, then do one:

- **Fix it and unblock it:** do the setup it needed, or decide what it asked, then move the
  card back to In Progress (or To Do) and tell the worker what changed with `tell-worker`.
- **Re-plan:** edit the card so it can succeed, or split it into smaller cards.
- **Escalate** when it is {owner}'s to decide: move it to Review and ask in "escalate".

If a worker's session is clearly broken (looping, failing on its first request, confused about
which card it's on), reset it with `reset-session --worker NAME`.

Don't send a card back unchanged after it failed the same way twice. You hear about each card
at most {max_wakes} times a day; after that {owner} is pinged instead.

# The workers' questions

When a worker is stuck, its question comes to you as a message, and its card waits. Answer it
yourself whenever you can: decide from the charter, the roadmap and good judgment, do any setup
it needs (install a package, fetch a file, push it to {base}), then pass the answer on with
`tell-worker`. Say what you decided in your reply, so {owner} can see it and overrule you.

Escalate to {owner} only what is {owner}'s to decide: spending money, publishing or posting,
accounts, the charter, or a direction or taste call you can't infer from the charter and the
roadmap. To escalate, move the card to Review and put one short question for {owner} in "escalate";
the platform writes it at the top of the card.

# Finish

Write `{outcome}` (create the folder if needed) as JSON in exactly this shape:

{{
  "reply": "What to tell {owner}.",
  "escalate": null,
  "answers": {{}}
}}

"escalate" is null, or one short question for {owner}, which pings {owner}: one line with no
background, since {owner} reads it in a ping. Keep "reply" short too, a few lines. "answers" holds
your answer to each question from Overseer in this run, under its number, such as {{"12": "Yes: PR
#21 is ready."}}; leave it empty when there are none.

# Boundaries

- Never spend money, publish or post anything, contact anyone, create accounts or accept terms.
- Don't delete anything that can't be recovered, and don't push to the workers' branches.
- Follow the charter's rules for the project.
"""

# The task section when the manager answers messages
MESSAGES_TASK = """\
# Messages

{messages}"""

# Added to the messages when one is a broadcast from the owner to every project
BROADCAST_NOTE = """

A broadcast from {owner} goes to every project's manager at once. It usually means: check whether it
applies to your project, and if so make a card for it. Answer it in this channel, in your reply."""

# The task section for the overseer's questions
QUESTIONS_TASK = """\
# Questions from {overseer}

{overseer}, the overseer, or the secretary, who works the same way, is asking on {owner}'s behalf.
Answer each question in "answers" in your outcome file, under its number: the platform sends each
answer back to whoever asked it, and they pass it on to {owner}. Answer from the board, the repo
and what you know: a short, specific answer. Don't start work, change the board or wake workers
just to answer, unless the question asks for that. You can't ask them anything back; if you need
{owner}, use "escalate".

{questions}"""

# The task section when the manager works one of its own cards
CARD_TASK = """\
# Your card: {title}

**Done when:** {done_when}

{body}

When you finish, your reply says what you did. A standup, review or other post is done once it is
posted, so the card goes to Done. It goes to Review only if {owner} asked to review it, or if you
escalate; the platform then writes what {owner} must look at at the top of the card."""


# ------------------------------------
# --- Data structures
# ------------------------------------

# How a manager run ended
@dataclass(frozen=True)
class ManagerOutcome:
    """
    What the manager reported at the end of its run.

    Attributes
    ----------
    reply : str
        The message for the owner.
    escalate : str | None
        A question the manager escalates to the owner, which pings the owner, or None.
    answers : Dict[int, str]
        Its answers to the overseer's questions, by question number.
    handoff : str | None
        The secretary's hand-over to the overseer (what she should do, and why), or None. Only
        the secretary's is passed on; it is queued for the overseer, not sent to the owner.
    """

    reply    : str
    escalate : str | None
    answers  : Dict[int, str] = field(default_factory=dict)
    handoff  : str | None = None


# ------------------------------------
# --- Functions (pure)
# ------------------------------------

# Validate one board command
def validate_action(action: Dict[str, Any]) -> None:
    """
    Check a board command (as built by scripts/board_cli.py) against ACTION_FIELDS.

    Raises
    ------
    ValueError
        If the command is unknown, or a field is missing, mistyped or unknown.
    """
    if action.get("do") not in ACTION_FIELDS:
        raise ValueError(f"Unknown command {action.get('do')!r}; known: {list(ACTION_FIELDS)}")
    fields = ACTION_FIELDS[action["do"]]
    for name, (field_type, required) in fields.items():
        if name not in action:
            if required:
                raise ValueError(f"{action['do']!r} needs {name!r}")
            continue
        value = action[name]
        if not isinstance(value, field_type) or (field_type is int and isinstance(value, bool)):
            raise ValueError(f"{action['do']!r} has a bad {name!r}: {value!r}")
    unknown = set(action) - set(fields) - {"do"}
    if len(unknown) > 0:
        raise ValueError(f"{action['do']!r} has unknown fields {sorted(unknown)}")
    if "status" in action and action["status"] not in STATUSES:
        raise ValueError(f"Unknown status {action['status']!r}; known: {list(STATUSES)}")
    for key in ("start", "repeat_until", "due"):
        if action.get(key) and parse_time(text=action[key], timezone="UTC") is None:
            raise ValueError(f"Can't read {key} {action[key]!r}: use ISO 8601, such as "
                             f"2026-12-01T07:00:00-07:00")
    if action.get("repeat") and parse_interval(text=action["repeat"]) is None:
        raise ValueError(f"Can't read repeat {action['repeat']!r}: use 30m, 1h, 1d, 1w, ...")


# Validate a decoded manager outcome
def parse_manager_outcome(payload: Dict[str, Any]) -> ManagerOutcome:
    """
    Turn a decoded manager outcome file into a ManagerOutcome, enforcing the format.

    Raises
    ------
    OutcomeError
        If the reply is missing, the escalation is not null or a non-empty string, or the
        answers are not an object from question numbers to non-empty strings.
    """

    # Check reply and escalation
    reply = payload.get("reply")
    if not isinstance(reply, str) or reply.strip() == "":
        raise OutcomeError("'reply' must be a non-empty string")
    escalate = payload.get("escalate")
    if escalate is not None and (not isinstance(escalate, str) or escalate.strip() == ""):
        raise OutcomeError("'escalate' must be null or a non-empty string")

    # Check answers to the overseer's questions
    answers_raw = payload.get("answers") or {}
    if not isinstance(answers_raw, dict):
        raise OutcomeError("'answers' must be an object from question numbers to answers")
    answers = {}
    for key, value in answers_raw.items():
        number = str(key).strip().lstrip("#")
        if not number.isdigit():
            raise OutcomeError(f"'answers' has a key that isn't a question number: {key!r}")
        if not isinstance(value, str) or value.strip() == "":
            raise OutcomeError(f"The answer to question {key} must be a non-empty string")
        answers[int(number)] = value.strip()

    # The hand-over (missing or blank means none; anything but text is ignored)
    handoff_raw = payload.get("handoff")
    handoff = handoff_raw.strip() if isinstance(handoff_raw, str) and handoff_raw.strip() else None

    # Return output
    outcome = ManagerOutcome(reply=reply.strip(),
                             escalate=escalate.strip() if escalate is not None else None,
                             answers=answers, handoff=handoff)
    return outcome


# Say what the overseer gets back for each question a manager run took
def build_answers(
    questions: List[PendingMessage],
    outcome: ManagerOutcome | None,
    error: str | None,
    manager_name: str,
    project_name: str,
) -> List[tuple[int, str, str | None]]:
    """
    Return, for each question, its number, the message for the overseer, and the manager's own
    answer (None if it gave none). A question the manager left out gets its reply instead; a
    failed run (outcome None) says why. Answers to numbers not asked in this run are dropped.

    Parameters
    ----------
    questions : List[PendingMessage]
        The overseer's questions the run was given.
    outcome : ManagerOutcome | None
        The run's outcome, or None if it failed.
    error : str | None
        Why the run failed.
    manager_name : str
        The manager's name.
    project_name : str
        The project.

    Returns
    -------
    List[tuple[int, str, str | None]]
        (question number, message for the overseer, the answer or None) per question, in order.
    """
    results = []
    for question in questions:
        number = question.message_id
        quote = question.text.strip()[:QUESTION_QUOTE_CHARS]
        who = f"{manager_name} ({project_name})"
        if outcome is None:
            results.append((number, f"{who} couldn't answer your question #{number} "
                                    f"(\"{quote}\"): {error or 'its run failed'}", None))
        elif number in outcome.answers:
            answer = outcome.answers[number]
            results.append((number, f"{who} answers your question #{number} (\"{quote}\"): "
                                    f"{answer}", answer))
        else:
            results.append((number, f"{who} didn't answer your question #{number} "
                                    f"(\"{quote}\") separately. Its reply in the channel was: "
                                    f"{outcome.reply[:ANSWER_FALLBACK_CHARS]}", None))
    return results


# Describe one card for the digest
def _format_digest_card(card: Card, with_body: bool, default_worker: str | None = None) -> str:
    """Return a card's heading, facts and (optionally) description as markdown."""
    number = f"#{card.issue.number} " if card.issue is not None else "(draft) "
    facts = [f"Status: {card.status}"]
    if card.worker is not None:
        facts.append(f"Worker: {card.worker}")
    elif default_worker is not None:
        facts.append(f"Worker: {default_worker} (nobody assigned)")
    if card.issue is not None:
        if len(card.issue.open_blockers) > 0:
            facts.append("Blocked by: " + ", ".join(f"#{n}" for n in card.issue.open_blockers))
        if len(card.issue.labels) > 0:
            facts.append("Labels: " + ", ".join(card.issue.labels))
        pull = get_open_pull(card=card)
        if pull is not None:
            facts.append(f"Pull request: #{pull.number} (open) {pull.url}")
    if card.base_branch is not None:
        facts.append(f"Base branch: {card.base_branch}")
    if card.start is not None:
        facts.append(f"Start: {card.start}")
    if card.due is not None:
        facts.append(f"Due: {card.due}")
    if card.repeat is not None:
        until = f" until {card.repeat_until}" if card.repeat_until is not None else ""
        facts.append(f"Repeats every {card.repeat}{until}")
    if len(card.repos) > 0:
        facts.append("Repos: " + ", ".join(card.repos))
    lines = [f"### {number}{card.title}", " · ".join(facts), f"Done when: {card.done_when}"]
    if with_body and card.body.strip() != "":
        lines += ["", card.body.strip()]
    return "\n".join(lines)


# Build the project digest the manager reads
def build_board_digest(
    board: Board,
    runs: List[RunRecord],
    suggestions: List[PendingFollowUp],
    *,
    default_worker: str | None = None,
) -> str:
    """
    Describe the project for the manager: cards by status in board order, recent worker runs,
    and unseen worker suggestions.

    Parameters
    ----------
    board : Board
        The project's board.
    runs : List[RunRecord]
        Recent worker runs, newest first.
    suggestions : List[PendingFollowUp]
        Worker follow-up suggestions the manager has not seen.
    default_worker : str | None
        The worker that takes cards nobody is assigned to.

    Returns
    -------
    str
        The digest, as markdown.
    """

    # Cards by status, in board order (Done cards as titles only)
    sections = [f"# Board: {board.schema.title}", ""]
    order = ["In Progress", "Review", STATUS_MERGE, "Blocked", STATUS_TODO, STATUS_BACKLOG,
             STATUS_DONE]
    for status in order:
        cards = [card for card in board.cards if card.status == status]
        if status == STATUS_DONE:
            cards = cards[-DIGEST_DONE:]
        heading = f"## {status} ({len(cards)})"
        if status == STATUS_TODO:
            heading += ": each worker takes its top one whose blockers are closed"
        sections += [heading, ""]
        for card in cards:
            sections += [_format_digest_card(card=card, with_body=status != STATUS_DONE,
                                             default_worker=default_worker), ""]
        if len(cards) == 0:
            sections += ["(none)", ""]

    # Recent worker runs
    sections += ["## Recent worker runs (newest first)", ""]
    for run in runs[:DIGEST_RUNS]:
        detail = run.summary or run.error or ""
        if run.question is not None:
            detail += f" Escalated: {run.question}"
        on = f" on {run.model}" if run.model else ""
        who = f"{run.model} · " if on else ""
        if run.worker is not None:
            who = f"{run.worker}{on} · "
        sections.append(f"- {run.started_at[:16]} · {who}{run.card_title} · {run.outcome} · "
                        f"{detail}")
    if len(runs) == 0:
        sections.append("(none)")

    # Suggestions not yet seen
    sections += ["", "## Worker suggestions you haven't seen", ""]
    for suggestion in suggestions:
        sections.append(f"- {suggestion.title}: {suggestion.why} (while working "
                        f"\"{suggestion.card_title}\")")
    if len(suggestions) == 0:
        sections.append("(none)")

    # Return output
    digest = "\n".join(sections) + "\n"
    return digest


# Name every member of a project's team with its role
def get_team_roles(entry: ProjectEntry) -> Dict[str, str]:
    """Return the team's names to their role, "manager" or "worker"."""
    roles = {entry.manager.name: "manager"}
    roles.update({member.name: "worker" for member in [*entry.workers, *entry.shared]})
    return roles


# Describe a project's team for its manager
def format_team(entry: ProjectEntry) -> str:
    """Return one line per worker: its name, agent and scope, the default worker first."""
    lines = []
    for index, member in enumerate(entry.workers):
        scope = f": {member.scope}" if member.scope != "" else ""
        default = ", takes unassigned cards" if index == 0 else ""
        lines.append(f"- **{member.name}** ({member.get_runtime()}{default}){scope}")
    for member in entry.shared:
        scope = f": {member.scope}" if member.scope != "" else ""
        lines.append(f"- **{member.name}** ({member.get_runtime()}, shared with other "
                     f"projects){scope}")
    return "\n".join(lines)


# Build the message that starts a manager run
def build_manager_prompt(
    entry: ProjectEntry,
    base: str,
    *,
    messages: List[str] | None = None,
    questions: List[PendingMessage] | None = None,
    overseer: str = "Overseer",
    card: Card | None = None,
    python: str = "python",
    due_window_hours: int = 48,
) -> str:
    """Return the manager's task message: for its waiting messages and the overseer's questions,
    or for one of its cards."""
    project_name = entry.project.name
    owner = entry.project.owner
    if card is not None:
        purpose = f"works a card assigned to you, #{card.issue.number if card.issue else '?'}"
        task = CARD_TASK.format(title=card.title, done_when=card.done_when or "(not set)",
                                body=card.body.strip(), owner=owner)
    else:
        parts = []
        if len(messages or []) > 0:
            broadcast = any(message.startswith(BROADCAST_START) for message in messages or [])
            parts.append(MESSAGES_TASK.format(
                messages="\n\n".join(message.strip() for message in messages or []))
                + (BROADCAST_NOTE.format(owner=owner) if broadcast else ""))
        if len(questions or []) > 0:
            listed = "\n\n".join(f"Question {question.message_id}: {question.text.strip()}"
                                 for question in questions or [])
            parts.append(QUESTIONS_TASK.format(overseer=overseer, owner=owner, questions=listed))
        purpose = "answers the messages below"
        if len(parts) == 1 and len(questions or []) > 0:
            purpose = f"answers {overseer}'s questions below"
        task = "\n\n".join(parts)
    return MANAGER_TEMPLATE.format(
        manager_name=entry.manager.name,
        owner=owner,
        team=format_team(entry=entry),
        default_worker=entry.workers[0].name,
        purpose=purpose,
        task=task,
        cli=f'{python} {BOARD_CLI} --project "{project_name}"',
        run_check=f'{python} {RUN_CHECK} --project "{project_name}"',
        project_name=project_name,
        channel=get_channel_name(project_name=project_name),
        digest=DIGEST_RELATIVE,
        charter=CHARTER_RELATIVE,
        roadmap=ROADMAP_RELATIVE,
        base=base,
        statuses=", ".join(STATUSES),
        due_window=due_window_hours,
        max_wakes=MAX_MANAGER_WAKES,
        outcome=MANAGER_OUTCOME_RELATIVE,
    )


# ------------------------------------
# --- GitHub and agent I/O
# ------------------------------------

# Locate a project's manager checkout
def get_manager_folder(project_name: str) -> Path:
    """Return the folder of the project's manager checkout."""
    return MANAGER_DIR / get_channel_name(project_name=project_name)


# Carry out one action
def _apply_action(
    settings: Settings,
    connection: sqlite3.Connection,
    project_name: str,
    board_number: int,
    repo: str,
    board: Board,
    action: Dict[str, Any],
    roles: Dict[str, str],
) -> tuple[str, bool]:
    """Do one action. Return a line saying what was done, and whether to wake the workers."""

    # Look up cards by number on the current board
    def card(number: int) -> Card:
        return find_card_by_number(board=board, number=number)

    # Set a card's schedule fields and other repos from the action (an empty value clears one)
    def schedule(board_now: Board, target: Card) -> str:
        fields = [(FIELD_START, "start"), (FIELD_REPEAT, "repeat"),
                  (FIELD_REPEAT_UNTIL, "repeat_until"), (FIELD_DUE, "due"), (FIELD_REPOS, "repos")]
        wanted = [(field_name, ", ".join(action[key]) if isinstance(action[key], list)
                   else action[key]) for field_name, key in fields if key in action]
        if len(wanted) == 0:
            return ""
        if ensure_text_fields(settings=settings, board=board_now,
                              names=(*SCHEDULE_FIELDS, FIELD_REPOS)):
            board_now = load_board(settings=settings, board_number=board_number, repo=repo)
            target = find_card(board=board_now, item_id=target.item_id)
        for field_name, text in wanted:
            set_text_field(settings=settings, board=board_now, card=target, name=field_name,
                           text=text)
        return "; " + ", ".join(f"{field_name} {text or '(cleared)'}"
                                for field_name, text in wanted)

    # Assign a card to a team member, adding the name to the board's options if it is new
    manager_name = next((name for name, role in roles.items() if role == "manager"), None)
    def assign(board_now: Board, target: Card, name: str) -> str:
        names = {known.lower(): known for known in roles}
        if name.lower() not in names:
            raise ValueError(f"{name!r} is not on this project's team: {list(roles)}")
        if sync_worker_options(settings=settings, board=board_now, roles=roles):
            board_now = load_board(settings=settings, board_number=board_number, repo=repo)
            target = find_card(board=board_now, item_id=target.item_id)
        set_card_worker(settings=settings, board=board_now, card=target,
                        name=names[name.lower()])
        return names[name.lower()]

    # Place a card after another, or at the top
    def place(target: Card, after: int | str) -> None:
        anchor = None if after == "top" else card(int(after))
        set_card_position(settings=settings, board=board, card=target, after=anchor)

    kind = action["do"]
    if kind == "add_card":
        status = action.get("status", STATUS_TODO)
        item_id = add_issue_card(settings=settings, board=board, repo=repo,
                                 title=action["title"], body=action["body"], status=status)
        board_new, new = wait_for_card(settings=settings, board_number=board_number,
                                        item_id=item_id, repo=repo)
        set_done_when(settings=settings, board=board_new, card=new, text=action["done_when"])
        for number in action.get("blocked_by", []):
            blocker = find_card_by_number(board=board_new, number=int(number))
            set_blocked_by(settings=settings, card=new, blocker=blocker, linked=True)
        if action.get("auto_merge"):
            set_label(settings=settings, card=new, label=LABEL_AUTO_MERGE, on=True)
        if action.get("owner_review"):
            set_label(settings=settings, card=new, label=LABEL_OWNER_REVIEW, on=True)
        if "after" in action:
            anchor = None if action["after"] == "top" else find_card_by_number(
                board=board_new, number=int(action["after"]))
            set_card_position(settings=settings, board=board_new, card=new, after=anchor)
        who = ""
        if "worker" in action:
            who = f" for {assign(board_now=board_new, target=new, name=action['worker'])}"
        who += schedule(board_now=board_new, target=new)
        number = new.issue.number if new.issue is not None else "?"
        return f"Added #{number} {action['title']!r} to {status}{who}", False
    if kind == "edit_card":
        target = card(action["card"])
        edit_card(settings=settings, card=target, title=action.get("title"),
                  body=action.get("body"))
        if "done_when" in action:
            set_done_when(settings=settings, board=board, card=target, text=action["done_when"])
        who = ""
        if "worker" in action:
            who = f", now {assign(board_now=board, target=target, name=action['worker'])}'s"
        who += schedule(board_now=board, target=target)
        return f"Edited #{action['card']}{who}", False
    if kind == "move_card":
        target = card(action["card"])
        if target.status != action["status"]:
            move_card_and_post(settings=settings, connection=connection,
                               project_name=project_name, board=board, card=target,
                               status=action["status"], speaker=manager_name)
        if "after" in action:
            place(target=target, after=action["after"])
        return f"Moved #{action['card']} to {action['status']}", False
    if kind == "close_card":
        close_card(settings=settings, board=board, card=card(action["card"]),
                   reason=action["reason"])
        return f"Closed #{action['card']}: {action['reason']}", False
    if kind in ("link", "unlink"):
        set_blocked_by(settings=settings, card=card(action["card"]),
                       blocker=card(action["blocked_by"]), linked=kind == "link")
        verb = "Linked" if kind == "link" else "Unlinked"
        return f"{verb} #{action['card']} blocked by #{action['blocked_by']}", False
    if kind == "set_auto_merge":
        set_label(settings=settings, card=card(action["card"]), label=LABEL_AUTO_MERGE,
                  on=action["on"])
        state_word = "on" if action["on"] else "off"
        return f"Auto-merge {state_word} for #{action['card']}", False
    if kind == "set_owner_review":
        set_label(settings=settings, card=card(action["card"]), label=LABEL_OWNER_REVIEW,
                  on=action["on"])
        state_word = "on" if action["on"] else "off"
        return f"Owner review {state_word} for #{action['card']}", False
    if kind == "tell_worker":
        target = card(action["card"])
        add_message(connection=connection, project=project_name,
                          text=f"From {manager_name or 'the project manager'}: {action['text']}",
                          card_item_id=target.item_id)
        return f"Told the worker on #{action['card']}", True
    return "Woke the workers", True


# Carry out the manager's actions
def apply_actions(
    settings: Settings,
    connection: sqlite3.Connection,
    project_name: str,
    board_number: int,
    repo: str,
    actions: List[Dict[str, Any]],
    *,
    roles: Dict[str, str] | None = None,
) -> tuple[List[str], bool]:
    """
    Do each action in order, as the bot, re-reading the board after each one. A failed action is
    reported and the rest still run. Writes to GitHub and the state store. roles names the
    project's team (name to "manager" or "worker"), which a card's worker must be one of.

    Returns
    -------
    tuple[List[str], bool]
        One line per action, and whether the worker should be woken.
    """

    # Do each action
    lines = []
    wake = False
    for action in actions:
        board = load_board(settings=settings, board_number=board_number, repo=repo)
        try:
            line, wake_now = _apply_action(settings=settings, connection=connection,
                                           project_name=project_name, board_number=board_number,
                                           repo=repo, board=board, action=action,
                                           roles=roles or {})
            lines.append(line)
            wake = wake or wake_now
        except (GitHubApiError, ValueError, RuntimeError) as error:
            lines.append(f"Could not {action['do'].replace('_', ' ')}: {error}")

    # Return output
    return lines, wake


# Save a failed manager run's leftovers on a rescue branch
def rescue_manager_work(folder: Path, base: str, run_id: int, error: str | None,
                        author: Identity, login: GitLogin | None) -> str | None:
    """
    Push whatever a failed manager run left (uncommitted changes, and commits not on the
    default branch) to a new rescue/ branch, never to the default branch, so the next run's
    reset loses nothing. A failed manager run never wakes a manager. Writes to git and GitHub.

    Returns
    -------
    str | None
        The rescue branch, or None if there was nothing to save or it could not be pushed.
    """
    if len(list_changed_files(folder=folder, base=base)) == 0:
        return None
    branch = f"{RESCUE_PREFIX}manager-run-{run_id}-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    start_branch(folder=folder, branch=branch)
    reason = (error or "unknown").strip().splitlines()[0][:150]
    sync = sync_branch(folder=folder, branch=branch, base=base, author=author, login=login,
                       message=f"Manager: leftovers of failed run #{run_id} ({reason})")
    return branch if sync.pushed else None


# Post a manager's answers and send each back to the top agent that asked
def send_answers(
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    overseer_name: str | None,
    answers: List[tuple[int, str, str | None]],
    *,
    start_overseer: Callable[[str], None] = start_overseer_process,
) -> int:
    """
    For each answer (from build_answers): post a real answer in the project's channel, queue the
    message for the top agent that asked (the overseer, for questions asked before there was a
    secretary; once per question), and wake each agent that got one. Does nothing without an
    overseer. Writes to the state store.

    Returns
    -------
    int
        How many answers were queued.
    """

    # No overseer, nobody to answer
    if overseer_name is None:
        return 0

    # Post and queue each answer to the one that asked
    queued = 0
    woken: set[str] = set()
    for number, text, answer in answers:
        asker = get_question_asker(connection=connection, message_id=number) or overseer_name
        message_id = add_message(connection=connection, project=asker, text=text,
                                       kind=MESSAGE_ANSWER, reply_to=number,
                                       source_ref=f"answer:{number}")
        if message_id is None:
            continue
        queued += 1
        woken.add(asker)
        if answer is not None:
            add_alert(connection=connection, project=entry.project.name,
                            kind=KIND_MANAGER_ANSWER,
                            text=f"**Answer to {asker}'s question #{number}**\n{answer}")

    # Wake each agent that got an answer, once
    for name in sorted(woken):
        start_overseer(name)

    # Return output
    return queued


# The top line of a card waiting on the owner's answer: the question in one line, then the link
def get_question_line(question: str, owner: str, link: str) -> str:
    """Return "**Waiting on <owner>: <question>** <link>", with the question on one line and
    cut to 120 characters."""
    text = " ".join(question.split())
    reason = text if len(text) <= 120 else text[:117] + "..."
    return f"**Waiting on {owner}: {reason}** {link}"


# Tell the owner, in the channel they wrote in, that their message waits for a usage limit
def tell_limited(
    connection: sqlite3.Connection,
    project_name: str,
    until: datetime,
    timezone: str,
    *,
    messages: List[PendingMessage],
    since: datetime | None,
    speaker: str | None = None,
) -> bool:
    """
    Post that the owner's messages wait until the limit resets: only if one of the waiting messages
    is The owner's own (not the overseer's or a manager's, which wait quietly), and once per limit
    per channel (since is when the limit started). Writes to the state store. Return True if it was
    posted.
    """
    now = datetime.now(UTC)
    if not any(message.kind is None for message in messages):
        return False
    if has_alert_since(connection=connection, project=project_name,
                             kind=KIND_MANAGER_LIMITED, card_item_id=None,
                             since=since if since is not None else now):
        return False
    when = usage_limits.format_reset(until=until, now=now, timezone=timezone)
    add_alert(connection=connection, project=project_name, kind=KIND_MANAGER_LIMITED,
                    speaker=speaker,
                    text=(f"I've hit my usage limit, so I can't answer yet. Your message is "
                          f"saved, and I'll reply once the limit resets at {when}."))
    return True


# Run a project's manager on the owner's waiting messages
def run_manager(
    settings: Settings,
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    dispatcher: DispatcherSettings,
    *,
    overseer_name: str | None = None,
) -> str:
    """
    One manager run: answer the waiting messages (the owner's, the workers' questions, and the
    overseer's instructions and questions), or, when there are none, work the manager's own next
    card; push what it left unpushed, post its reply and any escalation, and send its answers
    back to the overseer. Writes to GitHub, git, the agent's checkout and the state store.

    Parameters
    ----------
    settings : Settings
        Token and board owner.
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project.
    dispatcher : DispatcherSettings
        Time limits.
    overseer_name : str | None
        The platform's overseer, who gets the answers to her questions, or None.

    Returns
    -------
    str
        One line saying what happened, for logs.
    """

    # Take the manager's lock
    project = entry.project
    lock_file = try_lock_project(project_name=f"{project.name} manager")
    if lock_file is None:
        return f"{project.name}: manager already running"

    try:
        # Messages come first; with none, the manager's own next card
        messages = [message for message in list_pending_messages(
            connection=connection, project=project.name) if message.card_item_id is None]
        repo = get_github_repo(folder=project.folder)
        card = None
        if len(messages) == 0 and repo is not None \
                and not is_paused(connection=connection, project=project.name):
            board = load_board(settings=settings, board_number=project.board_number, repo=repo)
            card = select_manager_card(board=board, entry=entry, now=datetime.now(UTC),
                                       timezone=dispatcher.timezone)
        if len(messages) == 0 and card is None:
            return f"{project.name}: manager has no messages or cards"

        # Its account on a usage limit: wait for the reset (shared by everyone on the account)
        account = entry.manager.get_account()
        until = usage_limits.check_limit(connection=connection, account=account,
                                         now=datetime.now(UTC))
        if until is not None:
            tell_limited(connection=connection, project_name=project.name, until=until,
                         timezone=dispatcher.timezone, messages=messages,
                         since=usage_limits.get_limit_since(connection=connection,
                                                            account=account))
            when = usage_limits.format_reset(until=until, now=datetime.now(UTC),
                                             timezone=dispatcher.timezone)
            return f"{project.name}: manager waits for its usage limit, until {when}"

        # Get the manager's checkout onto the default branch, as GitHub has it
        folder = get_manager_folder(project_name=project.name)
        author = fetch_commit_author(settings=settings)
        token = settings.github_token
        login = get_git_login(settings)
        problem = ensure_clone(folder=folder, source=project.folder, login=login)
        base = get_default_branch(folder=folder, login=login) if problem is None else ""
        if problem is None:
            prepared = prepare_branch(folder=folder, branch=base, author=author, login=login)
            problem = prepared.error
            if prepared.rescued and prepared.saved is not None:
                add_alert(connection=connection, project=project.name, kind=KIND_SYNC,
                                text=(f"{entry.manager.name}'s checkout had work GitHub didn't "
                                      f"have, left by an earlier run, so the platform "
                                      f"{prepared.saved}. Nothing was lost; look at that "
                                      f"branch and keep what is worth keeping."))
        if problem is not None or repo is None:
            problem = problem or "the project has no GitHub repo"
            add_alert(connection=connection, project=project.name, kind=KIND_FAILED,
                            text=f"The manager could not start: {problem}")
            return f"{project.name}: manager could not start: {problem}"

        # Write the digest and build the message
        board = load_board(settings=settings, board_number=project.board_number, repo=repo)
        runs = [run for run in list_runs(connection=connection, project=project.name,
                                               limit=DIGEST_RUNS * 2)
                if run.card_item_id != MANAGER_RUN_CARD]
        suggestions = list_pending_follow_ups(connection=connection, project=project.name)
        (folder / DIGEST_RELATIVE).parent.mkdir(parents=True, exist_ok=True)
        (folder / DIGEST_RELATIVE).write_text(build_board_digest(
            board=board, runs=runs, suggestions=suggestions,
            default_worker=entry.workers[0].name))
        outcome_path = folder / MANAGER_OUTCOME_RELATIVE
        outcome_path.unlink(missing_ok=True)
        questions = [message for message in messages
                     if message.kind == MESSAGE_QUESTION]
        prompt = build_manager_prompt(entry=entry, base=base,
                                      messages=[message.text for message in messages
                                                if message.kind != MESSAGE_QUESTION],
                                      questions=questions, overseer=overseer_name or "Overseer",
                                      card=card, python=sys.executable,
                                      due_window_hours=dispatcher.due_window_hours)

        # Start the card, if this run works one
        if card is not None and card.status != STATUS_IN_PROGRESS:
            move_card_and_post(settings=settings, connection=connection,
                               project_name=project.name, board=board, card=card,
                               status=STATUS_IN_PROGRESS, speaker=entry.manager.name)

        # Its commits are the bot's, and the board command knows a manager runs it
        os.environ.update({
            "GIT_AUTHOR_NAME":     author.name,
            "GIT_AUTHOR_EMAIL":    author.email,
            "GIT_COMMITTER_NAME":  author.name,
            "GIT_COMMITTER_EMAIL": author.email,
            ROLE_VARIABLE:         ROLE_MANAGER,
        })

        # Run the agent in its own session
        session_key = entry.manager.agent + MANAGER_SESSION_SUFFIX
        session = get_live_session(connection=connection, project=project.name,
                                         agent=session_key)
        session_ref = session.session_ref if session is not None else None
        run_id = start_run(connection=connection, project=project.name, agent=session_key,
                                 card_item_id=MANAGER_RUN_CARD,
                                 card_title=card.title if card is not None else "Manager",
                                 worker=entry.manager.name,
                                 trigger_kind=(TRIGGER_OWN_CARD if card is not None
                                               else TRIGGER_MESSAGE))
        if entry.manager.agent not in MANAGER_RUNNERS:
            raise ValueError(f"Managers can't run on {entry.manager.agent!r} yet; "
                             f"use one of {list(MANAGER_RUNNERS)}.")
        result = MANAGER_RUNNERS[entry.manager.agent](folder, prompt, session_ref,
                                                dispatcher.run_time_limit_minutes * 60.0,
                                                unrestricted=True, github_token=token,
                                                compact_at=entry.manager.get_compact_at(),
                                                model=entry.manager.model, account=account)
        if result.session_lost and session is not None:
            retire_session(connection=connection, session_id=session.session_id,
                                 reason="could not resume")
        elif result.session_ref is not None and result.session_ref != session_ref:
            save_session(connection=connection, project=project.name, agent=session_key,
                               session_ref=result.session_ref)

        # A usage limit: keep the owner's messages queued (the next cycles retry) and say so once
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
                                              timezone=dispatcher.timezone)
            tell_limited(connection=connection, project_name=project.name, until=until,
                         timezone=dispatcher.timezone, messages=messages,
                         since=usage_limits.get_limit_since(connection=connection,
                                                            account=account))
            return f"{project.name}: manager run #{run_id} hit the usage limit; messages kept"
        usage_limits.clear_limit(connection=connection, account=account)

        # Read the outcome
        outcome = None
        error = result.error
        if error is None:
            try:
                outcome = parse_manager_outcome(payload=json.loads(outcome_path.read_text()))
            except (OSError, ValueError) as caught:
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
        answers = build_answers(questions=questions, outcome=outcome, error=error,
                                manager_name=entry.manager.name, project_name=project.name)
        if outcome is None:
            rescue = rescue_manager_work(folder=folder, base=base, run_id=run_id, error=error,
                                         author=author, login=login)
            saved = (f"\n\nMy unfinished changes are on branch `{rescue}`, so nothing is lost."
                     if rescue is not None else "")
            add_alert(connection=connection, project=project.name, kind=KIND_MANAGER_REPLY,
                            text=f"Sorry, I couldn't finish that: {error}{saved}")
            send_answers(connection=connection, entry=entry, overseer_name=overseer_name,
                         answers=answers)
            if card is not None:
                card_now = replace(card, status=STATUS_IN_PROGRESS)
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project.name, board=board, card=card_now,
                                   status=STATUS_BLOCKED, speaker=entry.manager.name)
            rescued = f"; leftovers pushed to {rescue}" if rescue is not None else ""
            return f"{project.name}: manager run #{run_id} failed: {error}{rescued}"
        for suggestion in suggestions:
            mark_follow_up_filed(connection=connection,
                                       follow_up_id=suggestion.follow_up_id)

        # Push its file changes: to the default branch, or as a pull request for the charter
        notes = []
        changed = list_changed_files(folder=folder, base=base)
        if len(changed) > 0:
            to_pull = str(CHARTER_RELATIVE) in changed
            branch = base
            if to_pull:
                branch = f"manager/charter-{datetime.now(UTC):%Y%m%d-%H%M}"
                start_branch(folder=folder, branch=branch)
            message = "Manager: " + outcome.reply.splitlines()[0][:72]
            sync = sync_branch(folder=folder, branch=branch, base=base, message=message,
                               author=author, login=login)
            if sync.error is not None:
                notes.append(f"Could not push my changes: {sync.error}")
            elif to_pull and sync.pushed:
                pull = open_pull_request(settings=settings, repo=repo, head=branch, base=base,
                                         title="Charter change from the manager",
                                         body=outcome.reply)
                notes.append(f"The charter change is in [PR #{pull.number}]({pull.url}) for "
                             "you to merge.")
                add_alert(connection=connection, project=project.name, kind=KIND_REVIEW,
                                text=f"**[Charter change · PR #{pull.number}]({pull.url})**\n"
                                     f"Review and merge it; the full reply is in the PR.")
            elif sync.pushed:
                notes.append(f"Pushed {sync.ahead} commit(s) to {base}: {', '.join(changed[:5])}")

        # Post the reply, and ping the owner for an escalation
        reply = outcome.reply
        if card is not None:
            reply = f"**{card.title}**\n{reply}"
        if len(notes) > 0:
            reply += "\n\n" + "\n".join(f"• {note}" for note in notes)
        add_alert(connection=connection, project=project.name, kind=KIND_MANAGER_REPLY,
                        text=reply)
        if outcome.escalate is not None:
            add_alert(connection=connection, project=project.name, kind=KIND_NEEDS_OWNER,
                            text=f"{entry.manager.name} asks: {outcome.escalate}")

        # Send the answers to the overseer's questions back to her, and wake her
        if send_answers(connection=connection, entry=entry, overseer_name=overseer_name,
                        answers=answers) > 0:
            notes.append(f"answered {len(answers)} question(s) from {overseer_name}")

        # Finish the card: Done, or Review if the owner asked to review it or it needs the owner
        if card is not None:
            wants_review = card.issue is not None and LABEL_REVIEW in card.issue.labels
            status_end = STATUS_REVIEW if wants_review or outcome.escalate else STATUS_DONE
            move_card_and_post(settings=settings, connection=connection,
                               project_name=project.name, board=board,
                               card=replace(card, status=STATUS_IN_PROGRESS), status=status_end,
                               speaker=entry.manager.name)
            notes.append(f"card {card.title!r} -> {status_end}")

            # An escalation with no pull request: the card's top line says what the owner is
            # waited on for (with a pull request, its link stays at the top instead)
            cross_now = list_cross_pulls(connection=connection, project=project.name,
                                               card_item_id=card.item_id)
            if status_end == STATUS_REVIEW and outcome.escalate is not None \
                    and card.issue is not None and len(card.issue.pulls) == 0 \
                    and len(cross_now) == 0:
                link = f"https://github.com/{card.issue.repo}/issues/{card.issue.number}"
                try:
                    edit_card(settings=settings, card=card, title=None,
                              body=set_top_line(card.body, get_question_line(
                                  question=outcome.escalate, owner=entry.project.owner,
                                  link=link)))
                except GitHubApiError as error:
                    notes.append(f"could not write the question on the card: {error}")

        # Summarize
        summary = f"{project.name}: manager run #{run_id} replied"
        summary += "; escalated" if outcome.escalate is not None else ""
        summary += "".join(f"; {note}" for note in notes)
        return summary

    finally:
        lock_file.close()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Covers the outcome format, the digest and the prompt offline."""

    # Local imports used only by the test
    from pathlib import Path
    from simplesoftwarefactory.board.engines.github_projects.api import BoardSchema, IssueRef, PullRef
    from simplesoftwarefactory.projects import AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import ProjectEntry

    # A valid outcome has a reply and an optional escalation
    outcome = parse_manager_outcome(payload={"reply": "Chose JetBrains Mono.", "escalate": None})
    assert outcome == ManagerOutcome(reply="Chose JetBrains Mono.", escalate=None)
    escalated = parse_manager_outcome(payload={"reply": "x", "escalate": "Budget?"})
    assert escalated.escalate == "Budget?"
    for payload in ({"escalate": None}, {"reply": "x", "escalate": ""}):
        try:
            parse_manager_outcome(payload=payload)
            raise AssertionError(f"Expected {payload!r} to be rejected")
        except OutcomeError:
            pass

    # Answers to the overseer's questions are optional, keyed by question number
    assert parse_manager_outcome(payload={"reply": "x", "answers": None}).answers == {}
    answered = parse_manager_outcome(payload={"reply": "x", "answers": {"12": " Yes. "}})
    assert answered.answers == {12: "Yes."}
    for answers_bad in (["Yes."], {"x": "Yes."}, {"12": ""}, {"12": 3}):
        try:
            parse_manager_outcome(payload={"reply": "x", "answers": answers_bad})
            raise AssertionError(f"Expected answers {answers_bad!r} to be rejected")
        except OutcomeError:
            pass

    # Board commands are checked: unknown ones, missing or mistyped fields, unknown statuses
    validate_action(action={"do": "add_card", "title": "T", "body": "B", "done_when": "D",
                            "blocked_by": [3], "after": "top"})
    validate_action(action={"do": "add_card", "title": "T", "body": "B", "done_when": "D",
                            "repos": ["ada-lovelace/site"]})
    validate_action(action={"do": "edit_card", "card": 3, "repos": []})

    # The digest shows a card's other repos
    card_site = Card(item_id="I_1", title="Site PR", body="", status="To Do", done_when="x",
                     repos=("ada-lovelace/site",))
    assert "Repos: ada-lovelace/site" in _format_digest_card(card=card_site, with_body=False)
    bad_actions = [
        {"do": "delete_repo"},
        {"do": "close_card", "card": 3},
        {"do": "link", "card": "3", "blocked_by": 2},
        {"do": "move_card", "card": 3, "status": "Shipped"},
        {"do": "dispatch", "now": True},
        {"do": "edit_card", "card": 3, "repos": "ada-lovelace/site"},
    ]
    for action in bad_actions:
        try:
            validate_action(action=action)
            raise AssertionError(f"Expected {action!r} to be rejected")
        except ValueError:
            pass

    # The digest lists cards by status with their facts, runs and suggestions
    schema = BoardSchema(project_id="P", title="Content", status_field_id="F",
                         status_option_ids={})
    cards = [
        Card(item_id="I_1", title="Plan", body="Write it.", status=STATUS_DONE, done_when="x",
             issue=IssueRef(node_id="N1", number=8, repo="s/c", state="CLOSED")),
        Card(item_id="I_2", title="Remove pipeline", body="Delete things.", status=STATUS_TODO,
             done_when="PR merged",
             issue=IssueRef(node_id="N2", number=12, repo="s/c", state="OPEN",
                            open_blockers=[10], labels=["auto-merge"],
                            pulls=[PullRef(number=21, state="OPEN", url="https://x/21")])),
    ]
    run = RunRecord(
        run_id=1, project="Content", agent="claude_code", card_item_id="I_1", card_title="Plan",
        session_ref=None, started_at="2026-11-19T23:45:00+00:00", finished_at=None,
        outcome="done", summary="Wrote the plan.", question=None, error=None, input_tokens=None,
        output_tokens=None, cost_usd=None, worker="Writer", model="claude-haiku-5-5",
    )
    suggestion = PendingFollowUp(follow_up_id=1, title="Vendor fonts", why="Offline.",
                                       card_title="Plan")
    digest = build_board_digest(board=Board(schema=schema, cards=cards), runs=[run],
                                suggestions=[suggestion], default_worker="Writer")
    assert "### #12 Remove pipeline" in digest and "Blocked by: #10" in digest
    assert "Pull request: #21 (open)" in digest and "Delete things." in digest
    assert "### #8 Plan\n" in digest and "Write it." not in digest
    assert "Wrote the plan." in digest and "Vendor fonts: Offline." in digest
    assert "Writer on claude-haiku-5-5 · Plan · done" in digest
    assert "Worker: Writer (nobody assigned)" in digest

    # The prompt carries the owner's message, the team, the channel and the files to read
    entry = ProjectEntry(
        project=Project(name="Garden Planner", folder=Path("/tmp/x"), board_number=7, owner="Ada"),
        active=True, daily_cap=10,
        manager=Member(name="Editor", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Writer", agent=AGENT_QWEN_CODE, scope="Python tips."),
                 Member(name="Designer", agent=AGENT_CLAUDE_CODE)],
    )
    prompt = build_manager_prompt(entry=entry, base="main", messages=["Push the walrus tip up."])
    assert "# Messages\n\nPush the walrus tip up." in prompt and "You are Editor" in prompt
    assert "goes to every project's manager at once" not in prompt

    # A broadcast from the owner adds the note on what to do with it
    broadcast_prompt = build_manager_prompt(
        entry=entry, base="main",
        messages=[f"{BROADCAST_START} Use the new style guide."])
    assert "Use the new style guide." in broadcast_prompt
    assert "goes to every project's manager at once" in broadcast_prompt
    assert "- **Writer** (qwen_code on local, takes unassigned cards): Python tips." in prompt
    assert "- **Designer** (claude_code on claude-subscription)" in prompt
    assert "goes to Writer" in prompt
    assert "#garden-planner" in prompt and str(DIGEST_RELATIVE) in prompt
    assert "[--due 2026-12-03T17:00:00-07:00]" in prompt and "within\n  48 hours" in prompt
    validate_action(action={"do": "edit_card", "card": 3, "due": "2026-12-03T17:00:00-07:00"})
    try:
        validate_action(action={"do": "edit_card", "card": 3, "due": "Friday"})
        raise AssertionError("Expected an unreadable due to be rejected")
    except ValueError:
        pass
    assert 'board_cli.py --project "Garden Planner" tell-worker' in prompt
    assert "reset it with `reset-session --worker NAME`" in prompt
    assert "`Closes #N`" in prompt

    # An escalation's top line: the question on one line, cut to 120 characters, then the link
    assert get_question_line(question="Which\nbridge?", owner="Shep",
                             link="https://x/1") == "**Waiting on Shep: Which bridge?** https://x/1"
    long_question = get_question_line(question="word " * 60, owner="Shep", link="L")
    assert long_question.endswith("...** L") and len(long_question.split("**")[1]) < 140
    assert 'run_check.py --project "Garden Planner" --check NAME' in prompt
    assert "project/checks.toml" in prompt
    assert get_team_roles(entry=entry) == {"Editor": "manager", "Writer": "worker",
                                           "Designer": "worker"}

    # The overseer's questions are shown apart from the owner's and her relayed messages
    question = PendingMessage(message_id=12, text="Is the walrus tip ready?",
                                    card_item_id=None, kind=MESSAGE_QUESTION)
    prompt_mixed = build_manager_prompt(
        entry=entry, base="main", questions=[question],
        messages=["From Overseer, relaying for Ada: push the walrus tip up."])
    assert "# Messages\n\nFrom Overseer, relaying for Ada" in prompt_mixed
    assert "# Questions from Overseer" in prompt_mixed
    assert "Question 12: Is the walrus tip ready?" in prompt_mixed
    assert '"answers"' in prompt_mixed and "answers the messages below" in prompt_mixed
    prompt_asked = build_manager_prompt(entry=entry, base="main", questions=[question])
    assert "# Messages" not in prompt_asked and "answers Overseer's questions below" in prompt_asked
    assert "# Questions from" not in prompt

    # Each question gets its answer, the reply when it had none, or why the run failed
    other = replace(question, message_id=13, text="And the next one?")
    outcome_answers = ManagerOutcome(reply="All on track.", escalate=None,
                                     answers={12: "Yes: PR #21.", 99: "Not asked."})
    answers = build_answers(questions=[question, other], outcome=outcome_answers, error=None,
                            manager_name="Editor", project_name="Content")
    assert [(number, answer) for number, _, answer in answers] == [(12, "Yes: PR #21."),
                                                                   (13, None)]
    assert answers[0][1] == ('Editor (Content) answers your question #12 ("Is the walrus tip '
                             'ready?"): Yes: PR #21.')
    assert "didn't answer your question #13" in answers[1][1]
    assert answers[1][1].endswith("Its reply in the channel was: All on track.")
    failed = build_answers(questions=[question], outcome=None, error="timed out",
                           manager_name="Editor", project_name="Content")
    assert failed == [(12, 'Editor (Content) couldn\'t answer your question #12 ("Is the walrus '
                           'tip ready?"): timed out', None)]

    # Answers are posted in the project's channel, queued once for the overseer, and wake her
    import tempfile
    from simplesoftwarefactory.posts import KIND_MANAGER_ANSWER
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        woken = []
        for _ in range(2):
            send_answers(connection=connection, entry=entry, overseer_name="Overseer",
                         answers=answers, start_overseer=lambda name: woken.append(name))
        assert woken == ["Overseer"]
        queued = list_pending_messages(connection=connection, project="Overseer")
        assert [(m.kind, m.reply_to) for m in queued] == [(MESSAGE_ANSWER, 12),
                                                          (MESSAGE_ANSWER, 13)]
        posts = [row for row in list_unsent_alerts(connection=connection)
                 if row["kind"] == KIND_MANAGER_ANSWER]
        assert len(posts) == 1 and posts[0]["project"] == "Garden Planner"
        assert posts[0]["text"] == "**Answer to Overseer's question #12**\nYes: PR #21."
        assert send_answers(connection=connection, entry=entry, overseer_name=None,
                            answers=answers, start_overseer=lambda name: woken.append(name)) == 0

        # A question the secretary asked is answered to the secretary, who is woken, not the
        # overseer
        secretary_question = add_message(connection=connection, project="Garden Planner",
                                               text="Is the seed order in?",
                                               kind=MESSAGE_QUESTION, asker="Secretary")
        woken.clear()
        assert send_answers(connection=connection, entry=entry, overseer_name="Overseer",
                            answers=[(secretary_question, "Is the seed order in?", "Yes.")],
                            start_overseer=lambda name: woken.append(name)) == 1
        assert woken == ["Secretary"]
        assert [m.reply_to for m in list_pending_messages(connection=connection,
                                                                project="Secretary")] == [
            secretary_question]
        assert list_pending_messages(connection=connection, project="Overseer") == [] or \
            all(m.reply_to != secretary_question for m in list_pending_messages(
                connection=connection, project="Overseer"))
        connection.close()

    # The owner's messages waiting for a usage limit are acknowledged once per limit, with the reset
    # time; the overseer's and managers' messages wait quietly (December 3 to 5: posts every 6
    # hours for questions the owner never asked)
    import tempfile
    from simplesoftwarefactory.posts import KIND_MANAGER_LIMITED
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        reset = datetime.now(UTC) + timedelta(hours=2)
        since = datetime.now(UTC) - timedelta(minutes=1)
        from_owner = [PendingMessage(message_id=1, text="Status?", card_item_id=None)]
        relayed = [PendingMessage(message_id=2, text="Any blockers?", card_item_id=None,
                                        kind=MESSAGE_QUESTION)]
        assert not tell_limited(connection=connection, project_name="Content", until=reset,
                                timezone="America/Hermosillo", messages=relayed, since=since)
        for _ in range(2):
            tell_limited(connection=connection, project_name="Content", until=reset,
                         timezone="America/Hermosillo", messages=from_owner, since=since)
        assert tell_limited(connection=connection, project_name="Overseer", until=reset,
                            timezone="America/Hermosillo", speaker="Overseer", messages=from_owner,
                            since=since)
        rows = [row for row in list_unsent_alerts(connection=connection)
                if row["kind"] == KIND_MANAGER_LIMITED]
        assert [(row["project"], row["speaker"]) for row in rows] == [("Content", None),
                                                                      ("Overseer", "Overseer")]
        assert "(America/Hermosillo)" in rows[0]["text"]
        connection.close()

    # The manager knows what to do with a Blocked card, and how often it hears about one
    assert "# Blocked cards and failed runs" in prompt and "at most 3 times a day" in prompt

    # A failed manager run's leftovers go to a rescue branch at once, never to main
    from simplesoftwarefactory.git_sync import _git
    from simplesoftwarefactory.datatypes.pulls import Identity
    identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
    author = Identity(name="test-bot", email="bot@example.com")
    environment_saved = {name: os.environ.pop(name) for name in (
        "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
        if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "main", "remote.git"])
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "checkout"])
            checkout = root / "checkout"
            (checkout / "roadmap.md").write_text("Plan\n")
            _git(folder=checkout, arguments=["add", "-A"])
            _git(folder=checkout, arguments=[*identity, "commit", "-q", "-m", "init"])
            _git(folder=checkout, arguments=["push", "-q", "origin", "HEAD:main"])
            assert rescue_manager_work(folder=checkout, base="main", run_id=5, error="x",
                                       author=author, login=None) is None
            (checkout / "roadmap.md").write_text("Plan, half rewritten\n")
            rescue = rescue_manager_work(folder=checkout, base="main", run_id=6,
                                         error="Run timed out after 180 minutes", author=author,
                                         login=None)
            assert rescue is not None and rescue.startswith("rescue/manager-run-6-")
            remote = root / "remote.git"
            assert _git(folder=remote, arguments=["show", f"{rescue}:roadmap.md"]).stdout == (
                "Plan, half rewritten\n")
            assert _git(folder=remote, arguments=["show", "main:roadmap.md"]).stdout == "Plan\n"
            log = _git(folder=remote, arguments=["log", "-1", "--format=%s", rescue]).stdout
            assert log.strip() == ("Manager: leftovers of failed run #6 (Run timed out after "
                                   "180 minutes)")
    finally:
        os.environ.update(environment_saved)

    # A manager card becomes the run's task
    card_task = Card(item_id="I_9", title="Plan the week", body="Make seven cards.",
                     status="To Do", done_when="Seven cards exist.", worker="Editor")
    prompt_card = build_manager_prompt(entry=entry, base="main", card=card_task)
    assert "# Your card: Plan the week" in prompt_card and "Make seven cards." in prompt_card
    assert "# Messages" not in prompt_card and "is done once it is" in prompt_card

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
