# Documentation
"""
Review Decks

Defines the short slide deck the owner reviews finished work from, and keeps each review on this machine.

A project's manager presents each card that waits for the owner (see dispatch/present). It writes a deck in its
checkout (see DECK_DIR_RELATIVE):

    {
      "slides": [
        {"title": "What changed", "text": "A few lines, or a list.", "image": "after.png", "caption": "The new page"}
      ]
    }

Images are PNG, JPEG, GIF or WebP files in the same folder, named by a slide's "image". When the manager presents
the card, the platform reads the deck, adds what it knows itself (the card, the headline, the worker's summary, the
pull requests), and keeps the whole as one review: a folder under REVIEWS_DIR, named by a key nobody can guess,
holding the review as JSON and its images. The owner's decision is written into the same file.

A card that is presented again gets a new version of its review, and the earlier versions are kept. The versions of
a card's review are all the reviews kept for that card, oldest first; the owner decides the latest one.

Lenient fields: a slide without a title or text is dropped, a missing or oversized image is left out, and a deck that
cannot be read counts as no deck. Each fix is recorded in the review's warnings, which the owner sees.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List, Tuple

# Regular imports
import re
import json
import shutil
import secrets
from pathlib import Path
from dataclasses import asdict, dataclass, field, replace

# Local imports
from simplesoftwarefactory.folders import STATE_DIR
from simplesoftwarefactory.state.store import get_now_text


# ------------------------------------
# --- Constants
# ------------------------------------

# Where a manager writes a deck, relative to its checkout, and the deck's own file there
DECK_DIR_RELATIVE = Path(".cache/agent/review")
DECK_FILE         = "deck.json"

# Where reviews are kept, and the file each one's folder holds
REVIEWS_DIR = STATE_DIR / "reviews"
REVIEW_FILE = "review.json"

# The image files a slide may show, each with the type it is served as
IMAGE_TYPES = {
    ".png"  : "image/png",
    ".jpg"  : "image/jpeg",
    ".jpeg" : "image/jpeg",
    ".gif"  : "image/gif",
    ".webp" : "image/webp",
}

# The most slides kept, the longest text of one, and the largest image, in bytes
SLIDES_MAX      = 12
TEXT_CHARS      = 2000
TITLE_CHARS     = 120
IMAGE_BYTES_MAX = 8_000_000

# The owner's decisions
DECISION_APPROVE = "approve"
DECISION_REVISE  = "revise"
DECISIONS = (DECISION_APPROVE, DECISION_REVISE)

# What a review's key and its image names may be made of
KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{8,64}")

# Example shown to agents, kept here so it always matches the parser
DECK_EXAMPLE = """\
{
  "slides": [
    {
      "title": "Short title of the slide",
      "text": "A few short lines, or a list with one '- ' item per line.",
      "image": "after.png",
      "caption": "One line saying what the image shows."
    }
  ]
}"""


# ------------------------------------
# --- Data structures
# ------------------------------------

# One slide of a deck
@dataclass(frozen=True, kw_only=True)
class Slide:
    """
    One slide.

    --- Attributes ---
    title
        Its title.
    text
        Its text: short paragraphs, or lines that start with "- " for a list.
    image
        The file name of its image. In a manager's deck, a file beside the deck; in a kept review, a file in the
        review's folder. Empty for none.
    caption
        One line under the image.
    """

    title   : str
    text    : str = ""
    image   : str = ""
    caption : str = ""


# One review: a deck, what the platform knows, and the owner's decision
@dataclass(frozen=True, kw_only=True)
class Review:
    """
    One piece of finished work as the owner reviews it.

    --- Attributes ---
    key
        The review's name in its address and on disk. Random, so the address cannot be guessed.
    token
        A second random value the page sends back with a decision, so only a page this server made can decide.
    project
        The project's name.
    card_id
        The board's own ID of the card.
    card_title
        The card's title.
    version
        Which presentation of the card this is, counted from 1.
    worker
        The team member who last worked the card, or "" when no run is on record.
    headline
        The manager's one sentence for the owner.
    summary
        The full summary of the card's last run, or "".
    done_when
        The card's Done when.
    links
        Where to read more, each a label with an address: the pull requests and the card.
    facts
        What the platform found itself, one line each, such as how many files changed.
    warnings
        What was wrong with the deck, one line each.
    slides
        The manager's slides.
    created_at
        When the review was made, as UTC ISO text.
    decision
        One of DECISIONS, or "" while the owner has not decided.
    note
        What the owner wrote with the decision.
    decided_at
        When the owner decided, as UTC ISO text, or "".
    """

    key        : str
    token      : str
    project    : str
    card_id    : str
    card_title : str
    version    : int = 1
    worker     : str = ""
    headline   : str = ""
    summary    : str = ""
    done_when  : str = ""
    links      : List[Tuple[str, str]] = field(default_factory=list)
    facts      : List[str] = field(default_factory=list)
    warnings   : List[str] = field(default_factory=list)
    slides     : List[Slide] = field(default_factory=list)
    created_at : str = ""
    decision   : str = ""
    note       : str = ""
    decided_at : str = ""


# ------------------------------------
# --- Reading a deck
# ------------------------------------

# Read the slides out of a decoded deck
def parse_slides(payload: object) -> Tuple[List[Slide], List[str]]:
    """
    Turn a decoded deck into slides, fixing what can be fixed.

    --- Arguments ---
    payload
        The decoded deck.json.
    --- Returns ---
        The slides, and one line per thing that was dropped or cut.
    """

    # Find the list of slides: under "slides", or the deck itself when it is a list
    raw = payload.get("slides") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        return [], ["the deck has no list of slides"]

    # Keep each slide that says something
    slides: List[Slide] = []
    warnings: List[str] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            warnings.append(f"slide {index} is not an object and was dropped")
            continue
        texts = {name: str(item.get(name) or "").strip() for name in ("title", "text", "image", "caption")}
        if texts["title"] == "" and texts["text"] == "" and texts["image"] == "":
            warnings.append(f"slide {index} is empty and was dropped")
            continue
        if len(slides) == SLIDES_MAX:
            warnings.append(f"only the first {SLIDES_MAX} slides were kept")
            break
        slides.append(Slide(
            title=texts["title"][:TITLE_CHARS],
            text=texts["text"][:TEXT_CHARS],
            image=texts["image"],
            caption=texts["caption"][:TITLE_CHARS],
        ))

    # Return output
    return slides, warnings


# Read the deck a manager left in its checkout
def read_deck(folder: Path) -> Tuple[List[Slide], List[str]]:
    """
    Read the deck a run left in a project folder.

    --- Arguments ---
    folder
        The manager's checkout of the repo.
    --- Returns ---
        The slides, each image still named as the manager named it, and one line per problem. No deck is no slides
        and no problems.
    """

    # No deck is fine
    path = folder / DECK_DIR_RELATIVE / DECK_FILE
    if not path.is_file():
        return [], []

    # A deck that cannot be read counts as none
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [], [f"the deck could not be read: {error}"]
    slides, warnings = parse_slides(payload)

    # Return output
    return slides, warnings


# Remove the deck a run left, so the next run starts without one
def clear_deck(folder: Path) -> None:
    """Delete a project folder's deck and its images, if there are any."""
    shutil.rmtree(folder / DECK_DIR_RELATIVE, ignore_errors=True)


# ------------------------------------
# --- Keeping reviews
# ------------------------------------

# Check a review's key
def is_key(text: str) -> bool:
    """Say whether a text could be a review's key, so it is safe to use as a folder name."""
    return KEY_PATTERN.fullmatch(text) is not None


# Decode a kept review
def parse_review(document: Dict[str, Any]) -> Review:
    """Build a review from its decoded review.json."""
    values = {**document}
    values["slides"] = [Slide(**slide) for slide in document.get("slides", [])]
    values["links"] = [(str(label), str(url)) for label, url in document.get("links", [])]
    review = Review(**values)
    return review


# Write a review's file
def write_review(review: Review, *, reviews_dir: Path = REVIEWS_DIR) -> None:
    """Write a review's review.json, replacing the one there. Writes to the reviews folder."""
    folder = reviews_dir / review.key
    folder.mkdir(parents=True, exist_ok=True)
    partial = folder / f"{REVIEW_FILE}.partial"
    partial.write_text(json.dumps(asdict(review), indent=2), encoding="utf-8")
    partial.replace(folder / REVIEW_FILE)


# Keep a new review, with the images of its slides
def save_review(review: Review, *, images_dir: Path | None = None, reviews_dir: Path = REVIEWS_DIR) -> Review:
    """
    Keep a new review. Copies each slide's image into the review's folder under a name of the platform's own, and
    leaves out an image that is missing, too large, outside the deck's folder or not a picture. Writes to the reviews
    folder.

    --- Arguments ---
    review
        The review, its slides naming images as the deck named them. Its key, token and created_at are set here.
    images_dir
        The folder those images are in. None keeps no images.
    reviews_dir
        Where reviews are kept.
    --- Returns ---
        The review as kept.
    """

    # Name the review
    key = secrets.token_urlsafe(12)
    folder = reviews_dir / key
    folder.mkdir(parents=True, exist_ok=True)

    # Copy each image that may be shown
    slides: List[Slide] = []
    warnings = list(review.warnings)
    for index, slide in enumerate(review.slides, start=1):
        name = ""
        if slide.image != "" and images_dir is not None:
            source = (images_dir / slide.image).resolve()
            suffix = source.suffix.lower()
            if not source.is_relative_to(images_dir.resolve()) or not source.is_file():
                warnings.append(f"slide {index}: the image {slide.image!r} was not found beside the deck")
            elif suffix not in IMAGE_TYPES:
                warnings.append(f"slide {index}: {slide.image!r} is not a PNG, JPEG, GIF or WebP image")
            elif source.stat().st_size > IMAGE_BYTES_MAX:
                warnings.append(f"slide {index}: the image {slide.image!r} is too large to show")
            else:
                name = f"image-{index}{suffix}"
                shutil.copyfile(source, folder / name)
        slides.append(replace(slide, image=name))

    # Write it down
    kept = replace(
        review,
        key=key,
        token=secrets.token_urlsafe(24),
        slides=slides,
        warnings=warnings,
        created_at=get_now_text(),
    )
    write_review(kept, reviews_dir=reviews_dir)

    # Return output
    return kept


# Read one review
def load_review(key: str, *, reviews_dir: Path = REVIEWS_DIR) -> Review | None:
    """Return the review with this key, or None when there is none or its file cannot be read."""
    review = None
    path = reviews_dir / key / REVIEW_FILE
    if is_key(key) and path.is_file():
        try:
            review = parse_review(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            review = None
    return review


# Read every review
def list_reviews(*, reviews_dir: Path = REVIEWS_DIR) -> List[Review]:
    """Return every kept review, newest first."""
    keys = [path.name for path in reviews_dir.iterdir()] if reviews_dir.is_dir() else []
    found = [load_review(key, reviews_dir=reviews_dir) for key in keys]
    reviews = sorted(
        (review for review in found if review is not None),
        key=lambda review: (review.created_at, review.version),
    )
    reviews.reverse()
    return reviews


# Read the versions of one card's review
def list_card_reviews(project: str, card_id: str, *, reviews_dir: Path = REVIEWS_DIR) -> List[Review]:
    """Return every version of a card's review, oldest first. The last one is the one the owner decides."""
    reviews = [
        review for review in reversed(list_reviews(reviews_dir=reviews_dir))
        if review.project == project and review.card_id == card_id
    ]
    return reviews


# Read each card's review as it stands
def list_latest_reviews(*, reviews_dir: Path = REVIEWS_DIR) -> List[Review]:
    """Return the latest version of each card's review, newest first."""
    seen: List[Tuple[str, str]] = []
    reviews: List[Review] = []
    for review in list_reviews(reviews_dir=reviews_dir):
        if (review.project, review.card_id) not in seen:
            seen.append((review.project, review.card_id))
            reviews.append(review)
    return reviews


# Find where one of a review's images is
def get_image_path(review: Review, name: str, *, reviews_dir: Path = REVIEWS_DIR) -> Path | None:
    """Return the file of an image one of the review's slides shows, or None when no slide shows that name."""
    names = [slide.image for slide in review.slides if slide.image != ""]
    path = reviews_dir / review.key / name if name in names else None
    return path


# Write the owner's decision into a review
def record_decision(review: Review, decision: str, note: str, *, reviews_dir: Path = REVIEWS_DIR) -> Review:
    """
    Record what the owner decided. Writes to the reviews folder.

    --- Arguments ---
    review
        The review.
    decision
        One of DECISIONS.
    note
        What the owner wrote with it.
    reviews_dir
        Where reviews are kept.
    --- Returns ---
        The review as decided.
    """

    # Validate inputs
    if decision not in DECISIONS:
        raise ValueError(f"A decision is one of {', '.join(DECISIONS)}, not {decision!r}.")

    # Write it down
    decided = replace(review, decision=decision, note=note.strip(), decided_at=get_now_text())
    write_review(decided, reviews_dir=reviews_dir)

    # Return output
    return decided


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Keeps reviews in a temporary folder."""

    # Import test tools
    import tempfile

    # A deck's slides are kept in order; what says nothing is dropped, and long text is cut
    slides, warnings = parse_slides({"slides": [
        {"title": "What changed", "text": "- Faster search", "image": "after.png", "caption": "The page"},
        "not a slide",
        {"title": " ", "text": None},
        {"text": "x" * (TEXT_CHARS + 5)},
    ]})
    assert [slide.title for slide in slides] == ["What changed", ""]
    assert slides[0] == Slide(title="What changed", text="- Faster search", image="after.png", caption="The page")
    assert len(slides[1].text) == TEXT_CHARS and len(warnings) == 2
    assert parse_slides([{"title": "A bare list works"}])[0] == [Slide(title="A bare list works")]
    assert parse_slides({"slides": "none"}) == ([], ["the deck has no list of slides"])
    many, warnings_many = parse_slides([{"title": str(index)} for index in range(SLIDES_MAX + 3)])
    assert len(many) == SLIDES_MAX and warnings_many == [f"only the first {SLIDES_MAX} slides were kept"]

    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        folder, reviews_dir = root / "repo", root / "reviews"

        # A folder without a deck has no slides; one that cannot be read says so
        assert read_deck(folder) == ([], [])
        deck_dir = folder / DECK_DIR_RELATIVE
        deck_dir.mkdir(parents=True)
        (deck_dir / DECK_FILE).write_text("{not json")
        assert read_deck(folder)[0] == [] and "could not be read" in read_deck(folder)[1][0]

        # A deck with a real image, a missing one, one outside the folder and one that is no picture
        (deck_dir / "after.png").write_bytes(b"png-bytes")
        (deck_dir / "notes.txt").write_text("not a picture")
        (root / "secret.png").write_bytes(b"elsewhere")
        (deck_dir / DECK_FILE).write_text(json.dumps({"slides": [
            {"title": "After", "image": "after.png"},
            {"title": "Missing", "image": "gone.png"},
            {"title": "Outside", "image": "../../../../secret.png"},
            {"title": "Text", "image": "notes.txt"},
        ]}))
        slides, warnings = read_deck(folder)
        assert len(slides) == 4 and warnings == []

        # Keeping the review copies only the image that may be shown, under the platform's own name
        review = save_review(
            Review(key="", token="", project="Garden", card_id="c1", card_title="Plant tulips", slides=slides),
            images_dir=deck_dir,
            reviews_dir=reviews_dir,
        )
        assert is_key(review.key) and review.token != "" and review.created_at != ""
        assert [slide.image for slide in review.slides] == ["image-1.png", "", "", ""]
        assert len(review.warnings) == 3
        image_path = get_image_path(review, "image-1.png", reviews_dir=reviews_dir)
        assert image_path is not None and image_path.read_bytes() == b"png-bytes"
        assert get_image_path(review, REVIEW_FILE, reviews_dir=reviews_dir) is None

        # It reads back the same, by its key only
        assert load_review(review.key, reviews_dir=reviews_dir) == review
        assert load_review("../" + review.key, reviews_dir=reviews_dir) is None
        assert load_review("no-such-review", reviews_dir=reviews_dir) is None

        # A decision is written into it, and reviews list newest first
        decided = record_decision(review, DECISION_REVISE, " Make the tulips red. ", reviews_dir=reviews_dir)
        assert decided.decision == DECISION_REVISE and decided.note == "Make the tulips red."
        assert load_review(review.key, reviews_dir=reviews_dir) == decided
        try:
            record_decision(review, "maybe", "", reviews_dir=reviews_dir)
            raise AssertionError("an unknown decision should be refused")
        except ValueError:
            pass
        later = save_review(
            replace(Review(key="", token="", project="Garden", card_id="c2", card_title="Later")),
            reviews_dir=reviews_dir,
        )
        listed = list_reviews(reviews_dir=reviews_dir)
        assert {item.key for item in listed} == {review.key, later.key}
        assert list_reviews(reviews_dir=root / "nothing") == []

        # A card presented again has two versions, oldest first, and the latest stands for the card
        again = save_review(
            replace(review, version=2, decision="", note="", decided_at="", slides=[]),
            reviews_dir=reviews_dir,
        )
        again = replace(again, created_at="9999-01-01T00:00:00+00:00")
        write_review(again, reviews_dir=reviews_dir)
        versions = list_card_reviews("Garden", "c1", reviews_dir=reviews_dir)
        assert [item.key for item in versions] == [review.key, again.key]
        assert [item.key for item in list_latest_reviews(reviews_dir=reviews_dir)] == [again.key, later.key]
        assert list_card_reviews("Garden", "c9", reviews_dir=reviews_dir) == []

        # Clearing the deck leaves the folder without one
        clear_deck(folder)
        assert read_deck(folder) == ([], [])

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
