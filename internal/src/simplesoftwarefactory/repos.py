# Documentation
"""
Repos

Repo names as the platform writes them: "owner/name". A card may name other repos it changes besides its
project's own; this module reads that list from text.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import re


# ------------------------------------
# --- Constants
# ------------------------------------

# A repo name: owner/name
REPO_PATTERN = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")

# What separates the entries of a list of repos
SEPARATOR_PATTERN = re.compile(r"[,\s]+")


# ------------------------------------
# --- Functions
# ------------------------------------

# Split a list of repos into its entries
def split_repos(text: str | None) -> List[str]:
    """
    Split a list of repos on commas and whitespace.

    --- Arguments ---
    text
        The list as written, or None for no list.
    --- Returns ---
        Its entries, whether or not each is a repo name.
    """

    # Split, dropping the empty pieces
    entries = [part for part in SEPARATOR_PATTERN.split(text or "") if part != ""]

    # Return output
    return entries


# Read the repos a card names
def parse_repos(text: str | None, *, own_repo: str | None = None) -> List[str]:
    """
    Read the other repos a card names, in order: without duplicates in any case, without the card's own repo, and
    without entries that are not owner/name (`find_bad_repos` lists those).

    --- Arguments ---
    text
        The list as written, such as "ada-lovelace/ada-lovelace.github.io, grace/site".
    own_repo
        The card's own repo, which needs no entry.
    --- Returns ---
        The other repos.
    """

    # Keep valid, new, other repos
    seen = {own_repo.lower()} if own_repo else set()
    repos = []
    for entry in split_repos(text):
        if REPO_PATTERN.match(entry) is None or entry.lower() in seen:
            continue
        seen.add(entry.lower())
        repos.append(entry)

    # Return output
    return repos


# List the entries that are not repo names
def find_bad_repos(text: str | None) -> List[str]:
    """
    List the entries of a list of repos that are not owner/name, so they can be reported.

    --- Arguments ---
    text
        The list as written.
    --- Returns ---
        The entries that are not repo names.
    """

    # Keep what does not look like a repo
    bad = [entry for entry in split_repos(text) if REPO_PATTERN.match(entry) is None]

    # Return output
    return bad


# Tell whose a repo is
def is_owned_by(repo: str, owner: str) -> bool:
    """Return True if the repo's owner is the given account, in any case."""
    return owner != "" and repo.split("/")[0].lower() == owner.lower()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Commas and spaces, duplicates, the own repo dropped, bad names skipped
    text = "ada-lovelace/site, grace/tools ada-lovelace/SITE,  Grace/Chess not-a-repo a/b/c"
    assert parse_repos(text, own_repo="grace/chess") == ["ada-lovelace/site", "grace/tools"]
    assert find_bad_repos(text) == ["not-a-repo", "a/b/c"]
    assert parse_repos(None) == [] and parse_repos("") == []

    # A repo is its owner's in any case, and nobody's when no owner is known
    assert is_owned_by("Ada-Lovelace/site", "ada-lovelace")
    assert not is_owned_by("grace/site", "ada-lovelace") and not is_owned_by("grace/site", "")

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
