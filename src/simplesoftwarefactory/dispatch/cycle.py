# Documentation
"""
Dispatch Cycle

One cycle of the dispatcher, run on a timer. It keeps the board ready for the teams, then for each project: wakes the
manager for waiting messages, runs the review pass, schedules repeating cards, and in working hours stores the
morning summary, reports stalled and due-soon cards, and starts the manager and the workers. Outside working hours
only waiting feedback starts a worker.

The cycle starts agents through the callables it is given, so it never runs one itself.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from pathlib import Path
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import ProjectEntry, Registry
    from simplesoftwarefactory.datatypes.cards import Board

# Local imports
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.board.core import load_board, prepare_board
from simplesoftwarefactory.forge.core import get_identity
from simplesoftwarefactory.state.holds import is_paused
from simplesoftwarefactory.state.messages import list_pending_messages
from simplesoftwarefactory.dispatch.decide import is_working_hours, select_manager_card
from simplesoftwarefactory.dispatch.notices import check_due_soon, check_stalls, post_morning_summary
from simplesoftwarefactory.dispatch.repeats import schedule_repeats
from simplesoftwarefactory.dispatch.review import ReviewPass, check_reviews
from simplesoftwarefactory.dispatch.slots import LOCK_DIR, try_lock_reviews
from simplesoftwarefactory.projects import ROLE_MANAGER, ROLE_WORKER, get_project_repo
from simplesoftwarefactory.posts import get_channel_name
from simplesoftwarefactory.settings import get_board_source, get_forge_host


# ------------------------------------
# --- The board
# ------------------------------------

# List every team member with its role
def get_team_roles(registry: Registry) -> Dict[str, str]:
    """Return each project team member's role by name: managers first, so a name that is both stays a manager."""
    roles: Dict[str, str] = {}
    for entry in registry.entries:
        roles.setdefault(entry.manager.name, ROLE_MANAGER)
        for member in [*entry.workers, *entry.shared]:
            roles.setdefault(member.name, ROLE_WORKER)
    return roles


# Write the board's README
def build_board_readme(registry: Registry, *, host: str) -> str:
    """
    Return the board's README: a table of every project with its status, team, charter, repo and channel, and how
    the board works.

    --- Arguments ---
    registry
        The projects and the top-level agents.
    host
        The forge's host, for links to each project's repo.
    --- Returns ---
        Markdown.
    """

    # One row per project
    lines = [
        "# Projects",
        "",
        "Every project the platform runs, on one board. Each card belongs to one project.",
        "",
        "| Project | Status | Team | Charter | Repo | Channel |",
        "|---|---|---|---|---|---|",
    ]
    for entry in registry.entries:
        members = [f"{member.name} ({member.get_runtime()})" for member in [*entry.workers, *entry.shared]]
        team = ", ".join([f"{entry.manager.name} (manager)", *members])
        repo = get_project_repo(entry.project)
        charter = f"[Charter](https://{host}/{repo}/blob/HEAD/project/charter.md)" if repo else "-"
        link = f"[repo](https://{host}/{repo})" if repo else "-"
        status = "active" if entry.active else "paused"
        channel = get_channel_name(project_name=entry.project.name)
        lines.append(f"| {entry.project.name} | {status} | {team} | {charter} | {link} | #{channel} |")

    # Who to talk to
    overseer, secretary = registry.overseer, registry.secretary
    lines += ["", "## How it works", ""]
    if overseer is not None:
        lines.append(
            f"- **{overseer.name}** (#{overseer.name.lower()}) keeps track of every project: ask how things are "
            f"going, or to pass something on to the managers.",
        )
    if secretary is not None:
        lines.append(
            f"- **{secretary.name}** (#{secretary.name.lower()}) handles day-to-day admin: it gets the daily update "
            f"and the platform's notices, and passes anything bigger on to "
            f"{overseer.name if overseer is not None else 'the overseer'}.",
        )
    if registry.advisor is not None:
        lines.append(
            f"- **{registry.advisor.name}** (#{registry.advisor.name.lower()}) is the overseer's copy on its most "
            f"capable model, for the hardest decisions: ask it for a recommendation, and it says what it would do.",
        )

    # How cards move
    lines += [
        "- **Each project's manager** is who you talk to in its channel: it plans, keeps the roadmap, runs the "
        "board, and gives each card to the right worker.",
        "- **Workers** take the top To Do card assigned to them (the **Worker** field; nobody means the project's "
        "first worker) whose blockers are closed, work it on its own branch, and open a pull request. Its manager "
        "merges it when it is clean and tested, unless the card is labeled `owner-review`, which waits in Review "
        "until you approve its pull request or move the card to Merge yourself.",
        "- **Columns:** Backlog (deferred; only you or a manager move cards out), To Do, In Progress, Review (your "
        "turn: an `owner-review` card, or a question), Merge (finished; the manager merges it), Blocked, Done.",
        "- **Schedules:** **Start** holds a card until a time (ISO 8601, such as `2026-12-01T07:00:00-07:00`); "
        "**Repeat** (`1h`, `1d`, `1w`) and **Repeat until** make it a series. Clear Repeat on the latest card to "
        "stop one.",
    ]
    readme = "\n".join(lines) + "\n"

    # Return output
    return readme


# Keep the board ready for the teams
def keep_board_ready(settings: Settings, registry: Registry) -> List[str]:
    """
    Give the shared board whatever the platform relies on: the teams' names to assign cards to, its columns and
    fields, and its README. Writes to the board.

    --- Arguments ---
    settings
        Where the board is.
    registry
        The projects and their teams.
    --- Returns ---
        One line per change made, or one line if the board could not be reached.
    """

    # A platform without projects has no board to keep
    lines: List[str] = []
    if len(registry.entries) == 0:
        return lines

    # Create only what is missing
    try:
        changes = prepare_board(
            get_board_source(settings, repo=None),
            workers=get_team_roles(registry),
            readme=build_board_readme(registry, host=get_forge_host(settings)),
        )
        lines += [f"board: {change}" for change in changes]
    except ToolError as error:
        lines.append(f"board: could not make the board ready: {error}")

    # Return output
    return lines


# ------------------------------------
# --- One project
# ------------------------------------

# Run the review pass and the repeats for one project
def keep_project_current(
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
        entry: ProjectEntry,
        board: Board,
        *,
        repo: str,
        author_ignored: str,
        now: datetime,
        start_manager: Callable[[str], None],
        lock_dir: Path,
    ) -> List[str]:
    """
    Do what a project needs at any hour: follow its pull requests, under the reviews lock a sync shares, and make
    the next copy of each repeating card that was picked up. Writes to the board, the forge and the state store.

    --- Arguments ---
    settings
        Where the forge is.
    connection
        Open state database.
    registry
        The dispatcher's settings.
    entry
        The project.
    board
        The project's board.
    repo
        The project's own repo, as "owner/name".
    author_ignored
        The account the platform acts as, whose own comments are not feedback.
    now
        The current time.
    start_manager
        Starts the manager of a project, by project name.
    lock_dir
        The folder the reviews lock is in.
    --- Returns ---
        One line per thing that happened.
    """

    # Pull requests: merges, closes and new feedback. A pass skipped while a sync runs is done by the sync
    name = entry.project.name
    lines = []
    lock_file = try_lock_reviews(lock_dir=lock_dir)
    if lock_file is None:
        lines.append(f"{name}: reviews skipped, a sync is running")
    else:
        try:
            review = ReviewPass(
                connection=connection,
                forge=settings.forge,
                entry=entry,
                board=board,
                repo=repo,
                author_ignored=author_ignored,
                start_manager=start_manager,
            )
            lines += check_reviews(review)
        finally:
            lock_file.close()

    # Repeating cards: the next copy of each one picked up
    try:
        lines += schedule_repeats(connection, name, board, now=now, timezone=registry.dispatcher.timezone)
    except (RuntimeError, ValueError) as error:
        lines.append(f"{name}: could not schedule a repeating card: {error}")

    # Return output
    return lines


# Do a project's working-hours checks and start its team
def start_project_work(
        connection: sqlite3.Connection,
        registry: Registry,
        entry: ProjectEntry,
        board: Board,
        *,
        now: datetime,
        start_worker: Callable[[str], Any],
        start_manager: Callable[[str], None],
    ) -> List[str]:
    """
    In working hours: store the morning summary in the day's first cycle, report stalled and due-soon cards, start
    the manager on a card of its own, and start the workers. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The dispatcher's settings.
    entry
        The project.
    board
        The project's board.
    now
        The current time.
    start_worker
        Starts the workers of a project, by project name.
    start_manager
        Starts the manager of a project, by project name.
    --- Returns ---
        One line per thing that happened.
    """

    # Morning summary, in the first cycle of the day
    name, dispatcher = entry.project.name, registry.dispatcher
    lines = []
    if post_morning_summary(connection, entry, board, dispatcher, now):
        lines.append(f"{name}: morning summary stored")

    # Cards that stalled, and cards due soon that nobody is working
    for title in check_stalls(connection, entry, board, dispatcher, now):
        lines.append(f"{name}: stalled card reported: {title!r}")
    for title in check_due_soon(connection, entry, board, dispatcher, now):
        lines.append(f"{name}: due-soon card reported: {title!r}")

    # Start the manager on its own card, if one is ready, and the workers
    if select_manager_card(board, entry, now=now, timezone=dispatcher.timezone) is not None:
        start_manager(name)
        lines.append(f"{name}: manager started for its card")
    start_worker(name)
    lines.append(f"{name}: workers started")

    # Return output
    return lines


# ------------------------------------
# --- The cycle
# ------------------------------------

# Run one cycle across all projects
def run_cycle(
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
        now: datetime,
        *,
        start_worker: Callable[[str], Any],
        start_manager: Callable[[str], None],
        is_any_time: bool = False,
        lock_dir: Path = LOCK_DIR,
    ) -> List[str]:
    """
    The timer's entry point. Wakes managers with messages waiting, for any project at any hour; follows active
    projects' pull requests; then, in working hours, stores morning summaries, reports stalls and starts each
    active project's team. Outside working hours only a project with feedback waiting gets its workers.

    --- Arguments ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    registry
        The projects and the dispatcher's settings.
    now
        The current time.
    start_worker
        Starts the workers of a project, by project name, normally as separate processes.
    start_manager
        Starts the manager of a project, by project name, normally as a separate process.
    is_any_time
        True to act as if inside working hours, for runs made by hand.
    lock_dir
        The folder the reviews lock is in.
    --- Returns ---
        One line per thing that happened.
    """

    # Keep the board ready for the teams
    is_working = is_any_time or is_working_hours(now=now, dispatcher=registry.dispatcher)
    author_ignored = get_identity(settings.forge).name
    lines = keep_board_ready(settings, registry)

    # Go through the projects
    for entry in registry.entries:
        name = entry.project.name

        # Messages waiting for the manager wake it, for any project
        messages = list_pending_messages(connection=connection, project=name)
        if any(message.card_item_id is None for message in messages):
            start_manager(name)
            lines.append(f"{name}: manager started for waiting messages")

        # Only an active project with a repo is worked. Its cards are read as its turn comes, not once for the
        # whole cycle: a cycle runs for minutes, and a sync may have moved cards since it began
        repo = get_project_repo(entry.project) if entry.active else None
        if repo is None:
            continue
        board = load_board(get_board_source(settings, repo=repo))
        lines += keep_project_current(
            settings,
            connection,
            registry,
            entry,
            board,
            repo=repo,
            author_ignored=author_ignored,
            now=now,
            start_manager=start_manager,
            lock_dir=lock_dir,
        )

        # Paused: no card work, and nothing reported as stalled for it
        if is_paused(connection=connection, project=name):
            lines.append(f"{name}: paused, no card work")
            continue

        # Outside working hours, only waiting feedback starts the workers
        if is_working:
            lines += start_project_work(
                connection,
                registry,
                entry,
                board,
                now=now,
                start_worker=start_worker,
                start_manager=start_manager,
            )
        elif any(message.card_item_id is not None for message in messages):
            start_worker(name)
            lines.append(f"{name}: workers started for waiting feedback")

    # Say so when a quiet hour had nothing to do
    if len(lines) == 0 and not is_working:
        lines.append("outside working hours, nothing to do")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs whole cycles on a memory board and forge; the agents are never started."""

    # Import test tools
    import tempfile
    from datetime import UTC, datetime
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.holds import set_pause
    from simplesoftwarefactory.state.messages import add_message
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card, Status
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

    # Build two active projects and one that is not, with an overseer
    def make_entry(name: str, repo: str, *, is_active: bool = True) -> ProjectEntry:
        entry = ProjectEntry(
            project=Project(name=name, folder=Path("/tmp") / name, board_number=1, owner="Ada", repo=repo),
            active=is_active,
            daily_cap=10,
            manager=Member(name="Zookeeper", agent=AGENT_CLAUDE_CODE),
            workers=[Member(name="CodeMonkey", agent=AGENT_QWEN_CODE)],
        )
        return entry
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    registry = Registry(
        dispatcher=dispatcher,
        entries=[
            make_entry("Animal Facts", "grace/facts"),
            make_entry("Chess", "grace/chess"),
            make_entry("Old Site", "grace/site", is_active=False),
        ],
        overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE),
    )

    # Team members are listed once, and the README names every project and nothing tool-specific
    assert get_team_roles(registry) == {"Zookeeper": ROLE_MANAGER, "CodeMonkey": ROLE_WORKER}
    readme = build_board_readme(registry, host="git.example.com")
    assert "| Animal Facts | active | Zookeeper (manager), CodeMonkey (qwen_code on " in readme
    assert "[repo](https://git.example.com/grace/facts)" in readme and "| Old Site | paused |" in readme
    assert "**Overseer** (#overseer)" in readme and "Discord" not in readme and "GitHub" not in readme

    # A board with a card to work, and a forge
    board_store = MemoryBoard(cards=[
        Card(card_id="c1", title="Otter fact", status=Status.TODO, number=1, url="https://b/1", done_when="x"),
    ])
    settings = Settings(
        board=BoardSource(engine="memory", options={OPTION_STORE: board_store}),
        forge=ForgeSource(engine="memory", options={OPTION_FORGE_STORE: MemoryForge()}),
        chat=ChatSource(engine="memory"),
        checks="local",
    )
    noon = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    night = datetime(2026, 3, 2, 23, 0, tzinfo=UTC)

    # Run cycles against a real state store, recording what would be started
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        connection = open_state(db_path=folder / "state.db")
        workers: List[str] = []
        managers: List[str] = []
        def cycle(now: datetime, *, is_any_time: bool = False) -> List[str]:
            workers.clear()
            managers.clear()
            lines = run_cycle(
                settings,
                connection,
                registry,
                now,
                start_worker=workers.append,
                start_manager=managers.append,
                is_any_time=is_any_time,
                lock_dir=folder / "locks",
            )
            return lines

        # In working hours each active project's workers start; the first cycle makes the board ready
        lines = cycle(noon)
        assert workers == ["Animal Facts", "Chess"] and managers == []
        assert any(line.startswith("board: ") for line in lines)
        assert "Animal Facts: morning summary stored" in lines and "Chess: workers started" in lines
        assert board_store.workers == {"Zookeeper": ROLE_MANAGER, "CodeMonkey": ROLE_WORKER}
        assert "Animal Facts" in board_store.readme

        # A second cycle changes nothing on the board and stores no second summary
        lines = cycle(noon)
        assert not any(line.startswith("board: ") or "morning summary" in line for line in lines)

        # Outside working hours nothing starts, unless run by hand
        assert cycle(night) == ["outside working hours, nothing to do"] and workers == []
        assert cycle(night, is_any_time=True)[-1] == "Chess: workers started"

        # A waiting message wakes the manager at any hour, even an inactive project's; feedback wakes the workers
        add_message(connection=connection, project="Old Site", text="Is this still running?")
        add_message(connection=connection, project="Chess", text="Rename it.", card_item_id="c9")
        lines = cycle(night)
        assert managers == ["Old Site"] and workers == ["Chess"]
        expected = ["Chess: workers started for waiting feedback", "Old Site: manager started for waiting messages"]
        assert lines == expected

        # While the reviews lock is held by a sync, the cycle leaves reviews to it
        lock_file = try_lock_reviews(lock_dir=folder / "locks")
        assert "Animal Facts: reviews skipped, a sync is running" in cycle(noon)
        assert lock_file is not None
        lock_file.close()

        # A paused project gets no card work
        set_pause(connection=connection, scope="Animal Facts")
        lines = cycle(noon)
        assert "Animal Facts: paused, no card work" in lines and workers == ["Chess"]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
