# Documentation
"""
Page Shell

What every page of the platform's own app shares: one look, one bar across the top with the app's sections, and the
small parts pages are made of (a chip, a time said as "3 h ago", Markdown turned into HTML). A page is written by
handing `render_page` its title and the parts of its body.

The look is quiet and dense, made for a phone first and a wide screen second, in light and dark. Its colours are CSS
variables (STYLE_BASE), so a page with a layout of its own, such as a review's slides, shares them.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import List, Sequence

# Regular imports
import re
import html
from datetime import datetime

# Local imports
from simplesoftwarefactory.utils.web_pages import HOME_PATH


# ------------------------------------
# --- Constants
# ------------------------------------

# The app's name, as the bar shows it
APP_NAME = "Software Factory"

# Where each section of the app is
PROJECTS_PATH = "/projects"
PROJECT_PATH  = "/project/"
REVIEWS_PATH  = "/reviews"
REVIEW_PATH   = "/review/"
ACTIVITY_PATH = "/activity"
TEAM_PATH     = "/team"

# The sections the bar links to, in order, each with its name
SECTIONS = (
    (HOME_PATH, "Home"),
    (PROJECTS_PATH, "Projects"),
    (REVIEWS_PATH, "Reviews"),
    (ACTIVITY_PATH, "Activity"),
    (TEAM_PATH, "Team"),
)

# The tones a chip or a line can take: what is good, what is wrong, what to watch, what is news, and the rest
TONE_YES  = "yes"
TONE_NO   = "no"
TONE_WARN = "warn"
TONE_INFO = "info"
TONE_DIM  = "dim"

# The colours and the base every page shares
STYLE_BASE = """
  :root { color-scheme: light dark; --bg: #f5f6f8; --surface: #ffffff; --line: #e2e5ea; --soft: #eef0f4;
          --text: #1b1f27; --dim: #68707d; --accent: #3558d6; --yes: #1c8a4a; --no: #c4372f; --warn: #a96a09; }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #0e1014; --surface: #161920; --line: #272c36; --soft: #1e222b; --text: #e7e9ee; --dim: #949dac;
            --accent: #86a2ff; --yes: #45bd76; --no: #f2766f; --warn: #e2ab4f; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font: 15px/1.5 system-ui, -apple-system, sans-serif;
         -webkit-text-size-adjust: 100%; }
  a { color: var(--accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
  code { font: .9em ui-monospace, monospace; background: var(--soft); border-radius: 4px; padding: 0 .25rem; }
  .chip { display: inline-block; padding: .05rem .5rem; border-radius: 999px; font-size: .75rem; font-weight: 600;
          line-height: 1.5; white-space: nowrap; background: var(--soft); color: var(--dim); }
  .chip.yes { color: var(--yes); background: color-mix(in srgb, var(--yes) 13%, transparent); }
  .chip.no { color: var(--no); background: color-mix(in srgb, var(--no) 13%, transparent); }
  .chip.warn { color: var(--warn); background: color-mix(in srgb, var(--warn) 15%, transparent); }
  .chip.info { color: var(--accent); background: color-mix(in srgb, var(--accent) 13%, transparent); }
"""

# The bar across the top of every page
STYLE_BAR = """
  .top { position: sticky; top: 0; z-index: 5; display: flex; align-items: center; gap: 1.2rem; padding: 0 1rem;
         background: var(--surface); border-bottom: 1px solid var(--line); overflow-x: auto; scrollbar-width: none; }
  .top::-webkit-scrollbar { display: none; }
  .top .brand { font-weight: 700; color: var(--text); white-space: nowrap; padding: .75rem 0; }
  .top nav { display: flex; gap: .2rem; }
  .top nav a { padding: .75rem .6rem; color: var(--dim); font-weight: 500; white-space: nowrap;
               border-bottom: 2px solid transparent; }
  .top nav a:hover { color: var(--text); text-decoration: none; }
  .top nav a.on { color: var(--text); border-bottom-color: var(--accent); }
"""

# What the pages under the bar add
STYLE_APP = """
  main { max-width: 76rem; margin: 0 auto; padding: 1.2rem 1rem 4rem; }
  main.narrow { max-width: 48rem; }
  h1 { font-size: 1.5rem; line-height: 1.25; margin: 0 0 .2rem; overflow-wrap: anywhere; }
  h1 .chip { vertical-align: middle; margin-left: .4rem; }
  .sub { color: var(--dim); margin: 0 0 1rem; font-size: .9rem; overflow-wrap: anywhere; }
  .crumbs { font-size: .85rem; color: var(--dim); margin-bottom: .5rem; }
  .crumbs a { color: var(--dim); }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(9.5rem, 1fr)); gap: .7rem; margin: 1rem 0; }
  .tile { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: .7rem .9rem; }
  .tile .label { font-size: .78rem; color: var(--dim); }
  .tile .value { font-size: 1.55rem; font-weight: 650; line-height: 1.3; }
  .tile .value.warn { color: var(--warn); }
  .split { display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); gap: 1rem; align-items: start; }
  @media (max-width: 800px) { .split { grid-template-columns: minmax(0, 1fr); } }
  .panel { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; margin-bottom: 1rem;
           overflow: hidden; }
  .panel > h2 { display: flex; justify-content: space-between; align-items: baseline; gap: .6rem; margin: 0;
                padding: .65rem .9rem; font-size: .8rem; text-transform: uppercase; letter-spacing: .05em;
                color: var(--dim); border-bottom: 1px solid var(--line); }
  .panel > h2 a { text-transform: none; letter-spacing: 0; font-weight: 500; }
  .panel > .pad { padding: .8rem .9rem; }
  .panel > .empty { padding: .9rem; color: var(--dim); margin: 0; }
  a.item { display: block; padding: .6rem .9rem; border-top: 1px solid var(--line); color: inherit; }
  a.item:first-of-type, h2 + a.item { border-top: 0; }
  a.item:hover { background: var(--soft); text-decoration: none; }
  a.item b { display: block; font-weight: 600; overflow-wrap: anywhere; }
  a.item span { font-size: .85rem; color: var(--dim); overflow-wrap: anywhere; }
  a.item .chip { margin-right: .4rem; }
  .event { padding: .55rem .9rem; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
  h2 + .event { border-top: 0; }
  .event .meta { font-size: .8rem; color: var(--dim); display: flex; gap: .5rem; flex-wrap: wrap; align-items: center; }
  .event .text { font-size: .9rem; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(17rem, 1fr)); gap: .8rem; }
  a.proj { display: block; background: var(--surface); border: 1px solid var(--line); border-radius: 10px;
           padding: .8rem .9rem; color: inherit; }
  a.proj:hover { border-color: var(--accent); text-decoration: none; }
  a.proj .name { display: flex; justify-content: space-between; align-items: center; gap: .5rem; font-weight: 650; }
  a.proj .now { font-size: .85rem; color: var(--dim); margin-top: .35rem; overflow: hidden; text-overflow: ellipsis;
                white-space: nowrap; }
  .bar { display: flex; height: .4rem; border-radius: 999px; overflow: hidden; background: var(--soft);
         margin: .6rem 0 .35rem; }
  .bar i { display: block; }
  .bar .review { background: var(--accent); } .bar .progress { background: var(--yes); }
  .bar .todo { background: var(--dim); } .bar .merge { background: var(--warn); }
  .bar .blocked { background: var(--no); }
  .counts { font-size: .8rem; color: var(--dim); }
  .section { font-size: .8rem; text-transform: uppercase; letter-spacing: .05em; color: var(--dim);
             margin: 1.6rem 0 .6rem; }
  .tabs { display: flex; gap: .2rem; border-bottom: 1px solid var(--line); margin: 0 0 1rem; overflow-x: auto;
          scrollbar-width: none; }
  .tabs::-webkit-scrollbar { display: none; }
  .tabs a { padding: .55rem .7rem; color: var(--dim); font-weight: 500; white-space: nowrap;
            border-bottom: 2px solid transparent; margin-bottom: -1px; }
  .tabs a:hover { color: var(--text); text-decoration: none; }
  .tabs a.on { color: var(--text); border-bottom-color: var(--accent); }
  .tabs a .n { color: var(--dim); font-weight: 400; margin-left: .25rem; }
  .board { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(15.5rem, 1fr); gap: .7rem;
           overflow-x: auto; align-items: start; padding-bottom: .6rem; }
  .column { background: var(--soft); border-radius: 10px; padding: .5rem; }
  .column > h3 { display: flex; justify-content: space-between; margin: .2rem .3rem .5rem; font-size: .8rem;
                 text-transform: uppercase; letter-spacing: .05em; color: var(--dim); }
  .column .stack { display: flex; flex-direction: column; gap: .45rem; max-height: 70vh; overflow-y: auto; }
  a.card { display: block; background: var(--surface); border: 1px solid var(--line); border-radius: 8px;
           padding: .5rem .6rem; color: inherit; font-size: .9rem; overflow-wrap: anywhere; }
  a.card:hover { border-color: var(--accent); text-decoration: none; }
  a.card .meta { display: block; font-size: .78rem; color: var(--dim); margin-top: .2rem; }
  a.card .num { color: var(--dim); }
  @media (max-width: 800px) {
    .board { display: block; }
    .column { margin-bottom: .7rem; }
    .column .stack { max-height: 22rem; }
  }
  .scroll { overflow-x: auto; }
  table.rows { width: 100%; border-collapse: collapse; font-size: .88rem; }
  table.rows th { text-align: left; font-size: .75rem; text-transform: uppercase; letter-spacing: .05em;
                  color: var(--dim); font-weight: 600; padding: .5rem .9rem; border-bottom: 1px solid var(--line);
                  white-space: nowrap; }
  table.rows td { padding: .5rem .9rem; border-top: 1px solid var(--line); vertical-align: top; }
  table.rows tr:first-child td { border-top: 0; }
  table.rows td.num, table.rows th.num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
  table.rows td.tight { white-space: nowrap; }
  .facts { display: flex; flex-wrap: wrap; gap: .4rem; margin: .5rem 0 1rem; align-items: center; }
  .prose { overflow-wrap: anywhere; }
  .prose h2 { font-size: 1.2rem; margin: 1.3rem 0 .4rem; }
  .prose h3 { font-size: 1.05rem; margin: 1.1rem 0 .3rem; }
  .prose h4, .prose h5, .prose h6 { font-size: 1rem; margin: 1rem 0 .3rem; }
  .prose > :first-child { margin-top: 0; }
  .prose p, .prose ul, .prose ol, .prose pre, .prose blockquote { margin: 0 0 .8rem; }
  .prose ul, .prose ol { padding-left: 1.3rem; }
  .prose pre { background: var(--soft); border-radius: 8px; padding: .7rem; overflow-x: auto; }
  .prose pre code { background: none; padding: 0; }
  .prose blockquote { border-left: 3px solid var(--line); padding-left: .8rem; color: var(--dim); }
  .prose .table { overflow-x: auto; margin: 0 0 .8rem; }
  .prose table { border-collapse: collapse; font-size: .9rem; }
  .prose th, .prose td { border: 1px solid var(--line); padding: .3rem .5rem; text-align: left; vertical-align: top; }
  .prose hr { border: 0; border-top: 1px solid var(--line); margin: 1.2rem 0; }
"""

# Every page under the bar. Its placeholders are filled by render_page.
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__TITLE__ · __APP__</title>
<style>__STYLE__</style>
</head>
<body>
__BAR__
<main__CLASS__>
__BODY__
</main>
</body>
</html>
"""


# ------------------------------------
# --- Functions
# ------------------------------------

# Name a project in an address
def get_slug(name: str) -> str:
    """Return a project's name as it appears in its page's address: lowercase, with hyphens between words."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug


# Turn a line of Markdown into HTML
def render_inline(line: str) -> str:
    """Return one line as HTML, with `code`, **bold**, *italic* and [links](https://...) marked and the rest escaped."""

    # Code spans are kept as written; the rest is marked up
    pieces = re.split(r"(`[^`]+`)", html.escape(line))
    for index, piece in enumerate(pieces):
        if piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            pieces[index] = f"<code>{piece[1:-1]}</code>"
            continue
        piece = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', piece)
        piece = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", piece)
        piece = re.sub(r"(?<![*\w])\*([^*\s][^*]*)\*(?![*\w])", r"<i>\1</i>", piece)
        pieces[index] = piece
    markup = "".join(pieces)

    # Return output
    return markup


# Turn Markdown into HTML
def render_markdown(text: str) -> str:
    """
    Return a Markdown text as HTML: headings, paragraphs, lists, tables, quotes, rules and fenced code. A heading is
    shown one level lower than written, since the page has a title of its own. What is not understood is shown as
    written, and nothing in the text can add markup of its own.

    --- Arguments ---
    text
        The Markdown.
    --- Returns ---
        The HTML, safe to place in a page.
    """

    # The block being gathered: its kind and its lines
    parts: List[str] = []
    kind = ""
    held: List[str] = []

    # Write the gathered block and start afresh
    def close() -> None:
        nonlocal kind, held
        if kind == "p":
            parts.append("<p>" + " ".join(render_inline(line) for line in held) + "</p>")
        elif kind in ("ul", "ol"):
            parts.append(f"<{kind}>" + "".join(f"<li>{render_inline(line)}</li>" for line in held) + f"</{kind}>")
        elif kind == "quote":
            parts.append("<blockquote>" + " ".join(render_inline(line) for line in held) + "</blockquote>")
        elif kind == "code":
            parts.append("<pre><code>" + html.escape("\n".join(held)) + "</code></pre>")
        elif kind == "table":
            rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in held]
            has_head = len(rows) > 1 and all(re.fullmatch(r":?-{2,}:?", cell) for cell in rows[1])
            body = rows[2:] if has_head else rows
            markup = "<table>"
            if has_head:
                markup += "<tr>" + "".join(f"<th>{render_inline(cell)}</th>" for cell in rows[0]) + "</tr>"
            for row in body:
                markup += "<tr>" + "".join(f"<td>{render_inline(cell)}</td>" for cell in row) + "</tr>"
            parts.append(f'<div class="table">{markup}</table></div>')
        kind, held = "", []
        return

    # Add a line to the block of its kind, closing a block of another kind first
    def hold(line_kind: str, line: str) -> None:
        nonlocal kind
        if kind != line_kind:
            close()
            kind = line_kind
        held.append(line)
        return

    # Go through the lines
    for line in text.splitlines():
        stripped = line.strip()
        heading = re.fullmatch(r"(#{1,6})\s+(.*?)\s*#*", stripped)
        bullet = re.fullmatch(r"[-*+]\s+(.*)", stripped)
        number = re.fullmatch(r"\d+[.)]\s+(.*)", stripped)
        if kind == "code":
            if stripped.startswith("```"):
                close()
            else:
                held.append(line)
        elif stripped.startswith("```"):
            close()
            kind = "code"
        elif stripped == "":
            close()
        elif heading is not None:
            close()
            level = min(len(heading.group(1)) + 1, 6)
            parts.append(f"<h{level}>{render_inline(heading.group(2))}</h{level}>")
        elif re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            close()
            parts.append("<hr>")
        elif stripped.startswith("|"):
            hold("table", stripped)
        elif bullet is not None:
            hold("ul", bullet.group(1))
        elif number is not None:
            hold("ol", number.group(1))
        elif stripped.startswith(">"):
            hold("quote", stripped.lstrip("> "))
        elif kind in ("ul", "ol", "quote") and line.startswith((" ", "\t")):
            held[-1] += " " + stripped
        else:
            hold("p", stripped)
    close()
    markup = "".join(parts)

    # Return output
    return markup


# Shorten a time as a card gives it
def render_time(text: str) -> str:
    """Return a card's time for reading: an ISO time as its date, hour and minute, anything else as written."""
    match = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})", text)
    shown = f"{match.group(1)} {match.group(2)}" if match is not None else text
    return shown


# Say where one card's page is
def get_card_path(project: str, card_key: str) -> str:
    """
    Return the address of a card's page.

    --- Arguments ---
    project
        The project's name.
    card_key
        The card's number, or the board's own ID of it.
    --- Returns ---
        The address, from the root of the app.
    """
    path = f"{PROJECT_PATH}{get_slug(project)}/card/{card_key}"
    return path


# Write a chip
def render_chip(text: str, tone: str = TONE_DIM) -> str:
    """Return a short label in a pill, coloured by its tone (one of the TONE_* values)."""
    kind = f" {tone}" if tone != TONE_DIM else ""
    markup = f'<span class="chip{kind}">{html.escape(text)}</span>'
    return markup


# Say how long ago a time was
def render_ago(text: str | None, now: datetime) -> str:
    """
    Return a stored time for reading, as how long ago it was: "just now", "5 min ago", "3 h ago", "2 d ago", and
    its date once it is over a week old. A time that cannot be read is shown as written, and none as "never".

    --- Arguments ---
    text
        The time, as UTC ISO text, or None.
    now
        The current time, time zone aware.
    --- Returns ---
        The words, safe to place in a page.
    """

    # Read the time
    if text is None or text == "":
        return "never"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return html.escape(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=now.tzinfo)

    # Say it in the largest unit that fits
    seconds = (now - moment).total_seconds()
    if seconds < 90:
        said = "just now"
    elif seconds < 3600:
        said = f"{int(seconds // 60)} min ago"
    elif seconds < 86400:
        said = f"{int(seconds // 3600)} h ago"
    elif seconds < 7 * 86400:
        said = f"{int(seconds // 86400)} d ago"
    else:
        said = moment.astimezone(now.tzinfo).strftime("%b %-d, %Y")

    # Return output
    return said


# Say an amount of money
def render_cost(amount: float) -> str:
    """Return an amount in dollars for reading: cents below a hundred dollars, whole dollars from there."""
    said = f"${amount:,.2f}" if amount < 100 else f"${amount:,.0f}"
    return said


# Write the bar across the top
def render_bar(section: str = "") -> str:
    """
    Return the bar every page starts with: the app's name, which leads home, then a link to each section.

    --- Arguments ---
    section
        The address of the section the page belongs to, one of SECTIONS, which the bar marks. Empty marks none.
    --- Returns ---
        The bar's HTML. Its look is STYLE_BAR.
    """
    links: List[str] = []
    for path, name in SECTIONS:
        marked = ' class="on"' if path == section else ""
        links.append(f'<a href="{path}"{marked}>{name}</a>')
    bar = f'<div class="top"><a class="brand" href="{HOME_PATH}">{APP_NAME}</a><nav>{"".join(links)}</nav></div>'
    return bar


# Fill the page
def render_page(title: str, body: Sequence[str], *, section: str = "", is_narrow: bool = False) -> str:
    """
    Return a whole page of the app: the bar across the top, then the body.

    --- Arguments ---
    title
        The page's title, for the browser's tab.
    body
        The parts of the body, as HTML.
    section
        The address of the section the page belongs to, one of SECTIONS, which the bar marks. Empty marks none.
    is_narrow
        True for a page of text, which reads better in a narrow column.
    --- Returns ---
        The page's HTML.
    """

    # The bar, with this page's section marked, then the body
    page = (
        PAGE
        .replace("__STYLE__", STYLE_BASE + STYLE_BAR + STYLE_APP)
        .replace("__TITLE__", html.escape(title))
        .replace("__APP__", APP_NAME)
        .replace("__BAR__", render_bar(section))
        .replace("__CLASS__", ' class="narrow"' if is_narrow else "")
        .replace("__BODY__", "".join(body))
    )

    # Return output
    return page


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Serves nothing."""

    # Import test tools
    from datetime import timedelta, timezone

    # A card's time is shortened only when it is an ISO time
    assert render_time("2026-12-15T07:00:00-07:00") == "2026-12-15 07:00" and render_time("Friday") == "Friday"

    # A slug is safe in an address, and a card's page is under its project's
    assert get_slug("River Crossing Game") == "river-crossing-game" and get_slug("  A/B & c ") == "a-b-c"
    assert get_card_path("River Crossing Game", "12") == "/project/river-crossing-game/card/12"

    # Markdown becomes HTML, and markup written in it is shown, not obeyed
    text = (
        "# Charter\n\n*Status: v1.* See [the site](https://example.org/a?b=1&c=2).\n\n"
        "## Why\nOne line\nand another.\n\n"
        "- First `x*y*z`\n- Second **bold**\n  carried on\n\n1. One\n2. Two\n\n"
        "| A | B |\n|---|---|\n| 1 | <b>2</b> |\n\n"
        "```\nprint('<hi>')\n```\n\n> Quoted\n\n---\n<script>alert(1)</script>"
    )
    markup = render_markdown(text)
    assert "<h2>Charter</h2>" in markup and "<h3>Why</h3>" in markup
    assert "<i>Status: v1.</i>" in markup and '<a href="https://example.org/a?b=1&amp;c=2">the site</a>' in markup
    assert "<p>One line and another.</p>" in markup
    assert "<ul><li>First <code>x*y*z</code></li><li>Second <b>bold</b> carried on</li></ul>" in markup
    assert "<ol><li>One</li><li>Two</li></ol>" in markup
    assert "<th>A</th><th>B</th>" in markup and "<td>1</td><td>&lt;b&gt;2&lt;/b&gt;</td>" in markup
    assert "<pre><code>print(&#x27;&lt;hi&gt;&#x27;)</code></pre>" in markup
    assert "<blockquote>Quoted</blockquote><hr>" in markup
    assert "<script>" not in markup and "&lt;script&gt;" in markup
    assert render_markdown("") == "" and "<a " not in render_inline("[x](javascript:alert(1))")

    # A time is said as how long ago it was
    now = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
    def ago(delta: timedelta) -> str:
        return render_ago((now - delta).isoformat(timespec="seconds"), now)
    assert ago(timedelta(seconds=20)) == "just now" and ago(timedelta(minutes=5)) == "5 min ago"
    assert ago(timedelta(hours=3, minutes=40)) == "3 h ago" and ago(timedelta(days=2)) == "2 d ago"
    assert ago(timedelta(days=30)) == "Dec 11, 2025"
    assert render_ago(None, now) == "never" and render_ago("<soon>", now) == "&lt;soon&gt;"

    # Money and chips
    assert render_cost(3.456) == "$3.46" and render_cost(1234.5) == "$1,234" and render_cost(0) == "$0.00"
    assert render_chip("A <b>", TONE_NO) == '<span class="chip no">A &lt;b&gt;</span>'
    assert render_chip("Idle") == '<span class="chip">Idle</span>'

    # A page has the bar, with its section marked, and nothing of the title's own markup
    page = render_page("Plant <tulips>", ["<p>Body</p>"], section=TEAM_PATH, is_narrow=True)
    assert f"<title>Plant &lt;tulips&gt; · {APP_NAME}</title>" in page and '<main class="narrow">' in page
    assert f'<a href="{TEAM_PATH}" class="on">Team</a>' in page and f'<a href="{HOME_PATH}">Home</a>' in page
    assert "<p>Body</p>" in page and "__" not in page

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
