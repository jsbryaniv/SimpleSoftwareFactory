# Documentation
"""
Dispatch Present

How finished work reaches the owner: the project's manager presents it. A card that waits in Review for the owner is
handed to its manager (see dispatch/work), who writes a short slide deck in its checkout (see review_decks) and runs
the board command's `present`. The platform then keeps the deck as a review, with what it knows itself (the card, the
last run's summary, the pull requests), and pings the owner with the review's page, where the owner approves or asks
for changes (see dispatch/owner_decision).

Only a card in Review is presented, and only with at least one slide. Presenting a card again adds a version to its
review, at the same address; the earlier versions are kept, and the owner decides the latest.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import List, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import ProjectEntry
    from simplesoftwarefactory.datatypes.cards import Card

# Regular imports
from pathlib import Path

# Local imports
from simplesoftwarefactory.datatypes.cards import PullState, Status
from simplesoftwarefactory.posts import KIND_REVIEW
from simplesoftwarefactory.review_decks import DECK_DIR_RELATIVE, DECK_FILE, REVIEWS_DIR, Review
from simplesoftwarefactory.review_decks import clear_deck, list_card_reviews, read_deck, save_review
from simplesoftwarefactory.review_pages import REVIEW_PATH
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.cards import list_card_pulls
from simplesoftwarefactory.state.runs import get_last_run_for_card
from simplesoftwarefactory.utils.web_pages import get_pages_url


# ------------------------------------
# --- Constants
# ------------------------------------

# The longest headline kept, in characters
HEADLINE_CHARS = 300


# ------------------------------------
# --- Functions
# ------------------------------------

# List where a card's code is
def list_card_links(connection: sqlite3.Connection, project_name: str, card: Card) -> List[Tuple[str, str]]:
    """
    Return where to read a card's work: its pull requests that are not closed, the ones the platform opened in other
    repos, then the card itself.

    --- Arguments ---
    connection
        Open state database.
    project_name
        The project's name.
    card
        The card.
    --- Returns ---
        Each link as a label and an address, with no address twice.
    """

    # The card's own pull requests, then the recorded ones in other repos, then the card
    links = [
        (f"Pull request {pull.repo}#{pull.number}" if pull.repo != "" else f"Pull request #{pull.number}", pull.url)
        for pull in card.pulls
        if pull.state != PullState.CLOSED
    ]
    recorded = list_card_pulls(connection=connection, project=project_name, card_item_id=card.card_id)
    links += [(f"Pull request {pull.repo}#{pull.number}", pull.url) for pull in recorded]
    links += [("The card", card.url)] if card.url is not None else []
    seen: List[str] = []
    links_once = []
    for label, url in links:
        if url not in seen:
            seen.append(url)
            links_once.append((label, url))

    # Return output
    return links_once


# Put a card in Review before the owner
def present_card(
        settings: Settings,
        connection: sqlite3.Connection,
        entry: ProjectEntry,
        card: Card,
        *,
        headline: str,
        folder: Path,
        reviews_dir: Path = REVIEWS_DIR,
    ) -> str:
    """
    Keep the manager's deck as the latest version of the card's review and ping the owner with its page. Writes to
    the reviews folder and the state store, and removes the deck from the manager's checkout.

    --- Arguments ---
    settings
        Where the platform's pages are.
    connection
        Open state database.
    entry
        The project.
    card
        The card to present, as the board has it now.
    headline
        The manager's one sentence for the owner: what was done.
    folder
        The manager's checkout, which holds the deck.
    reviews_dir
        The folder the owner's reviews are kept in.
    --- Returns ---
        One line saying what was presented and where.
    --- Raises ---
    ValueError
        If the card does not wait in Review, the headline is empty, or the deck has no slide. The message is written
        to the manager.
    """

    # Validate inputs
    project_name, owner = entry.project.name, entry.project.owner
    number = f"#{card.number}" if card.number is not None else repr(card.title)
    if card.status != Status.REVIEW:
        raise ValueError(f"Card {number} is in {card.status}; only a card in Review is presented to {owner}.")
    headline = " ".join(headline.split())[:HEADLINE_CHARS]
    if headline == "":
        raise ValueError(f"Say in one sentence what was done on card {number}, with --headline.")
    deck = (DECK_DIR_RELATIVE / DECK_FILE).as_posix()
    slides, warnings = read_deck(folder=folder)
    if len(slides) == 0:
        problem = f" ({'; '.join(warnings)})" if len(warnings) > 0 else ""
        raise ValueError(f"There are no slides to present{problem}. Write the deck as `{deck}` first.")

    # What the platform knows itself: who last worked the card, and who presents it
    run = get_last_run_for_card(connection=connection, project=project_name, card_item_id=card.card_id)
    worker = (run.worker or "") if run is not None else ""
    facts = [f"Presented by {entry.manager.name}, the project's manager, who wrote these slides."]
    if run is not None:
        facts.append(f"Last worked in run #{run.run_id}" + (f" by {worker}." if worker != "" else "."))
    else:
        facts.append("No worker run is on record for this card.")
    links = list_card_links(connection, project_name, card)

    # Keep the review, as the next version of the card's, then clear the deck so the next one starts empty
    earlier = list_card_reviews(project_name, card.card_id, reviews_dir=reviews_dir)
    try:
        review = save_review(
            Review(
                key="",
                token="",
                project=project_name,
                card_id=card.card_id,
                card_title=card.title,
                version=len(earlier) + 1,
                worker=worker,
                headline=headline,
                summary=(run.summary or "") if run is not None else "",
                done_when=(card.done_when or "").strip(),
                links=links,
                facts=facts,
                warnings=warnings,
                slides=slides,
            ),
            images_dir=folder / DECK_DIR_RELATIVE,
            reviews_dir=reviews_dir,
        )
    except OSError as error:
        raise ValueError(f"The review could not be kept: {error}") from error
    clear_deck(folder=folder)

    # Ping the owner with the page, where the owner decides, and where the code is. The page's address is the same
    # for every version: the first one's key
    key = earlier[0].key if len(earlier) > 0 else review.key
    version = f", version {review.version}" if review.version > 1 else ""
    url = f"{get_pages_url(settings.web)}{REVIEW_PATH}{key}"
    code = ", ".join(f"[{label}]({address})" for label, address in links if address != card.url)
    action = "Approve or ask for changes on that page." + (f" The code: {code}." if code != "" else "")
    add_alert(
        connection=connection,
        project=project_name,
        kind=KIND_REVIEW,
        text=f"**[{card.title} · Review{version}]({url})** {headline}\n{action}",
        card_item_id=card.card_id,
    )
    n_left = len(review.warnings)
    line = f"Presented {number} to {owner} with {len(review.slides)} slide(s){version}: {url}"
    line += f" ({n_left} problem(s) with the deck: {'; '.join(review.warnings)})" if n_left > 0 else ""

    # Return output
    return line


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Uses a board in memory and a state store and folders in a temporary folder."""

    # Import test tools
    import json
    import tempfile
    from dataclasses import replace
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member, Project
    from simplesoftwarefactory.registry import ProjectEntry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.runs import RunFinish, finish_run, start_run
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.board.core import add_card, load_board
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.datatypes.cards import BoardSource, PullRef
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.datatypes.messages import ChatSource

    # A project with a card waiting in Review, which has a pull request, and one still being worked
    store = MemoryBoard(title="Garden")
    settings = Settings(
        board=BoardSource(engine="memory", options={OPTION_STORE: store}),
        forge=ForgeSource(engine="memory"),
        chat=ChatSource(engine="memory"),
        checks="local",
        web={"url": "https://pages.example/"},
    )
    entry = ProjectEntry(
        project=Project(name="Garden", folder=Path("/nonexistent/garden"), board_number=1, owner="Ada"),
        active=True,
        daily_cap=1,
        manager=Member(name="Gardener", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Sprout", agent=AGENT_CLAUDE_CODE)],
    )
    board = load_board(settings.board)
    tulips = add_card(board, title="Plant tulips", body="", status=Status.REVIEW, done_when="Planted.")
    tulips = replace(tulips, pulls=[PullRef(number=4, state=PullState.OPEN, url="https://x/4")])
    roses = add_card(board, title="Prune roses", body="", status=Status.IN_PROGRESS, done_when="Pruned.")

    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        folder, reviews_dir = root / "manager", root / "reviews"
        connection = open_state(db_path=root / "state.db")
        def present(card: Card, headline: str = "Tulips are in the front bed.") -> str:
            line = present_card(
                settings,
                connection,
                entry,
                card,
                headline=headline,
                folder=folder,
                reviews_dir=reviews_dir,
            )
            return line
        def write_deck(title: str) -> None:
            deck_dir = folder / DECK_DIR_RELATIVE
            deck_dir.mkdir(parents=True, exist_ok=True)
            (deck_dir / "bed.png").write_bytes(b"png-bytes")
            (deck_dir / DECK_FILE).write_text(json.dumps({"slides": [{"title": title, "image": "bed.png"}]}))

        # Without slides, without a headline, or outside Review, nothing is presented
        for card, headline, reason in [
            (tulips, "Tulips are in.", "no slides to present"),
            (tulips, "  ", "--headline"),
            (roses, "Roses are pruned.", "only a card in Review"),
        ]:
            try:
                present(card, headline)
                raise AssertionError("a card that cannot be presented should be refused")
            except ValueError as error:
                assert reason in str(error), error
        assert list_card_reviews("Garden", tulips.card_id, reviews_dir=reviews_dir) == []
        assert list_unsent_alerts(connection=connection) == []

        # The worker's last run on the card is on record
        run_id = start_run(connection, "Garden", AGENT_CLAUDE_CODE, tulips.card_id, tulips.title, worker="Sprout")
        finish_run(connection, run_id, RunFinish(
            session_ref=None,
            outcome="done",
            summary="Planted forty bulbs.",
            question=None,
            error=None,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
        ))

        # Presenting keeps the deck as a review, with the run's summary and the links, and clears the deck
        write_deck("The front bed")
        line = present(tulips)
        reviews = list_card_reviews("Garden", tulips.card_id, reviews_dir=reviews_dir)
        assert len(reviews) == 1 and line.startswith("Presented #1 to Ada with 1 slide(s): https://pages.example/review/")
        review = reviews[0]
        assert (review.worker, review.summary, review.done_when) == ("Sprout", "Planted forty bulbs.", "Planted.")
        assert review.headline == "Tulips are in the front bed." and review.slides[0].image == "image-1.png"
        assert review.links[0] == ("Pull request #4", "https://x/4") and "Gardener" in review.facts[0]
        assert f"run #{run_id} by Sprout" in review.facts[1]
        assert read_deck(folder) == ([], [])

        # The owner is pinged with the page first, then the code
        alerts = list_unsent_alerts(connection=connection)
        assert len(alerts) == 1 and alerts[0]["kind"] == KIND_REVIEW
        assert alerts[0]["text"].startswith(f"**[Plant tulips · Review](https://pages.example/review/{review.key})**")
        assert "The code: [Pull request #4](https://x/4)." in alerts[0]["text"]

        # Presenting again adds a version at the same address, and keeps the first
        write_deck("The front bed, weeded")
        line = present(tulips)
        assert line.endswith(f"1 slide(s), version 2: https://pages.example/review/{review.key}")
        versions = list_card_reviews("Garden", tulips.card_id, reviews_dir=reviews_dir)
        assert [item.slides[0].title for item in versions] == ["The front bed", "The front bed, weeded"]
        again = list_unsent_alerts(connection=connection)[-1]["text"]
        assert again.startswith(f"**[Plant tulips · Review, version 2](https://pages.example/review/{review.key})**")
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
