# Documentation
"""
Outcome File

Defines how every run reports how it ended, in a form any agent can produce.

At the end of each run the agent writes a small JSON file (see projects.OUTCOME_RELATIVE):

    {
      "outcome": "progress",
      "summary": "What this run did, in full: it goes on the pull request.",
      "question": null,
      "follow_ups": [{"title": "Short title", "why": "Why it is worth doing later"}]
    }

Outcomes:
- done:       the card's Done when is met
- progress:   real progress, more to do on the same card
- blocked:    cannot continue; the summary says why
- needs_owner: needs a decision or answer; the question says what

Follow-ups are out-of-scope work worth doing later. The dispatcher files them as Backlog cards.

An optional "review": true asks for the owner's review on a card that would otherwise be merged
automatically (see dispatcher.py). It is only offered on such cards, so it is not in the example.

Strict and lenient fields: a missing or unreadable file, an unknown "outcome", an empty
"summary", or a needs_owner without a "question" means the run failed (a clean exit alone is not
success). The optional fields never fail a run. A follow-up written as a plain string becomes
its title (first line, up to FOLLOW_UP_TITLE_CHARS) and why (the rest); one with only a title
or only a why is filled in; anything else is dropped; a "follow_ups" that isn't a list is
wrapped or ignored. A "review" that isn't true or false counts as false, and a malformed
"question" on any other outcome counts as none. Each fix is recorded in Outcome.warnings, which
the dispatcher logs and lists in the pull request.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List, Tuple

# Regular imports
import re
import json
from pathlib import Path
from dataclasses import dataclass, field


# ------------------------------------
# --- Constants
# ------------------------------------

# Outcome names
OUTCOME_DONE        = "done"
OUTCOME_PROGRESS    = "progress"
OUTCOME_BLOCKED     = "blocked"
OUTCOME_NEEDS_OWNER = "needs_owner"
OUTCOMES = (OUTCOME_DONE, OUTCOME_PROGRESS, OUTCOME_BLOCKED, OUTCOME_NEEDS_OWNER)

# Longest title a plain-string follow-up keeps; the rest is its why
FOLLOW_UP_TITLE_CHARS = 80

# How much of a malformed value a warning quotes
WARNING_QUOTE_CHARS = 80

# The longest headline kept: one sentence for the owner's pings
HEADLINE_CHARS = 150

# Example shown to agents, kept here so it always matches the parser
OUTCOME_EXAMPLE = """\
{
  "outcome": "progress",
  "summary": "What this run did, in full: it goes on the pull request.",
  "headline": "One sentence for the owner: what was done, or what they need to do.",
  "question": null,
  "follow_ups": [{"title": "Short title", "why": "Why it is worth doing later"}]
}"""


# ------------------------------------
# --- Data structures
# ------------------------------------

# Signal that an outcome file is missing or malformed
class OutcomeError(ValueError):
    """Raised when an outcome file is missing, unreadable, or breaks the format."""


# One piece of out-of-scope work reported by a run
@dataclass(kw_only=True, frozen=True)
class FollowUp:
    """
    Out-of-scope work worth doing later.

    --- Attributes ---
    title
        Short title for the Backlog card.
    why
        Why it is worth doing, and why not now.
    """

    title: str
    why: str


# How one run ended
@dataclass(kw_only=True, frozen=True)
class Outcome:
    """
    How one run ended, as reported by the agent.

    --- Attributes ---
    outcome
        One of OUTCOMES.
    summary
        One line on what the run did, or why it is blocked.
    question
        The question for the owner, required when outcome is needs_owner.
    follow_ups
        Out-of-scope work worth doing later.
    review
        True if the agent asks for review of automatically merged work.
    headline
        One sentence for the owner's pings; made from the summary if absent.
    warnings
        What was fixed up or dropped in the optional fields.
    """

    outcome: str
    summary: str
    question: str | None
    follow_ups: List[FollowUp]
    review: bool = False
    headline: str = ""
    warnings: List[str] = field(default_factory=list)


# ------------------------------------
# --- Functions
# ------------------------------------

# Cut text to one line of at most HEADLINE_CHARS
def cut_headline(text: str) -> str:
    """Return the text as one line, cut with an ellipsis to HEADLINE_CHARS."""

    # Join the text into one line
    line = " ".join(text.split())

    # Cut with an ellipsis when longer than the limit
    if len(line) > HEADLINE_CHARS:
        line = line[:HEADLINE_CHARS - 1].rstrip() + "…"

    # Return output
    return line


# Make a headline from a summary: its first sentence
def headline_from_summary(summary: str) -> str:
    """Return the summary's first sentence, cut to HEADLINE_CHARS."""

    # Take the first line; a blank summary has none
    first_line = summary.strip().splitlines()[0] if summary.strip() != "" else ""

    # Take the line's first sentence
    first_sentence = re.split(r"(?<=[.!?])\s", first_line, maxsplit=1)[0]

    # Return output
    return cut_headline(text=first_sentence)


# Quote a value briefly in a warning
def _quote(value: Any) -> str:
    """Return the value's repr, cut to WARNING_QUOTE_CHARS."""

    # Cut the repr when it is longer than the limit
    text = repr(value)
    text = text if len(text) <= WARNING_QUOTE_CHARS else text[:WARNING_QUOTE_CHARS - 1] + "…"

    # Return output
    return text


# Split text into a short title and the rest
def _split_title(text: str) -> Tuple[str, str]:
    """
    Return a short title and the rest of the text.

    --- Returns ---
        The title (the first line, cut at a word) and the rest.
    """

    # Split the first line from the rest
    first, _, rest = text.strip().partition("\n")
    first = first.strip()
    rest  = rest.strip()

    # Cut a long title at a word, moving the overflow into the rest
    if len(first) > FOLLOW_UP_TITLE_CHARS:
        cut = first.rfind(" ", 0, FOLLOW_UP_TITLE_CHARS)
        cut = cut if cut > 0 else FOLLOW_UP_TITLE_CHARS
        rest = (first[cut:].strip() + ("\n" + rest if rest else "")).strip()
        first = first[:cut].strip()

    # Return output
    return first, rest


# Turn whatever an agent wrote as follow-ups into FollowUps
def coerce_follow_ups(raw: Any) -> Tuple[List[FollowUp], List[str]]:
    """
    Return the follow-ups that can be salvaged, with a warning for each fix or drop.

    --- Arguments ---
    raw
        The payload's "follow_ups": normally a list of {"title", "why"} objects.
    --- Returns ---
        The follow-ups, and a warning for each one fixed up or dropped.
    """

    # Nothing given means no follow-ups
    if raw is None:
        return [], []

    # A single string or object is read as one follow-up
    warnings: List[str] = []
    if isinstance(raw, (str, dict)):
        warnings.append(f"'follow_ups' was not a list; read it as one item: {_quote(value=raw)}")
        raw = [raw]

    # Each item: a proper object, a plain string, half an object, or nothing usable
    follow_ups: List[FollowUp] = []
    if isinstance(raw, list):
        for number, item in enumerate(raw, start=1):
            label = f"follow-up {number}"
            if isinstance(item, str):
                title, why = _split_title(text=item)
                if title == "":
                    warnings.append(f"{label} was an empty string, so it was dropped")
                    continue
                follow_ups.append(FollowUp(title=title, why=why))
                warnings.append(f"{label} was a plain string; kept as the title {title!r}")
                continue
            if isinstance(item, dict):
                title_raw = item.get("title")
                why_raw   = item.get("why")
                title     = str(title_raw).strip() if title_raw is not None else ""
                why       = str(why_raw).strip() if why_raw is not None else ""
                if title == "" and why == "":
                    warnings.append(
                        f"{label} had no title or why, so it was dropped: {_quote(value=item)}")
                    continue
                if title == "":
                    title, _ = _split_title(text=why)
                    warnings.append(f"{label} had no title; took {title!r} from its why")
                elif why == "" and ("why" not in item or why_raw is None):
                    warnings.append(f"{label} ({title!r}) had no why")
                follow_ups.append(FollowUp(title=title, why=why))
                continue
            warnings.append(
                f"{label} was not an object or text, so it was dropped: {_quote(value=item)}")
    else:
        # Whatever is left that isn't a list is dropped
        warnings.append(f"'follow_ups' was not a list, so it was ignored: {_quote(value=raw)}")

    # Return output
    return follow_ups, warnings


# Validate a decoded outcome payload
def parse_outcome(payload: Dict[str, Any]) -> Outcome:
    """
    Turn a decoded outcome file into an Outcome, strict on the required fields.

    The optional fields are lenient: every fix is listed in Outcome.warnings.

    --- Arguments ---
    payload
        The decoded JSON, untyped because it comes from the agent.
    --- Returns ---
        The validated outcome.
    """

    # Check outcome name
    if "outcome" not in payload or payload["outcome"] not in OUTCOMES:
        outcome_given = payload["outcome"] if "outcome" in payload else None
        raise OutcomeError(f"'outcome' must be one of {list(OUTCOMES)}, got {outcome_given!r}")
    outcome_name = payload["outcome"]

    # Check summary
    summary_raw = payload["summary"] if "summary" in payload else None
    if not isinstance(summary_raw, str) or summary_raw.strip() == "":
        raise OutcomeError("'summary' must be a non-empty string")
    summary = summary_raw.strip()

    # Check question (missing means none): required and strict for needs_owner, else lenient
    warnings: List[str] = []
    question = payload["question"] if "question" in payload else None
    if isinstance(question, str):
        question = question.strip() or None  # An empty question means none
    if outcome_name == OUTCOME_NEEDS_OWNER:
        if question is None:
            raise OutcomeError("'question' is required when outcome is needs_owner")
        if not isinstance(question, str):
            raise OutcomeError("'question' must be a non-empty string")
    elif question is not None and not isinstance(question, str):
        warnings.append(
            f"'question' was not a question, so it was ignored: {_quote(value=question)}")
        question = None

    # Follow-ups (missing means none): salvaged, never fatal
    follow_ups, follow_up_warnings = coerce_follow_ups(raw=payload.get("follow_ups"))
    warnings += follow_up_warnings

    # The review request (missing means no): anything but true counts as false
    review = payload["review"] if "review" in payload else False
    if not isinstance(review, bool):
        warnings.append(
            f"'review' was not true or false, so it counts as false: {_quote(value=review)}")
        review = False

    # The headline (missing means made from the summary): lenient, like the other optional fields
    headline_raw = payload["headline"] if "headline" in payload else None
    headline = ""
    if isinstance(headline_raw, str) and headline_raw.strip() != "":
        headline = cut_headline(text=headline_raw)
        if len(" ".join(headline_raw.split())) > HEADLINE_CHARS:
            warnings.append(
                f"'headline' was longer than {HEADLINE_CHARS} characters, so it was cut")
    elif headline_raw is not None:
        warnings.append(f"'headline' was not text, so it was ignored: {_quote(value=headline_raw)}")
    if headline == "":
        headline = headline_from_summary(summary=summary)

    # Assemble outcome
    outcome = Outcome(
        outcome=outcome_name,
        summary=summary,
        question=question,
        follow_ups=follow_ups,
        review=review,
        headline=headline,
        warnings=warnings,
    )

    # Return output
    return outcome


# Read and validate an outcome file
def read_outcome_file(path: Path) -> Outcome:
    """
    Read the outcome file an agent wrote at the end of a run.

    --- Arguments ---
    path
        Location of the outcome file.
    --- Returns ---
        The validated outcome.
    """

    # Check existence
    if not path.exists():
        raise OutcomeError(f"The agent did not write an outcome file at {path}")

    # Decode JSON
    try:
        payload = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise OutcomeError(f"Outcome file {path} is not valid JSON: {error}") from error
    if not isinstance(payload, dict):
        raise OutcomeError(f"Outcome file {path} must hold a JSON object")

    # Validate
    outcome = parse_outcome(payload=payload)

    # Return output
    return outcome


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # The documented example parses
    outcome = parse_outcome(payload=json.loads(OUTCOME_EXAMPLE))
    assert outcome.outcome == OUTCOME_PROGRESS
    assert outcome.follow_ups[0].title == "Short title"

    # Question and follow-ups may be left out
    outcome_done = parse_outcome(payload={"outcome": "done", "summary": "Finished."})
    assert outcome_done.question is None and outcome_done.follow_ups == []
    assert not outcome_done.review

    # The agent can ask for review; anything but true or false counts as false, with a warning
    assert parse_outcome(payload={"outcome": "done", "summary": "x", "review": True}).review
    outcome_review = parse_outcome(payload={"outcome": "done", "summary": "x", "review": "yes"})
    assert not outcome_review.review and "'review' was not true or false" in (
        outcome_review.warnings[0])
    assert parse_outcome(payload=json.loads(OUTCOME_EXAMPLE)).warnings == []

    # A follow-up given as a plain string (seen from a real run): the run is still done
    run_119 = {
        "outcome": "done",
        "summary": "Added the Merge tool page with drag-to-reorder and tests.",
        "question": None,
        "follow_ups": ["Link the Merge tool from the root index page (out of scope for this card)"],
    }
    outcome_119 = parse_outcome(payload=run_119)
    assert outcome_119.outcome == OUTCOME_DONE
    follow_up = FollowUp(
        title="Link the Merge tool from the root index page (out of scope for this card)",
        why="",
    )
    assert outcome_119.follow_ups == [follow_up]
    assert outcome_119.warnings == [
        "follow-up 1 was a plain string; kept as the title 'Link the Merge tool from the root "
        "index page (out of scope for this card)'"]

    # A long string is cut at a word; its first line is the title, the rest the why
    long_text = ("Add a progress bar while large PDFs are merged in the browser, since the page "
                 "freezes for several seconds on 50 MB files\nSeen on the 120-page sample.")
    [long_follow_up], _ = coerce_follow_ups(raw=[long_text])
    assert len(long_follow_up.title) <= FOLLOW_UP_TITLE_CHARS
    assert long_follow_up.title.startswith("Add a progress bar")
    assert long_follow_up.why.endswith("Seen on the 120-page sample.")
    assert "freezes" in long_follow_up.why

    # Half an object is filled in; nothing usable is dropped; the run still succeeds
    messy = {
        "outcome": "progress",
        "summary": "x",
        "follow_ups": [
            {"title": "Only a title"},
            {"why": "Only a why, on one line"},
            {"title": "Both", "why": "Fine"},
            {"note": "neither"},
            42,
            "   ",
            None,
        ],
    }
    outcome_messy = parse_outcome(payload=messy)
    assert outcome_messy.follow_ups == [
        FollowUp(title="Only a title", why=""),
        FollowUp(title="Only a why, on one line", why="Only a why, on one line"),
        FollowUp(title="Both", why="Fine"),
    ]
    assert len(outcome_messy.warnings) == 6
    assert any("follow-up 5 was not an object or text" in w for w in outcome_messy.warnings)

    # A follow_ups that isn't a list is wrapped, or ignored
    wrapped = parse_outcome(payload={
        "outcome": "done",
        "summary": "x",
        "follow_ups": "Write the README",
    })
    assert wrapped.follow_ups == [FollowUp(title="Write the README", why="")]
    ignored = parse_outcome(payload={"outcome": "done", "summary": "x", "follow_ups": 7})
    assert ignored.follow_ups == [] and "was ignored" in ignored.warnings[0]
    assert parse_outcome(payload={
        "outcome": "done",
        "summary": "x",
        "follow_ups": None,
    }).warnings == []

    # A malformed question is ignored unless the outcome needs one (an empty one means none,
    # with no warning)
    outcome_q = parse_outcome(payload={"outcome": "done", "summary": "x", "question": 3})
    assert outcome_q.question is None and len(outcome_q.warnings) == 1
    assert parse_outcome(payload={
        "outcome": "done",
        "summary": "x",
        "question": "",
    }).warnings == []
    try:
        parse_outcome(payload={"outcome": "needs_owner", "summary": "x", "question": "  "})
        raise AssertionError("Expected needs_owner with an empty question to raise")
    except OutcomeError:
        pass

    # The required fields stay strict
    for payload_bad in (
            {"outcome": "done"},
            {"outcome": "done", "summary": "   "},
            {"outcome": "done", "summary": 3}):
        try:
            parse_outcome(payload=payload_bad)
            raise AssertionError(f"Expected {payload_bad!r} to raise")
        except OutcomeError:
            pass

    # An empty question means none (as some agents write it)
    outcome_blank = parse_outcome(payload={"outcome": "done", "summary": "x", "question": "  "})
    assert outcome_blank.question is None

    # A headline is kept as given; a missing one is the summary's first sentence; a long one
    # is cut with a warning; one that isn't text is ignored with a warning
    given = parse_outcome(payload={
        "outcome": "done",
        "summary": "Long work. More detail.",
        "headline": "  Shipped the\nnew   page.  ",
    })
    assert given.headline == "Shipped the new page."
    made = parse_outcome(payload={"outcome": "done", "summary": "Shipped the page. More detail."})
    assert made.headline == "Shipped the page."
    assert made.warnings == []
    no_stop = parse_outcome(payload={"outcome": "done", "summary": "Shipped the page\nDetail"})
    assert no_stop.headline == "Shipped the page"
    long_line = "word " * 60
    cut = parse_outcome(payload={"outcome": "done", "summary": "x", "headline": long_line})
    assert len(cut.headline) == HEADLINE_CHARS and cut.headline.endswith("…")
    assert any("was longer" in warning for warning in cut.warnings)
    not_text = parse_outcome(payload={"outcome": "done", "summary": "x", "headline": 7})
    assert not_text.headline == "x" and any("not text" in warning for warning in not_text.warnings)

    # needs_owner without a question fails loudly
    try:
        parse_outcome(payload={"outcome": "needs_owner", "summary": "Stuck."})
        raise AssertionError("Expected needs_owner without a question to raise")
    except OutcomeError as error:
        assert "question" in str(error)

    # An unknown outcome fails loudly
    try:
        parse_outcome(payload={"outcome": "finished", "summary": "x"})
        raise AssertionError("Expected an unknown outcome to raise")
    except OutcomeError as error:
        assert "must be one of" in str(error)

    # A missing file fails loudly
    try:
        read_outcome_file(path=Path("/nonexistent/outcome.json"))
        raise AssertionError("Expected a missing file to raise")
    except OutcomeError as error:
        assert "did not write" in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
