# Documentation
"""
Manager

Each project has a team: workers, dispatched to work the cards assigned to them, and one manager, the one the owner
talks to in the project's channel. The manager plans with the owner, runs the board and gives each card to the right
worker.

A manager run starts when the owner writes in the project's channel, when a worker asks a question, when the
overseer asks or passes something on, or, with no messages waiting, for a card assigned to the manager. The owner's
broadcast to every project is not answered as a message: it becomes a card of the manager's own, at the top of To Do,
so it waits, is retried and shows its progress like any other card:
1. The manager works in its own checkout of the project, on the base branch, so it never disturbs the workers' card
   branches. It is cloned on first use under the state directory.
2. It runs with the machine's own access, not contained like a worker, and acts on the forge as the platform. It
   changes the board with the platform's board command, pushes its own commits, and wakes the workers itself.
3. It gets the messages and a digest of the project: every card with its description, recent worker runs, and the
   workers' follow-up suggestions it has not seen.
4. It ends with an outcome file: a reply, posted in the channel under the manager's name, optionally a question it
   escalates to the owner, and its answer to each question the overseer asked, which is sent back to her.
5. It presents each finished card that waits for the owner: it writes a slide deck in its checkout and runs the
   board command's `present`, which makes the owner's review page (see dispatch/present).
6. Changes it left unpushed are pushed to the base branch, except a charter change, which goes to the owner as a
   pull request instead.

Manager runs never count toward the daily cap.

A manager with `sandbox = true` in config.toml runs contained instead: it holds no token and cannot read the config
folder, and it reaches the board command and the checks through the command exchange (command_exchange.py). Its own
commits are still pushed for it after the run.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.roles.run import MemberRun
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.git_sync import GitLogin
    from simplesoftwarefactory.state.follow_ups import PendingFollowUp
    from simplesoftwarefactory.state.messages import PendingMessage
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.datatypes.cards import Board, Card
    from simplesoftwarefactory.datatypes.pulls import Identity
    from simplesoftwarefactory.datatypes.runs import AgentRun

# Regular imports
import json
import secrets
import sys
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.agents.core import run_agent
from simplesoftwarefactory.board.core import add_card, edit_card, load_board, set_card_position
from simplesoftwarefactory.board.rules import get_open_pull, is_owner_review, set_top_line
from simplesoftwarefactory.forge.core import get_identity, open_pull
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.cards import get_unmoved_manager_run, list_card_pulls
from simplesoftwarefactory.state.cards import mark_manager_run_moved, record_manager_run
from simplesoftwarefactory.state.follow_ups import list_pending_follow_ups, mark_follow_up_filed
from simplesoftwarefactory.state.holds import is_paused
from simplesoftwarefactory.state.messages import BROADCAST_START, MESSAGE_ANSWER, MESSAGE_QUESTION
from simplesoftwarefactory.state.messages import add_message, get_question_asker, list_pending_messages
from simplesoftwarefactory.state.messages import mark_messages_consumed
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_FAILED, TRIGGER_MESSAGE, TRIGGER_OWN_CARD
from simplesoftwarefactory.state.runs import list_runs
from simplesoftwarefactory.state.sessions import get_live_session
from simplesoftwarefactory.folders import STATE_DIR
from simplesoftwarefactory.dispatch.decide import select_manager_card
from simplesoftwarefactory.dispatch.notices import MAX_MANAGER_WAKES, move_card_and_post
from simplesoftwarefactory.dispatch.slots import LOCK_DIR, try_lock_manager
from simplesoftwarefactory.projects import ROLE_MANAGER, ROLE_WORKER
from simplesoftwarefactory.roles.questions import QUESTION_QUOTE_CHARS
from simplesoftwarefactory.roles.run import finish_member_run, get_identity_environment, hold_limited_run
from simplesoftwarefactory.roles.run import run_member, tell_limited
from simplesoftwarefactory.roles.command_exchange import CommandWatcher, get_command_line
from simplesoftwarefactory.git_sync import ensure_clone, get_default_branch, list_changed_files, prepare_branch
from simplesoftwarefactory.git_sync import start_branch, sync_branch
from simplesoftwarefactory.outcome import OutcomeError
from simplesoftwarefactory.posts import KIND_FAILED, KIND_MANAGER_ANSWER, KIND_MANAGER_REPLY, KIND_NEEDS_OWNER
from simplesoftwarefactory.posts import KIND_REVIEW, KIND_SYNC, get_channel_name, get_report_style
from simplesoftwarefactory.projects import CHARTER_RELATIVE, get_project_repo
from simplesoftwarefactory.review_decks import DECK_DIR_RELATIVE, DECK_EXAMPLE, DECK_FILE, clear_deck
from simplesoftwarefactory.settings import get_board_source, get_git_login
from simplesoftwarefactory.usage_limits import check_limit, clear_limit, format_reset, get_limit_since


# ------------------------------------
# --- Constants
# ------------------------------------

# Where managers' checkouts live, one folder per project
MANAGER_DIR = STATE_DIR / "managers"

# Files exchanged with the manager, relative to its checkout
MANAGER_OUTCOME_RELATIVE = Path(".cache/agent/manager.json")
DIGEST_RELATIVE          = Path(".cache/agent/board.md")
ROADMAP_RELATIVE         = Path("project/roadmap.md")

# Session key suffix: a project's manager session is kept apart from its workers'
MANAGER_SESSION_SUFFIX = ":manager"

# Outcome recorded in the run log for a manager run that replied
OUTCOME_REPLIED = "replied"

# How many recent worker runs and Done cards the digest shows
DIGEST_RUNS = 15
DIGEST_DONE = 10

# Where a failed manager run's leftovers are pushed, never the base branch
RESCUE_PREFIX = "rescue/"

# How much of a reply the overseer gets when a question had no answer of its own
ANSWER_FALLBACK_CHARS = 1500

# How long the question at the top of an escalated card may be
QUESTION_LINE_CHARS = 120

# The platform's commands a manager runs, as modules of this package
BOARD_COMMAND = "simplesoftwarefactory.commands.board"
CHECK_COMMAND = "simplesoftwarefactory.commands.run_check"

# Their names, as a sandboxed manager asks for them, and all it may ask for
COMMAND_BOARD    = "board"
COMMAND_CHECK    = "run_check"
MANAGER_COMMANDS = (COMMAND_BOARD, COMMAND_CHECK)

# The order the digest lists the columns in: what needs attention first
DIGEST_ORDER = (
    Status.IN_PROGRESS,
    Status.REVIEW,
    Status.MERGE,
    Status.BLOCKED,
    Status.TODO,
    Status.BACKLOG,
    Status.DONE,
)

# The card a broadcast from the owner becomes: how long its title may be, its description and its Done when
BROADCAST_TITLE_CHARS = 60
BROADCAST_CARD_BODY = """\
{owner} wrote this in #general, to every project's manager at once:

{quote}

Check whether it applies to this project. If it does, do what it asks, or make the cards for your team to do it. If
it does not, say so in your reply and change nothing."""
BROADCAST_DONE_WHEN = "The broadcast is handled for this project, or the reply says why it does not apply."

# The message that starts a manager run
MANAGER_TEMPLATE = """\
You are {manager_name}, the manager of the project "{project_name}". {owner}, who owns it, talks
to you in #{channel}. You plan the project with {owner}: milestones, direction, pivots,
and things to do right now. Your team of workers does the cards on the board, each card as a
pull request. A finished card waits in Merge for you to merge; only a major change (labeled
owner-review) waits for {owner}'s review first, which you present to {owner} as a short slide
deck, and a card labeled auto-merge is merged by the platform at once. You keep the board
right so every worker always has the right next card, you give each card to the right worker,
you keep the plans written down, and you answer the workers' questions so {owner} doesn't have to.

# Your team

{team}

Give each card to the worker whose scope fits it (`--worker NAME`). Each worker is listed with the
tool and account it runs on. A worker on a local model is free, but slower, and best at small,
clearly specified cards; give the complex ones to the others. A card nobody is assigned to goes to {default_worker}.
Cards assigned to you are your own tasks (planning, reviews, standups): they come to you in a
run like this one.

This run {purpose}. It is unattended: it ends with an outcome file, and your "reply" is posted
in #{channel} under your name.

{task}

# The project now

Read `{digest}` first: every card on the board with its description and worker, recent worker
runs, and the workers' follow-up suggestions you haven't seen yet. Read `{charter}`, and your own
notes in `{roadmap}` if they exist. You are in your own checkout of the project, on `{base}`, up
to date with the forge; the workers' branches are there too (`git log origin/card/...`).

# What you can do

You run with this machine's own access, not contained like a worker: the network, installs, and
the forge as the platform's account (git push works). Use them to get things done rather than
asking {owner}.

- **Talk.** Your reply goes to #{channel}: plain, and in the report style below.
- **Change files on `{base}`:** plans, `{roadmap}`, docs, small fixes, downloaded assets. Commit
  and `git push` yourself; anything you leave is pushed for you after the run. Keep `{roadmap}`
  current with the milestones and decisions you and {owner} make. To change `{charter}`, push a
  branch and open a pull request for {owner}: never change it on `{base}`.
- **Open a pull request** for {owner} (a charter change, or work for a board card) from a branch
  you pushed: `{cli} open-pull --branch NAME --title "..." --body-file body.md [--card N]`. Name
  the card with `--card`, so the card links the pull request and closes when it merges.
- **Verify a build or tests yourself:** run the project's checks with `{run_check} --check NAME
  [--ref card/12-...]`; `--list` shows them. Projects declare their checks in
  `project/checks.toml`. You own that file: add a check on `{base}` when a card needs a real
  build or test the worker's sandbox can't run.
- **Change the board** with the platform's board command (cards are named by number):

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
      {cli} present 12 --headline "..."    (shows a card in Review to {owner}, from your slide deck)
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

  A card that changes another repo names it with `--repos`. The platform needs write access
  there, which is checked now; the platform checks it out for the worker and opens the PR there.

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
repos. Merge each one when it is clean and its tests pass, with
`{cli} merge-pull NUMBER [--repo owner/name] --head COMMIT`, naming the head commit you tested
(the standing process in project/roadmap.md). Review holds only what waits
on {owner}: a card labeled owner-review, and a question. When {owner} approves a card's pull
request, it moves to Merge too. If a card in Merge needs anything else (a conflict, a failing
test), tell its worker with `tell-worker`; the card stays in Merge while its worker fixes it, and
you merge it once it is clean. The platform moves a merged card to Done. Don't ping {owner} about
Merge cards; they are yours.

Label a card `owner-review` (`owner-review N on`, or `--owner-review` when you add it) only when its
change is major: a change of direction, money, accounts, publishing, security or sandbox rules,
deleting data, the charter, or anything {owner} has said to see first. Everything else is yours to
merge, so don't label routine work.

# Presenting to {owner}

{owner} reviews finished work from a short slide deck on a page the platform hosts, often on a
phone, and decides there, with Approve or Revise, without reading the code. You make that deck;
the worker does not. When a finished card waits in Review for {owner}, the platform tells you in
a message starting "Platform: present ...", and {owner} may ask you to present any card that is in
Review. For each one, read the card, its pull request and its branch, check the work yourself
where you can, then write the deck as `{deck}`, with its images beside it:

{deck_example}

- Three to six slides, in this order: what changed, as {owner} would see it in the product; each
  decision that was made, with the alternative turned down and why; what was not tested or is
  unsure; and what {owner} must decide, if anything.
- Show it. Run the product from the card's branch and take screenshots (before and after, where
  that helps), in a folder of its own such as a `git worktree`, so your checkout stays on
  `{base}`. For work with nothing to look at, make a diagram or a chart, or show the real output.
  One image per slide, as PNG or JPEG, named in "image".
- Keep "text" to a few short lines, or a list with one "- " item per line. No code and no file
  names, unless the decision is about them.
- Say only what is true of the work. The platform adds the card, the worker's summary and the
  pull requests itself.

Then present it: `{cli} present 12 --headline "One sentence saying what was done."` The platform
keeps the deck as the card's review page, pings {owner} with it, and removes the deck, so write
and present one card's deck before you start the next. {owner} hears about the card only when
you present it, so don't leave one waiting. When {owner} approves, the card moves to Merge for
you; when {owner} asks for changes, the note goes to the card's worker, and you present the card
again once it is back in Review.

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

# How to report

{report_style}

# Finish

Write `{outcome}` (create the folder if needed) as JSON in exactly this shape:

{{
  "reply": "What to tell {owner}.",
  "escalate": null,
  "answers": {{}}
}}

"escalate" is null, or one short question for {owner}, which pings {owner}: one line with no
background, since {owner} reads it in a ping. Keep "reply" to the report style above. "answers" holds
your answer to each question from the overseer in this run, under its number, such as {{"12": "Yes: PR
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
# --- Classes
# ------------------------------------

# How a manager run ended
@dataclass(frozen=True)
class ManagerOutcome:
    """
    What the manager reported at the end of its run.

    --- Attributes ---
    reply
        The message for the owner.
    escalate
        A question the manager escalates to the owner, which pings the owner, or None.
    answers
        Its answers to the overseer's questions, by question number.
    handoff
        The secretary's hand-over to the overseer (what she should do, and why), or None. Only
        the secretary's is passed on; it is queued for the overseer, not sent to the owner.
    """

    reply    : str
    escalate : str | None
    answers  : Dict[int, str] = field(default_factory=dict)
    handoff  : str | None = None


# ------------------------------------
# --- What the manager reads and writes
# ------------------------------------

# Validate a decoded manager outcome
def parse_manager_outcome(payload: Dict[str, Any]) -> ManagerOutcome:
    """
    Turn a decoded manager outcome file into a ManagerOutcome, enforcing the format.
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
    outcome = ManagerOutcome(
        reply=reply.strip(),
        escalate=escalate.strip() if escalate is not None else None,
        answers=answers,
        handoff=handoff,
    )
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

    --- Arguments ---
    questions
        The overseer's questions the run was given.
    outcome
        The run's outcome, or None if it failed.
    error
        Why the run failed.
    manager_name
        The manager's name.
    project_name
        The project.
    --- Returns ---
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
def format_digest_card(card: Card, *, has_body: bool, default_worker: str | None = None) -> str:
    """Return a card's heading, facts and (optionally) description as markdown."""
    number = f"#{card.number} " if card.number is not None else "(draft) "
    facts = [f"Status: {card.status}"]
    if card.worker is not None:
        facts.append(f"Worker: {card.worker}")
    elif default_worker is not None:
        facts.append(f"Worker: {default_worker} (nobody assigned)")
    if card.number is not None:
        if len(card.blockers) > 0:
            facts.append("Blocked by: " + ", ".join(f"#{n}" for n in card.blockers))
        if len(card.labels) > 0:
            facts.append("Labels: " + ", ".join(card.labels))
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
    if has_body and card.body.strip() != "":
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

    --- Arguments ---
    board
        The project's board.
    runs
        Recent worker runs, newest first.
    suggestions
        Worker follow-up suggestions the manager has not seen.
    default_worker
        The worker that takes cards nobody is assigned to.
    --- Returns ---
        The digest, as markdown.
    """

    # Cards by status, in board order (Done cards as titles only)
    sections = [f"# Board: {board.title}", ""]
    for status in DIGEST_ORDER:
        cards = [card for card in board.cards if card.status == status]
        if status == Status.DONE:
            cards = cards[-DIGEST_DONE:]
        heading = f"## {status} ({len(cards)})"
        if status == Status.TODO:
            heading += ": each worker takes its top one whose blockers are closed"
        sections += [heading, ""]
        for card in cards:
            text = format_digest_card(card, has_body=status != Status.DONE, default_worker=default_worker)
            sections += [text, ""]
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
    roles = {entry.manager.name: ROLE_MANAGER}
    roles.update({member.name: ROLE_WORKER for member in [*entry.workers, *entry.shared]})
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
        is_sandboxed: bool = False,
        due_window_hours: int = 48,
    ) -> str:
    """Return the manager's task message: for its waiting messages and the overseer's questions,
    or for one of its cards."""
    project_name = entry.project.name
    owner = entry.project.owner
    if card is not None:
        purpose = f"works a card assigned to you, #{card.number if card.number is not None else '?'}"
        task = CARD_TASK.format(
            title=card.title,
            done_when=card.done_when or "(not set)",
            body=card.body.strip(),
            owner=owner,
        )
    else:
        parts = []
        if len(messages or []) > 0:
            broadcast = any(message.startswith(BROADCAST_START) for message in messages or [])
            parts.append(MESSAGES_TASK.format(messages="\n\n".join(message.strip() for message in messages or []))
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
        report_style=get_report_style(owner=owner),
        team=format_team(entry=entry),
        default_worker=entry.workers[0].name,
        purpose=purpose,
        task=task,
        cli=f'{get_command_line(COMMAND_BOARD, python=python, is_sandboxed=is_sandboxed)} --project "{project_name}"',
        run_check=(
            f'{get_command_line(COMMAND_CHECK, python=python, is_sandboxed=is_sandboxed)} --project "{project_name}"'
        ),
        project_name=project_name,
        channel=get_channel_name(project_name=project_name),
        digest=DIGEST_RELATIVE,
        charter=CHARTER_RELATIVE,
        roadmap=ROADMAP_RELATIVE,
        base=base,
        statuses=", ".join(status.value for status in Status),
        due_window=due_window_hours,
        max_wakes=MAX_MANAGER_WAKES,
        outcome=MANAGER_OUTCOME_RELATIVE,
        deck=(DECK_DIR_RELATIVE / DECK_FILE).as_posix(),
        deck_example=DECK_EXAMPLE,
    )


# ------------------------------------
# --- After a run
# ------------------------------------

# Locate a project's manager checkout
def get_manager_folder(project_name: str, *, manager_dir: Path = MANAGER_DIR) -> Path:
    """Return the folder of the project's manager checkout."""
    folder = manager_dir / get_channel_name(project_name=project_name)
    return folder


# Save a failed manager run's leftovers on a rescue branch
def rescue_manager_work(
        folder: Path,
        base: str,
        run_id: int,
        error: str | None,
        author: Identity,
        login: GitLogin | None,
    ) -> str | None:
    """
    Push whatever a failed manager run left (uncommitted changes, and commits not on the
    default branch) to a new rescue/ branch, never to the default branch, so the next run's
    reset loses nothing. A failed manager run never wakes a manager. Writes to git and GitHub.

    --- Returns ---
        The rescue branch, or None if there was nothing to save or it could not be pushed.
    """
    if len(list_changed_files(folder=folder, base=base)) == 0:
        return None
    # The random suffix makes the name unique even for two rescues of the same run in the same second, which a
    # second-resolution time alone does not: the second push to such a name is rejected and the rescue is lost
    branch = f"{RESCUE_PREFIX}manager-run-{run_id}-{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    start_branch(folder=folder, branch=branch)
    reason = (error or "unknown").strip().splitlines()[0][:150]
    sync = sync_branch(
        folder=folder,
        branch=branch,
        base=base,
        author=author,
        login=login,
        message=f"Manager: leftovers of failed run #{run_id} ({reason})",
    )
    return branch if sync.pushed else None


# Post a manager's answers and send each back to the top agent that asked
def send_answers(
        connection: sqlite3.Connection,
        entry: ProjectEntry,
        overseer_name: str | None,
        answers: List[tuple[int, str, str | None]],
        *,
        start_top_agent: Callable[[str], None],
    ) -> int:
    """
    For each answer (from build_answers): post a real answer in the project's channel, queue the
    message for the top agent that asked (the overseer, for questions asked before there was a
    secretary; once per question), and wake each agent that got one. Does nothing without an
    overseer. Writes to the state store.

    --- Returns ---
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
        message_id = add_message(
            connection=connection,
            project=asker,
            text=text,
            kind=MESSAGE_ANSWER,
            reply_to=number,
            source_ref=f"answer:{number}",
        )
        if message_id is None:
            continue
        queued += 1
        woken.add(asker)
        if answer is not None:
            add_alert(
                connection=connection,
                project=entry.project.name,
                kind=KIND_MANAGER_ANSWER,
                text=f"**Answer to {asker}'s question #{number}**\n{answer}",
            )

    # Wake each agent that got an answer, once
    for name in sorted(woken):
        start_top_agent(name)

    # Return output
    return queued


# The top line of a card waiting on the owner's answer: the question in one line, then the link
def get_question_line(question: str, *, owner: str, link: str) -> str:
    """Return "**Waiting on <owner>: <question>** <link>", with the question on one line and
    cut to 120 characters."""
    text = " ".join(question.split())
    reason = text if len(text) <= QUESTION_LINE_CHARS else text[:QUESTION_LINE_CHARS - 3] + "..."
    return f"**Waiting on {owner}: {reason}** {link}"



# ------------------------------------
# --- One run
# ------------------------------------

# One manager run and what it calls out to
@dataclass(frozen=True, kw_only=True)
class ManagerPass:
    """
    What one manager run works with.

    --- Attributes ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    entry
        The project.
    dispatcher
        Time limits and the time zone.
    overseer_name
        The platform's overseer, who gets the answers to her questions, or None.
    start_top_agent
        Starts a top-level agent, by its name.
    run
        Runs an agent tool. Replaced in tests.
    lock_dir
        The folder the manager's lock is in.
    manager_dir
        The folder the managers' checkouts are in.
    """

    settings        : Settings
    connection      : sqlite3.Connection
    entry           : ProjectEntry
    dispatcher      : DispatcherSettings
    start_top_agent : Callable[[str], None]
    overseer_name   : str | None = None
    run             : Callable[..., AgentRun] = run_agent
    lock_dir        : Path = LOCK_DIR
    manager_dir     : Path = MANAGER_DIR


# Get the manager's checkout onto the base branch
def prepare_checkout(
        work: ManagerPass,
        folder: Path,
        *,
        author: Identity,
        login: GitLogin | None,
    ) -> Tuple[str, str | None]:
    """
    Clone the manager's checkout on first use and put it on the project's base branch, as the forge has it. Work an
    earlier run left there is saved on a branch of its own first, and the owner is told. Writes to the folder and
    the state store.

    --- Arguments ---
    work
        The run.
    folder
        The manager's checkout.
    author
        Who saved work is committed as.
    login
        Git's sign-in for the forge; None uses the machine's own.
    --- Returns ---
        The base branch, and error text if the checkout could not be made ready.
    """

    # Clone it on first use
    project = work.entry.project
    problem = ensure_clone(folder=folder, source=project.folder, login=login)
    if problem is not None:
        return "", problem

    # Match the base branch
    base = project.branch or get_default_branch(folder=folder, login=login)
    prepared = prepare_branch(folder=folder, branch=base, author=author, login=login)
    if prepared.rescued and prepared.saved is not None:
        add_alert(
            connection=work.connection,
            project=project.name,
            kind=KIND_SYNC,
            text=(
                f"{work.entry.manager.name}'s checkout had work the forge didn't have, left by an earlier run, so "
                f"the platform {prepared.saved}. Nothing was lost; look at that branch and keep what is worth "
                f"keeping."
            ),
        )

    # Return output
    return base, prepared.error


# Push the files a manager run changed
def push_manager_changes(
        work: ManagerPass,
        folder: Path,
        *,
        base: str,
        repo: str,
        reply: str,
        author: Identity,
        login: GitLogin | None,
    ) -> List[str]:
    """
    Push what the manager left unpushed: to the base branch, or, when it changed the charter, to a branch of its
    own with a pull request for the owner. Writes to the repo, the forge and the state store.

    --- Arguments ---
    work
        The run.
    folder
        The manager's checkout.
    base
        The base branch.
    repo
        The project's repo, as "owner/name".
    reply
        The manager's reply, whose first line names the commit.
    author
        Who the commit is made as.
    login
        Git's sign-in for the forge; None uses the machine's own.
    --- Returns ---
        Notes to add to the reply.
    """

    # Nothing changed, nothing to push
    notes: List[str] = []
    changed = list_changed_files(folder=folder, base=base)
    if len(changed) == 0:
        return notes

    # A charter change goes to a branch of its own
    is_charter = str(CHARTER_RELATIVE) in changed
    branch = base
    if is_charter:
        branch = f"manager/charter-{datetime.now(UTC):%Y%m%d-%H%M}"
        start_branch(folder=folder, branch=branch)
    message = "Manager: " + reply.splitlines()[0][:72]
    sync = sync_branch(folder=folder, branch=branch, base=base, message=message, author=author, login=login)

    # Say what happened to the changes
    if sync.error is not None:
        notes.append(f"Could not push my changes: {sync.error}")
    elif is_charter and sync.pushed:
        pull = open_pull(
            work.settings.forge,
            repo=repo,
            head=branch,
            base=base,
            title="Charter change from the manager",
            body=reply,
        )
        notes.append(f"The charter change is in [PR #{pull.number}]({pull.url}) for you to merge.")
        add_alert(
            connection=work.connection,
            project=work.entry.project.name,
            kind=KIND_REVIEW,
            text=(
                f"**[Charter change · PR #{pull.number}]({pull.url})**\n"
                f"Review and merge it; the full reply is in the PR."
            ),
        )
    elif sync.pushed:
        notes.append(f"Pushed {sync.ahead} commit(s) to {base}: {', '.join(changed[:5])}")

    # Return output
    return notes


# The status a manager's own card goes to when its run ends: Review when the owner must look, else Done; Blocked when
# the run failed and so there is no outcome
def get_manager_card_status(card: Card, outcome: ManagerOutcome | None) -> Status:
    """
    Return where a manager's run leaves its own card: Blocked with no outcome, Review when the owner reviews the card or
    the manager escalated, else Done.
    """
    if outcome is None:
        return Status.BLOCKED
    is_for_owner = is_owner_review(card=card) or outcome.escalate is not None
    status = Status.REVIEW if is_for_owner else Status.DONE
    return status


# Move a manager's own card to where its run left it, once, and record that it landed
def settle_manager_card(work: ManagerPass, board: Board, card: Card, status: Status) -> tuple[List[str], bool]:
    """
    Move a manager's own card to the status its run ended in. A card the manager put in Review during its run is left
    there, and a card already in that status is only recorded as moved. A board read or move that fails leaves the
    card where it is and not recorded as moved, so the next pass retries the move. Writes to the board and the state
    store.

    --- Arguments ---
    work
        The run.
    board
        The project's board, for the move.
    card
        The card the run worked.
    status
        The status the run ends in.
    --- Returns ---
        Notes for the logs, and whether the card is where its run left it.
    """

    # Read the board now: the manager may have presented the card during its run, or moved it already
    project_name = work.entry.project.name
    if status != Status.BLOCKED:
        try:
            board_now = load_board(get_board_source(work.settings, repo=get_project_repo(work.entry.project)))
        except ToolError as error:
            return [f"card {card.title!r} is not moved yet, as the board could not be read: {error}"], False
        status_now = next((now.status for now in board_now.cards if now.card_id == card.card_id), None)
        if status_now == Status.REVIEW:
            mark_manager_run_moved(connection=work.connection, card_item_id=card.card_id)
            return [f"card {card.title!r} stays in {Status.REVIEW}"], True
        if status_now == status:
            mark_manager_run_moved(connection=work.connection, card_item_id=card.card_id)
            return [f"card {card.title!r} is already {status}"], True

    # Move it, and record that it landed
    try:
        move_card_and_post(
            work.connection,
            project_name,
            board,
            replace(card, status=Status.IN_PROGRESS),
            status=status,
            speaker=work.entry.manager.name,
        )
    except ToolError as error:
        return [f"card {card.title!r} is not moved to {status} yet: {error}"], False
    mark_manager_run_moved(connection=work.connection, card_item_id=card.card_id)
    return [f"card {card.title!r} -> {status}"], True


# Finish the card a manager run worked
def finish_manager_card(work: ManagerPass, board: Board, card: Card, outcome: ManagerOutcome) -> List[str]:
    """
    Move the manager's own card on: to Done, or to Review if the owner reviews it or the manager escalated. A card
    the manager moved to Review itself during the run, by presenting it to the owner, is left there. An
    escalation with no pull request writes its question at the top of the card. Writes to the board and the state
    store.

    --- Arguments ---
    work
        The run.
    board
        The project's board.
    card
        The card the run worked.
    outcome
        What the manager reported.
    --- Returns ---
        Notes for the logs.
    """

    # Move the card where its run left it, leaving it in Review when the manager presented it during the run
    project_name = work.entry.project.name
    status = get_manager_card_status(card=card, outcome=outcome)
    notes, _ = settle_manager_card(work, board, card, status)

    # An escalation with no pull request: the card's top line says what the owner is waited on for
    recorded = list_card_pulls(connection=work.connection, project=project_name, card_item_id=card.card_id)
    has_pull = len(card.pulls) > 0 or len(recorded) > 0
    if outcome.escalate is not None and card.number is not None and not has_pull:
        line = get_question_line(outcome.escalate, owner=work.entry.project.owner, link=card.url or "")
        try:
            edit_card(board, card, body=set_top_line(card.body, line=line))
        except ToolError as error:
            notes.append(f"could not write the question on the card: {error}")

    # Return output
    return notes


# Turn the owner's broadcasts into cards of the manager's own
def file_broadcast_cards(work: ManagerPass, repo: str, broadcasts: List[PendingMessage]) -> List[str]:
    """
    Add one card per broadcast at the top of To Do, assigned to the project's manager, and take each broadcast off the
    manager's messages once its card exists. Writes to the board and the state store.

    --- Arguments ---
    work
        The run.
    repo
        The project's repo, as "owner/name".
    broadcasts
        The waiting broadcasts, oldest first.
    --- Returns ---
        Notes for the logs.
    --- Raises ---
    ToolError
        If the board could not be read or changed. A broadcast whose card was not added stays queued.
    """

    # One card each, newest on top, so the oldest is worked last only if several arrive at once
    entry = work.entry
    board = load_board(get_board_source(work.settings, repo=repo))
    notes = []
    for message in broadcasts:
        text = message.text.removeprefix(BROADCAST_START).strip()
        first_line = " ".join((text.splitlines() or [""])[0].split())
        title = first_line
        if len(title) > BROADCAST_TITLE_CHARS:
            title = title[:BROADCAST_TITLE_CHARS - 3] + "..."
        card = add_card(
            board,
            title=f"Broadcast: {title}",
            body=BROADCAST_CARD_BODY.format(
                owner=entry.project.owner,
                quote="\n".join(f"> {line}" for line in text.splitlines()),
            ),
            status=Status.TODO,
            done_when=BROADCAST_DONE_WHEN,
            worker=entry.manager.name,
        )
        set_card_position(board, card, after=None)
        mark_messages_consumed(connection=work.connection, message_ids=[message.message_id])
        notes.append(f"filed broadcast as card {card.title!r}")

    # Return output
    return notes


# Answer the waiting messages, or work the manager's next card
def manage_once(work: ManagerPass) -> str:
    """
    One manager run, with the manager's lock held: choose what to do, run the agent, and act on what it reported.
    Writes to the board, the forge, the manager's checkout and the state store.

    --- Arguments ---
    work
        The run.
    --- Returns ---
        One line saying what happened, for logs.
    """

    # Messages come first; with none, the manager's own next card
    connection, entry, dispatcher = work.connection, work.entry, work.dispatcher
    project, manager = entry.project, entry.manager
    pending = list_pending_messages(connection=connection, project=project.name)
    messages = [message for message in pending if message.card_item_id is None]
    repo = get_project_repo(project)

    # A broadcast from the owner becomes a card of the manager's own, worked like any other card
    notes_filed: List[str] = []
    broadcasts = [message for message in messages if message.text.startswith(BROADCAST_START)]
    if len(broadcasts) > 0 and repo is not None:
        try:
            notes_filed = file_broadcast_cards(work, repo, broadcasts)
        except ToolError as error:
            return f"{project.name}: manager could not file a broadcast as a card, so it stays queued: {error}"
        messages = [message for message in messages if message not in broadcasts]
    filed = "".join(f"; {note}" for note in notes_filed)

    # With no messages, its next card, unless card work is paused
    card = None
    if len(messages) == 0 and repo is not None and not is_paused(connection=connection, project=project.name):
        try:
            board_now = load_board(get_board_source(work.settings, repo=repo))
        except ToolError as error:
            return f"{project.name}: manager could not read the board, so its card waits: {error}{filed}"
        card = select_manager_card(board_now, entry, now=datetime.now(UTC), timezone=dispatcher.timezone)

        # A card whose run already ended is not run again: only its move is left, and that is retried
        ended = None
        if card is not None:
            ended = get_unmoved_manager_run(connection=connection, card_item_id=card.card_id)
        if card is not None and ended is not None:
            notes_moved, _ = settle_manager_card(work, board_now, card, Status(ended.status))
            notes_text = "; ".join(notes_moved)
            return (
                f"{project.name}: manager's card {card.title!r} already ran in run #{ended.run_id}, so it is not run "
                f"again; {notes_text}{filed}"
            )
    if len(messages) == 0 and card is None:
        return f"{project.name}: manager has no messages or cards{filed}"

    # Its account on a usage limit: wait for the reset, which everyone on the account shares
    account = manager.get_account()
    until = check_limit(connection=connection, account=account, now=datetime.now(UTC))
    if until is not None:
        tell_limited(
            connection,
            project.name,
            until,
            dispatcher.timezone,
            messages=messages,
            since=get_limit_since(connection=connection, account=account),
        )
        when = format_reset(until=until, now=datetime.now(UTC), timezone=dispatcher.timezone)
        return f"{project.name}: manager waits for its usage limit, until {when}"

    # Get the manager's checkout onto the base branch
    folder = get_manager_folder(project.name, manager_dir=work.manager_dir)
    author = get_identity(work.settings.forge)
    login = get_git_login(work.settings)
    base, problem = prepare_checkout(work, folder, author=author, login=login)
    if repo is None:
        problem = problem or "the project has no repo on the forge"
    if problem is not None or repo is None:
        add_alert(
            connection=connection,
            project=project.name,
            kind=KIND_FAILED,
            text=f"The manager could not start: {problem}",
        )
        return f"{project.name}: manager could not start: {problem}"

    # Write the digest and build the task message
    try:
        board = load_board(get_board_source(work.settings, repo=repo))
    except ToolError as error:
        return f"{project.name}: manager could not read the board, so it did not run: {error}"
    runs = list_runs(connection=connection, project=project.name, limit=DIGEST_RUNS * 2)
    suggestions = list_pending_follow_ups(connection=connection, project=project.name)
    digest = build_board_digest(
        board,
        [run for run in runs if run.card_item_id != MANAGER_RUN_CARD],
        suggestions,
        default_worker=entry.workers[0].name,
    )
    (folder / DIGEST_RELATIVE).parent.mkdir(parents=True, exist_ok=True)
    (folder / DIGEST_RELATIVE).write_text(digest)
    outcome_path = folder / MANAGER_OUTCOME_RELATIVE
    outcome_path.unlink(missing_ok=True)
    clear_deck(folder=folder)
    questions = [message for message in messages if message.kind == MESSAGE_QUESTION]
    is_sandboxed = bool(manager.is_sandboxed)
    prompt = build_manager_prompt(
        entry,
        base,
        messages=[message.text for message in messages if message.kind != MESSAGE_QUESTION],
        questions=questions,
        overseer=work.overseer_name or "Overseer",
        card=card,
        python=sys.executable,
        is_sandboxed=is_sandboxed,
        due_window_hours=dispatcher.due_window_hours,
    )

    # Start the card, if this run works one
    if card is not None and card.status != Status.IN_PROGRESS:
        try:
            move_card_and_post(
                connection,
                project.name,
                board,
                card,
                status=Status.IN_PROGRESS,
                speaker=manager.name,
            )
        except ToolError as error:
            return f"{project.name}: manager could not start its card {card.title!r}, so it did not run: {error}"

    # Run the agent in the manager's own session: with the machine's access and the platform's token, or contained,
    # holding no secret and reaching the platform's commands through the exchange
    session_key = manager.agent + MANAGER_SESSION_SUFFIX
    environment = get_identity_environment(author, role=ROLE_MANAGER)
    def run_now() -> MemberRun:
        started = run_member(
            connection,
            manager,
            folder,
            prompt,
            project_name=project.name,
            session_key=session_key,
            session=get_live_session(connection=connection, project=project.name, agent=session_key),
            card_id=MANAGER_RUN_CARD,
            card_title=card.title if card is not None else "Manager",
            trigger_kind=TRIGGER_OWN_CARD if card is not None else TRIGGER_MESSAGE,
            timeout_seconds=dispatcher.run_time_limit_minutes * 60.0,
            timezone=dispatcher.timezone,
            is_sandboxed=is_sandboxed,
            forge_token=login.token if login is not None and not is_sandboxed else None,
            environment=environment,
            run=work.run,
        )
        return started
    if is_sandboxed:
        with CommandWatcher(folder=folder, commands=MANAGER_COMMANDS, environment=environment):
            member_run = run_now()
    else:
        member_run = run_now()
    run_id = member_run.run_id

    # A usage limit: keep the messages queued for the next cycles, and say so once
    if member_run.agent.is_limited:
        hold_limited_run(
            connection,
            member_run,
            account,
            project_name=project.name,
            timezone=dispatcher.timezone,
            messages=messages,
        )
        return f"{project.name}: manager run #{run_id} hit the usage limit; messages kept"
    clear_limit(connection=connection, account=account)

    # Read the outcome and record the run
    outcome = None
    error = member_run.agent.error
    if error is None:
        try:
            outcome = parse_manager_outcome(json.loads(outcome_path.read_text()))
        except (OSError, ValueError) as caught:
            error = f"Run finished without a valid outcome: {caught}"
    # The run has ended: remember where its card goes before anything else can fail, so the card is not run again
    if card is not None:
        ends_at = get_manager_card_status(card=card, outcome=outcome)
        record_manager_run(connection, project.name, card.card_id, run_id, status=ends_at)
    finish_member_run(
        connection,
        member_run,
        outcome_name=OUTCOME_REPLIED if outcome is not None else OUTCOME_FAILED,
        summary=outcome.reply if outcome is not None else None,
        error=error,
    )
    mark_messages_consumed(connection=connection, message_ids=[message.message_id for message in messages])
    answers = build_answers(questions, outcome, error, manager_name=manager.name, project_name=project.name)

    # A failed run: save what it left, say so, and block the card it was working
    if outcome is None:
        rescue = rescue_manager_work(folder, base, run_id, error, author=author, login=login)
        saved = f"\n\nMy unfinished changes are on branch `{rescue}`, so nothing is lost." if rescue else ""
        add_alert(
            connection=connection,
            project=project.name,
            kind=KIND_MANAGER_REPLY,
            text=f"Sorry, I couldn't finish that: {error}{saved}",
        )
        send_answers(connection, entry, work.overseer_name, answers, start_top_agent=work.start_top_agent)
        if card is not None:
            settle_manager_card(work, board, card, Status.BLOCKED)
        rescued = f"; leftovers pushed to {rescue}" if rescue is not None else ""
        return f"{project.name}: manager run #{run_id} failed: {error}{rescued}"

    # The suggestions it was shown are seen now
    for suggestion in suggestions:
        mark_follow_up_filed(connection=connection, follow_up_id=suggestion.follow_up_id)

    # Push its file changes, then post the reply and ping the owner for an escalation
    notes = push_manager_changes(
        work,
        folder,
        base=base,
        repo=repo,
        reply=outcome.reply,
        author=author,
        login=login,
    )
    reply = f"**{card.title}**\n{outcome.reply}" if card is not None else outcome.reply
    if len(notes) > 0:
        reply += "\n\n" + "\n".join(f"• {note}" for note in notes)
    add_alert(connection=connection, project=project.name, kind=KIND_MANAGER_REPLY, text=reply)
    if outcome.escalate is not None:
        add_alert(
            connection=connection,
            project=project.name,
            kind=KIND_NEEDS_OWNER,
            text=f"{manager.name} asks: {outcome.escalate}",
        )

    # Send the answers to the overseer's questions back, and finish the card
    n_sent = send_answers(connection, entry, work.overseer_name, answers, start_top_agent=work.start_top_agent)
    if n_sent > 0:
        notes.append(f"answered {len(answers)} question(s) from {work.overseer_name}")
    if card is not None:
        notes += finish_manager_card(work, board, card, outcome)

    # Summarize
    line = f"{project.name}: manager run #{run_id} replied"
    line += "; escalated" if outcome.escalate is not None else ""
    line += "".join(f"; {note}" for note in notes) + filed

    # Return output
    return line


# Run a project's manager once
def run_manager(work: ManagerPass) -> str:
    """
    One manager run: answer the waiting messages, or, with none, work the manager's own next card; push what it
    left unpushed, post its reply and any escalation, and send its answers back to the overseer. One run per
    project at a time. Writes to the board, the forge, the manager's checkout and the state store.

    --- Arguments ---
    work
        The run: the project and what it calls out to.
    --- Returns ---
        One line saying what happened, for logs.
    """

    # Take the manager's lock
    lock_file = try_lock_manager(work.entry.project.name, lock_dir=work.lock_dir)
    if lock_file is None:
        return f"{work.entry.project.name}: manager already running"

    # Run, then let go of the lock
    try:
        line = manage_once(work)
    finally:
        lock_file.close()

    # Return output
    return line


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs a scripted agent on real git repos and a memory board and forge."""

    # Import test tools
    import os
    import tempfile
    from simplesoftwarefactory.state.holds import clear_pause, set_pause
    import pytest
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.git_sync import IDENTITY_VARIABLES, _git
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.follow_ups import PendingFollowUp
    from simplesoftwarefactory.state.messages import PendingMessage
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.agents.engines.memory import MemoryAgent, MemoryStep
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import Board, BoardSource, Card, Label, PullRef, PullState
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource, Identity
    from simplesoftwarefactory.datatypes.runs import AgentRun

    # A valid outcome has a reply and an optional escalation
    outcome = parse_manager_outcome({"reply": "Chose JetBrains Mono.", "escalate": None})
    assert outcome == ManagerOutcome(reply="Chose JetBrains Mono.", escalate=None)
    assert parse_manager_outcome({"reply": "x", "escalate": "Budget?"}).escalate == "Budget?"
    for payload in ({"escalate": None}, {"reply": "x", "escalate": ""}):
        with pytest.raises(OutcomeError):
            parse_manager_outcome(payload)

    # Answers to the overseer's questions are optional, keyed by question number
    assert parse_manager_outcome({"reply": "x", "answers": None}).answers == {}
    assert parse_manager_outcome({"reply": "x", "answers": {"12": " Yes. "}}).answers == {12: "Yes."}
    for answers_bad in (["Yes."], {"x": "Yes."}, {"12": ""}, {"12": 3}):
        with pytest.raises(OutcomeError):
            parse_manager_outcome({"reply": "x", "answers": answers_bad})

    # The digest lists cards by status with their facts, runs and suggestions
    card_site = Card(card_id="I_1", title="Site PR", status=Status.TODO, done_when="x", repos=("ada-lovelace/site",))
    assert "Repos: ada-lovelace/site" in format_digest_card(card_site, has_body=False)
    cards = [
        Card(card_id="I_1", title="Plan", body="Write it.", status=Status.DONE, number=8, done_when="x"),
        Card(
            card_id="I_2",
            title="Remove pipeline",
            body="Delete things.",
            status=Status.TODO,
            number=12,
            done_when="PR merged",
            blockers=(10,),
            labels=(Label.AUTO_MERGE,),
            pulls=(PullRef(number=21, state=PullState.OPEN, url="https://x/21"),),
        ),
    ]
    run = RunRecord(
        run_id=1,
        project="Content",
        agent="claude_code",
        card_item_id="I_1",
        card_title="Plan",
        session_ref=None,
        started_at="2026-11-19T23:45:00+00:00",
        finished_at=None,
        outcome="done",
        summary="Wrote the plan.",
        question=None,
        error=None,
        input_tokens=None,
        output_tokens=None,
        cost_usd=None,
        worker="Writer",
        model="claude-haiku-5-5",
    )
    suggestion = PendingFollowUp(follow_up_id=1, title="Vendor fonts", why="Offline.", card_title="Plan")
    board_digest = Board(source=BoardSource(engine="memory"), title="Content", cards=cards)
    digest = build_board_digest(board_digest, [run], [suggestion], default_worker="Writer")
    assert "### #12 Remove pipeline" in digest and "Blocked by: #10" in digest
    assert "Pull request: #21 (open)" in digest and "Delete things." in digest
    assert "### #8 Plan\n" in digest and "Write it." not in digest
    assert "Wrote the plan." in digest and "Vendor fonts: Offline." in digest
    assert "Writer on claude-haiku-5-5 · Plan · done" in digest
    assert "Worker: Writer (nobody assigned)" in digest

    # The prompt carries the owner's message, the team, the channel and the files to read
    def make_entry(folder: Path) -> ProjectEntry:
        entry = ProjectEntry(
            project=Project(name="Garden Planner", folder=folder, board_number=7, owner="Ada", repo="ada/garden"),
            active=True,
            daily_cap=10,
            manager=Member(name="Editor", agent=AGENT_CLAUDE_CODE),
            workers=[
                Member(name="Writer", agent=AGENT_QWEN_CODE, scope="Python tips."),
                Member(name="Designer", agent=AGENT_CLAUDE_CODE),
            ],
        )
        return entry
    entry = make_entry(Path("/tmp/x"))
    prompt = build_manager_prompt(entry, "main", messages=["Push the walrus tip up."])
    assert "# Messages\n\nPush the walrus tip up." in prompt and "You are Editor" in prompt

    # A sandboxed manager is told to reach the platform's commands through the exchange
    prompt_sandboxed = build_manager_prompt(entry, "main", messages=["Hello."], is_sandboxed=True)
    assert '.cache/platform/run board --project "Garden Planner"' in prompt_sandboxed
    assert f"-m {BOARD_COMMAND}" not in prompt_sandboxed and f"-m {CHECK_COMMAND}" not in prompt_sandboxed
    assert "goes to every project's manager at once" not in prompt
    assert "- **Writer** (qwen_code on local, takes unassigned cards): Python tips." in prompt
    assert "- **Designer** (claude_code on claude-subscription)" in prompt
    assert "goes to Writer" in prompt and "#garden-planner" in prompt and str(DIGEST_RELATIVE) in prompt
    assert "[--due 2026-12-03T17:00:00-07:00]" in prompt and "within\n  48 hours" in prompt
    assert f'-m {BOARD_COMMAND} --project "Garden Planner" tell-worker' in prompt
    assert "# How to report" in prompt and "Report to Ada as a short bullet list" in prompt
    assert "the card stays in Merge while its worker fixes it" in prompt and "move it back to In Progress" not in prompt
    assert f'-m {CHECK_COMMAND} --project "Garden Planner" --check NAME' in prompt
    assert "reset it with `reset-session --worker NAME`" in prompt and "project/checks.toml" in prompt
    assert "# Blocked cards and failed runs" in prompt and "at most 3 times a day" in prompt
    assert "# Presenting to Ada" in prompt and "`.cache/agent/review/deck.json`" in prompt
    assert f'-m {BOARD_COMMAND} --project "Garden Planner" present 12 --headline' in prompt
    assert get_team_roles(entry=entry) == {"Editor": "manager", "Writer": "worker", "Designer": "worker"}

    # The prompt names no chat or forge product: those belong to the engines
    for product in ("Discord", "GitHub", "gh pr"):
        assert product not in prompt, product

    # A broadcast from the owner adds the note on what to do with it
    broadcast = build_manager_prompt(entry, "main", messages=[f"{BROADCAST_START} Use the new style guide."])
    assert "Use the new style guide." in broadcast and "goes to every project's manager at once" in broadcast

    # An escalation's top line: the question on one line, cut short, then the link
    line = get_question_line("Which\nbridge?", owner="Ada", link="https://x/1")
    assert line == "**Waiting on Ada: Which bridge?** https://x/1"
    long_line = get_question_line("word " * 60, owner="Ada", link="L")
    assert long_line.endswith("...** L") and len(long_line.split("**")[1]) < 140

    # The overseer's questions are shown apart from the owner's and her relayed messages
    question = PendingMessage(message_id=12, text="Is the walrus tip ready?", card_item_id=None, kind=MESSAGE_QUESTION)
    relayed = ["From Overseer, relaying for Ada: push the walrus tip up."]
    prompt_mixed = build_manager_prompt(entry, "main", questions=[question], messages=relayed)
    assert "# Messages\n\nFrom Overseer, relaying for Ada" in prompt_mixed
    assert "# Questions from Overseer" in prompt_mixed and "Question 12: Is the walrus tip ready?" in prompt_mixed
    assert '"answers"' in prompt_mixed and "answers the messages below" in prompt_mixed
    prompt_asked = build_manager_prompt(entry, "main", questions=[question])
    assert "# Messages" not in prompt_asked and "answers Overseer's questions below" in prompt_asked
    assert "# Questions from" not in prompt

    # A manager card becomes the run's task
    card_task = Card(
        card_id="I_9",
        title="Plan the week",
        body="Make seven cards.",
        status=Status.TODO,
        number=9,
        url="https://b/9",
        done_when="Seven cards exist.",
        worker="Editor",
    )
    prompt_card = build_manager_prompt(entry, "main", card=card_task)
    assert "# Your card: Plan the week" in prompt_card and "Make seven cards." in prompt_card
    assert "# Messages" not in prompt_card and "is done once it is" in prompt_card

    # Each question gets its answer, the reply when it had none, or why the run failed
    other = replace(question, message_id=13, text="And the next one?")
    outcome_answers = ManagerOutcome(reply="All on track.", escalate=None, answers={12: "Yes: PR #21.", 99: "No."})
    answers = build_answers([question, other], outcome_answers, None, manager_name="Editor", project_name="Content")
    assert [(number, answer) for number, _, answer in answers] == [(12, "Yes: PR #21."), (13, None)]
    assert answers[0][1] == 'Editor (Content) answers your question #12 ("Is the walrus tip ready?"): Yes: PR #21.'
    assert "didn't answer your question #13" in answers[1][1]
    assert answers[1][1].endswith("Its reply in the channel was: All on track.")
    failed = build_answers([question], None, "timed out", manager_name="Editor", project_name="Content")
    text_failed = 'Editor (Content) couldn\'t answer your question #12 ("Is the walrus tip ready?"): timed out'
    assert failed == [(12, text_failed, None)]

    # Answers are posted in the project's channel, queued once for whoever asked, and wake them
    with tempfile.TemporaryDirectory() as folder_text:
        connection = open_state(db_path=Path(folder_text) / "state.db")
        woken: List[str] = []
        for _ in range(2):
            send_answers(connection, entry, "Overseer", answers, start_top_agent=woken.append)
        assert woken == ["Overseer"]
        queued = list_pending_messages(connection=connection, project="Overseer")
        assert [(each.kind, each.reply_to) for each in queued] == [(MESSAGE_ANSWER, 12), (MESSAGE_ANSWER, 13)]
        posts = [row for row in list_unsent_alerts(connection=connection) if row["kind"] == KIND_MANAGER_ANSWER]
        assert len(posts) == 1 and posts[0]["project"] == "Garden Planner"
        assert posts[0]["text"] == "**Answer to Overseer's question #12**\nYes: PR #21."
        assert send_answers(connection, entry, None, answers, start_top_agent=woken.append) == 0

        # A question the secretary asked is answered to the secretary, who is woken, not the overseer
        asked = add_message(
            connection=connection,
            project="Garden Planner",
            text="Is the seed order in?",
            kind=MESSAGE_QUESTION,
            asker="Secretary",
        )
        assert asked is not None
        woken.clear()
        secretary_answers: List[tuple[int, str, str | None]] = [(asked, "Is the seed order in?", "Yes.")]
        assert send_answers(connection, entry, "Overseer", secretary_answers, start_top_agent=woken.append) == 1
        assert woken == ["Secretary"]
        waiting = list_pending_messages(connection=connection, project="Secretary")
        assert [each.reply_to for each in waiting] == [asked]
        connection.close()

    # Whole runs: real git repos, a memory board and forge, and a scripted agent
    script = MemoryAgent()
    def run_scripted(folder_run: Path, prompt_run: str, *, engine: str, **options: object) -> AgentRun:
        return run_agent(folder_run, prompt_run, engine="memory", store=script, **options)  # type: ignore[arg-type]
    def make_step(payload: Dict[str, Any] | None, files: Dict[str, str] | None = None) -> MemoryStep:
        written = dict(files or {})
        if payload is not None:
            written[str(MANAGER_OUTCOME_RELATIVE)] = json.dumps(payload)
        return MemoryStep(files=written)
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=0,
        end_hour=24,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    saved = {name: os.environ.pop(name) for name in IDENTITY_VARIABLES if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
            author = Identity(name="test-bot", email="bot@example.com")

            # A remote with a roadmap and a charter, and the owner's checkout of it
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "main", "remote.git"])
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "project"])
            checkout = root / "project"
            (checkout / "project").mkdir()
            (checkout / "project" / "roadmap.md").write_text("Plan\n")
            (checkout / "project" / "charter.md").write_text("Charter\n")
            _git(folder=checkout, arguments=["add", "-A"])
            _git(folder=checkout, arguments=[*identity, "commit", "-q", "-m", "init"])
            _git(folder=checkout, arguments=["push", "-q", "origin", "HEAD:main"])
            remote = root / "remote.git"

            # A failed run's leftovers go to a rescue branch at once, never to the base branch
            assert rescue_manager_work(checkout, "main", 5, "x", author=author, login=None) is None
            (checkout / "project" / "roadmap.md").write_text("Plan, half rewritten\n")
            error_text = "Run timed out after 180 minutes"
            rescue = rescue_manager_work(checkout, "main", 6, error_text, author=author, login=None)
            assert rescue is not None and rescue.startswith("rescue/manager-run-6-")
            shown = _git(folder=remote, arguments=["show", f"{rescue}:project/roadmap.md"]).stdout
            assert shown == "Plan, half rewritten\n"
            assert _git(folder=remote, arguments=["show", "main:project/roadmap.md"]).stdout == "Plan\n"
            log = _git(folder=remote, arguments=["log", "-1", "--format=%s", rescue]).stdout
            assert log.strip() == "Manager: leftovers of failed run #6 (Run timed out after 180 minutes)"

            # The project, its board with a card of the manager's own, and its forge
            board_store = MemoryBoard(cards=[card_task])
            forge_store = MemoryForge()
            settings = Settings(
                board=BoardSource(engine="memory", options={OPTION_STORE: board_store}),
                forge=ForgeSource(engine="memory", options={OPTION_FORGE_STORE: forge_store}),
                chat=ChatSource(engine="memory"),
                checks="local",
            )
            connection = open_state(db_path=root / "state.db")
            started: List[str] = []
            work = ManagerPass(
                settings=settings,
                connection=connection,
                entry=make_entry(checkout),
                dispatcher=dispatcher,
                start_top_agent=started.append,
                overseer_name="Overseer",
                run=run_scripted,
                lock_dir=root / "locks",
                manager_dir=root / "managers",
            )
            def list_posts() -> List[Tuple[str, str]]:
                return [(row["kind"], row["text"]) for row in list_unsent_alerts(connection=connection)]

            # A message from the owner: the manager replies, and its roadmap change is pushed to the base branch
            add_message(connection=connection, project="Garden Planner", text="Plan the spring.")
            script.steps.append(make_step({"reply": "Planned it."}, {"project/roadmap.md": "Spring plan\n"}))
            line = run_manager(work)
            assert "manager run #1 replied" in line and "Pushed 1 commit(s) to main" in line
            assert _git(folder=remote, arguments=["show", "main:project/roadmap.md"]).stdout == "Spring plan\n"
            call = script.calls[-1]
            assert not call.is_sandboxed and call.environment["SIMPLESF_ROLE"] == ROLE_MANAGER
            assert "# Messages\n\nPlan the spring." in call.prompt
            assert (call.folder / DIGEST_RELATIVE).read_text().startswith("# Board: ")
            assert list_posts()[-1][0] == KIND_MANAGER_REPLY and "Planned it." in list_posts()[-1][1]
            assert list_pending_messages(connection=connection, project="Garden Planner") == []

            # A manager with the sandbox on runs contained, without the token, with the commands' client in its folder
            entry_sandboxed = replace(work.entry, manager=replace(work.entry.manager, is_sandboxed=True))
            add_message(connection=connection, project="Garden Planner", text="Anything new?")
            script.steps.append(make_step({"reply": "Nothing new."}))
            assert "replied" in run_manager(replace(work, entry=entry_sandboxed))
            call = script.calls[-1]
            assert call.is_sandboxed and call.environment["SIMPLESF_ROLE"] == ROLE_MANAGER
            assert (call.folder / ".cache" / "platform" / "run").is_file()
            assert ".cache/platform/run board" in call.prompt

            # With no messages, it works its own card: escalating sends the card to Review with the question on top
            script.steps.append(make_step({"reply": "Made five cards.", "escalate": "Two more, or stop at five?"}))
            line = run_manager(work)
            assert "escalated" in line and "card 'Plan the week' -> Review" in line
            assert script.calls[-1].session_ref is not None and "# Your card: Plan the week" in script.calls[-1].prompt
            card_now = board_store.cards[0]
            assert card_now.status == Status.REVIEW
            assert card_now.body.startswith("**Waiting on Ada: Two more, or stop at five?** https://b/9")
            assert (KIND_NEEDS_OWNER, "Editor asks: Two more, or stop at five?") in list_posts()

            # A card the manager put in Review during its run is not moved on to Done after it
            stale = replace(card_now, status=Status.IN_PROGRESS)
            board_stale = load_board(get_board_source(settings, repo=get_project_repo(work.entry.project)))
            notes = finish_manager_card(work, board_stale, stale, ManagerOutcome(reply="Presented it.", escalate=None))
            assert notes == ["card 'Plan the week' stays in Review"]
            assert board_store.cards[0].status == Status.REVIEW

            # A charter change goes to the owner as a pull request, never to the base branch
            add_message(connection=connection, project="Garden Planner", text="Tighten the charter.")
            script.steps.append(make_step({"reply": "Tightened it."}, {"project/charter.md": "Tighter charter\n"}))
            line = run_manager(work)
            assert "The charter change is in [PR #1]" in line and len(forge_store.pulls) == 1
            assert forge_store.pulls[0].head.startswith("manager/charter-")
            assert _git(folder=remote, arguments=["show", "main:project/charter.md"]).stdout == "Charter\n"

            # The overseer's question is answered back to her, and she is woken
            add_message(connection=connection, project="Garden Planner", text="On track?", kind=MESSAGE_QUESTION)
            number = list_pending_messages(connection=connection, project="Garden Planner")[0].message_id
            script.steps.append(make_step({"reply": "Answered.", "answers": {str(number): "Yes."}}))
            line = run_manager(work)
            assert "answered 1 question(s) from Overseer" in line and started == ["Overseer"]
            assert "Yes." in list_pending_messages(connection=connection, project="Overseer")[0].text

            # A run without a valid outcome says so, and what it left is saved on a rescue branch
            add_message(connection=connection, project="Garden Planner", text="Rewrite the roadmap.")
            script.steps.append(make_step(None, {"project/roadmap.md": "Half a rewrite\n"}))
            line = run_manager(work)
            assert "failed: Run finished without a valid outcome" in line and "leftovers pushed to rescue/" in line
            assert "Sorry, I couldn't finish that" in list_posts()[-1][1]
            assert _git(folder=remote, arguments=["show", "main:project/roadmap.md"]).stdout == "Spring plan\n"

            # A usage limit keeps the message for the next run and tells the owner once
            add_message(connection=connection, project="Garden Planner", text="Status?")
            script.steps.append(MemoryStep(run=AgentRun(is_limited=True, error="You have hit your usage limit")))
            assert "hit the usage limit; messages kept" in run_manager(work)
            assert len(list_pending_messages(connection=connection, project="Garden Planner")) == 1
            assert "waits for its usage limit" in run_manager(work)

            # Nothing waiting and no card: nothing runs
            connection.execute("DELETE FROM messages")
            connection.execute("DELETE FROM usage_limits")
            connection.commit()
            n_calls = len(script.calls)
            assert run_manager(work) == "Garden Planner: manager has no messages or cards"
            assert len(script.calls) == n_calls

            # A broadcast becomes a card of the manager's own, on top of To Do; while card work is paused it waits
            def send_broadcast(text: str) -> None:
                add_message(connection=connection, project="Garden Planner", text=f"{BROADCAST_START} {text}")
            set_pause(connection=connection, scope="Garden Planner", reason="test")
            send_broadcast("Use the new style guide.\nIt is in the docs.")
            line = run_manager(work)
            assert "no messages or cards; filed broadcast as card 'Broadcast: Use the new style guide.'" in line
            assert len(script.calls) == n_calls
            assert list_pending_messages(connection=connection, project="Garden Planner") == []
            filed_card = board_store.cards[0]
            assert (filed_card.status, filed_card.worker) == (Status.TODO, "Editor")
            assert "> Use the new style guide.\n> It is in the docs." in filed_card.body

            # Once card work resumes, the manager works it like any card of its own, and it ends in Done
            clear_pause(connection=connection, scope="Garden Planner")
            script.steps.append(make_step({"reply": "Made a card for the style guide."}))
            line = run_manager(work)
            assert "card 'Broadcast: Use the new style guide.' -> Done" in line
            assert "# Your card: Broadcast: Use the new style guide." in script.calls[-1].prompt

            # A repeating card of the manager's ran twice on 2026-12-21: its move failed after its reply, so it stayed
            # In Progress and the next pass ran it again. Now a refused move is retried, and the agent is not run again
            repeat_card = Card(
                card_id="I_50",
                title="Propose 5 Python tips",
                body="Five ideas.",
                status=Status.IN_PROGRESS,
                number=50,
                done_when="Five ideas posted.",
                worker="Editor",
            )
            board_store.cards = [repeat_card]
            refusals = {"moves": 1}
            def refuse_one_move(operation: str) -> bool:
                if operation != "move" or refusals["moves"] <= 0:
                    return False
                refusals["moves"] -= 1
                return True
            board_store.refuse = refuse_one_move
            script.steps.append(make_step({"reply": "Five ideas."}))
            calls = len(script.calls)
            line = run_manager(work)
            assert "replied" in line and "is not moved to Done yet" in line
            assert len(script.calls) == calls + 1 and board_store.cards[0].status == Status.IN_PROGRESS
            line = run_manager(work)
            assert "already ran in run #" in line and "not run again" in line and "-> Done" in line
            assert len(script.calls) == calls + 1 and board_store.cards[0].status == Status.DONE
            assert run_manager(work) == "Garden Planner: manager has no messages or cards"
            assert len(script.calls) == calls + 1

            # The same when the board cannot be read after the run: the move waits for the next pass, and the run
            # does not repeat
            board_store.cards = [replace(repeat_card, card_id="I_51", number=51)]
            reads = {"n": 0}
            def refuse_read_after_run(operation: str) -> bool:
                if operation != "read":
                    return False
                reads["n"] += 1
                return reads["n"] == 3
            board_store.refuse = refuse_read_after_run
            script.steps.append(make_step({"reply": "Five more."}))
            calls = len(script.calls)
            line = run_manager(work)
            assert "replied" in line and "could not be read" in line
            assert len(script.calls) == calls + 1 and board_store.cards[0].status == Status.IN_PROGRESS
            board_store.refuse = None
            line = run_manager(work)
            assert "already ran in run #" in line and board_store.cards[0].status == Status.DONE
            assert len(script.calls) == calls + 1

            # A run that ends without an outcome blocks its card; a refused block is retried the same way
            board_store.cards = [replace(repeat_card, card_id="I_52", number=52)]
            refusals["moves"] = 1
            board_store.refuse = refuse_one_move
            script.steps.append(make_step(None))
            calls = len(script.calls)
            line = run_manager(work)
            assert "failed: Run finished without a valid outcome" in line
            assert len(script.calls) == calls + 1 and board_store.cards[0].status == Status.IN_PROGRESS
            line = run_manager(work)
            assert "already ran in run #" in line and board_store.cards[0].status == Status.BLOCKED
            assert len(script.calls) == calls + 1
            board_store.refuse = None
            connection.close()
    finally:
        os.environ.update(saved)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
