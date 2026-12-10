# Documentation
"""
New Project

Sets up a project on the platform in one command, so starting one needs no hand work. The
overseer runs it after talking the project through with the owner; the owner can run it too.

1. **The repo,** as its owner (your GitHub login on this machine, through `gh`): creates a
   private repo, or adopts an existing one with --repo; deletes merged branches automatically;
   invites the bot with Write access.
2. **As the bot:** accepts the invitation, adds the `auto-merge` and `review` labels, installs
   the review-labels workflow, and makes sure the repo has its charter (from --charter-file, or a
   skeleton to fill in), a README and a .gitignore.
3. **The owner's checkout** of it at --folder (default ~/Code/<RepoName>).
4. **The platform:** adds the project to projects.toml and pushes that. Its Discord channel
   appears within a minute, and its team on the board's Worker field and README within a cycle.
5. **Other repos** (--other-repo, repeatable), for a project known from the start to deliver
   elsewhere: the bot gets Write on each (repo_access.grant_bot_write, as the owner), and the result
   is printed. Nothing is stored: cards still name their repos (the Repos field).

Usage:
    python scripts/new_project.py --name "Garden Planner" --charter-file charter.md \
        [--repo ada-lovelace/GardenPlanner] [--description "..."] [--folder ~/Code/GardenPlanner] \
        [--manager-name Gardener] [--worker-name Sprout] [--worker-agent qwen_code] [--paused] \
        [--other-repo ada-lovelace/ada-lovelace.github.io ...]
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import re
import json
import argparse
from pathlib import Path

# Local imports
from simplesoftwarefactory.settings import PROJECTS_PATH, get_git_login, load_settings
from simplesoftwarefactory.utils.github_api import GitHubApiError, run_rest
from simplesoftwarefactory.git_sync import clone_repo, commit_and_push, get_default_branch
from simplesoftwarefactory.config_sync import save_config
from simplesoftwarefactory.projects import AGENTS, CHARTER_RELATIVE
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.dispatcher import fetch_commit_author
from simplesoftwarefactory.forge.engines.github.pulls import install_review_workflow
from simplesoftwarefactory.repo_access import REPO_PATTERN, accept_invitation, gh_owner
from simplesoftwarefactory.repo_access import grant_bot_write


# ------------------------------------
# --- Constants
# ------------------------------------

# Labels every project repo has: (name, color, description)
LABELS = [
    ("auto-merge", "0e8a16", "Merge the card's pull request without the owner's review"),
    ("review", "5319e7", "The owner reviews this card, even without a pull request"),
    ("owner-review", "d93f0b", "A major change: the owner reviews it before it merges"),
]

# What a new repo starts with besides its charter
GITIGNORE = ".env\n.venv/\n.cache/\n__pycache__/\n"

# The charter skeleton, when none is given
CHARTER_SKELETON = """\
# {name}: Charter

## Why

(What this project is for, and why it matters.)

## What success looks like

(How we'll know it's working.)

## What agents may and may not do

- Never spend money, publish or post anything, contact anyone, create accounts or accept terms.
- (Anything else specific to this project.)
"""


# ------------------------------------
# --- Helpers
# ------------------------------------

# Turn a project name into a repo name
def get_repo_name(project_name: str) -> str:
    """Return the project name as a repo name: its words joined in CamelCase."""
    words = re.findall(r"[A-Za-z0-9]+", project_name)
    return "".join(word[:1].upper() + word[1:] for word in words)


# Write a project's entry for projects.toml
def build_entry(name: str, folder: str, active: bool, manager_name: str | None,
                worker_name: str | None, worker_agent: str, default_agent: str) -> str:
    """Return the [[projects]] block for a new project, in projects.toml's format; the worker is
    written out only if it isn't the default ("Worker" on default_agent)."""
    lines = ["", "[[projects]]", f"name = {json.dumps(name)}", f"folder = {json.dumps(folder)}",
             f"active = {'true' if active else 'false'}", "daily_cap = 10"]
    if manager_name is not None:
        lines.append(f"manager = {{ name = {json.dumps(manager_name)} }}")
    if worker_name is not None or worker_agent != default_agent:
        worker = json.dumps(worker_name or "Worker")
        lines.append(f"workers = [{{ name = {worker}, agent = {json.dumps(worker_agent)} }}]")
    return "\n".join(lines) + "\n"


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Parse arguments
    parser = argparse.ArgumentParser(description="Set up a new project on the platform.")
    parser.add_argument("--name", required=True, help="The project's name.")
    parser.add_argument("--repo", help="owner/name; created private if it doesn't exist.")
    parser.add_argument("--description", default="", help="One line for the repo.")
    parser.add_argument("--charter-file", help="The project's charter (markdown).")
    parser.add_argument("--folder", help="Your checkout (default ~/Code/<RepoName>).")
    parser.add_argument("--manager-name", help='The manager\'s name (default "Manager").')
    parser.add_argument("--worker-name", help='The worker\'s name (default "Worker").')
    parser.add_argument("--worker-agent", choices=list(AGENTS),
                        help="The worker's tool (default: platform.toml's [defaults]).")
    parser.add_argument("--paused", action="store_true", help="Add it inactive.")
    parser.add_argument("--other-repo", action="append", default=[],
                        help="Another repo its cards will change (owner/name); repeatable.")
    arguments = parser.parse_args()
    for other in arguments.other_repo:
        if REPO_PATTERN.match(other) is None:
            raise SystemExit(f"--other-repo {other!r} is not owner/name.")
    registry = load_registry()
    worker_agent = arguments.worker_agent or registry.worker_agent
    if any(entry.project.name == arguments.name for entry in registry.entries):
        raise SystemExit(f"{arguments.name!r} is already a project.")
    settings = load_settings()
    bot = fetch_commit_author(settings=settings)
    owner = gh_owner(["api", "user", "--jq", ".login"]).stdout.strip()
    repo = arguments.repo or f"{owner}/{get_repo_name(project_name=arguments.name)}"
    folder_text = arguments.folder or f"~/Code/{repo.split('/')[1]}"
    folder = Path(folder_text).expanduser()

    # 1. The repo, as its owner
    if gh_owner(["repo", "view", repo, "--json", "name"], check=False).returncode == 0:
        print(f"Adopted {repo}")
    else:
        gh_owner(["repo", "create", repo, "--private", "--description", arguments.description])
        print(f"Created {repo} (private)")
    gh_owner(["api", "-X", "PATCH", f"repos/{repo}", "-F", "delete_branch_on_merge=true",
              "--silent"])
    gh_owner(["api", "-X", "PUT", f"repos/{repo}/collaborators/{bot.name}",
              "-f", "permission=push", "--silent"])

    # 2. As the bot: the invitation, labels, workflow
    if accept_invitation(settings=settings, repo=repo):
        print(f"{bot.name} joined {repo}")
    for label, color, description in LABELS:
        try:
            run_rest(method="POST", path=f"/repos/{repo}/labels", token=settings.github_token,
                     host=settings.github_host,
                     body={"name": label, "color": color, "description": description})
        except GitHubApiError:
            pass  # Already there

    # 3. The owner's checkout, with the charter, README and .gitignore
    problem = clone_repo(repo=repo, folder=folder, login=get_git_login(settings))
    if problem is not None:
        raise SystemExit(problem)
    charter = folder / CHARTER_RELATIVE
    if not charter.exists():
        charter.parent.mkdir(parents=True, exist_ok=True)
        text = (Path(arguments.charter_file).read_text() if arguments.charter_file
                else CHARTER_SKELETON.format(name=arguments.name))
        charter.write_text(text)
    elif arguments.charter_file:
        print(f"Kept the charter already in {repo}; --charter-file was not used")
    if not (folder / "README.md").exists():
        (folder / "README.md").write_text(f"# {arguments.name}\n\n{arguments.description}\n")
    if not (folder / ".gitignore").exists():
        (folder / ".gitignore").write_text(GITIGNORE)
    branch = get_default_branch(folder=folder, login=get_git_login(settings)) or "main"
    problem = commit_and_push(folder=folder, message=f"Set up {arguments.name}",
                              author=bot, login=get_git_login(settings), branch=branch)
    if problem is not None:
        raise SystemExit(problem)
    print(f"Checkout at {folder}, with {CHARTER_RELATIVE} on {branch}")
    print(install_review_workflow(settings=settings, repo=repo, bot_login=bot.name))

    # 4. The platform: the project's entry in projects.toml, committed and pushed if the config
    # folder is in git
    with open(PROJECTS_PATH, "a") as projects_file:
        projects_file.write(build_entry(
            name=arguments.name, folder=folder_text, active=not arguments.paused,
            manager_name=arguments.manager_name, worker_name=arguments.worker_name,
            worker_agent=worker_agent, default_agent=registry.worker_agent,
        ))
    load_registry()  # Fails loudly if the entry broke the file
    problem = save_config(message=f"Add the {arguments.name} project", author=bot,
                          login=get_git_login(settings))
    if problem is not None:
        raise SystemExit(f"Added to {PROJECTS_PATH} but could not push it: {problem}")
    channel = re.sub(r"[^a-z0-9]+", "-", arguments.name.lower()).strip("-")
    print(f"Added {arguments.name!r} to the platform; its channel #{channel} appears shortly")

    # 5. Other repos its cards will change: the bot gets Write on each, as the owner
    for other in arguments.other_repo:
        problem = grant_bot_write(settings=settings, repo=other, bot_login=bot.name)
        print(f"{bot.name} has Write on {other}" if problem is None
              else f"Could not give {bot.name} Write on {other}: {problem}")

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Covers the pure parts; the setup itself needs GitHub."""

    # Repo names, and registry entries that parse
    import tomllib
    assert get_repo_name(project_name="Garden planner 2") == "GardenPlanner2"
    entry = build_entry(name="Garden Planner", folder="~/Code/GardenPlanner", active=True,
                        manager_name="Gardener", worker_name=None, worker_agent="qwen_code",
                        default_agent="qwen_code")
    project = tomllib.loads(entry)["projects"][0]
    assert project["manager"] == {"name": "Gardener"} and "workers" not in project
    entry_claude = build_entry(name="X", folder="~/Code/X", active=False, manager_name=None,
                               worker_name="Sprout", worker_agent="claude_code",
                               default_agent="qwen_code")
    assert tomllib.loads(entry_claude)["projects"][0]["workers"] == [
        {"name": "Sprout", "agent": "claude_code"}]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
