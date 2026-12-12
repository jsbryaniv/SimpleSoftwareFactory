# Documentation
"""
Task Prompt

Builds the message handed to an agent at the start of a run. Agent-neutral: any agent that
can read files, edit files, and follow instructions can work from it.

The message gives the agent only what it needs (design.md section 4): the card itself, where
the charter and progress note are, how to end the run with an outcome file, and the boundaries.
It never includes the whole board or past history: the progress note carries continuity.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import List
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.projects import Member, Project
    from simplesoftwarefactory.checks.specs import CheckSpec
    from simplesoftwarefactory.git_sync import OtherRepo

# Regular imports
import os
from pathlib import Path

# Local imports
from simplesoftwarefactory.outcome import OUTCOME_EXAMPLE
from simplesoftwarefactory.board.rules import get_card_slug, is_owner_review
from simplesoftwarefactory.projects import CHARTER_RELATIVE, OUTCOME_RELATIVE, PROGRESS_DIR_RELATIVE
from simplesoftwarefactory.review_decks import DECK_DIR_RELATIVE, DECK_EXAMPLE, DECK_FILE


# ------------------------------------
# --- Constants
# ------------------------------------

# The command that starts Python on this system, as the worker should type it
PYTHON = "python" if os.name == "nt" else "python3"

# The body of every task message. Placeholders are filled by build_task_prompt.
TASK_TEMPLATE = """\
You are {member_name}, a worker on the project "{project_name}". You work the cards the project's
manager gives you, one at a time. This run is unattended: nobody is watching, and nobody can
answer questions until the run ends.
{role}
# Your card: {card_title}

**Done when:** {done_when}
{scheduled}
{card_body}
{stopped}{message}
# How to work

1. Read `{charter}` first. It says why the project exists, what success looks like, and what you
   may and may not do.
2. Read `{progress}` if it exists. It is your own working note for this card from earlier runs:
   sub-tasks done, sub-tasks left, and decisions made. Continue from it rather than starting over.
3. Work toward the card's Done when.
4. Before you finish, update `{progress}` so a fresh agent with no memory of this run could pick
   up where you left off. Keep it short: sub-tasks done, sub-tasks left, decisions made. When the
   card is done, delete the note.
5. Finish by writing `{outcome}` (create the folder if needed) as JSON in exactly this shape:

{outcome_example}

   - "headline": one sentence, no longer than 150 characters, that stands alone: what was done,
     or what {owner} needs to do. {owner} reads only this in their ping, with a link. Put the full
     detail in "summary", which goes on the pull request.
   - "done": the Done when is fully met.
   - "progress": real progress, but more is left on this card.
   - "blocked": you cannot continue; the summary says why.
   - "needs_owner": you need a decision or answer before you can go on; put it in "question".
     The project's manager answers it (asking {owner} if it must), and you continue in a later run.
   - "follow_ups": suggestions for the project's manager: work an agent could do later that is
     out of this card's scope. Leave the list empty if there is none, and do not do that work
     now. Anything {owner} must do goes in "summary" or "question", not here. Each follow-up is
     an object with "title" and "why", never a plain string.{known_follow_ups}

{branch_section}# Boundaries

- Stay inside this project folder. Settings files that appear in it during a run (such as
  `.bashrc`, `.gitconfig`, `.mcp.json`, `.idea`, `.vscode` or your own tool's folder) belong to
  your sandbox: ignore them.
- Never spend money, publish or post anything, contact anyone, create accounts, accept terms,
  delete anything that cannot be recovered, or change the charter. If the card needs any of
  these, stop and report "needs_owner" with the question.
- Do not change the project's board or cards. The platform does that from your outcome file.
"""

# Extra section with the worker's own scope and instructions
ROLE_TEMPLATE = """
# Your role

{text}
"""

# Extra section when the previous run was stopped by the time limit
STOPPED_TEMPLATE = """
# Your previous run was stopped

Your previous run on this card was stopped after {minutes} minutes, the platform's safety net
for runs that never finish. Its work so far was kept and pushed. That much time usually means a
command never returned, such as a server, a watcher, a prompt waiting for input, or an endless
loop. Look for anything like that before carrying on, and run anything long with a timeout or
in the background.
"""

# Extra section when the previous run's session outgrew the model's context
CONTEXT_FULL_TEMPLATE = """
# Your previous run ran out of context

Your previous run on this card died because its session no longer fit the model's context, so
this is a fresh session with none of its history. Its work so far was kept. Start from
`{progress}` rather than re-reading everything, and keep the context small: read only the files
you need, and large ones in parts (a range of lines, or a search for what you need); keep
command output short (pipe it through `tail` or `head`, use quiet flags). Update the progress note
as you finish each sub-task, so little is lost if this happens again.
"""

# Extra instruction listing follow-ups already reported on this card
KNOWN_FOLLOW_UPS_TEMPLATE = """
     Already reported for this card, so do not report again:
{titles}"""

# Extra section carrying the owner's message from the chat
MESSAGE_TEMPLATE = """
# Message from {owner}

{text}

Answer it or act on it in this run, within the boundaries below. Your outcome's "summary" (and
"question", if you ask one) is posted back to {owner} in the chat as your reply, so write it to
{owner}.
"""

# Extra section saying where the run's work goes
BRANCH_TEMPLATE = """# Where your work goes

You are on the git branch `{branch}`, made for this card from `{base}`. When you report "done",
the platform pushes the branch and opens a pull request into `{base}`. {review_text} You may
commit as you go; anything left uncommitted is committed for you. Do not push or switch
branches.{conflict}

"""

# How the pull request gets approved, for reviewed and automatically merged cards
REVIEW_TEXT = (
    "Its manager merges it when it is clean and its tests pass, unless the card is labeled"
    " owner-review: then {owner} reviews it first. Comments on the pull request come back to you in"
    " a later run. If your change is major (a change of direction, money, accounts, publishing,"
    " security or sandbox rules, deleting data, or the charter), add `\"review\": true` to the"
    " outcome file so {owner} reviews it first."
)
AUTO_MERGE_TEXT = (
    "This card is merged automatically, without {owner}'s review. If your change is risky, or you"
    " are unsure it is right, add `\"review\": true` to the outcome file and {owner} will review it"
    " first."
)

# Extra section on the slides the owner reviews finished work from (see review_decks)
REVIEW_DECK_TEMPLATE = """# Review deck

{owner} reviews finished work from a short slide deck, often on a phone, and decides there without
reading the code. {when} Write it as `{deck}`, with its images beside it:

{example}

- Three to six slides, in this order: what changed, as {owner} would see it in the product; each
  decision you made, with the alternative you turned down and why; what you did not test or are
  unsure of; and what {owner} must decide, if anything.
- Show it. Run the product and take screenshots (before and after, where that helps). For work
  with nothing to look at, make a diagram or a chart, or show the real output. One image per
  slide, as PNG or JPEG, named in "image".
- Keep "text" to a few short lines, or a list with one "- " item per line. No code and no file
  names, unless the decision is about them.
- Say only what is true of this run. The platform adds the card, your headline and summary, the
  pull request and the number of files changed itself.

"""

# When a worker writes a deck: always for a card the owner reviews, else only when it asks for the review
DECK_ALWAYS_TEXT = 'This card is labeled owner-review, so write one when you report "done".'
DECK_ASKED_TEXT  = 'Write one only when you report "done" and add `"review": true` to the outcome file.'

# Extra section for a project with checks: real builds and tests the platform runs (the checks package)
CHECKS_TEMPLATE = """# Checks

The platform runs this project's real builds and tests for you, outside your own sandbox. Run one
from the repo root, and read its output:

{lines}

    {python} .cache/checks/check NAME

It waits up to 8 minutes; if the check is still running, it tells you how to wait for it
again. Checks see this folder and write their output under `.cache/checks/`. To add or change a
check, ask the manager: they are read from `project/checks.toml` on the default branch.{problems}

"""

# Extra section for a card that also changes other repos, each checked out in the folder
OTHER_REPOS_TEMPLATE = """# Other repos

This card also changes these repos. Each is checked out inside your folder, on its own branch:

{lines}

Make the changes there. You may commit as you go; anything left is committed for you. When you
report "done", the platform pushes each branch and opens a pull request into each repo's
default branch for {owner} to review. Don't push, switch branches, or copy those files into this
repo.{conflicts}

"""

# Extra instruction when another repo's default branch could not be merged in cleanly
OTHER_CONFLICT_TEMPLATE = (
    "\n\n**First, in `{path}`:** `{base}` changed since its branch was made, and merging it"
    " conflicts. Run `git merge origin/{base}` there, resolve the conflicts keeping the intent of"
    " both sides, and commit the merge before anything else."
)

# Extra instruction when the base branch could not be merged in cleanly
CONFLICT_TEMPLATE = (
    "\n\n**First:** `{base}` changed since this branch was made, and merging it conflicts. Run"
    " `git merge origin/{base}`, resolve the conflicts keeping the intent of both sides, and"
    " commit the merge before anything else."
)



# ------------------------------------
# --- Functions
# ------------------------------------

# Locate a card's progress note
def get_progress_relative(card: Card) -> Path:
    """Return the card's progress note path, relative to the project folder."""
    return PROGRESS_DIR_RELATIVE / f"{get_card_slug(card=card)}.md"


# Build the task message for one run
def build_task_prompt(
        project: Project,
        card: Card,
        *,
        member: Member | None = None,
        known_follow_ups: List[str] | None = None,
        stopped_after_minutes: int | None = None,
        message: str | None = None,
        branch: str | None = None,
        base: str | None = None,
        has_conflict: bool = False,
        is_auto_merge: bool = False,
        checks: List[CheckSpec] | None = None,
        check_problems: List[str] | None = None,
        other_repos: List[OtherRepo] | None = None,
        folder: Path | None = None,
        is_context_full: bool = False,
    ) -> str:
    """
    Build the message that starts an agent's run on a card.

    --- Arguments ---
    project
        The project being worked.
    card
        The card to work.
    member
        The worker running it: its name, scope and instructions. None for an unnamed worker.
    known_follow_ups
        Titles of follow-ups already reported on this card, so they are not repeated.
    stopped_after_minutes
        If the previous run on this card was stopped by the time limit, that limit in minutes,
        so the agent knows and looks for what hung.
    message
        The owner's message from the chat, or the owner's feedback on the card's pull request.
    branch
        The card's git branch, if the project is a repo.
    base
        The default branch the card's branch comes from.
    has_conflict
        True if the default branch could not be merged in; the agent must merge it first.
    is_auto_merge
        True if the card's pull request is merged without the owner's review.
    checks
        The project's checks for this run (the checks package), or None.
    check_problems
        Problems with the project's checks.toml, told to the worker.
    other_repos
        The card's other repos, checked out in the folder (cross-repo work), or None.
    folder
        The worker's folder, so each other repo's checkout is named relative to it.
    is_context_full
        True if the previous run's session outgrew the model's context, so the agent starts
        from the progress note and keeps what it reads small.
    --- Returns ---
        The task message.
    """

    # Validate inputs
    if card.done_when is None or card.done_when.strip() == "":
        raise ValueError(f"Card {card.title!r} has no Done when. Add one before it is worked.")

    # Build optional lines
    if known_follow_ups is None:
        known_follow_ups = []
    role_parts = [] if member is None else [member.scope, member.instructions]
    role_text = "\n\n".join(part for part in role_parts if part.strip() != "")
    role = "" if role_text == "" else ROLE_TEMPLATE.format(text=role_text)
    stopped = ""
    if stopped_after_minutes is not None:
        stopped = STOPPED_TEMPLATE.format(minutes=stopped_after_minutes)
    if is_context_full:
        stopped += CONTEXT_FULL_TEMPLATE.format(progress=get_progress_relative(card=card))
    known_lines = "\n".join(f"       - {title}" for title in known_follow_ups)
    message_section = "" if message is None else MESSAGE_TEMPLATE.format(text=message.strip(), owner=project.owner)
    branch_section = ""
    if branch is not None:
        conflict_text = CONFLICT_TEMPLATE.format(base=base) if has_conflict else ""
        review_text = (AUTO_MERGE_TEXT if is_auto_merge else REVIEW_TEXT).format(owner=project.owner)
        branch_section = BRANCH_TEMPLATE.format(
            branch=branch,
            base=base,
            conflict=conflict_text,
            review_text=review_text,
            owner=project.owner,
        )
        branch_section += REVIEW_DECK_TEMPLATE.format(
            owner=project.owner,
            when=DECK_ALWAYS_TEXT if is_owner_review(card=card) else DECK_ASKED_TEXT,
            deck=(DECK_DIR_RELATIVE / DECK_FILE).as_posix(),
            example=DECK_EXAMPLE,
        )
    if checks:
        lines = "\n".join(f"- `{check.name}`: {check.description} (up to "
                          f"{check.timeout_minutes} min)" for check in checks)
        problems = "".join(f"\n\nchecks.toml has a problem: {problem}"
                           for problem in check_problems or [])
        branch_section += CHECKS_TEMPLATE.format(lines=lines, problems=problems, python=PYTHON)
    if other_repos:
        def relative(other: OtherRepo) -> str:
            if folder is not None and other.folder.is_relative_to(folder):
                return str(other.folder.relative_to(folder))
            return str(other.folder)
        lines = "\n".join(f"- {other.repo} in `{relative(other)}`, on `{other.branch}`, made from "
                          f"`{other.base}`." for other in other_repos)
        conflicts = "".join(OTHER_CONFLICT_TEMPLATE.format(path=relative(other), base=other.base)
                            for other in other_repos if other.conflict)
        branch_section += OTHER_REPOS_TEMPLATE.format(lines=lines, conflicts=conflicts, owner=project.owner)
    known = ""
    if len(known_follow_ups) > 0:
        known = KNOWN_FOLLOW_UPS_TEMPLATE.format(titles=known_lines)

    # Fill template
    prompt = TASK_TEMPLATE.format(
        project_name=project.name,
        owner=project.owner,
        member_name=member.name if member is not None else "the worker",
        scheduled=f"**Scheduled for:** {card.start}\n" if card.start is not None else "",
        role=role,
        card_title=card.title,
        done_when=card.done_when.strip(),
        card_body=card.body.strip(),
        charter=CHARTER_RELATIVE,
        progress=get_progress_relative(card=card),
        outcome=OUTCOME_RELATIVE,
        outcome_example=OUTCOME_EXAMPLE,
        stopped=stopped,
        known_follow_ups=known,
        message=message_section,
        branch_section=branch_section,
    )

    # Return output
    return prompt


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Local imports used only by the test
    from pathlib import Path
    from simplesoftwarefactory.datatypes.cards import Card, Status
    from simplesoftwarefactory.projects import AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.git_sync import OtherRepo

    # A sample project and card
    project = Project(
        name="Animal Facts",
        folder=Path("/home/ada/Code/AnimalFacts"),
        board_number=6,
        owner="Ada",
    )
    card = Card(
        card_id="I_1",
        title="December 1, 2026",
        body="Write the first entry.",
        status=Status.TODO,
        done_when="calendar/2026-12.md has a sourced December 1 entry.",
    )

    # The prompt carries the card, the file locations, and the outcome format
    prompt = build_task_prompt(project=project, card=card)
    assert "December 1, 2026" in prompt
    assert "project/charter.md" in prompt and "project/progress/december-1-2026.md" in prompt
    assert "Where your work goes" not in prompt
    assert ".cache/agent/outcome.json" in prompt
    assert '"follow_ups"' in prompt
    assert "at most" not in prompt
    assert "Message from Ada" not in prompt

    # A message from the owner is included, with how the reply gets back to them
    prompt_message = build_task_prompt(project=project, card=card, message="Use NOAA too.")
    assert "# Message from Ada\n\nUse NOAA too." in prompt_message

    # A repo project's run is told its branch, and to merge first after a conflict
    prompt_branch = build_task_prompt(project=project, card=card, branch="card/1-x", base="main", has_conflict=True)
    assert "branch `card/1-x`, made for this card from `main`" in prompt_branch
    assert "git merge origin/main" in prompt_branch
    assert "Its manager merges it" in prompt_branch and "owner-review" in prompt_branch

    # It is told how to write a review deck: always for a card the owner reviews, else only when it asks for one
    assert "# Review deck" in prompt_branch and ".cache/agent/review/deck.json" in prompt_branch
    assert DECK_ASKED_TEXT in prompt_branch and DECK_ALWAYS_TEXT not in prompt_branch
    from dataclasses import replace
    card_reviewed = replace(card, labels=("owner-review",))
    prompt_reviewed = build_task_prompt(project=project, card=card_reviewed, branch="card/1-x", base="main")
    assert DECK_ALWAYS_TEXT in prompt_reviewed and "# Review deck" not in prompt

    # A project with checks is told each one, with its time limit; without, nothing
    from simplesoftwarefactory.checks.specs import CheckSpec as Spec
    jekyll = Spec(
        name="jekyll-build",
        description="The site through Jekyll",
        image="ruby:3.1",
        command="x",
        timeout_minutes=15,
    )
    prompt_checks = build_task_prompt(
        project=project,
        card=card,
        branch="card/1-x",
        base="main",
        checks=[jekyll],
        check_problems=["slow: bad timeout"],
    )
    assert "# Checks" in prompt_checks
    assert "- `jekyll-build`: The site through Jekyll (up to 15 min)" in prompt_checks
    assert f"{PYTHON} .cache/checks/check NAME" in prompt_checks
    assert "checks.toml has a problem: slow: bad timeout" in prompt_checks
    assert "# Checks" not in prompt_branch
    # A card with other repos is told each checkout, branch and base, and to merge first
    site = OtherRepo(
        repo="ada-lovelace/site",
        folder=Path("/w/.repos/ada-lovelace/site"),
        branch="facts/card/1-x",
        base="master",
        conflict=True,
    )
    prompt_cross = build_task_prompt(
        project=project,
        card=card,
        branch="card/1-x",
        base="main",
        other_repos=[site],
        folder=Path("/w"),
    )
    assert "# Other repos" in prompt_cross
    assert ("- ada-lovelace/site in `.repos/ada-lovelace/site`, on `facts/card/1-x`, made from "
            "`master`.") in prompt_cross
    assert "**First, in `.repos/ada-lovelace/site`:**" in prompt_cross
    assert "git merge origin/master" in prompt_cross
    assert "# Other repos" not in prompt_branch

    # An automatically merged card is told how to ask for review anyway
    prompt_auto = build_task_prompt(project=project, card=card, branch="card/1-x", base="main", is_auto_merge=True)
    assert "merged automatically" in prompt_auto and '"review": true' in prompt_auto

    # Runs are never told to stop early
    assert "minutes" not in prompt and "checkpoint" not in prompt

    # A run after a timeout is told, and known follow-ups are passed on
    prompt_full = build_task_prompt(
        project=project,
        card=card,
        stopped_after_minutes=180,
        known_follow_ups=["Add images"],
    )
    assert "stopped after 180 minutes" in prompt_full and "in the background" in prompt_full
    assert "do not report again" in prompt_full and "- Add images" in prompt_full

    # A run after a full context is told to start from the note and read less
    prompt_context = build_task_prompt(project=project, card=card, is_context_full=True)
    assert "# Your previous run ran out of context" in prompt_context
    assert "project/progress/december-1-2026.md` rather than" in prompt_context
    assert "in parts" in prompt_context and "ran out of context" not in prompt

    # A worker is addressed by name, with its scope and instructions
    member = Member(
        name="CodeMonkey",
        agent=AGENT_QWEN_CODE,
        scope="Daily fact entries.",
        instructions="Check every source is current.",
    )
    prompt_member = build_task_prompt(project=project, card=card, member=member)
    assert prompt_member.startswith("You are CodeMonkey, a worker")
    assert "# Your role" in prompt_member and "Check every source is current." in prompt_member
    assert "# Your role" not in prompt

    # A card without Done when fails loudly
    card_bare = Card(card_id="I_2", title="Bare", body="", status=Status.TODO, done_when=None)
    try:
        build_task_prompt(project=project, card=card_bare)
        raise AssertionError("Expected a card without Done when to raise")
    except ValueError as error:
        assert "Done when" in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
