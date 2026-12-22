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
name their manager and worker in config.toml. A post stored with its own speaker (the
overseer's relayed instructions and questions in a project's channel) is sent under that name.

Channels are found by name: each project's channel is its name in lowercase with dashes
("Animal Facts" -> #animal-facts). The bridge creates missing channels itself.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from datetime import datetime
    from typing import Dict, List
    from simplesoftwarefactory.datatypes.cards import Board, Card
    from simplesoftwarefactory.state.runs import RunRecord

# Regular imports
import re

# Local imports
from simplesoftwarefactory.board.rules import select_next_card
from simplesoftwarefactory.datatypes.cards import Status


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

    --- Arguments ---
    project_name
        The project the post is about.
    kind
        Post kind, one of the KIND_* constants.
    text
        The stored text.
    --- Returns ---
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


# How long a title may be in a report's bullet, in words
REPORT_WORDS = 8


# Say how every agent reports to the owner: a short bullet list, grouped, with links. Every prompt that asks for a
# report uses this, so they all say the same thing.
def get_report_style(owner: str) -> str:
    """
    Return the rule for reporting to the owner: short bullets under Done, Blocked, Needs you and Next, with a link where
    there is one, and the detail left to the card or pull request.

    --- Arguments ---
    owner
        The owner's name, as agents use it.
    --- Returns ---
        The rule, ready to put in a prompt.
    """

    # Say what goes where
    style = (
        f"Report to {owner} as a short bullet list, grouped under **Done**, **Blocked**, **Needs you** and "
        f"**Next** (leave out a group with nothing in it). Each bullet is a few words, eight at most, with a link to "
        f"its card or pull request where there is one. Put the detail on the card or in the pull request, not in the "
        f"message."
    )
    return style


# Shorten a title to a bullet's length, in words
def shorten_words(text: str, limit: int = REPORT_WORDS) -> str:
    """Return the text in at most limit words, with an ellipsis when it is cut."""
    words = text.split()
    if len(words) <= limit:
        return " ".join(words)
    return " ".join(words[:limit]) + "…"


# Link a card in a report bullet, by its number and address
def get_card_link(card: Card | None) -> str:
    """Return " · [#N](address)" for a card with a number, or an empty string."""
    if card is None or card.number is None:
        return ""
    label = f"[#{card.number}]({card.url})" if card.url else f"#{card.number}"
    return f" · {label}"


# Days with nothing finished before the summary says the project is stalled
STALL_DAYS = 3


# Say what a card that blocks another, or a To Do card, waits on, in a few words
def describe_wait(card: Card | None, number: int | None = None) -> str:
    """
    Return what a blocking card is in a few words: a review, or the card with its status.

    --- Arguments ---
    card
        The blocking card, or None if the board does not have it.
    number
        The number it was named by, used when the board does not have it.
    --- Returns ---
        The description.
    """
    if card is None:
        return f"#{number}"
    if card.status == Status.REVIEW:
        return f"the review of #{card.number} {shorten_words(card.title)}"
    return f"#{card.number} {shorten_words(card.title)} ({card.status})"


# Pick the next To Do card, or say what the first one waits on
def get_next_todo(board: Board, now: datetime | None, timezone: str) -> tuple[Card | None, str | None, str]:
    """
    Return the To Do card the dispatcher would start, using its own rule; if none can start, what the first To Do card
    waits on, and the link of the card it waits for.

    --- Arguments ---
    board
        The project's board now.
    now
        The current time, or None to ignore start times, as the dispatcher does without one.
    timezone
        The time zone a start written without an offset is read in.
    --- Returns ---
        The card that can start (None if none can), what the first To Do card waits on (None if a card can start), and
        the link of the blocker it waits for (empty if none).
    """

    # Some To Do card can start: the dispatcher's own pick
    pick = select_next_card(board, now=now, timezone=timezone)
    if pick is not None:
        return pick, None, ""

    # Nothing can start: say what the first To Do card waits on
    todo = [card for card in board.cards if card.status == Status.TODO]
    if len(todo) == 0:
        return None, None, ""
    first = todo[0]
    by_number = {card.number: card for card in board.cards if card.number is not None}
    if len(first.blockers) > 0:
        waits = " and ".join(describe_wait(by_number.get(number), number) for number in first.blockers)
        blocker = by_number.get(first.blockers[0])
        return None, waits, get_card_link(blocker) if blocker is not None else ""
    return None, f"its start time ({first.start})", ""


# Build one project's morning summary
def build_morning_summary(
        project_name: str,
        board: Board,
        runs_yesterday: List[RunRecord],
        day_label: str,
        *,
        now: datetime | None = None,
        timezone: str = "UTC",
        last_done_at: datetime | None = None,
    ) -> str:
    """
    Build the 7 am summary from the board and yesterday's runs, as a short bullet list grouped under Done yesterday,
    Blocked, Needs you and Next, each line a card with its link. A group with nothing in it is left out. Costs no
    tokens. "Done yesterday" lists cards the agent finished (sent for review or merged).

    --- Arguments ---
    project_name
        The project.
    board
        The project's board now.
    runs_yesterday
        Runs started yesterday, oldest first.
    day_label
        Today's date as shown in the heading, such as "Thursday, November 19".
    now
        The current time, for start times and the stall count; None ignores start times and skips the stall.
    timezone
        The time zone a start written without an offset is read in.
    last_done_at
        When the project last finished a card, or None if it never has.
    --- Returns ---
        The summary message.
    """

    # Done yesterday: cards whose run ended done, in order, without repeats
    by_id = {card.card_id: card for card in board.cards}
    done_items: List[str] = []
    seen: List[str] = []
    for run in runs_yesterday:
        key = run.card_item_id or run.card_title
        if run.outcome == "done" and key not in seen:
            seen.append(key)
            card = by_id.get(run.card_item_id)
            done_items.append(f"- {shorten_words(run.card_title)}{get_card_link(card)}")
    run_count = len(runs_yesterday)
    done_head = "**Done yesterday**"
    if run_count > 0:
        by_worker: Dict[str, int] = {}
        for run in runs_yesterday:
            if run.worker is not None:
                by_worker[run.worker] = by_worker.get(run.worker, 0) + 1
        who = ""
        if len(by_worker) > 0:
            who = ": " + ", ".join(f"{name} {count}" for name, count in by_worker.items())
        done_head += f" ({run_count} run{'s' if run_count != 1 else ''}{who})"

    # Blocked, and what waits for the owner (cards in Review)
    blocked_items = [f"- {shorten_words(card.title)}{get_card_link(card)}"
                     for card in board.cards if card.status == Status.BLOCKED]
    needs_items = [f"- Review: {shorten_words(card.title)}{get_card_link(card)}"
                   for card in board.cards if card.status == Status.REVIEW]

    # Next: the In Progress card, else the first To Do card the dispatcher would start; if none can start, what it
    # waits on
    next_items: List[str] = []
    pick, waits_on, waits_link = get_next_todo(board, now=now, timezone=timezone)
    in_progress = [card for card in board.cards if card.status == Status.IN_PROGRESS]
    if len(in_progress) > 0:
        next_items = [f"- {shorten_words(in_progress[0].title)} ({Status.IN_PROGRESS}){get_card_link(in_progress[0])}"]
    elif pick is not None:
        next_items = [f"- {shorten_words(pick.title)} ({Status.TODO}){get_card_link(pick)}"]
    elif waits_on is not None:
        next_items = [f"- Nothing can start: waits on {waits_on}{waits_link}"]

    # Stalled: nothing finished for STALL_DAYS or more, and something is waiting (a blocker, or a review)
    stalled_items: List[str] = []
    if now is not None and last_done_at is not None:
        days = (now - last_done_at).days
        reviews = [card for card in board.cards if card.status == Status.REVIEW]
        reason = waits_on if waits_on is not None else (describe_wait(reviews[0]) if len(reviews) > 0 else None)
        if days >= STALL_DAYS and reason is not None:
            stalled_items = [f"- {days} days with nothing finished: waits on {reason}"]

    # Backlog size, so deferred work stays visible
    backlog_count = len([card for card in board.cards if card.status == Status.BACKLOG])

    # Assemble: each group as a heading and bullets, empty groups left out
    lines = [f"**{project_name}** · {day_label}"]
    groups = [(done_head, done_items), ("**Blocked**", blocked_items), ("**Needs you**", needs_items),
              ("**Next**", next_items), ("**Stalled**", stalled_items)]
    for heading, items in groups:
        if len(items) > 0:
            lines.append(heading)
            lines += items
    if len(lines) == 1:
        lines.append("Nothing done, blocked or waiting.")
    if backlog_count > 0:
        lines.append(f"**Backlog** · {backlog_count} card{'s' if backlog_count != 1 else ''}")

    # Return output
    summary = fit_message(text="\n".join(lines))
    return summary


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Local imports used only by the test
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.datatypes.cards import Board, BoardSource, Card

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
        assert route_post(project_name="Color of Music", kind=quiet_kind, text="x")[0] == "color-of-music"
    for owner_kind in (KIND_NEEDS_OWNER, KIND_REVIEW, KIND_ACCESS, KIND_DUE, KIND_USAGE_LIMIT,
                       KIND_MODEL_DOWN):
        assert route_post(project_name="Color of Music", kind=owner_kind, text="x")[0] == NEEDS_YOU_CHANNEL
    for platform_kind in (KIND_USAGE_BACK, KIND_MODEL_BACK):
        assert route_post(project_name="Color of Music", kind=platform_kind, text="x")[0] == OVERSEER_CHANNEL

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
    cards = [
        Card(card_id="I_0", title="Dec 4", body="", status=Status.DONE, done_when="x"),
        Card(card_id="I_1", title="Dec 6", body="", status=Status.TODO, done_when="x"),
        Card(card_id="I_2", title="Dec 7", body="", status=Status.TODO, done_when="x"),
        Card(card_id="I_3", title="Idea", body="", status=Status.BACKLOG, done_when=None),
    ]
    board = Board(source=BoardSource(engine="memory"), title="T", cards=cards)
    run = RunRecord(
        run_id=1,
        project="Animal Facts",
        agent="claude_code",
        card_item_id="I_0",
        card_title="Dec 4",
        session_ref=None,
        started_at="",
        finished_at=None,
        outcome="done",
        summary=None,
        question=None,
        error=None,
        input_tokens=None,
        output_tokens=None,
        cost_usd=None,
    )
    summary = build_morning_summary(
        project_name="Animal Facts",
        board=board,
        runs_yesterday=[run],
        day_label="Thursday, November 19",
    )
    assert "**Done yesterday** (1 run)\n- Dec 4" in summary
    assert "**Next**\n- Dec 6 (To Do)" in summary
    assert "**Blocked**" not in summary and "**Needs you**" not in summary
    assert "**Backlog** · 1 card" in summary

    # Every bullet is a few words and a link: the title is shortened past eight words, and a card with no link has none
    long_card = Card(
        card_id="I_7",
        title="One two three four five six seven eight nine ten",
        body="",
        status=Status.BLOCKED,
        number=7,
        url="https://g/7",
        done_when="x",
    )
    review_card = Card(card_id="I_8", title="Ship it", body="", status=Status.REVIEW, number=8, url=None, done_when="x")
    report = build_morning_summary(
        project_name="Animal Facts",
        board=Board(source=BoardSource(engine="memory"), title="T", cards=[long_card, review_card]),
        runs_yesterday=[],
        day_label="Thursday, November 19",
    )
    assert "**Blocked**\n- One two three four five six seven eight… · [#7](https://g/7)" in report
    assert "**Needs you**\n- Review: Ship it · #8" in report
    assert "**Done yesterday**" not in report and report.splitlines()[0].startswith("**Animal Facts**")
    for line in report.splitlines():
        if line.startswith("- "):
            assert len(line.split(" · ")[0].split()) <= REPORT_WORDS + 1, line
    assert build_morning_summary(
        project_name="Empty", board=Board(source=BoardSource(engine="memory"), title="T", cards=[]),
        runs_yesterday=[], day_label="Monday",
    ).endswith("Nothing done, blocked or waiting.")

    # The rule the prompts share names every group and asks for a few words per line
    rule = get_report_style("Ada")
    assert "Report to Ada as a short bullet list" in rule
    assert "**Done**, **Blocked**, **Needs you** and **Next**" in rule

    # Runs are counted per worker when the run log knows who ran them
    from dataclasses import replace
    summary_team = build_morning_summary(
        project_name="Animal Facts",
        board=board,
        day_label="Thursday, November 19",
        runs_yesterday=[replace(run, worker="CodeMonkey"), replace(run, worker="CodeMonkey")],
    )
    assert "**Done yesterday** (2 runs: CodeMonkey 2)" in summary_team

    # Next names the card the dispatcher would start; when none can start, it says what the top To Do waits on
    from datetime import UTC, datetime, timedelta
    review_33 = Card(card_id="I_33", title="Python tip: negative indices", body="", status=Status.REVIEW, number=33,
                     url="https://g/33", done_when="x")
    blocked_34 = Card(card_id="I_34", title="Python tip: slice steps", body="", status=Status.TODO, number=34,
                      url="https://g/34", done_when="x", blockers=(33,))
    stuck = Board(source=BoardSource(engine="memory"), title="T", cards=[review_33, blocked_34])
    now_day = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    waiting = build_morning_summary(
        project_name="Tips", board=stuck, runs_yesterday=[], day_label="Tuesday, December 15",
        now=now_day, last_done_at=now_day - timedelta(days=7),
    )
    assert "**Next**\n- Nothing can start: waits on the review of #33 Python tip: negative indices" in waiting
    assert "[#33](https://g/33)" in waiting
    stalled_text = ("**Stalled**\n- 7 days with nothing finished: waits on the review of #33 "
                    "Python tip: negative indices")
    assert stalled_text in waiting

    # Not stalled with a finish two days ago, nor without the clock; a card that can start is the Next
    recent = build_morning_summary(
        project_name="Tips", board=stuck, runs_yesterday=[], day_label="Tue",
        now=now_day, last_done_at=now_day - timedelta(days=2),
    )
    assert "**Stalled**" not in recent and "Nothing can start" in recent
    no_clock = build_morning_summary(project_name="Tips", board=stuck, runs_yesterday=[], day_label="Tue")
    assert "**Stalled**" not in no_clock
    free_35 = Card(card_id="I_35", title="Python tip: walrus", body="", status=Status.TODO, number=35, url=None,
                   done_when="x")
    free = Board(source=BoardSource(engine="memory"), title="T", cards=[review_33, blocked_34, free_35])
    startable = build_morning_summary(project_name="Tips", board=free, runs_yesterday=[], day_label="Tue",
                                      now=now_day, last_done_at=now_day - timedelta(days=7))
    assert "**Next**\n- Python tip: walrus (To Do)" in startable and "Nothing can start" not in startable
    assert "**Stalled**" in startable

    # A card held back by its start time waits for it
    later = Card(card_id="I_36", title="Python tip: later", body="", status=Status.TODO, number=36, url=None,
                 done_when="x", start="2099-01-01T09:00:00+00:00")
    held = Board(source=BoardSource(engine="memory"), title="T", cards=[later])
    assert "- Nothing can start: waits on its start time (2099-01-01T09:00:00+00:00)" in build_morning_summary(
        project_name="Tips", board=held, runs_yesterday=[], day_label="Tue", now=now_day)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
