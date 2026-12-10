# Documentation
"""
Posts

What the platform says on Discord, and where (design.md section 5). Pure functions only: the
dispatcher stores posts in the state store's alerts table, and the Discord bridge sends them
using the routing and formatting here.

Where posts go:
- Pings (a pull request ready for review, a question for the owner, blocked, a pull request closed
  without merging, failed or stalled runs, and once per usage limit, platform-wide: the limit
  with its reset time, and that it is running again if work waited) go to the needs-you
  channel.
  The owner sets that channel to notify on every message, so their phone buzzes only for these.
- Card moves, the morning summary, replies and the worker's questions go to the project's own
  channel, which stays quiet.

Each post has a speaker, shown as its sender in Discord (the bridge posts through webhooks):
the project's manager (its replies, and its answers to the overseer's questions), its worker
(card moves, its replies and its questions), or "Platform" (summaries and every ping). Projects
name their manager and worker in projects.toml. A post stored with its own speaker (the
overseer's relayed instructions and questions in a project's channel) is sent under that name.

Channels are found by name: each project's channel is its name in lowercase with dashes
("Animal Facts" -> #animal-facts). The bridge creates missing channels itself.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Dict, List
    from simplesoftwarefactory.board.engines.github_projects.api import Board
    from simplesoftwarefactory.state.runs import RunRecord

# Regular imports
import re

# Local imports
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_BACKLOG, STATUS_BLOCKED, STATUS_IN_PROGRESS
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_REVIEW, STATUS_TODO


# ------------------------------------
# --- Constants
# ------------------------------------

# Post kinds that ping the owner in the needs-you channel
KIND_FAILED     = "failed"
KIND_BLOCKED    = "blocked"
KIND_NEEDS_OWNER = "needs_owner"
KIND_REVIEW     = "review"
KIND_CLOSED     = "pull_closed"
KIND_STALLED    = "stalled"
KIND_SYNC       = "sync_failed"
KIND_ACCESS     = "access"        # The bot lacks Write on a repo a card needs
KIND_DUE        = "due_soon"        # A card due soon that isn't In Progress
KIND_USAGE_LIMIT = "usage_limit"    # A backend hit its usage limit (once per limit, platform-wide)
KIND_USAGE_BACK  = "usage_back"     # It is running again, and work had waited for it
KIND_MODEL_DOWN  = "model_down"     # A local model server has been down a while (health.py)
KIND_MODEL_BACK  = "model_back"     # It answers again

# Post kinds that go quietly to the project's channel
KIND_MOVED         = "moved"
KIND_SUMMARY       = "summary"
KIND_REPLY         = "reply"
KIND_QUESTION      = "question"
KIND_MANAGER_REPLY = "manager_reply"
KIND_LIMITED       = "limited"
KIND_STOPPED       = "stopped"
KIND_SCHEDULED     = "scheduled"
KIND_OVERSEER_REPLY = "overseer_reply"
KIND_RELAYED       = "relayed"
KIND_MANAGER_LIMITED = "manager_limited"
KIND_ASKED         = "asked"           # The overseer's question for a manager, as her
KIND_MANAGER_ANSWER = "manager_answer"  # A manager's answer to the overseer's question
KIND_CONFLICT      = "conflict"        # A pull request that conflicts with main, queued

# Who says each post: the project's manager, its worker, or the platform
SPEAKER_MANAGER  = "manager"
SPEAKER_WORKER   = "worker"
SPEAKER_PLATFORM = "platform"
PLATFORM_NAME    = "Platform"
WORKER_KINDS     = (KIND_MOVED, KIND_REPLY, KIND_QUESTION)

# The heading shown on each ping
PING_LABELS = {
    KIND_FAILED:     "Run failed",
    KIND_BLOCKED:    "Blocked",
    KIND_NEEDS_OWNER: "Needs you",
    KIND_REVIEW:     "Ready for review",
    KIND_CLOSED:     "PR closed",
    KIND_STALLED:    "Stalled",
    KIND_SYNC:       "Sync failed",
    KIND_ACCESS:     "Access needed",
    KIND_DUE:        "Due soon",
    KIND_USAGE_LIMIT: "Usage limit",
    KIND_USAGE_BACK:  "Running again",
    KIND_MODEL_DOWN:  "Model down",
    KIND_MODEL_BACK:  "Model back",
}

# The channel the owner's pings go to: only what the owner must act on (decided in #79)
NEEDS_YOU_CHANNEL = "needs-you"

# The kinds that go to #needs-you: a manager's escalation or the owner's question, a card for the
# owner's review (owner-review, a worker's review request, or a merge that failed), access the
# platform lacks, a card due soon, a usage limit, and a local model that is down. Everything else
# goes to the project's channel (its manager handles it first) or, if platform-wide, to #overseer.
NEEDS_YOU_KINDS = (KIND_NEEDS_OWNER, KIND_REVIEW, KIND_ACCESS, KIND_DUE, KIND_USAGE_LIMIT,
                   KIND_MODEL_DOWN)

# The platform-wide kinds that go to the overseer's channel (not to a project's)
OVERSEER_CHANNEL = "overseer"
OVERSEER_KINDS = (KIND_USAGE_BACK, KIND_MODEL_BACK)

# The most a ping may say, heading and reply line included. Pings are meant to be a headline, an
# action and a link; this is the backstop for any that run long
PING_CAP = 350


# Cut a ping's text to a limit, with an ellipsis
def cut_ping(text: str, limit: int) -> str:
    """Return the text, or its first limit-1 characters and an ellipsis if it is longer."""
    if len(text) <= limit:
        return text
    return text[:max(limit - 1, 0)].rstrip() + "…"

# Discord's limit on one message, in characters
MESSAGE_LIMIT = 2000


# ------------------------------------
# --- Functions
# ------------------------------------

# Turn a project name into its channel name
def get_channel_name(project_name: str) -> str:
    """Return a project's Discord channel name: lowercase words joined by dashes."""
    words = re.findall(r"[a-z0-9]+", project_name.lower())
    return "-".join(words)


# Shorten text to fit in one Discord message
def fit_message(text: str) -> str:
    """Return the text, cut with an ellipsis if it is longer than one Discord message."""
    if len(text) <= MESSAGE_LIMIT:
        return text
    return text[: MESSAGE_LIMIT - 1] + "…"


# Decide who says a post
def get_speaker(kind: str) -> str:
    """Return SPEAKER_MANAGER, SPEAKER_WORKER or SPEAKER_PLATFORM for a post kind."""
    if kind in (KIND_MANAGER_REPLY, KIND_MANAGER_LIMITED, KIND_MANAGER_ANSWER):
        return SPEAKER_MANAGER
    if kind in WORKER_KINDS:
        return SPEAKER_WORKER
    return SPEAKER_PLATFORM


# Decide where a post goes and what it says
def route_post(project_name: str, kind: str, text: str) -> tuple[str, str]:
    """
    Return the channel name and message for one stored post.

    Parameters
    ----------
    project_name : str
        The project the post is about.
    kind : str
        Post kind, one of the KIND_* constants.
    text : str
        The stored text.

    Returns
    -------
    tuple[str, str]
        The channel name and the message to send there.
    """

    # The owner's pings go to needs-you, headed by project and kind. The heading and the reply line
    # are kept whole; the text in between is cut to the ping cap (the full text lives in the PR or
    # channel)
    if kind in NEEDS_YOU_KINDS:
        heading = f"**{project_name}** · {PING_LABELS[kind]}\n"
        trailer = ""
        if kind == KIND_NEEDS_OWNER:
            trailer = f"\nReply in #{get_channel_name(project_name=project_name)}."
        body = cut_ping(text=text, limit=PING_CAP - len(heading) - len(trailer))
        return NEEDS_YOU_CHANNEL, fit_message(text=heading + body + trailer)

    # Platform-wide notices go to the overseer's channel as is
    if kind in OVERSEER_KINDS:
        return OVERSEER_CHANNEL, fit_message(text=text)

    # Everything else goes to the project's channel as is: a manager handles it first
    channel = get_channel_name(project_name=project_name)
    return channel, fit_message(text=text)


# Build one project's morning summary
def build_morning_summary(
    project_name: str,
    board: Board,
    runs_yesterday: List[RunRecord],
    day_label: str,
) -> str:
    """
    Build the 7 am summary from the board and yesterday's runs. Costs no tokens.
    "Done yesterday" lists cards the agent finished (sent for review or merged).

    Parameters
    ----------
    project_name : str
        The project.
    board : Board
        The project's board now.
    runs_yesterday : List[RunRecord]
        Runs started yesterday, oldest first.
    day_label : str
        Today's date as shown in the heading, such as "Thursday, November 19".

    Returns
    -------
    str
        The summary message.
    """

    # Done yesterday: cards whose run ended done, in order, without repeats
    done_titles = []
    for run in runs_yesterday:
        if run.outcome == "done" and run.card_title not in done_titles:
            done_titles.append(run.card_title)
    done_line = "; ".join(done_titles) if len(done_titles) > 0 else "nothing"
    run_count = len(runs_yesterday)
    if run_count > 0:
        by_worker: Dict[str, int] = {}
        for run in runs_yesterday:
            if run.worker is not None:
                by_worker[run.worker] = by_worker.get(run.worker, 0) + 1
        who = ""
        if len(by_worker) > 0:
            who = ": " + ", ".join(f"{name} {count}" for name, count in by_worker.items())
        done_line += f" ({run_count} run{'s' if run_count != 1 else ''}{who})"

    # Next: the In Progress card, else the top To Do card
    next_line = "nothing in To Do"
    for status in (STATUS_IN_PROGRESS, STATUS_TODO):
        cards = [card for card in board.cards if card.status == status]
        if len(cards) > 0:
            next_line = f"{cards[0].title} ({status})"
            break

    # The owner's turn, and what can't move
    review = [card.title for card in board.cards if card.status == STATUS_REVIEW]
    review_line = "; ".join(review) if len(review) > 0 else "nothing"
    blocked = [card.title for card in board.cards if card.status == STATUS_BLOCKED]
    blocked_line = "; ".join(blocked) if len(blocked) > 0 else "nothing"

    # Backlog size, so deferred work stays visible
    backlog_count = len([card for card in board.cards if card.status == STATUS_BACKLOG])

    # Assemble
    summary = "\n".join([
        f"**{project_name}** · {day_label}",
        f"Done yesterday: {done_line}",
        f"Next: {next_line}",
        f"Your review: {review_line}",
        f"Blocked: {blocked_line}",
        f"Backlog: {backlog_count} card{'s' if backlog_count != 1 else ''}",
    ])

    # Return output
    summary = fit_message(text=summary)
    return summary


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Local imports used only by the test
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.board.engines.github_projects.api import Board, BoardSchema, Card, STATUS_DONE

    # Channel names are lowercase and dashed
    assert get_channel_name(project_name="Animal Facts") == "animal-facts"
    assert get_channel_name(project_name="SimpleSoftwareFactory") == "simplesoftwarefactory"

    # Pings go to needs-you; a question says where to reply
    channel, message = route_post(project_name="Animal Facts", kind=KIND_NEEDS_OWNER, text="Q?")
    assert channel == NEEDS_YOU_CHANNEL
    assert message.startswith("**Animal Facts** · Needs you") and "#animal-facts" in message

    # A long ping is cut to the cap, keeping its heading, its link and the reply line
    long_text = "Headline with a link https://example.invalid/pull/1. " + "Detail. " * 200
    _, capped = route_post(project_name="Animal Facts", kind=KIND_NEEDS_OWNER, text=long_text)
    assert len(capped) <= PING_CAP and capped.startswith("**Animal Facts** · Needs you")
    assert "https://example.invalid/pull/1" in capped and capped.endswith("#animal-facts.")
    _, capped_review = route_post(project_name="Animal Facts", kind=KIND_REVIEW, text=long_text)
    assert len(capped_review) <= PING_CAP and capped_review.endswith("…")
    _, short_review = route_post(project_name="Animal Facts", kind=KIND_REVIEW, text="Done.")
    assert short_review == "**Animal Facts** · Ready for review\nDone."

    # Only what the owner must act on reaches needs-you; a run failure, a blocked or closed card,
    # a stalled or sync-failed card go to the project's channel (its manager handles them first);
    # the platform-wide "running again" notices go to the overseer's
    for quiet_kind in (KIND_FAILED, KIND_BLOCKED, KIND_CLOSED, KIND_STALLED, KIND_SYNC):
        assert route_post(project_name="Color of Music", kind=quiet_kind,
                          text="x")[0] == "color-of-music"
    for owner_kind in (KIND_NEEDS_OWNER, KIND_REVIEW, KIND_ACCESS, KIND_DUE, KIND_USAGE_LIMIT,
                       KIND_MODEL_DOWN):
        assert route_post(project_name="Color of Music", kind=owner_kind,
                          text="x")[0] == NEEDS_YOU_CHANNEL
    for platform_kind in (KIND_USAGE_BACK, KIND_MODEL_BACK):
        assert route_post(project_name="Color of Music", kind=platform_kind,
                          text="x")[0] == OVERSEER_CHANNEL

    # Speakers follow the kind
    assert get_speaker(kind=KIND_MANAGER_REPLY) == SPEAKER_MANAGER
    assert get_speaker(kind=KIND_QUESTION) == SPEAKER_WORKER
    assert get_speaker(kind=KIND_SUMMARY) == SPEAKER_PLATFORM
    assert get_speaker(kind=KIND_NEEDS_OWNER) == SPEAKER_PLATFORM
    assert get_speaker(kind=KIND_MANAGER_ANSWER) == SPEAKER_MANAGER

    # The overseer's questions and the managers' answers go quietly to the project's channel
    for kind in (KIND_ASKED, KIND_MANAGER_ANSWER):
        assert route_post(project_name="Animal Facts", kind=kind, text="Q") == ("animal-facts", "Q")

    # Moves, summaries and replies go to the project channel; long text is cut to fit
    channel, message = route_post(project_name="Animal Facts", kind=KIND_REPLY, text="x" * 3000)
    assert channel == "animal-facts" and len(message) == MESSAGE_LIMIT

    # The morning summary lists done, next, stuck and the backlog size
    schema = BoardSchema(project_id="P", title="T", status_field_id="F", status_option_ids={})
    cards = [
        Card(item_id="I_0", title="Dec 4", body="", status=STATUS_DONE, done_when="x"),
        Card(item_id="I_1", title="Dec 6", body="", status=STATUS_TODO, done_when="x"),
        Card(item_id="I_2", title="Dec 7", body="", status=STATUS_TODO, done_when="x"),
        Card(item_id="I_3", title="Idea", body="", status=STATUS_BACKLOG, done_when=None),
    ]
    board = Board(schema=schema, cards=cards)
    run = RunRecord(
        run_id=1, project="Animal Facts", agent="claude_code", card_item_id="I_0",
        card_title="Dec 4", session_ref=None, started_at="", finished_at=None, outcome="done",
        summary=None, question=None, error=None, input_tokens=None, output_tokens=None,
        cost_usd=None,
    )
    summary = build_morning_summary(
        project_name="Animal Facts",
        board=board,
        runs_yesterday=[run],
        day_label="Thursday, November 19",
    )
    assert "Done yesterday: Dec 4 (1 run)" in summary
    assert "Next: Dec 6 (To Do)" in summary
    assert "Your review: nothing" in summary and "Blocked: nothing" in summary
    assert "Backlog: 1 card" in summary

    # Runs are counted per worker when the run log knows who ran them
    from dataclasses import replace
    summary_team = build_morning_summary(
        project_name="Animal Facts", board=board, day_label="Thursday, November 19",
        runs_yesterday=[replace(run, worker="CodeMonkey"), replace(run, worker="CodeMonkey")],
    )
    assert "Done yesterday: Dec 4 (2 runs: CodeMonkey 2)" in summary_team

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
