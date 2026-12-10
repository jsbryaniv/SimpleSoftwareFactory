# Documentation
"""
Install Review Labels

Installs the review-labels GitHub Action (internal/src/simplesoftwarefactory/repo_files/
review-labels.yml) into a project's repo, as the bot, on its default branch. GitHub then tags a
card's issue "approved" or "changes requested" within seconds of the owner reviewing its pull
request, and clears the tag when the worker pushes a revision. Run it once per new project, and
again after changing the workflow; it is safe to rerun.

Usage:
    python scripts/install_review_labels.py --project "Animal Facts"
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import argparse

# Local imports
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.git_sync import get_github_repo
from simplesoftwarefactory.dispatcher import fetch_commit_author
from simplesoftwarefactory.forge.engines.github.pulls import install_review_workflow
from simplesoftwarefactory.registry import find_entry, load_registry


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Find the project's repo
    parser = argparse.ArgumentParser(description="Install the review-labels Action in a repo.")
    parser.add_argument("--project", required=True, help="Project name from projects.toml.")
    arguments = parser.parse_args()
    settings = load_settings()
    entry = find_entry(registry=load_registry(), name=arguments.project)
    repo = get_github_repo(folder=entry.project.folder)
    if repo is None:
        raise SystemExit(f"{entry.project.name}'s folder has no GitHub repo.")

    # Install
    bot = fetch_commit_author(settings=settings)
    print(install_review_workflow(settings=settings, repo=repo, bot_login=bot.name))

    # Done
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
