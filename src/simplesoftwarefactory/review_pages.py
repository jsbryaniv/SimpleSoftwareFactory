# Documentation
"""
Review Pages

The pages the owner reviews finished work on: one page per card's review (see review_decks), shown as slides with an
Approve and a Revise button, and a list of every review. Made to be read on a phone.

A card's review keeps one address however often the card is presented: the key of any of its versions opens the
latest one, and `?version=N` opens the Nth. Only the latest version is decided.

The pages are a route for the platform's own web server (utils.web_pages):

    GET  /reviews               every review, those waiting first
    GET  /review/KEY            the latest version of a card's review: its slides and its buttons
    GET  /review/KEY?version=N  an earlier version, to read
    GET  /review/KEY/NAME       one of its images
    POST /api/review/KEY        the owner's decision: {"decision": "approve" or "revise", "note": "...", "token": "..."}

Whoever can open a review's page can decide it, so the server should be reachable only by the owner (see the docs on
reaching the pages from a phone). A decision must carry the token its page was served with, so another website open
in the owner's browser cannot send one.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from pathlib import Path
    from typing import Callable, List
    from simplesoftwarefactory.review_decks import Review, Slide
    from simplesoftwarefactory.utils.web_pages import PageRequest, Route

# Regular imports
import re
import hmac
import html

# Local imports
from simplesoftwarefactory.review_decks import DECISION_APPROVE, DECISION_REVISE, DECISIONS, IMAGE_TYPES, REVIEWS_DIR
from simplesoftwarefactory.review_decks import get_image_path, list_card_reviews, list_latest_reviews
from simplesoftwarefactory.review_decks import load_review, record_decision
from simplesoftwarefactory.page_shell import PROJECT_PATH, REVIEW_PATH, REVIEWS_PATH, STYLE_BAR, STYLE_BASE
from simplesoftwarefactory.page_shell import TONE_INFO, TONE_WARN, TONE_YES
from simplesoftwarefactory.page_shell import get_card_path, get_slug, render_bar, render_chip, render_page
from simplesoftwarefactory.utils.web_pages import METHOD_GET, METHOD_POST
from simplesoftwarefactory.utils.web_pages import PageReply, reply_error, reply_json


# ------------------------------------
# --- Constants
# ------------------------------------

# The addresses of the pages
LIST_PATH   = REVIEWS_PATH
DECIDE_PATH = "/api/review/"

# The longest note the owner may send with a decision
NOTE_CHARS = 5000

# How a decision is named to the owner
DECISION_NAMES = {DECISION_APPROVE: "Approved", DECISION_REVISE: "Sent back for changes"}

# What an earlier version the owner never decided is called, and what a decision on one is answered with
REPLACED_NAME = "Replaced by a newer version"
NEWER_ERROR   = "A newer version of this work is waiting for you. Reload this page to see it."

# The look of a review's page, on top of the app's colours: slides that fill the screen, with the buttons under them
STYLE = """
  html, body { height: 100%; }
  body { font-size: 17px; display: flex; flex-direction: column; background: var(--surface); }
  header { display: flex; gap: .75rem; align-items: baseline; padding: .7rem 1rem; border-bottom: 1px solid var(--line);
           font-size: .85rem; color: var(--dim); }
  header .name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  header .name a { color: inherit; }
  header .home { font-size: 1rem; font-weight: 600; text-decoration: none; white-space: nowrap; }
  #deck { flex: 1; display: flex; overflow-x: auto; overflow-y: hidden; scroll-snap-type: x mandatory;
          scrollbar-width: none; }
  #deck::-webkit-scrollbar { display: none; }
  .slide { flex: 0 0 100%; scroll-snap-align: start; scroll-snap-stop: always; overflow-y: auto;
           padding: 1.4rem 1.2rem 2rem; }
  .slide > div { max-width: 46rem; margin: 0 auto; }
  .slide h1 { font-size: 1.7rem; line-height: 1.2; margin: .2rem 0 .8rem; overflow-wrap: anywhere; }
  .slide h2 { font-size: 1.4rem; line-height: 1.25; margin: 0 0 .8rem; overflow-wrap: anywhere; }
  .slide h3 { font-size: .8rem; text-transform: uppercase; letter-spacing: .06em; color: var(--dim);
              margin: 1.4rem 0 .3rem; }
  .slide p, .slide ul { margin: 0 0 .8rem; overflow-wrap: anywhere; }
  .slide ul { padding-left: 1.2rem; }
  .slide .lead { font-size: 1.2rem; }
  .slide .eyebrow { font-size: .8rem; text-transform: uppercase; letter-spacing: .06em; color: var(--dim); }
  .slide figure { margin: 1rem 0 0; }
  .slide img { display: block; max-width: 100%; max-height: 62vh; margin: 0 auto; border: 1px solid var(--line);
               border-radius: 8px; }
  .slide figcaption { font-size: .85rem; color: var(--dim); text-align: center; margin-top: .4rem; }
  .slide .warn { color: var(--no); }
  .slide .versions a, .slide .versions b { margin-right: .8rem; white-space: nowrap; }
  footer { border-top: 1px solid var(--line); padding: .7rem 1rem calc(.7rem + env(safe-area-inset-bottom)); }
  footer .row { display: flex; gap: .7rem; max-width: 46rem; margin: 0 auto; align-items: center; }
  footer .step { flex: 0 0 3.2rem; padding: .9rem 0; border: 1px solid var(--line); border-radius: 10px;
                 background: none; color: inherit; font: inherit; cursor: pointer; }
  footer .step:disabled { opacity: .3; }
  button.big { flex: 1; padding: .9rem 0; border: 0; border-radius: 10px; color: white; font: 600 1.05rem system-ui;
               cursor: pointer; }
  button.yes { background: var(--yes); }
  button.no { background: var(--no); }
  button.plain { flex: 1; padding: .9rem 0; border: 1px solid var(--line); border-radius: 10px; background: none;
                 color: inherit; font: inherit; cursor: pointer; }
  footer .decided { flex: 1; text-align: center; }
  footer a.plain { text-align: center; text-decoration: none; }
  dialog { width: min(34rem, 94vw); border: 1px solid var(--line); border-radius: 12px; padding: 1.2rem; }
  dialog h2 { margin: 0 0 .6rem; font-size: 1.15rem; }
  dialog textarea { width: 100%; min-height: 9rem; padding: .6rem; border: 1px solid var(--line); border-radius: 8px;
                    background: transparent; color: inherit; font: inherit; resize: vertical; }
  dialog .row { display: flex; gap: .7rem; margin-top: 1rem; }
  #problem { color: var(--no); margin-top: .6rem; }
"""

# The page of one review. Its placeholders are filled by render_review.
REVIEW_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__TITLE__</title>
<style>__BASE____STYLE__</style>
</head>
<body>
__BAR__
<header>
  <a class="home" href="__LIST__">‹ Reviews</a>
  <span class="name"><a href="__PROJECT_PAGE__">__PROJECT__</a> · <a href="__CARD_PAGE__">__CARD__</a>__VERSION__</span>
  <span id="count"></span>
</header>
<div id="deck">__SLIDES__</div>
<footer><div class="row">
  <button class="step" id="back" aria-label="Previous slide">‹</button>
  __FOOTER__
  <button class="step" id="next" aria-label="Next slide">›</button>
</div></footer>
<dialog id="ask">
  <h2 id="ask-title"></h2>
  <textarea id="note"></textarea>
  <div id="problem"></div>
  <div class="row">
    <button class="plain" id="cancel">Cancel</button>
    <button class="big" id="send"></button>
  </div>
</dialog>
<script>
  const key = "__KEY__", token = "__TOKEN__";
  const deck = document.getElementById("deck"), slides = deck.children;
  const count = document.getElementById("count");
  const back = document.getElementById("back"), next = document.getElementById("next");
  const ask = document.getElementById("ask"), note = document.getElementById("note");
  const send = document.getElementById("send"), problem = document.getElementById("problem");
  let decision = "";

  // Which slide is showing, and moving between them
  function current() { return Math.round(deck.scrollLeft / deck.clientWidth); }
  function show() {
    const index = current();
    count.textContent = (index + 1) + " / " + slides.length;
    back.disabled = index === 0;
    next.disabled = index === slides.length - 1;
  }
  function go(step) { deck.scrollTo({left: (current() + step) * deck.clientWidth, behavior: "smooth"}); }
  deck.addEventListener("scroll", show);
  back.addEventListener("click", () => go(-1));
  next.addEventListener("click", () => go(1));
  document.addEventListener("keydown", event => {
    if (ask.open) return;
    if (event.key === "ArrowRight") go(1);
    if (event.key === "ArrowLeft") go(-1);
  });
  show();

  // Asking for the decision, then sending it
  function open(which) {
    decision = which;
    const isApprove = which === "approve";
    document.getElementById("ask-title").textContent = isApprove ? "Approve this work?" : "What should change?";
    note.placeholder = isApprove ? "A note for the team (optional)" : "Say what to change. The worker reads this.";
    send.textContent = isApprove ? "Approve" : "Send back";
    send.className = "big " + (isApprove ? "yes" : "no");
    problem.textContent = "";
    ask.showModal();
    if (!isApprove) note.focus();
  }
  for (const button of document.querySelectorAll("[data-decision]")) {
    button.addEventListener("click", () => open(button.dataset.decision));
  }
  document.getElementById("cancel").addEventListener("click", () => ask.close());
  send.addEventListener("click", async () => {
    if (decision === "revise" && note.value.trim() === "") {
      problem.textContent = "Say what should change.";
      return;
    }
    send.disabled = true;
    problem.textContent = "";
    try {
      const response = await fetch("/api/review/" + key, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({decision: decision, note: note.value, token: token}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "It could not be sent.");
      location.reload();
    } catch (error) {
      problem.textContent = error.message;
      send.disabled = false;
    }
  });
</script>
</body>
</html>
"""


# ------------------------------------
# --- Writing the pages
# ------------------------------------

# Turn a slide's text into HTML
def render_text(text: str) -> str:
    """
    Return a slide's text as HTML: paragraphs split at blank lines, a block of "- " lines as a list, and `code` and
    **bold** marked. Everything else is shown as written.

    --- Arguments ---
    text
        The text.
    --- Returns ---
        The HTML, safe to place in a page.
    """

    # Mark up one line
    def mark(line: str) -> str:
        safe = html.escape(line)
        safe = re.sub(r"`([^`]+)`", r"<code>\1</code>", safe)
        safe = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", safe)
        return safe

    # Mark up each block
    parts: List[str] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip() != ""]
        if len(lines) == 0:
            continue
        if all(line.startswith(("- ", "* ")) for line in lines):
            parts.append("<ul>" + "".join(f"<li>{mark(line[2:])}</li>" for line in lines) + "</ul>")
        else:
            parts.append("<p>" + "<br>".join(mark(line) for line in lines) + "</p>")
    markup = "".join(parts)

    # Return output
    return markup


# Write one of the deck's slides
def render_slide(review: Review, slide: Slide) -> str:
    """Return one slide of a review as HTML."""
    parts = [f"<h2>{html.escape(slide.title)}</h2>" if slide.title != "" else "", render_text(slide.text)]
    if slide.image != "":
        address = f"{REVIEW_PATH}{review.key}/{slide.image}"
        caption = f"<figcaption>{html.escape(slide.caption)}</figcaption>" if slide.caption != "" else ""
        alt = html.escape(slide.caption or slide.title, quote=True)
        parts.append(f'<figure><a href="{address}"><img src="{address}" alt="{alt}"></a>{caption}</figure>')
    markup = '<section class="slide"><div>' + "".join(parts) + "</div></section>"
    return markup


# Write the page of one review
def render_review(review: Review, versions: List[Review] | None = None) -> str:
    """
    Return the page of one version of a card's review: a cover made from the card, the manager's slides, and a last
    slide with the full summary and what the platform found itself. The buttons stay under the slides of the latest
    version until the owner has decided; then a link back to the list stands beside the decision. An earlier version
    is only read: it names what became of it and links to the latest.

    --- Arguments ---
    review
        The version to show.
    versions
        Every version of the card's review, oldest first, this one among them. None is this one alone.
    --- Returns ---
        The page's HTML.
    """

    # Where this version stands among the card's: the first one's key is the review's lasting address
    versions = versions if versions is not None and len(versions) > 0 else [review]
    keys = [version.key for version in versions]
    number = keys.index(review.key) + 1 if review.key in keys else len(versions)
    is_latest = number == len(versions)
    address = f"{REVIEW_PATH}{keys[0]}"

    # The cover: what was asked, and the one sentence on what was done
    names = (review.project, review.worker)
    cover = [
        f'<div class="eyebrow">{html.escape(" · ".join(part for part in names if part != ""))}</div>',
        f"<h1>{html.escape(review.card_title)}</h1>",
        f'<div class="lead">{render_text(review.headline)}</div>',
    ]
    if review.done_when != "":
        cover += ["<h3>Done when</h3>", render_text(review.done_when)]
    if review.decision == DECISION_REVISE and review.note != "":
        cover += ["<h3>You asked for changes</h3>", render_text(review.note)]
    if len(versions) > 1:
        names_versions = [
            f"<b>Version {index}</b>" if index == number else f'<a href="{address}?version={index}">Version {index}</a>'
            for index in range(1, len(versions) + 1)
        ]
        cover += ["<h3>Versions</h3>", f'<p class="versions">{"".join(names_versions)}</p>']

    # The last slide: the full summary, the platform's own facts, and where to read more
    last = ["<h2>The details</h2>"]
    if review.summary != "":
        last += [f"<h3>{html.escape(review.worker or 'The worker')}'s summary</h3>", render_text(review.summary)]
    if len(review.facts) > 0:
        last += ["<h3>Checked by the platform</h3>", render_text("\n".join(f"- {fact}" for fact in review.facts))]
    card_page = get_card_path(review.project, review.card_id)
    places = [("The card's page here, with its runs and history", card_page), *review.links]
    links = "".join(
        f'<li><a href="{html.escape(url, quote=True)}">{html.escape(label)}</a></li>'
        for label, url in places
    )
    last += ["<h3>Read more</h3>", f"<ul>{links}</ul>"]
    if len(review.warnings) > 0:
        warnings = "\n".join(f"- {warning}" for warning in review.warnings)
        last += ["<h3>Problems with the deck</h3>", f'<div class="warn">{render_text(warnings)}</div>']
    if len(review.slides) == 0:
        last.append("<p>This review has no slides.</p>")

    # The buttons, or what became of this version
    onward = f'<a class="plain" href="{LIST_PATH}">All reviews</a>'
    if not is_latest:
        onward = f'<a class="plain" href="{address}">Latest version</a>'
    if review.decision == "" and is_latest:
        footer = ('<button class="big no" data-decision="revise">Revise</button>'
                  '<button class="big yes" data-decision="approve">Approve</button>')
    elif review.decision == "":
        footer = f'<div class="decided"><b>{REPLACED_NAME}</b></div>{onward}'
    else:
        name = DECISION_NAMES.get(review.decision, review.decision)
        footer = (f'<div class="decided"><b>{html.escape(name)}</b> · {html.escape(review.decided_at[:10])}</div>'
                  f'{onward}')

    # Fill the page
    def wrap(parts: List[str]) -> str:
        return '<section class="slide"><div>' + "".join(parts) + "</div></section>"
    slides = [wrap(cover), *(render_slide(review, slide) for slide in review.slides), wrap(last)]
    page = (
        REVIEW_PAGE
        .replace("__BASE__", STYLE_BASE + STYLE_BAR)
        .replace("__BAR__", render_bar(REVIEWS_PATH))
        .replace("__STYLE__", STYLE)
        .replace("__LIST__", LIST_PATH)
        .replace("__PROJECT_PAGE__", f"{PROJECT_PATH}{get_slug(review.project)}")
        .replace("__CARD_PAGE__", card_page)
        .replace("__SLIDES__", "".join(slides))
        .replace("__FOOTER__", footer)
        .replace("__TITLE__", html.escape(review.card_title))
        .replace("__PROJECT__", html.escape(review.project))
        .replace("__CARD__", html.escape(review.card_title))
        .replace("__VERSION__", f" · version {number} of {len(versions)}" if len(versions) > 1 else "")
        .replace("__KEY__", review.key)
        .replace("__TOKEN__", review.token)
    )

    # Return output
    return page


# Write the page that lists the reviews
def render_list(reviews: List[Review]) -> str:
    """
    Return the page that lists reviews, newest first as given: those waiting for the owner, then the rest. It is
    handed the latest version of each card's review, so a card stands in the list once.
    """

    # One line per review
    def render_item(review: Review) -> str:
        state = DECISION_NAMES.get(review.decision, "Waiting for you")
        tone = {DECISION_APPROVE: TONE_YES, DECISION_REVISE: TONE_WARN}.get(review.decision, TONE_INFO)
        when = (review.decided_at or review.created_at)[:10]
        version = f" · {review.version} versions" if review.version > 1 else ""
        line = (
            f'<a class="item" href="{REVIEW_PATH}{review.key}"><b>{html.escape(review.card_title)}</b>'
            f"<span>{render_chip(state, tone)}{html.escape(review.project)} · {html.escape(when)}{version}</span></a>"
        )
        return line

    # Waiting first
    waiting = [review for review in reviews if review.decision == ""]
    decided = [review for review in reviews if review.decision != ""]
    parts = [
        "<h1>Reviews</h1>",
        f'<p class="sub">{len(waiting)} waiting for you · {len(decided)} decided</p>',
        '<section class="panel"><h2><span>Waiting for you</span></h2>',
        "".join(render_item(review) for review in waiting) or '<p class="empty">Nothing is waiting for you.</p>',
        "</section>",
    ]
    if len(decided) > 0:
        parts += [
            '<section class="panel"><h2><span>Decided</span></h2>',
            "".join(render_item(review) for review in decided),
            "</section>",
        ]
    page = render_page("Reviews", parts, section=REVIEWS_PATH, is_narrow=True)

    # Return output
    return page


# ------------------------------------
# --- The route
# ------------------------------------

# Build the review pages
def build_review_route(
        decide: Callable[[Review, str, str], None],
        *,
        reviews_dir: Path = REVIEWS_DIR,
    ) -> Route:
    """
    Return the route for the review pages.

    --- Arguments ---
    decide
        Carries out the owner's decision on a review: it is handed the review, one of DECISIONS and the owner's
        note, and raises ValueError with a line for the owner when the decision cannot be carried out.
    reviews_dir
        Where reviews are kept.
    --- Returns ---
        The route, for `start_pages`.
    """

    # Take the owner's decision on one review
    def answer_decision(request: PageRequest, review: Review) -> PageReply:
        document = request.document or {}
        decision = str(document.get("decision", ""))
        note = str(document.get("note", "")).strip()[:NOTE_CHARS]
        if not hmac.compare_digest(str(document.get("token", "")).encode(), review.token.encode()):
            return reply_error("Open the review's page again, then decide there.", status=403)
        if decision not in DECISIONS:
            return reply_error("A decision is approve or revise.")
        if decision == DECISION_REVISE and note == "":
            return reply_error("Say what should change.")
        versions = list_card_reviews(review.project, review.card_id, reviews_dir=reviews_dir)
        if len(versions) > 0 and versions[-1].key != review.key:
            return reply_error(NEWER_ERROR, status=409)
        if review.decision != "":
            return reply_error("This review was already decided.", status=409)
        try:
            decide(review, decision, note)
        except ValueError as error:
            return reply_error(str(error), status=409)
        record_decision(review, decision, note, reviews_dir=reviews_dir)
        return reply_json({"decision": decision})

    # Answer the review pages' own requests, and leave the rest to other routes
    def route(request: PageRequest) -> PageReply | None:
        if request.method == METHOD_GET and request.path == LIST_PATH:
            return PageReply(body=render_list(list_latest_reviews(reviews_dir=reviews_dir)).encode())
        prefix = REVIEW_PATH if request.method == METHOD_GET else DECIDE_PATH
        if request.method not in (METHOD_GET, METHOD_POST) or not request.path.startswith(prefix):
            return None
        key, _, name = request.path[len(prefix):].partition("/")
        review = load_review(key, reviews_dir=reviews_dir)
        if review is None:
            return None
        if request.method == METHOD_POST:
            return answer_decision(request, review) if name == "" else None
        if name == "":
            versions = list_card_reviews(review.project, review.card_id, reviews_dir=reviews_dir)
            number = request.query.get("version", "")
            is_chosen = number.isdigit() and 1 <= int(number) <= len(versions)
            shown = versions[int(number) - 1] if is_chosen else versions[-1]
            return PageReply(body=render_review(shown, versions).encode())
        path = get_image_path(review, name, reviews_dir=reviews_dir)
        if path is None or not path.is_file():
            return None
        return PageReply(body=path.read_bytes(), content_type=IMAGE_TYPES[path.suffix.lower()])

    # Return output
    return route


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Keeps reviews in a temporary folder and serves nothing."""

    # Import test tools
    import json
    import tempfile
    from pathlib import Path
    from typing import Dict, Tuple
    from dataclasses import replace
    from simplesoftwarefactory.review_decks import DECK_DIR_RELATIVE, Review, Slide, save_review
    from simplesoftwarefactory.utils.web_pages import PageRequest

    # Text becomes paragraphs and lists, with nothing of its own markup let through
    listed = "<ul><li>a <code>b</code></li><li><b>c</b></li></ul>"
    assert render_text("One\ntwo\n\n- a `b`\n- **c**") == f"<p>One<br>two</p>{listed}"
    assert render_text("<script>") == "<p>&lt;script&gt;</p>" and render_text("  ") == ""

    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        reviews_dir, deck_dir = root / "reviews", root / "repo" / DECK_DIR_RELATIVE
        deck_dir.mkdir(parents=True)
        (deck_dir / "after.png").write_bytes(b"png-bytes")
        review = save_review(
            Review(
                key="",
                token="",
                project="Garden",
                card_id="c1",
                card_title="Plant <tulips>",
                worker="Sprout",
                headline="Planted two rows.",
                summary="Dug, planted, watered.",
                done_when="Two rows are in.",
                links=[("PR #4", "https://forge.example/pull/4")],
                facts=["3 files changed"],
                slides=[Slide(title="After", text="- Two rows", image="after.png", caption="The bed")],
            ),
            images_dir=deck_dir,
            reviews_dir=reviews_dir,
        )

        # The route, with a decision that is refused when the note says so
        decided: List[Tuple[str, str, str]] = []
        def decide(review: Review, decision: str, note: str) -> None:
            if note == "refuse":
                raise ValueError("The card is not in Review.")
            decided.append((review.card_id, decision, note))
        route = build_review_route(decide, reviews_dir=reviews_dir)
        def get(path: str) -> PageReply | None:
            return route(PageRequest(method=METHOD_GET, path=path, query={}))
        def post(key: str, document: Dict[str, object]) -> Tuple[int, Dict[str, object]]:
            reply = route(PageRequest(method=METHOD_POST, path=f"{DECIDE_PATH}{key}", query={}, document=document))
            assert reply is not None
            return reply.status, json.loads(reply.body)

        # The page shows the card, the slide with its image, the platform's facts and both buttons
        page = get(f"{REVIEW_PATH}{review.key}")
        assert page is not None
        text = page.body.decode()
        assert "Plant &lt;tulips&gt;" in text and "<tulips>" not in text
        assert f'src="{REVIEW_PATH}{review.key}/image-1.png"' in text and "The bed" in text
        assert "3 files changed" in text and "https://forge.example/pull/4" in text
        assert 'data-decision="approve"' in text and 'data-decision="revise"' in text
        assert text.count('<section class="slide">') == 3

        # It has the app's bar, with the way home, and links to its project and its card
        assert '<a class="brand" href="/home">' in text and '<a href="/reviews" class="on">Reviews</a>' in text
        assert '<a href="/project/garden">Garden</a>' in text and 'href="/project/garden/card/c1"' in text

        # Its image is served; nothing else in its folder is, and other addresses are left to other routes
        image = get(f"{REVIEW_PATH}{review.key}/image-1.png")
        assert image is not None and image.body == b"png-bytes" and image.content_type == "image/png"
        assert get(f"{REVIEW_PATH}{review.key}/review.json") is None
        assert get(f"{REVIEW_PATH}nothing-here") is None and get("/board") is None

        # The list has it waiting
        listing = get(LIST_PATH)
        assert listing is not None and "Waiting for you" in listing.body.decode()

        # A decision needs the page's token, a known decision, and a note to revise
        assert post(review.key, {"decision": "approve", "token": "wrong"})[0] == 403
        assert post(review.key, {"decision": "maybe", "token": review.token})[0] == 400
        assert post(review.key, {"decision": "revise", "note": " ", "token": review.token})[0] == 400
        assert decided == []

        # One that cannot be carried out is refused and not recorded
        status, document = post(review.key, {"decision": "revise", "note": "refuse", "token": review.token})
        assert status == 409 and document["error"] == "The card is not in Review."
        assert decided == [] and load_review(review.key, reviews_dir=reviews_dir) == review

        # One that can is carried out once and recorded; the page then shows it in place of the buttons
        sent: Dict[str, object] = {"decision": "revise", "note": "Make them red.", "token": review.token}
        assert post(review.key, sent) == (200, {"decision": "revise"})
        assert decided == [("c1", "revise", "Make them red.")]
        assert post(review.key, sent)[0] == 409 and len(decided) == 1
        page = get(f"{REVIEW_PATH}{review.key}")
        assert page is not None
        text = page.body.decode()
        assert "Sent back for changes" in text and "Make them red." in text and "data-decision=" not in text
        assert f'<a class="plain" href="{LIST_PATH}">All reviews</a>' in text
        listing = get(LIST_PATH)
        assert listing is not None and "Decided" in listing.body.decode()

        # Presented again, the card's review has a second version: every address of it opens the latest, the
        # earlier one is still read by its number, and the list has the card once, waiting again
        second = save_review(
            replace(review, version=2, decision="", note="", decided_at="", headline="Now red.", slides=[]),
            reviews_dir=reviews_dir,
        )
        for key in (review.key, second.key):
            page = get(f"{REVIEW_PATH}{key}")
            assert page is not None
            text = page.body.decode()
            assert "Now red." in text and "version 2 of 2" in text and 'data-decision="approve"' in text
            assert f'<a href="{REVIEW_PATH}{review.key}?version=1">Version 1</a><b>Version 2</b>' in text
        page = route(PageRequest(method=METHOD_GET, path=f"{REVIEW_PATH}{second.key}", query={"version": "1"}))
        assert page is not None
        text = page.body.decode()
        assert "Planted two rows." in text and "Sent back for changes" in text and "data-decision=" not in text
        assert f'<a class="plain" href="{REVIEW_PATH}{review.key}">Latest version</a>' in text
        listing = get(LIST_PATH)
        assert listing is not None
        text = listing.body.decode()
        assert text.count('class="item"') == 1 and "Decided" not in text

        # A third version leaves the second one undecided for good: it says so, and a decision sent from a page
        # that still shows it is answered with where the newer one is
        third = save_review(replace(second, version=3, headline="Now pink."), reviews_dir=reviews_dir)
        page = route(PageRequest(method=METHOD_GET, path=f"{REVIEW_PATH}{review.key}", query={"version": "2"}))
        assert page is not None and REPLACED_NAME in page.body.decode()
        status, document = post(second.key, {"decision": "approve", "token": second.token})
        assert status == 409 and document["error"] == NEWER_ERROR and len(decided) == 1
        assert post(third.key, {"decision": "approve", "token": third.token})[0] == 200 and len(decided) == 2

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
