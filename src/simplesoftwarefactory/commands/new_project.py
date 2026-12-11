# Documentation
"""
New Project Command

Sets up a project on the platform in one command, so starting one needs no hand work. The overseer runs it after
talking the project through with the owner; the owner can run it too.

1. **The repo:** the forge creates a private repo, or adopts an existing one with --repo, and makes sure the
   platform's account can write to it.
2. **The owner's checkout** of it at --folder (default ~/Code/<RepoName>), with the project's charter (from
   --charter-file, or a skeleton to fill in), a README and a .gitignore, pushed to the repo.
3. **What the platform relies on in the repo:** the forge adds its labels, settings and review automation.
4. **The platform:** adds the project to projects.toml, with its repo, and pushes that if the config folder is in
   git. Its channel appears within a minute, and its team on the board within a cycle.
5. **Other repos** (--other-repo, repeatable), for a project known from the start to deliver elsewhere: the
   platform's account gets write access to each where the forge allows it, and the result is printed. Nothing is
   stored: cards still name their repos.

Usage:
    python -m simplesoftwarefactory.commands.new_project --name "Garden Planner" --charter-file charter.md \\
        [--repo ada-lovelace/GardenPlanner] [--description "..."] [--folder ~/Code/GardenPlanner] \\
        [--manager-name Gardener] [--worker-name Sprout] [--worker-agent qwen_code] [--paused] \\
        [--other-repo ada-lovelace/ada-lovelace.github.io ...]
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

# Regular imports
import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path

# Local imports
from simplesoftwarefactory.forge.core import can_grant_write, create_repo, get_identity, get_permission, grant_write
from simplesoftwarefactory.forge.core import prepare_repo
from simplesoftwarefactory.config_sync import save_config
from simplesoftwarefactory.git_sync import clone_repo, commit_and_push, get_default_branch
from simplesoftwarefactory.posts import get_channel_name
from simplesoftwarefactory.projects import AGENTS, CHARTER_RELATIVE
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.repos import REPO_PATTERN
from simplesoftwarefactory.settings import PLATFORM_PATH, PROJECTS_PATH, get_git_login, load_settings


# ------------------------------------
# --- Constants
# ------------------------------------

# What a new repo starts with besides its charter
GITIGNORE = ".env\n.venv/\n.cache/\n__pycache__/\n"

# The branch an empty repo's first commit makes
BRANCH_FIRST = "main"

# How many runs a day a new project's workers may start
DAILY_CAP = 10

# The forge options that name the owner's account, in the order they are looked for
OWNER_OPTIONS = ("owner", "board_owner")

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
# --- Classes
# ------------------------------------

# The project to set up
@dataclass(frozen=True, kw_only=True)
class ProjectPlan:
    """
    What a new project is to be.

    --- Attributes ---
    name
        The project's name.
    repo
        Its repo, as "owner/name".
    folder_text
        The owner's checkout of it, as written in projects.toml (`~` allowed).
    description
        One line for the repo and its README.
    charter_text
        The project's charter, or None for the skeleton.
    manager_name
        Its manager's name, or None for the default.
    worker_name
        Its worker's name, or None for the default.
    worker_agent
        The tool its worker runs on.
    is_active
        False adds the project without starting work on it.
    other_repos
        Other repos its cards will change.
    """

    name         : str
    repo         : str
    folder_text  : str
    worker_agent : str
    description  : str = ""
    charter_text : str | None = None
    manager_name : str | None = None
    worker_name  : str | None = None
    is_active    : bool = True
    other_repos  : Tuple[str, ...] = ()


# ------------------------------------
# --- Functions
# ------------------------------------

# Turn a project name into a repo name
def get_repo_name(project_name: str) -> str:
    """Return the project name as a repo name: its words joined in CamelCase."""
    words = re.findall(r"[A-Za-z0-9]+", project_name)
    repo_name = "".join(word[:1].upper() + word[1:] for word in words)
    return repo_name


# Find whose account a new repo goes under
def get_repo_owner(forge: ForgeSource) -> str:
    """
    Return the account a project's repo is made under when none is named: the owner's, if the forge's options
    name it, else the platform's own.

    --- Arguments ---
    forge
        The forge.
    --- Returns ---
        The account's name.
    """

    # The owner named in the options wins
    named = [str(forge.options[option]) for option in OWNER_OPTIONS if forge.options.get(option)]
    owner = named[0] if len(named) > 0 else get_identity(forge).name

    # Return output
    return owner


# Write a project's entry for projects.toml
def build_entry(plan: ProjectPlan, *, default_agent: str) -> str:
    """
    Write the [[projects]] block for a new project, in projects.toml's format. The worker is written out only if
    it is not the default: one "Worker" on the default tool.

    --- Arguments ---
    plan
        The project.
    default_agent
        The tool a worker runs on when its entry names none.
    --- Returns ---
        The block, starting with an empty line.
    """

    # The project, then its team where it differs from the default
    lines = [
        "",
        "[[projects]]",
        f"name = {json.dumps(plan.name)}",
        f"folder = {json.dumps(plan.folder_text)}",
        f"repo = {json.dumps(plan.repo)}",
        f"active = {'true' if plan.is_active else 'false'}",
        f"daily_cap = {DAILY_CAP}",
    ]
    if plan.manager_name is not None:
        lines.append(f"manager = {{ name = {json.dumps(plan.manager_name)} }}")
    if plan.worker_name is not None or plan.worker_agent != default_agent:
        worker_name = json.dumps(plan.worker_name or "Worker")
        lines.append(f"workers = [{{ name = {worker_name}, agent = {json.dumps(plan.worker_agent)} }}]")
    entry = "\n".join(lines) + "\n"

    # Return output
    return entry


# Fill a new checkout with what every project starts with
def write_first_files(folder: Path, plan: ProjectPlan) -> List[str]:
    """
    Write the project's charter, README and .gitignore into its checkout, keeping any that are already there.

    --- Arguments ---
    folder
        The checkout.
    plan
        The project.
    --- Returns ---
        A line for the charter that was kept in place of the one given, if any.
    """

    # The charter: the one given, or the skeleton, unless the repo has one
    lines = []
    charter = folder / CHARTER_RELATIVE
    if not charter.exists():
        charter.parent.mkdir(parents=True, exist_ok=True)
        charter.write_text(plan.charter_text or CHARTER_SKELETON.format(name=plan.name))
    elif plan.charter_text is not None:
        lines.append(f"Kept the charter already in {plan.repo}; the one given was not used")

    # A README and a .gitignore
    if not (folder / "README.md").exists():
        (folder / "README.md").write_text(f"# {plan.name}\n\n{plan.description}\n")
    if not (folder / ".gitignore").exists():
        (folder / ".gitignore").write_text(GITIGNORE)

    # Return output
    return lines


# Set up a project
def set_up_project(
        plan: ProjectPlan,
        settings: Settings,
        registry: Registry,
        *,
        platform_path: Path = PLATFORM_PATH,
        projects_path: Path = PROJECTS_PATH,
        clone_url: str | None = None,
    ) -> List[str]:
    """
    Set up a project: its repo, the owner's checkout with its first files, what the platform relies on in the
    repo, its entry in projects.toml, and access to its other repos. Writes to the forge, the checkout and the
    config folder. A step that fails raises ValueError, or ToolError when the forge refuses.

    --- Arguments ---
    plan
        The project.
    settings
        Where the forge is.
    registry
        The platform, for the projects it has and its default worker tool.
    platform_path
        Where platform.toml is.
    projects_path
        Where projects.toml is.
    clone_url
        Where to clone the repo from. None builds the address from the forge's host.
    --- Returns ---
        One line per thing done.
    """

    # A project is added once
    if any(entry.project.name == plan.name for entry in registry.entries):
        raise ValueError(f"{plan.name!r} is already a project.")
    forge = settings.forge
    author = get_identity(forge)
    login = get_git_login(settings)
    folder = Path(plan.folder_text).expanduser()

    # 1. The repo
    lines = create_repo(forge, repo=plan.repo, description=plan.description)

    # 2. The owner's checkout, with the charter, README and .gitignore
    problem = clone_repo(repo=plan.repo, folder=folder, login=login, url=clone_url)
    if problem is not None:
        raise ValueError(problem)
    lines += write_first_files(folder, plan)
    branch = get_default_branch(folder=folder, login=login) or BRANCH_FIRST
    problem = commit_and_push(folder=folder, message=f"Set up {plan.name}", author=author, login=login, branch=branch)
    if problem is not None:
        raise ValueError(problem)
    lines.append(f"Checkout at {folder}, with {CHARTER_RELATIVE} on {branch}")

    # 3. What the platform relies on in the repo
    lines += prepare_repo(forge, repo=plan.repo)

    # 4. The project's entry in projects.toml, committed and pushed if the config folder is in git
    with open(projects_path, "a") as projects_file:
        projects_file.write(build_entry(plan, default_agent=registry.worker_agent))
    load_registry(platform_path=platform_path, projects_path=projects_path)
    problem = save_config(
        message=f"Add the {plan.name} project",
        author=author,
        login=login,
        config_dir=projects_path.parent,
    )
    if problem is not None:
        raise ValueError(f"Added to {projects_path} but could not push it: {problem}")
    channel = get_channel_name(project_name=plan.name)
    lines.append(f"Added {plan.name!r} to the platform; its channel #{channel} appears shortly")

    # 5. Other repos its cards will change: write access to each, where the platform can open it to itself
    for other in plan.other_repos:
        problem = grant_write(forge, repo=other) if can_grant_write(forge, repo=other) else None
        permission = get_permission(forge, repo=other)
        line = f"{author.name} has {permission} access to {other}"
        if problem is not None:
            line += f"; write access could not be granted: {problem}"
        lines.append(line)

    # Return output
    return lines


# ------------------------------------
# --- Main
# ------------------------------------

# Define argument parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for the new-project command."""

    # Create parser
    parser = argparse.ArgumentParser(prog="new_project", description="Set up a new project on the platform.")
    parser.add_argument("--name", required=True, help="The project's name.")
    parser.add_argument("--repo", help="owner/name; created private if it doesn't exist.")
    parser.add_argument("--description", default="", help="One line for the repo.")
    parser.add_argument("--charter-file", help="The project's charter (markdown).")
    parser.add_argument("--folder", help="Your checkout (default ~/Code/<RepoName>).")
    parser.add_argument("--manager-name", help='The manager\'s name (default "Manager").')
    parser.add_argument("--worker-name", help='The worker\'s name (default "Worker").')
    parser.add_argument("--worker-agent", choices=list(AGENTS), help="The worker's tool (default: the platform's).")
    parser.add_argument("--paused", action="store_true", help="Add it inactive.")
    parser.add_argument("--other-repo", action="append", default=[], help="Another repo its cards will change.")

    # Return output
    return parser


# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the new-project command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    arguments = build_parser().parse_args(arguments_line)
    for other in arguments.other_repo:
        if REPO_PATTERN.match(other) is None:
            raise SystemExit(f"--other-repo {other!r} is not owner/name.")
    settings = load_settings()
    registry = load_registry()

    # Fill in what was left out
    repo = arguments.repo or f"{get_repo_owner(settings.forge)}/{get_repo_name(arguments.name)}"
    plan = ProjectPlan(
        name=arguments.name,
        repo=repo,
        folder_text=arguments.folder or f"~/Code/{repo.split('/')[1]}",
        description=arguments.description,
        charter_text=Path(arguments.charter_file).read_text() if arguments.charter_file else None,
        manager_name=arguments.manager_name,
        worker_name=arguments.worker_name,
        worker_agent=arguments.worker_agent or registry.worker_agent,
        is_active=not arguments.paused,
        other_repos=tuple(arguments.other_repo),
    )

    # Set it up, printing what was done
    try:
        lines = set_up_project(plan, settings, registry)
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from error
    print("\n".join(lines))

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Sets up a project on a memory forge, a local git remote and a temporary config."""

    # Import test tools
    import os
    import tempfile
    import tomllib
    import pytest
    from simplesoftwarefactory.datatypes.cards import BoardSource
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource, Permission
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE, MemoryForge
    from simplesoftwarefactory.git_sync import IDENTITY_VARIABLES, _git
    from simplesoftwarefactory.settings import Settings

    # Repo names, and entries that parse
    assert get_repo_name("Garden planner 2") == "GardenPlanner2"
    plan = ProjectPlan(
        name="Garden Planner",
        repo="ada/GardenPlanner",
        folder_text="~/Code/GardenPlanner",
        worker_agent="qwen_code",
        manager_name="Gardener",
    )
    project = tomllib.loads(build_entry(plan, default_agent="qwen_code"))["projects"][0]
    assert project["manager"] == {"name": "Gardener"} and "workers" not in project
    assert (project["repo"], project["active"], project["daily_cap"]) == ("ada/GardenPlanner", True, 10)
    plan_other = ProjectPlan(
        name="X",
        repo="ada/X",
        folder_text="~/Code/X",
        worker_agent="claude_code",
        worker_name="Sprout",
        is_active=False,
    )
    project_other = tomllib.loads(build_entry(plan_other, default_agent="qwen_code"))["projects"][0]
    assert project_other["workers"] == [{"name": "Sprout", "agent": "claude_code"}] and not project_other["active"]

    # A new repo goes under the owner the forge names, else the platform's own account
    store = MemoryForge(owner="ada", permission_by_repo={"ada/site": Permission.READ, "grace/tools": Permission.NONE})
    forge = ForgeSource(engine="memory", options={OPTION_STORE: store})
    assert get_repo_owner(forge) == "bot"
    assert get_repo_owner(ForgeSource(engine="memory", options={OPTION_STORE: store, "board_owner": "ada"})) == "ada"

    # A whole setup, with a local bare repo standing in for the forge's git host
    platform_text = (
        'owner = "Ada"\n[github]\nboard_owner = "ada"\nboard = 7\n[dispatcher]\ntimezone = "UTC"\n'
        "start_hour = 7\nend_hour = 21\nrun_time_limit_minutes = 180\nstall_hours = 6\nmax_concurrent_runs = 1\n"
    )
    saved = {name: os.environ.pop(name) for name in IDENTITY_VARIABLES if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "main", "remote.git"])
            (root / "config").mkdir()
            platform_path = root / "config" / "platform.toml"
            projects_path = root / "config" / "projects.toml"
            platform_path.write_text(platform_text)
            settings = Settings(
                board=BoardSource(engine="memory"),
                forge=forge,
                chat=ChatSource(engine="memory"),
                checks="local",
            )
            plan_full = ProjectPlan(
                name="Garden Planner",
                repo="ada/GardenPlanner",
                folder_text=str(root / "checkout"),
                worker_agent="claude_code",
                description="Plan the beds.",
                charter_text="# Charter\n\nGrow things.\n",
                other_repos=("ada/site", "grace/tools"),
            )
            def set_up() -> List[str]:
                registry = load_registry(platform_path=platform_path, projects_path=projects_path)
                lines = set_up_project(
                    plan_full,
                    settings,
                    registry,
                    platform_path=platform_path,
                    projects_path=projects_path,
                    clone_url=str(root / "remote.git"),
                )
                return lines
            lines = set_up()
            assert lines == [
                "Created ada/GardenPlanner (private)",
                f"Checkout at {root / 'checkout'}, with {CHARTER_RELATIVE} on main",
                "ada/GardenPlanner: prepared",
                "Added 'Garden Planner' to the platform; its channel #garden-planner appears shortly",
                "bot has write access to ada/site",
                "bot has none access to grace/tools",
            ]

            # The charter, README and .gitignore are pushed as the platform's account
            shown = _git(folder=root / "remote.git", arguments=["show", f"main:{CHARTER_RELATIVE}"]).stdout
            assert shown == "# Charter\n\nGrow things.\n"
            files = _git(folder=root / "remote.git", arguments=["ls-tree", "--name-only", "main"]).stdout.split()
            assert "README.md" in files and ".gitignore" in files
            author = _git(folder=root / "remote.git", arguments=["log", "-1", "--format=%an", "main"]).stdout.strip()
            assert author == "bot"

            # The project is in the registry with its repo, and can't be set up twice
            registry_after = load_registry(platform_path=platform_path, projects_path=projects_path)
            project_after = registry_after.entries[0].project
            assert (project_after.name, project_after.repo) == ("Garden Planner", "ada/GardenPlanner")
            with pytest.raises(ValueError, match="already a project"):
                set_up()
    finally:
        os.environ.update(saved)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
