# Documentation
"""
Qwen Code Search

The `search` command inside the local worker's container. It asks the platform's own SearXNG
server (a free, keyless metasearch engine running next to the model server) and prints
the results compactly, so a web search costs the worker a few hundred tokens, not a page.

Usage, from the worker's shell:
    search "vllm tool call parser"
    search "python zoneinfo dst" --count 5

Standard library only: it runs with the container's system Python.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List

# Regular imports
import os
import sys
import json
import argparse
import textwrap
import urllib.parse
import urllib.request


# ------------------------------------
# --- Constants
# ------------------------------------

# Where the search server answers (set by the runner; this default is its container name)
SEARCH_URL = os.environ.get("SIMPLESF_SEARCH_URL", "http://simplesf-search:8080")

# Seconds to wait for results
TIMEOUT_SECONDS = 30

# Characters of each result's snippet that are shown
SNIPPET_LENGTH = 240


# ------------------------------------
# --- Functions
# ------------------------------------

# Turn search results into compact text
def format_results(results: List[Dict[str, Any]], count: int) -> str:
    """Return numbered results: title, URL, and a short snippet each."""

    # Format each result
    lines = []
    for index, result in enumerate(results[:count], start=1):
        title = str(result.get("title") or "").strip()
        url = str(result.get("url") or "").strip()
        snippet = " ".join(str(result.get("content") or "").split())
        if len(snippet) > SNIPPET_LENGTH:
            snippet = snippet[: SNIPPET_LENGTH - 1] + "…"
        lines.append(f"{index}. {title}\n   {url}")
        if snippet:
            lines.append(textwrap.indent(snippet, "   "))

    # Return output
    text = "\n".join(lines) if lines else "No results."
    return text


# Ask the search server
def search(query: str, count: int) -> str:
    """Return the formatted results for a query."""
    parameters = urllib.parse.urlencode({"q": query, "format": "json"})
    with urllib.request.urlopen(f"{SEARCH_URL}/search?{parameters}",
                                timeout=TIMEOUT_SECONDS) as response:
        payload = json.load(response)
    return format_results(results=payload.get("results", []), count=count)


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Parse arguments
    parser = argparse.ArgumentParser(prog="search", description="Search the web.")
    parser.add_argument("query", nargs="+", help="What to search for.")
    parser.add_argument("--count", type=int, default=8, help="Results to show (default 8).")
    arguments = parser.parse_args()

    # Search
    try:
        print(search(query=" ".join(arguments.query), count=arguments.count))
    except OSError as error:
        print(f"Search failed: {error}", file=sys.stderr)
        sys.exit(1)

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Checks formatting only: searching needs the server."""

    # Results are numbered, with long snippets cut
    results = [
        {"title": "vLLM docs", "url": "https://docs.vllm.ai", "content": "Tool calling " * 40},
        {"title": "Qwen", "url": "https://qwen.ai", "content": ""},
    ]
    text = format_results(results=results, count=5)
    assert text.startswith("1. vLLM docs\n   https://docs.vllm.ai") and "2. Qwen" in text
    assert "…" in text and len(text.splitlines()) == 5
    assert format_results(results=[], count=5) == "No results."

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
