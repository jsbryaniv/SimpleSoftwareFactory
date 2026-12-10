# Documentation
"""
Board Helper

The only code that reads or changes a project's GitHub Projects board.

All managed projects share one board (a GitHub Project v2), found by its number, with one
swimlane per project. A project's cards are the board's issues in its repo (filter_board). Each
card is a milestone and carries:
- Status:      Backlog, To Do, In Progress, Review, Merge, Blocked, or Done
- Done when:   a text field saying when the card is finished
- Base branch: an optional text field, for software projects: the branch the card's work
               starts from and merges into, instead of the repo's default branch

A finished card goes to Merge, where its manager merges it when it is clean and tested. Only a card
whose issue carries the label "owner-review" (a major change) waits in Review for the owner. A card
labeled "auto-merge" has its own pull request merged by the platform at once, without a manager step
(unless the agent asks for a review).

Cards are issues in the project's repo, so they can be linked ("blocked by") and closed by the
pull request that carries their work. A card is read with its issue's open blockers and its
linked pull requests. Draft cards are read too, but belong to no project, so they are never
worked: a card meant for a project is created as an issue in its repo.

Backlog holds deferred work. It is never picked: a card leaves Backlog only when the owner moves it.
Review means it is the owner's turn: a pull request to review or a question to answer. Merge is the
manager's queue: the owner approved the pull request, so it is merged when clean and its tests pass.

The module has three layers:
1. Data structures: Card, BoardSchema (the field and option IDs needed to move cards) and Board.
2. Pure functions that parse raw GraphQL pages into a Board and pick cards from it.
   These are what the test at the bottom exercises, offline.
3. Thin I/O wrappers that fetch a board from GitHub, move cards, and create issue cards.

Card order is the board's manual order: the order you drag cards into on a view with no sort.
The top To Do card whose blockers are all closed is the next one worked.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List, Tuple
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings

# Regular imports
import re
import time
from datetime import datetime
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.utils.github_api import run_graphql, run_rest
from simplesoftwarefactory.schedule import has_started
from simplesoftwarefactory.repo_access import parse_repos


# ------------------------------------
# --- Constants
# ------------------------------------

# Field names on a board
FIELD_STATUS      = "Status"
FIELD_DONE_WHEN   = "Done when"
FIELD_BASE_BRANCH = "Base branch"  # Optional: boards without it always use the default branch
FIELD_WORKER      = "Worker"       # Which team member works a card; created by sync_worker_options

# Schedule fields (text; see schedule.py), created by ensure_text_fields
FIELD_START        = "Start"
FIELD_REPEAT       = "Repeat"
FIELD_REPEAT_UNTIL = "Repeat until"
FIELD_DUE          = "Due"           # A deadline: due-soon cards go first for run slots
SCHEDULE_FIELDS    = (FIELD_START, FIELD_REPEAT, FIELD_REPEAT_UNTIL, FIELD_DUE)

# Optional text field: other repos a card changes (cross-repo work), such as
# "ada-lovelace/ada-lovelace.github.io". The platform clones them for the worker and opens their
# PRs.
FIELD_REPOS = "Repos"

# Issue label for cards merged without the owner's review
LABEL_AUTO_MERGE = "auto-merge"

# Issue label for a major change the owner reviews before it merges: the card goes to Review for
# the owner, not to Merge for its manager
LABEL_OWNER_REVIEW = "owner-review"

# Label asking for the owner's review of a card that has no pull request (a manager's card). It
# also means the owner reviews the card's pull request, as owner-review does; both are honored.
LABEL_REVIEW = "review"

# Worker field option colors: managers stand out from workers
COLOR_MANAGER = "PURPLE"
COLOR_WORKER  = "BLUE"
COLOR_MERGE   = "GREEN"
COLOR_STATUS_DEFAULT = "GRAY"

# Item type GitHub reports for a board item whose issue was deleted
ITEM_TYPE_DELETED = "REDACTED"

# Status names, in board order. Backlog is deferred work: only the owner moves cards out of it.
STATUS_BACKLOG     = "Backlog"
STATUS_TODO        = "To Do"
STATUS_IN_PROGRESS = "In Progress"
STATUS_REVIEW      = "Review"
STATUS_MERGE       = "Merge"    # Approved by the owner: the manager's queue; merged when clean
STATUS_BLOCKED     = "Blocked"
STATUS_DONE        = "Done"
STATUSES = (
    STATUS_BACKLOG,
    STATUS_TODO,
    STATUS_IN_PROGRESS,
    STATUS_REVIEW,
    STATUS_MERGE,
    STATUS_BLOCKED,
    STATUS_DONE,
)

# Statuses a board may lack until sync_status_options adds them (boards made before them)
OPTIONAL_STATUSES = (STATUS_MERGE,)

# What each status means, for the board's options (for statuses added after a board was made)
STATUS_DESCRIPTIONS = {
    STATUS_MERGE: ("Approved by the owner. The manager merges it when it is clean and its tests "
                   "pass."),
}

# Pull request states, as GitHub reports them
PULL_OPEN   = "OPEN"
PULL_MERGED = "MERGED"

# Whether a pull request merges cleanly into its base, as GitHub reports it. UNKNOWN means GitHub
# is still working it out (just after a push to either branch), so look again next cycle.
MERGEABLE_CLEAN       = "MERGEABLE"
MERGEABLE_CONFLICTING = "CONFLICTING"
MERGEABLE_UNKNOWN     = "UNKNOWN"

# Prefix of every card's branch, and the longest slug used in branch and file names
BRANCH_PREFIX = "card/"
SLUG_MAX_LENGTH = 40

# Items fetched per GraphQL page (GitHub's maximum is 100)
PAGE_SIZE = 100

# How often to re-read the board while GitHub catches up with a new card
READ_RETRIES       = 5
READ_RETRY_SECONDS = 2.0

# Read one page of a board: its fields, then its items in board order
QUERY_BOARD_PAGE = """
query ($owner: String!, $number: Int!, $pageSize: Int!, $cursor: String) {
  user(login: $owner) {
    projectV2(number: $number) {
      id
      title
      readme
      fields(first: 50) {
        nodes {
          ... on ProjectV2FieldCommon { id name }
          ... on ProjectV2SingleSelectField { options { id name color description } }
        }
      }
      items(first: $pageSize, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          type
          isArchived
          content {
            __typename
            ... on DraftIssue  { title body }
            ... on Issue {
              id number title body state
              repository { nameWithOwner }
              labels(first: 20) { nodes { name } }
              blockedBy(first: 20) { nodes { number state } }
              closedByPullRequestsReferences(first: 10, includeClosedPrs: true) {
                nodes { number state url mergeable headRefOid repository { nameWithOwner } }
              }
            }
            ... on PullRequest { title body }
          }
          fieldValues(first: 20) {
            nodes {
              __typename
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldTextValue {
                text
                field { ... on ProjectV2FieldCommon { name } }
              }
            }
          }
        }
      }
    }
  }
}
"""

# Set a card's Status
MUTATION_SET_STATUS = """
mutation ($projectId: ID!, $itemId: ID!, $fieldId: ID!, $optionId: String!) {
  updateProjectV2ItemFieldValue(input: {
    projectId: $projectId
    itemId: $itemId
    fieldId: $fieldId
    value: { singleSelectOptionId: $optionId }
  }) {
    projectV2Item { id }
  }
}
"""


# Set a text field on a card
MUTATION_SET_TEXT = """
mutation ($projectId: ID!, $itemId: ID!, $fieldId: ID!, $text: String!) {
  updateProjectV2ItemFieldValue(input: {
    projectId: $projectId, itemId: $itemId, fieldId: $fieldId, value: { text: $text }
  }) { projectV2Item { id } }
}
"""

# Add a single-select field to a board
MUTATION_CREATE_SELECT_FIELD = """
mutation ($projectId: ID!, $name: String!, $options: [ProjectV2SingleSelectFieldOptionInput!]) {
  createProjectV2Field(input: {
    projectId: $projectId, dataType: SINGLE_SELECT, name: $name, singleSelectOptions: $options
  }) { projectV2Field { ... on ProjectV2FieldCommon { id } } }
}
"""

# Replace a board's README
MUTATION_SET_README = """
mutation ($projectId: ID!, $readme: String!) {
  updateProjectV2(input: { projectId: $projectId, readme: $readme }) { projectV2 { id } }
}
"""

# Add a text field to a board
MUTATION_CREATE_TEXT_FIELD = """
mutation ($projectId: ID!, $name: String!) {
  createProjectV2Field(input: { projectId: $projectId, dataType: TEXT, name: $name }) {
    projectV2Field { ... on ProjectV2FieldCommon { id } }
  }
}
"""

# Clear a field on a card
MUTATION_CLEAR_FIELD = """
mutation ($projectId: ID!, $itemId: ID!, $fieldId: ID!) {
  clearProjectV2ItemFieldValue(input: { projectId: $projectId, itemId: $itemId, fieldId: $fieldId })
  { projectV2Item { id } }
}
"""

# Replace a single-select field's options (options passed with their IDs keep them, and the
# cards set to them)
MUTATION_SET_OPTIONS = """
mutation ($fieldId: ID!, $options: [ProjectV2SingleSelectFieldOptionInput!]) {
  updateProjectV2Field(input: { fieldId: $fieldId, singleSelectOptions: $options }) {
    projectV2Field { ... on ProjectV2FieldCommon { id } }
  }
}
"""

# Move a card in the board's order (no afterId puts it at the top)
MUTATION_SET_POSITION = """
mutation ($projectId: ID!, $itemId: ID!, $afterId: ID) {
  updateProjectV2ItemPosition(input: {
    projectId: $projectId, itemId: $itemId, afterId: $afterId
  }) { clientMutationId }
}
"""

# Archive a card on the board
MUTATION_ARCHIVE_ITEM = """
mutation ($projectId: ID!, $itemId: ID!) {
  archiveProjectV2Item(input: { projectId: $projectId, itemId: $itemId }) { item { id } }
}
"""

# Link and unlink "blocked by"
MUTATION_ADD_BLOCKED_BY = """
mutation ($issueId: ID!, $blockingIssueId: ID!) {
  addBlockedBy(input: { issueId: $issueId, blockingIssueId: $blockingIssueId }) { issue { id } }
}
"""
MUTATION_REMOVE_BLOCKED_BY = """
mutation ($issueId: ID!, $blockingIssueId: ID!) {
  removeBlockedBy(input: { issueId: $issueId, blockingIssueId: $blockingIssueId }) { issue { id } }
}
"""

# Find a repository's ID
QUERY_REPOSITORY_ID = """
query ($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { id }
}
"""

# Create an issue
MUTATION_CREATE_ISSUE = """
mutation ($repositoryId: ID!, $title: String!, $body: String!) {
  createIssue(input: { repositoryId: $repositoryId, title: $title, body: $body }) {
    issue { id }
  }
}
"""

# Add an existing issue to a board
MUTATION_ADD_ITEM = """
mutation ($projectId: ID!, $contentId: ID!) {
  addProjectV2ItemById(input: { projectId: $projectId, contentId: $contentId }) {
    item { id }
  }
}
"""

# Turn a draft card into an issue in a repository, keeping its place and fields
MUTATION_CONVERT_DRAFT = """
mutation ($itemId: ID!, $repositoryId: ID!) {
  convertProjectV2DraftIssueItemToIssue(input: { itemId: $itemId, repositoryId: $repositoryId }) {
    item { id }
  }
}
"""


# ------------------------------------
# --- Data structures
# ------------------------------------

# A pull request linked to a card's issue
@dataclass(frozen=True)
class PullRef:
    """
    A pull request that closes a card's issue when merged.

    Attributes
    ----------
    number : int
        Pull request number.
    state : str
        OPEN, CLOSED or MERGED.
    url : str
        Web address of the pull request.
    repo : str
        The repo it is in (owner/name). Empty if unknown (then the card's own).
    mergeable : str
        MERGEABLE, CONFLICTING or UNKNOWN (still being worked out by GitHub).
    head_oid : str
        The commit at the tip of the pull request's branch. Empty if unknown.
    """

    number    : int
    state     : str
    url       : str
    mergeable : str = MERGEABLE_UNKNOWN
    head_oid  : str = ""
    repo      : str = ""


# The issue behind a card
@dataclass(frozen=True)
class IssueRef:
    """
    The GitHub issue a card is, with what the dispatcher needs to know about it.

    Attributes
    ----------
    node_id : str
        GitHub's ID for the issue.
    number : int
        Issue number in its repo.
    repo : str
        The repo, as "owner/name".
    state : str
        OPEN or CLOSED.
    open_blockers : List[int]
        Numbers of issues blocking this one that are still open.
    pulls : List[PullRef]
        Pull requests that close this issue when merged, including closed and merged ones.
    labels : List[str]
        The issue's label names.
    """

    node_id       : str
    number        : int
    repo          : str
    state         : str
    open_blockers : List[int] = field(default_factory=list)
    pulls         : List[PullRef] = field(default_factory=list)
    labels        : List[str] = field(default_factory=list)


# One card on a board
@dataclass(frozen=True)
class Card:
    """
    One card (project item) on a board.

    Attributes
    ----------
    item_id : str
        GitHub's ID for the card on its board, used to move it.
    title : str
        Card title.
    body : str
        Card description. Empty if none.
    status : str | None
        Value of the Status field, or None if unset.
    done_when : str | None
        Value of the Done when field, or None if unset.
    issue : IssueRef | None
        The card's issue, or None for a draft card.
    base_branch : str | None
        Value of the optional Base branch field, or None to use the repo's default branch.
    worker : str | None
        Value of the Worker field: the team member assigned to the card, or None if nobody.
    start : str | None
        Value of the Start field: when it may be worked (see schedule.py), or None for now.
    repeat : str | None
        Value of the Repeat field, such as "1d", or None if it doesn't repeat.
    repeat_until : str | None
        Value of the Repeat until field, or None.
    repos : Tuple[str, ...]
        Other repos the card changes (owner/name), from the Repos field; empty if none.
    due : str | None
        Value of the Due field: the card's deadline (ISO 8601), or None.
    """

    item_id   : str
    title     : str
    body      : str
    status    : str | None
    done_when : str | None
    issue       : IssueRef | None = None
    base_branch : str | None = None
    worker      : str | None = None
    start        : str | None = None
    repeat       : str | None = None
    repeat_until : str | None = None
    repos        : Tuple[str, ...] = ()
    due          : str | None = None


# IDs needed to read and change a board's fields
@dataclass(frozen=True)
class BoardSchema:
    """
    A board's identity and the IDs of the fields this module uses.

    Attributes
    ----------
    project_id : str
        GitHub's ID for the board itself.
    title : str
        Board title.
    status_field_id : str
        ID of the Status field.
    status_option_ids : Dict[str, str]
        Status name to option ID, for every name in STATUSES.
    done_when_field_id : str
        ID of the Done when field.
    worker_field_id : str
        ID of the Worker field, or "" if the board has none yet.
    worker_options : List[Dict[str, str]]
        The Worker field's options as GitHub has them (id, name, color, description).
    text_field_ids : Dict[str, str]
        Every field without options (text fields such as Start), by name.
    readme : str
        The board's README.
    """

    project_id         : str
    title              : str
    status_field_id    : str
    status_option_ids  : Dict[str, str]
    done_when_field_id : str = ""
    status_options     : List[Dict[str, str]] = field(default_factory=list)
    worker_field_id    : str = ""
    worker_options     : List[Dict[str, str]] = field(default_factory=list)
    text_field_ids     : Dict[str, str] = field(default_factory=dict)
    readme             : str = ""


# A whole board: its schema and every non-archived card in board order
@dataclass(frozen=True)
class Board:
    """
    Snapshot of one board.

    Attributes
    ----------
    schema : BoardSchema
        Field and option IDs.
    cards : List[Card]
        Every non-archived card, in the board's manual order.
    """

    schema : BoardSchema
    cards  : List[Card]


# ------------------------------------
# --- Parsing (pure)
# ------------------------------------

# Find a field by name among a board's raw field nodes
def _find_field(field_nodes: List[Dict[str, Any]], name: str) -> Dict[str, Any]:
    """Return the raw field node with this name, or raise naming the missing field."""

    # Search fields
    for field_node in field_nodes:
        if "name" in field_node and field_node["name"] == name:
            return field_node

    # Fail loudly
    raise ValueError(f"Board has no field named {name!r}. Add it to the board.")


# Build the board schema from the raw project node
def parse_board_schema(project_node: Dict[str, Any]) -> BoardSchema:
    """
    Read the board's ID and the field IDs this module needs.

    Parameters
    ----------
    project_node : Dict[str, Any]
        The raw "projectV2" object from QUERY_BOARD_PAGE. Untyped because it is raw API output.

    Returns
    -------
    BoardSchema
        The board's identity and field IDs.

    Raises
    ------
    ValueError
        If a required field or Status option is missing from the board.
    """

    # Find required fields
    field_nodes       = project_node["fields"]["nodes"]
    status_field_node = _find_field(field_nodes=field_nodes, name=FIELD_STATUS)
    done_when_node    = _find_field(field_nodes=field_nodes, name=FIELD_DONE_WHEN)

    # Map status names to option IDs
    status_option_ids = {option["name"]: option["id"] for option in status_field_node["options"]}

    # Check every status exists (an optional one may be missing until sync_status_options adds it)
    statuses_missing = [status for status in STATUSES
                        if status not in status_option_ids and status not in OPTIONAL_STATUSES]
    if len(statuses_missing) > 0:
        raise ValueError(
            f"Board's {FIELD_STATUS} field is missing options {statuses_missing}. "
            f"It has {list(status_option_ids)}."
        )

    # The Worker field is optional until sync_worker_options creates it
    worker_nodes = [node for node in field_nodes if node.get("name") == FIELD_WORKER]
    worker_node = worker_nodes[0] if len(worker_nodes) > 0 else {"id": "", "options": []}

    # Assemble schema
    schema = BoardSchema(
        project_id=project_node["id"],
        title=project_node["title"],
        status_field_id=status_field_node["id"],
        status_option_ids=status_option_ids,
        done_when_field_id=done_when_node["id"],
        status_options=[dict(option) for option in status_field_node["options"]],
        worker_field_id=worker_node["id"],
        worker_options=[dict(option) for option in worker_node.get("options", [])],
        text_field_ids={node["name"]: node["id"] for node in field_nodes
                        if "name" in node and "options" not in node},
        readme=project_node.get("readme") or "",
    )

    # Return output
    return schema


# Build one card from a raw item node
def parse_card(item_node: Dict[str, Any]) -> Card:
    """
    Read one card's title, description and field values.

    Parameters
    ----------
    item_node : Dict[str, Any]
        One raw item from QUERY_BOARD_PAGE. Untyped because it is raw API output.

    Returns
    -------
    Card
        The parsed card.

    Raises
    ------
    ValueError
        If the card's content cannot be read (for example an issue in a repo the token can't see).
    """

    # Read content
    content = item_node["content"]
    if content is None or "title" not in content:
        raise ValueError(
            f"Cannot read card {item_node['id']}: its content is hidden from this token "
            "or is an unsupported type."
        )
    body = content["body"] if content["body"] is not None else ""

    # Collect field values by field name
    values_by_field: Dict[str, str] = {}
    for value_node in item_node["fieldValues"]["nodes"]:
        if "field" not in value_node:
            continue  # A value type this module doesn't use (date, number, ...)
        field_name = value_node["field"]["name"]
        if value_node["__typename"] == "ProjectV2ItemFieldSingleSelectValue":
            values_by_field[field_name] = value_node["name"]
        if value_node["__typename"] == "ProjectV2ItemFieldTextValue":
            values_by_field[field_name] = value_node["text"]

    # Read the issue behind the card, if it is one
    issue = None
    if content["__typename"] == "Issue":
        issue = IssueRef(
            node_id=content["id"],
            number=content["number"],
            repo=content["repository"]["nameWithOwner"],
            state=content["state"],
            open_blockers=[
                blocker["number"]
                for blocker in content["blockedBy"]["nodes"]
                if blocker["state"] == "OPEN"
            ],
            pulls=[
                PullRef(number=pull["number"], state=pull["state"], url=pull["url"],
                        repo=(pull.get("repository") or {}).get("nameWithOwner") or "",
                        mergeable=pull.get("mergeable") or MERGEABLE_UNKNOWN,
                        head_oid=pull.get("headRefOid") or "")
                for pull in content["closedByPullRequestsReferences"]["nodes"]
            ],
            labels=[label["name"] for label in content["labels"]["nodes"]],
        )

    # Assemble card (missing fields are intentionally None: the card simply has no value yet)
    card = Card(
        item_id=item_node["id"],
        title=content["title"],
        body=body,
        status=values_by_field.get(FIELD_STATUS),
        done_when=values_by_field.get(FIELD_DONE_WHEN),
        issue=issue,
        base_branch=(values_by_field.get(FIELD_BASE_BRANCH) or "").strip() or None,
        worker=values_by_field.get(FIELD_WORKER),
        start=(values_by_field.get(FIELD_START) or "").strip() or None,
        repeat=(values_by_field.get(FIELD_REPEAT) or "").strip() or None,
        repeat_until=(values_by_field.get(FIELD_REPEAT_UNTIL) or "").strip() or None,
        repos=tuple(parse_repos(text=values_by_field.get(FIELD_REPOS),
                                own_repo=issue.repo if issue is not None else None)),
        due=(values_by_field.get(FIELD_DUE) or "").strip() or None,
    )

    # Return output
    return card


# Build a board from its raw pages
def parse_board(project_pages: List[Dict[str, Any]]) -> Board:
    """
    Combine raw board pages into one Board snapshot.

    Parameters
    ----------
    project_pages : List[Dict[str, Any]]
        Raw "projectV2" objects, one per page, in page order.
        Untyped because they are raw API output.

    Returns
    -------
    Board
        The schema plus every non-archived card in board order.
    """

    # Read schema from the first page
    schema = parse_board_schema(project_node=project_pages[0])

    # Read cards from every page, skipping archived ones and leftovers of deleted issues
    cards: List[Card] = []
    for project_node in project_pages:
        for item_node in project_node["items"]["nodes"]:
            if item_node["isArchived"] or item_node.get("type") == ITEM_TYPE_DELETED:
                continue
            cards.append(parse_card(item_node=item_node))

    # Assemble board
    board = Board(schema=schema, cards=cards)

    # Return output
    return board


# ------------------------------------
# --- Selection (pure)
# ------------------------------------

# Check whether a card's blockers are all closed
def is_unblocked(card: Card) -> bool:
    """Return True if no open issue blocks this card (drafts have no blockers)."""
    return card.issue is None or len(card.issue.open_blockers) == 0


# Check whether a card is merged without the owner's review
def is_auto_merge(card: Card) -> bool:
    """Return True if the card's issue has the auto-merge label."""
    return card.issue is not None and LABEL_AUTO_MERGE in card.issue.labels


# Check whether the owner reviews a card before it merges (owner-review, or the older review label)
def is_owner_review(card: Card) -> bool:
    """Return True if the card's issue has the owner-review label (or the review label)."""
    return card.issue is not None and (LABEL_OWNER_REVIEW in card.issue.labels
                                       or LABEL_REVIEW in card.issue.labels)


# Find a card's open pull request
def get_open_pull(card: Card) -> PullRef | None:
    """Return the card's open pull request, or None."""
    if card.issue is None:
        return None
    for pull in card.issue.pulls:
        if pull.state == PULL_OPEN:
            return pull
    return None


# Find a card's merged pull request
def get_merged_pull(card: Card) -> PullRef | None:
    """Return a merged pull request that closed the card, or None."""
    if card.issue is None:
        return None
    for pull in card.issue.pulls:
        if pull.state == PULL_MERGED:
            return pull
    return None


# Build a short name for a card, used in its branch and progress note
def get_card_slug(card: Card) -> str:
    """Return the issue number and title as lowercase words joined by dashes."""
    words = "-".join(re.findall(r"[a-z0-9]+", card.title.lower()))[:SLUG_MAX_LENGTH].strip("-")
    if card.issue is not None:
        return f"{card.issue.number}-{words}"
    return words


# Name the branch a card's work goes on
def get_card_branch(card: Card) -> str:
    """Return the card's branch name, such as card/12-december-6-2026."""
    return BRANCH_PREFIX + get_card_slug(card=card)


# Name the branch a card's work goes on in another repo
def get_cross_branch(card: Card, project_repo: str) -> str:
    """Return the card's branch in another repo, prefixed by its own repo's name so two
    projects' cards never collide in a shared repo, such as chessclub/card/16-site-pr."""
    return f"{project_repo.split('/')[-1].lower()}/{get_card_branch(card=card)}"


# Pick the top To Do card whose blockers are closed and whose start has come
def select_next_card(
    board: Board,
    now: datetime | None = None,
    timezone: str = "UTC",
) -> Card | None:
    """
    Return the top To Do card whose blockers are all closed and whose Start has come, in board
    order.

    Parameters
    ----------
    board : Board
        Board snapshot.
    now : datetime | None
        Time zone aware current time; None ignores start times.
    timezone : str
        The time zone a start without an offset is read in.

    Returns
    -------
    Card | None
        The next card to work, or None if no To Do card is free to start.
    """

    # Find first unblocked, started To Do card
    card_next = None
    for card in board.cards:
        started = now is None or has_started(start_text=card.start, now=now, timezone=timezone)
        if card.status == STATUS_TODO and is_unblocked(card=card) and started:
            card_next = card
            break

    # Return output
    return card_next


# Find a card by its issue number
def find_card_by_number(board: Board, number: int) -> Card:
    """Return the card whose issue has this number, or raise naming it."""
    for card in board.cards:
        if card.issue is not None and card.issue.number == number:
            return card
    raise ValueError(f"No card #{number} on board {board.schema.title!r}.")


# Find a card by its item ID
def find_card(board: Board, item_id: str) -> Card:
    """
    Return the card with this item ID.

    Parameters
    ----------
    board : Board
        Board snapshot.
    item_id : str
        GitHub's ID for the card.

    Returns
    -------
    Card
        The matching card.

    Raises
    ------
    ValueError
        If no non-archived card has this ID.
    """

    # Search cards
    for card in board.cards:
        if card.item_id == item_id:
            return card

    # Fail loudly
    raise ValueError(f"No card with item ID {item_id!r} on board {board.schema.title!r}.")


# Format a card for printing
def format_card(card: Card) -> str:
    """
    Render a card as a few readable lines.

    Parameters
    ----------
    card : Card
        Card to render.

    Returns
    -------
    str
        Text with title, ID and fields. The body is left out because cards have long bodies.
    """

    # Build lines
    lines = [
        f"{card.title}",
        f"  id:        {card.item_id}",
        f"  status:    {card.status}",
        f"  done when: {card.done_when}",
    ]
    if card.base_branch is not None:
        lines.append(f"  base:      {card.base_branch}")
    if card.due is not None:
        lines.append(f"  due:       {card.due}")
    if card.issue is not None:
        lines.append(f"  issue:     {card.issue.repo}#{card.issue.number} ({card.issue.state})")
        if len(card.issue.labels) > 0:
            lines.append(f"  labels:    {', '.join(card.issue.labels)}")
        if len(card.issue.open_blockers) > 0:
            blockers = ", ".join(f"#{number}" for number in card.issue.open_blockers)
            lines.append(f"  blocked by: {blockers}")
        for pull in card.issue.pulls:
            lines.append(f"  pull:      #{pull.number} {pull.state} {pull.url}")

    # Join lines
    text = "\n".join(lines)

    # Return output
    return text


# ------------------------------------
# --- GitHub I/O
# ------------------------------------

# Fetch every raw page of a board from GitHub
def fetch_board_pages(settings: Settings, board_number: int) -> List[Dict[str, Any]]:
    """
    Download a board, following pagination until every item is read.

    Parameters
    ----------
    settings : Settings
        Token and board owner.
    board_number : int
        Board number, as shown in the board URL.

    Returns
    -------
    List[Dict[str, Any]]
        Raw "projectV2" objects, one per page. Untyped because they are raw API output.

    Raises
    ------
    ValueError
        If the owner has no board with this number.
    GitHubApiError
        If GitHub rejects the request.
    """

    # Page through items
    project_pages: List[Dict[str, Any]] = []
    cursor = None
    while True:

        # Request one page
        data = run_graphql(
            query=QUERY_BOARD_PAGE,
            variables={
                "owner": settings.board_owner,
                "number": board_number,
                "pageSize": PAGE_SIZE,
                "cursor": cursor,
            },
            token=settings.github_token, host=settings.github_host,
        )

        # Check the board exists
        project_node = data["user"]["projectV2"]
        if project_node is None:
            raise ValueError(
                f"No board number {board_number} owned by {settings.board_owner!r}, "
                "or the token cannot see it."
            )
        project_pages.append(project_node)

        # Stop on last page
        page_info = project_node["items"]["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        cursor = page_info["endCursor"]

    # Return output
    return project_pages


# Keep only one repo's cards
def filter_board(board: Board, repo: str) -> Board:
    """Return the board with only the issue cards from this repo ("owner/name", any case)."""
    cards = [
        card for card in board.cards
        if card.issue is not None and card.issue.repo.lower() == repo.lower()
    ]
    return Board(schema=board.schema, cards=cards)


# Fetch and parse a board
def load_board(settings: Settings, board_number: int, repo: str | None = None) -> Board:
    """
    Download a board from GitHub and parse it.

    Parameters
    ----------
    settings : Settings
        Token and board owner.
    board_number : int
        Board number, as shown in the board URL.
    repo : str | None
        A project's repo, as "owner/name", to keep only that project's cards. Every project
        shares one board, so the dispatcher and managers always pass it.

    Returns
    -------
    Board
        Board snapshot.
    """

    # Fetch pages
    project_pages = fetch_board_pages(settings=settings, board_number=board_number)

    # Parse board, keeping one project's cards if asked
    board = parse_board(project_pages=project_pages)
    if repo is not None:
        board = filter_board(board=board, repo=repo)

    # Return output
    return board


# Move a card to a new status on GitHub
def move_card(settings: Settings, board: Board, card: Card, status: str) -> None:
    """
    Set a card's Status on its board. This writes to GitHub.

    Parameters
    ----------
    settings : Settings
        Token used to authenticate.
    board : Board
        Board snapshot holding the field and option IDs.
    card : Card
        Card to move.
    status : str
        One of STATUSES.

    Raises
    ------
    ValueError
        If status is not one of STATUSES.
    GitHubApiError
        If GitHub rejects the change.
    """

    # Validate status
    if status not in STATUSES:
        raise ValueError(f"Unknown status {status!r}. Valid statuses are {list(STATUSES)}.")

    # Send change
    run_graphql(
        query=MUTATION_SET_STATUS,
        variables={
            "projectId": board.schema.project_id,
            "itemId": card.item_id,
            "fieldId": board.schema.status_field_id,
            "optionId": board.schema.status_option_ids[status],
        },
        token=settings.github_token, host=settings.github_host,
    )

    # Done
    return


# Find a repository's GitHub ID
def get_repository_id(settings: Settings, repo: str) -> str:
    """
    Return GitHub's ID for a repository.

    Parameters
    ----------
    settings : Settings
        Token used to authenticate.
    repo : str
        The repo, as "owner/name".

    Returns
    -------
    str
        The repository's node ID.
    """

    # Query repository
    owner, name = repo.split("/", 1)
    data = run_graphql(
        query=QUERY_REPOSITORY_ID,
        variables={"owner": owner, "name": name},
        token=settings.github_token, host=settings.github_host,
    )
    if data["repository"] is None:
        raise ValueError(f"No repository {repo!r}, or the token cannot see it.")

    # Return output
    repository_id = data["repository"]["id"]
    return repository_id


# Create an issue card on a board
def add_issue_card(
    settings: Settings,
    board: Board,
    repo: str,
    title: str,
    body: str,
    status: str,
) -> str:
    """
    Create an issue in the project's repo, add it to the board, and set its status.
    This writes to GitHub.

    Parameters
    ----------
    settings : Settings
        Token used to authenticate.
    board : Board
        Board snapshot holding the field and option IDs.
    repo : str
        The project's repo, as "owner/name".
    title : str
        Card title.
    body : str
        Card description (markdown).
    status : str
        One of STATUSES.

    Returns
    -------
    str
        The new card's item ID.
    """

    # Create the issue
    data_issue = run_graphql(
        query=MUTATION_CREATE_ISSUE,
        variables={
            "repositoryId": get_repository_id(settings=settings, repo=repo),
            "title": title,
            "body": body,
        },
        token=settings.github_token, host=settings.github_host,
    )
    issue_id = data_issue["createIssue"]["issue"]["id"]

    # Add it to the board
    data_item = run_graphql(
        query=MUTATION_ADD_ITEM,
        variables={"projectId": board.schema.project_id, "contentId": issue_id},
        token=settings.github_token, host=settings.github_host,
    )
    item_id = data_item["addProjectV2ItemById"]["item"]["id"]

    # Set its status
    card = Card(item_id=item_id, title=title, body=body, status=None, done_when=None)
    move_card(settings=settings, board=board, card=card, status=status)

    # Return output
    return item_id


# Turn a draft card into an issue
def convert_draft_to_issue(settings: Settings, card: Card, repo: str) -> None:
    """
    Make a draft card an issue in the project's repo. The card keeps its place, status and
    fields. This writes to GitHub.

    Parameters
    ----------
    settings : Settings
        Token used to authenticate.
    card : Card
        A draft card.
    repo : str
        The project's repo, as "owner/name".
    """

    # Convert
    run_graphql(
        query=MUTATION_CONVERT_DRAFT,
        variables={
            "itemId": card.item_id,
            "repositoryId": get_repository_id(settings=settings, repo=repo),
        },
        token=settings.github_token, host=settings.github_host,
    )

    # Done
    return


# Change a card's title or description
def edit_card(settings: Settings, card: Card, *, title: str | None, body: str | None) -> None:
    """Update an issue card's title and/or description. Writes to GitHub."""
    if card.issue is None:
        raise ValueError(f"{card.title!r} is a draft card, not an issue.")
    fields = {key: value for key, value in (("title", title), ("body", body)) if value is not None}
    if len(fields) > 0:
        run_rest(method="PATCH", path=f"/repos/{card.issue.repo}/issues/{card.issue.number}",
                 token=settings.github_token, host=settings.github_host, body=fields)


# The managed line at the top of a card's description: the pull requests to look at, or the
# owner's wait (a card in Review with no pull request)
TOP_LINE_PATTERN = re.compile(r"^\*\*(?:Pull requests?: |Waiting on ).*$")


# Put one managed line at the top of a card's description
def set_top_line(body: str, line: str) -> str:
    """
    Return the description with `line` as its first line, replacing a managed line already there
    (the platform's or a hand-written one in the same format), so repeating the call doesn't stack
    lines. The rest of the description follows after a blank line.
    """
    lines = body.replace("\r\n", "\n").split("\n")
    if TOP_LINE_PATTERN.match(lines[0].strip()):
        lines = lines[1:]
    while len(lines) > 0 and lines[0].strip() == "":
        lines = lines[1:]
    rest = "\n".join(lines).rstrip()
    return line if rest == "" else f"{line}\n\n{rest}"


# Read a card's first line, without its line ending or surrounding spaces
def get_top_line(body: str) -> str:
    """Return the description's first line, stripped ("" for an empty description)."""
    return body.replace("\r\n", "\n").split("\n")[0].strip()


# Put a link to a card's pull requests at the top of its description
def set_pull_links(body: str, urls: List[str]) -> str:
    """
    Return the description with one line at its top linking the pull requests (set_top_line).
    With no URLs the description is returned unchanged.
    """
    if len(urls) == 0:
        return body
    label = "Pull request" if len(urls) == 1 else "Pull requests"
    return set_top_line(body, f"**{label}: {' · '.join(urls)}**")


# Set a card's Done when
def set_done_when(settings: Settings, board: Board, card: Card, text: str) -> None:
    """Set the card's Done when field. Writes to GitHub."""
    run_graphql(
        query=MUTATION_SET_TEXT,
        variables={
            "projectId": board.schema.project_id,
            "itemId": card.item_id,
            "fieldId": board.schema.done_when_field_id,
            "text": text,
        },
        token=settings.github_token, host=settings.github_host,
    )


# Move a card to a place in the board's order
def set_card_position(settings: Settings, board: Board, card: Card, after: Card | None) -> None:
    """Place the card right after another card, or at the top when after is None."""
    variables = {"projectId": board.schema.project_id, "itemId": card.item_id}
    if after is not None:
        variables["afterId"] = after.item_id
    run_graphql(query=MUTATION_SET_POSITION, variables=variables, token=settings.github_token,
                host=settings.github_host)


# Add or remove a label on a card's issue
def set_label(settings: Settings, card: Card, label: str, on: bool) -> None:
    """Add (on=True) or remove a label on an issue card. Writes to GitHub."""
    if card.issue is None:
        raise ValueError(f"{card.title!r} is a draft card, not an issue.")
    path = f"/repos/{card.issue.repo}/issues/{card.issue.number}/labels"
    if on:
        run_rest(method="POST", path=path, token=settings.github_token, host=settings.github_host,
                 body={"labels": [label]})
    elif label in card.issue.labels:
        run_rest(method="DELETE", path=f"{path}/{label}", token=settings.github_token, host=settings.github_host)


# Read a new card back from GitHub
def wait_for_card(settings: Settings, board_number: int, item_id: str,
                  repo: str) -> tuple[Board, Card]:
    """
    Return the board (only the repo's cards, since every repo numbers its issues from 1) and a
    just-added card once GitHub shows it as an issue (it takes a moment).

    Raises
    ------
    RuntimeError
        If GitHub still doesn't show it after a few tries.
    """
    for _ in range(READ_RETRIES):
        board = load_board(settings=settings, board_number=board_number, repo=repo)
        try:
            card = find_card(board=board, item_id=item_id)
            if card.issue is not None:
                return board, card
        except ValueError:
            pass
        time.sleep(READ_RETRY_SECONDS)
    raise RuntimeError("GitHub doesn't show the new card yet; its fields and labels were skipped")


# Write the board's README from the projects
def build_board_readme(projects: List[Dict[str, str]], overseer: str | None,
                       secretary: str | None = None) -> str:
    """
    Return the board's README: a table of every project (status, team, charter, repo, Discord
    channel) and how the board works.

    Parameters
    ----------
    projects : List[Dict[str, str]]
        One row per project: name, status, team, repo ("owner/name", or "" if none), channel.
    overseer : str | None
        The overseer's name, or None.
    secretary : str | None
        The secretary's name, or None.

    Returns
    -------
    str
        Markdown.
    """
    lines = [
        "# Projects", "",
        "Every project the platform runs, on one board. Each swimlane is a project (grouped "
        "by repository), and each card is an issue in that project's repo.", "",
        "| Project | Status | Team | Charter | Repo | Discord |", "|---|---|---|---|---|---|",
    ]
    for row in projects:
        repo = row["repo"]
        charter = (f"[Charter](https://github.com/{repo}/blob/HEAD/project/charter.md)"
                   if repo else "-")
        link = f"[repo](https://github.com/{repo})" if repo else "-"
        lines.append(f"| {row['name']} | {row['status']} | {row['team']} | {charter} | {link} | "
                     f"#{row['channel']} |")
    lines += ["", "## How it works", ""]
    if overseer is not None:
        lines.append(f"- **{overseer}** (#{overseer.lower()}) keeps track of every project: ask "
                     f"her how things are going, or to pass something on to the managers.")
    if secretary is not None:
        lines.append(f"- **{secretary}** (#{secretary.lower()}) is the overseer's copy for "
                     f"day-to-day admin: it gets the daily update and the platform's notices, and "
                     f"passes anything bigger on to {overseer or 'the overseer'}.")
    lines += [
        "- **Each project's manager** is who you talk to in its Discord channel: it plans, keeps "
        "the roadmap, runs the board, and gives each card to the right worker.",
        "- **Workers** take the top To Do card assigned to them (the **Worker** field; nobody "
        "means the project's first worker) whose blockers are closed, work it on its own branch, "
        "and open a pull request. Its manager merges it when it is clean and tested, unless the "
        "card is labeled `owner-review`, which waits for your review in Review.",
        "- **Columns:** Backlog (deferred; only you or a manager move cards out), To Do, In "
        "Progress, Review (your turn: an `owner-review` card, or a question), Merge (finished; "
        "the manager merges it), Blocked, Done.",
        "- **Schedules:** **Start** holds a card until a time (ISO 8601, such as "
        "`2026-12-01T07:00:00-07:00`); **Repeat** (`1h`, `1d`, `1w`) and **Repeat until** make "
        "it a series. Clear Repeat on the latest card to stop one.",
        "- **Views:** Kanban (everything but Backlog), Needs me (Review and Blocked), Backlog.",
    ]
    return "\n".join(lines) + "\n"


# Replace the board's README if it differs
def update_board_readme(settings: Settings, board: Board, readme: str) -> bool:
    """Set the board's README when it differs from this. Return True if it was changed."""
    if board.schema.readme.strip() == readme.strip():
        return False
    run_graphql(query=MUTATION_SET_README, token=settings.github_token, host=settings.github_host,
                variables={"projectId": board.schema.project_id, "readme": readme})
    return True


# Make sure the board has the text fields the platform uses
def ensure_text_fields(settings: Settings, board: Board, names: Tuple[str, ...]) -> bool:
    """
    Create any of these text fields the board lacks. Writes to GitHub only when one is missing.

    Returns
    -------
    bool
        True if a field was created (reload the board to see it).
    """
    missing = [name for name in names if name not in board.schema.text_field_ids]
    for name in missing:
        run_graphql(query=MUTATION_CREATE_TEXT_FIELD, token=settings.github_token, host=settings.github_host,
                    variables={"projectId": board.schema.project_id, "name": name})
    return len(missing) > 0


# Set or clear a text field on a card
def set_text_field(settings: Settings, board: Board, card: Card, name: str, text: str) -> None:
    """
    Set a card's text field, or clear it when text is empty. This writes to GitHub.

    Raises
    ------
    ValueError
        If the board has no text field with this name (ensure_text_fields adds them).
    """
    if name not in board.schema.text_field_ids:
        raise ValueError(f"The board has no text field {name!r}.")
    variables = {"projectId": board.schema.project_id, "itemId": card.item_id,
                 "fieldId": board.schema.text_field_ids[name]}
    if text.strip() == "":
        run_graphql(query=MUTATION_CLEAR_FIELD, token=settings.github_token, host=settings.github_host,
                    variables=variables)
    else:
        run_graphql(query=MUTATION_SET_TEXT, token=settings.github_token, host=settings.github_host,
                    variables={**variables, "text": text.strip()})
    return


# Make sure the board's Worker field offers every team member
def sync_worker_options(settings: Settings, board: Board, roles: Dict[str, str]) -> bool:
    """
    Create the board's Worker field if it is missing, and add any team member it lacks as an
    option, keeping existing options (and the cards set to them). Writes to GitHub only when
    something is missing.

    Parameters
    ----------
    settings : Settings
        Token used to authenticate.
    board : Board
        Board snapshot.
    roles : Dict[str, str]
        Every team member's name to its role ("manager" or "worker"), across all projects.

    Returns
    -------
    bool
        True if the field or its options changed (reload the board to see them).
    """

    # Find what is missing
    have = {option["name"].lower() for option in board.schema.worker_options}
    missing = [name for name in roles if name.lower() not in have]
    if len(missing) == 0 and board.schema.worker_field_id != "":
        return False

    # Existing options keep their IDs; new ones are colored by role
    options = [{"id": option["id"], "name": option["name"], "color": option["color"],
                "description": option["description"]} for option in board.schema.worker_options]
    options += [{"name": name, "description": roles[name].title(),
                 "color": COLOR_MANAGER if roles[name] == "manager" else COLOR_WORKER}
                for name in missing]

    # Create the field, or update its options
    if board.schema.worker_field_id == "":
        run_graphql(query=MUTATION_CREATE_SELECT_FIELD, token=settings.github_token, host=settings.github_host,
                    variables={"projectId": board.schema.project_id, "name": FIELD_WORKER,
                               "options": options})
    else:
        run_graphql(query=MUTATION_SET_OPTIONS, token=settings.github_token, host=settings.github_host,
                    variables={"fieldId": board.schema.worker_field_id, "options": options})

    # Return output
    return True


# Add any status the Status field lacks (Merge, on boards made before it)
def sync_status_options(settings: Settings, board: Board) -> bool:
    """
    Add each status in STATUSES that the board's Status field lacks, keeping the existing options
    (with their IDs, so the cards set to them stay). Writes to GitHub only when one is missing.

    Parameters
    ----------
    settings : Settings
        Token used to authenticate.
    board : Board
        Board snapshot.

    Returns
    -------
    bool
        True if options were added (reload the board to see them).
    """

    # Find what is missing
    missing = [status for status in STATUSES if status not in board.schema.status_option_ids]
    if len(missing) == 0:
        return False

    # Existing options keep everything they have; the new ones get a color and a description
    options = [{"id": option["id"], "name": option["name"], "color": option["color"],
                "description": option["description"]} for option in board.schema.status_options]
    options += [{"name": status,
                 "color": COLOR_MERGE if status == STATUS_MERGE else COLOR_STATUS_DEFAULT,
                 "description": STATUS_DESCRIPTIONS.get(status, "")}
                for status in missing]
    run_graphql(query=MUTATION_SET_OPTIONS, token=settings.github_token, host=settings.github_host,
                variables={"fieldId": board.schema.status_field_id, "options": options})

    # Return output
    return True


# Assign a card to a team member
def set_card_worker(settings: Settings, board: Board, card: Card, name: str) -> None:
    """
    Set a card's Worker field. This writes to GitHub.

    Raises
    ------
    ValueError
        If the board has no Worker option with this name (sync_worker_options adds them).
    """
    options = {option["name"].lower(): option["id"] for option in board.schema.worker_options}
    if name.lower() not in options:
        raise ValueError(f"The board has no {FIELD_WORKER} option {name!r}.")
    run_graphql(query=MUTATION_SET_STATUS, token=settings.github_token, host=settings.github_host, variables={
        "projectId": board.schema.project_id, "itemId": card.item_id,
        "fieldId": board.schema.worker_field_id, "optionId": options[name.lower()]})
    return


# Close a card as not planned and take it off the board
def close_card(settings: Settings, board: Board, card: Card, reason: str) -> None:
    """Close an issue card as not planned with a comment, and archive it on the board."""
    if card.issue is not None:
        issue_path = f"/repos/{card.issue.repo}/issues/{card.issue.number}"
        run_rest(method="POST", path=f"{issue_path}/comments", token=settings.github_token, host=settings.github_host,
                 body={"body": f"Closed by the project's manager: {reason}"})
        run_rest(method="PATCH", path=issue_path, token=settings.github_token, host=settings.github_host,
                 body={"state": "closed", "state_reason": "not_planned"})
    run_graphql(query=MUTATION_ARCHIVE_ITEM,
                variables={"projectId": board.schema.project_id, "itemId": card.item_id},
                token=settings.github_token, host=settings.github_host)


# Close a card's issue as completed, once all its pull requests have merged
def close_issue_done(settings: Settings, card: Card, comment: str) -> None:
    """Comment on a card's open issue and close it as completed (a card whose PRs were all in
    other repos, so none closed it). Writes to GitHub."""
    if card.issue is None or card.issue.state != "OPEN":
        return
    issue_path = f"/repos/{card.issue.repo}/issues/{card.issue.number}"
    run_rest(method="POST", path=f"{issue_path}/comments", token=settings.github_token, host=settings.github_host,
             body={"body": comment})
    run_rest(method="PATCH", path=issue_path, token=settings.github_token, host=settings.github_host,
             body={"state": "closed", "state_reason": "completed"})


# Link or unlink "blocked by" between two issue cards
def set_blocked_by(settings: Settings, card: Card, blocker: Card, linked: bool) -> None:
    """Mark card as blocked by blocker (linked=True), or remove that link. Writes to GitHub."""
    if card.issue is None or blocker.issue is None:
        raise ValueError("Only issue cards can be linked.")
    query = MUTATION_ADD_BLOCKED_BY if linked else MUTATION_REMOVE_BLOCKED_BY
    run_graphql(query=query,
                variables={"issueId": card.issue.node_id, "blockingIssueId": blocker.issue.node_id},
                token=settings.github_token, host=settings.github_host)


# ------------------------------------
# --- Test
# ------------------------------------

# Build a raw item node shaped like GitHub's response
def _make_item_node(
    item_id: str,
    title: str,
    status: str,
    *,
    is_archived: bool = False,
    item_type: str = "DRAFT_ISSUE",
    issue_number: int | None = None,
    blockers: List[tuple[int, str]] | None = None,
    pulls: List[tuple[int, str] | tuple[int, str, str]] | None = None,
    labels: List[str] | None = None,
    base_branch: str | None = None,
    worker: str | None = None,
    start: str | None = None,
    repos: str | None = None,
    due: str | None = None,
) -> Dict[str, Any]:
    """Return a raw item node for tests."""

    # Assemble node
    item_node = {
        "id": item_id,
        "type": item_type,
        "isArchived": is_archived,
        "content": {"__typename": "DraftIssue", "title": title, "body": ""},
        "fieldValues": {"nodes": [
            {
                "__typename": "ProjectV2ItemFieldTextValue",
                "text": title,
                "field": {"name": "Title"},
            },
            {
                "__typename": "ProjectV2ItemFieldSingleSelectValue",
                "name": status,
                "field": {"name": FIELD_STATUS},
            },
            {
                "__typename": "ProjectV2ItemFieldTextValue",
                "text": "Draft saved",
                "field": {"name": FIELD_DONE_WHEN},
            },
        ]},
    }

    # Set the base branch if asked
    if base_branch is not None:
        item_node["fieldValues"]["nodes"].append({
            "__typename": "ProjectV2ItemFieldTextValue",
            "text": base_branch,
            "field": {"name": FIELD_BASE_BRANCH},
        })

    # Name other repos if asked
    if repos is not None:
        item_node["fieldValues"]["nodes"].append({
            "__typename": "ProjectV2ItemFieldTextValue",
            "text": repos,
            "field": {"name": FIELD_REPOS},
        })

    # Schedule it if asked
    if start is not None:
        item_node["fieldValues"]["nodes"].append({
            "__typename": "ProjectV2ItemFieldTextValue",
            "text": start,
            "field": {"name": FIELD_START},
        })
    if due is not None:
        item_node["fieldValues"]["nodes"].append({
            "__typename": "ProjectV2ItemFieldTextValue",
            "text": due,
            "field": {"name": FIELD_DUE},
        })

    # Assign it if asked
    if worker is not None:
        item_node["fieldValues"]["nodes"].append({
            "__typename": "ProjectV2ItemFieldSingleSelectValue",
            "name": worker,
            "field": {"name": FIELD_WORKER},
        })

    # Make it an issue card if asked
    if issue_number is not None:
        item_node["content"] = {
            "__typename": "Issue",
            "id": f"ISSUE_{issue_number}",
            "number": issue_number,
            "title": title,
            "body": "",
            "state": "OPEN",
            "repository": {"nameWithOwner": "grace/facts"},
            "labels": {"nodes": [{"name": name} for name in (labels or [])]},
            "blockedBy": {"nodes": [
                {"number": number, "state": state} for number, state in (blockers or [])
            ]},
            "closedByPullRequestsReferences": {"nodes": [
                {"number": pull[0], "state": pull[1], "url": f"https://x/pull/{pull[0]}",
                 "mergeable": pull[2] if len(pull) > 2 else MERGEABLE_CLEAN,
                 "headRefOid": f"sha-{pull[0]}", "repository": {"nameWithOwner": "grace/facts"}}
                for pull in (pulls or [])
            ]},
        }

    # Return output
    return item_node


# Define test
def test_file() -> None:
    """Module-level smoke test. Runs offline on a sample board shaped like GitHub's response."""

    # A board with five statuses and cards in board order
    project_node = {
        "id": "PVT_board",
        "title": "Weekly Newsletter",
        "fields": {"nodes": [
            {"id": "F_title", "name": "Title"},
            {"id": "F_status", "name": FIELD_STATUS, "options": [
                {"id": f"O_{index}", "name": status} for index, status in enumerate(STATUSES)
            ]},
            {"id": "F_done", "name": FIELD_DONE_WHEN},
        ]},
        "items": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [
                _make_item_node(
                    item_id="I_1",
                    title="Old idea",
                    status=STATUS_TODO,
                    is_archived=True,
                ),
                _make_item_node(
                    item_id="I_2",
                    title="Write outline",
                    status=STATUS_DONE,
                ),
                _make_item_node(
                    item_id="I_6",
                    title="",
                    status=STATUS_TODO,
                    item_type=ITEM_TYPE_DELETED,
                ),
                _make_item_node(
                    item_id="I_5",
                    title="Someday idea",
                    status=STATUS_BACKLOG,
                ),
                _make_item_node(
                    item_id="I_3",
                    title="Draft post one",
                    status=STATUS_TODO,
                    worker="CodeMonkey",
                ),
                _make_item_node(
                    item_id="I_4",
                    title="Draft post two",
                    status=STATUS_TODO,
                ),
            ],
        },
    }
    board = parse_board(project_pages=[project_node])

    # Archived cards and leftovers of deleted issues are dropped; the rest keep board order
    assert [card.item_id for card in board.cards] == ["I_2", "I_5", "I_3", "I_4"]
    assert board.schema.status_option_ids[STATUS_DONE] == f"O_{STATUSES.index(STATUS_DONE)}"

    # A board made before Merge loads, and sync_status_options adds Merge, keeping the other
    # options (with their IDs and colors) and the cards set to them
    from dataclasses import replace as replace_dataclass
    from simplesoftwarefactory.utils.github_api import GithubSettings as SettingsStatus
    old_options = [{**option, "color": "GRAY", "description": ""}
                   for option in board.schema.status_options if option["name"] != STATUS_MERGE]
    without_merge = replace_dataclass(board, schema=replace_dataclass(
        board.schema,
        status_option_ids={name: option_id for name, option_id
                           in board.schema.status_option_ids.items() if name != STATUS_MERGE},
        status_options=old_options))
    assert STATUS_MERGE not in without_merge.schema.status_option_ids
    sent: List[dict] = []
    real_graphql = globals()["run_graphql"]
    globals()["run_graphql"] = lambda query, token, variables, host="": sent.append(variables) or {}
    try:
        settings_status = SettingsStatus(github_token="t", board_owner="o")
        assert sync_status_options(settings=settings_status, board=without_merge) is True
        assert sync_status_options(settings=settings_status, board=board) is False
    finally:
        globals()["run_graphql"] = real_graphql
    assert len(sent) == 1 and sent[0]["fieldId"] == board.schema.status_field_id
    sent_options = sent[0]["options"]
    old_names = [option["name"] for option in old_options]
    assert [option["name"] for option in sent_options] == [*old_names, STATUS_MERGE]
    assert sent_options[0]["id"] == old_options[0]["id"] and sent_options[0]["color"] == "GRAY"
    assert sent_options[-1]["color"] == COLOR_MERGE
    assert "merges it" in sent_options[-1]["description"]

    # Fields are read by name; a board without the Worker field has nobody assigned
    card_outline = find_card(board=board, item_id="I_2")
    assert card_outline.status == STATUS_DONE
    assert card_outline.done_when == "Draft saved"
    assert card_outline.worker is None
    assert find_card(board=board, item_id="I_3").worker == "CodeMonkey"
    assert board.schema.worker_field_id == "" and board.schema.worker_options == []

    # The next card is the top To Do card, skipping the Backlog card above it
    card_next = select_next_card(board=board)
    assert card_next is not None and card_next.item_id == "I_3"

    # A To Do card whose start hasn't come is skipped until it has
    project_node_later = {**project_node, "fields": {"nodes": [
        *project_node["fields"]["nodes"], {"id": "F_start", "name": FIELD_START}]},
        "items": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [
            _make_item_node(item_id="I_9", title="Tomorrow", status=STATUS_TODO,
                            start="2026-12-02T07:00:00-07:00"),
            _make_item_node(item_id="I_10", title="Today", status=STATUS_TODO),
        ]}}
    board_later = parse_board(project_pages=[project_node_later])
    assert board_later.schema.text_field_ids[FIELD_START] == "F_start"
    assert find_card(board=board_later, item_id="I_9").start == "2026-12-02T07:00:00-07:00"
    card_due = parse_card(item_node=_make_item_node(item_id="I_10", title="Ship", status="To Do",
                                                    due=" 2026-12-01T12:00:00-07:00 "))
    assert card_due.due == "2026-12-01T12:00:00-07:00" and card_due.start is None
    assert "  due:       2026-12-01T12:00:00-07:00" in format_card(card=card_due)
    assert parse_card(item_node=_make_item_node(item_id="I_11", title="x",
                                                status="To Do")).due is None
    morning = datetime.fromisoformat("2026-12-01T08:00:00-07:00")
    picked = select_next_card(board=board_later, now=morning)
    assert picked is not None and picked.title == "Today"
    picked_later = select_next_card(board=board_later,
                                    now=datetime.fromisoformat("2026-12-02T07:00:00-07:00"))
    assert picked_later is not None and picked_later.title == "Tomorrow"

    # The README lists every project with links built from its repo
    readme = build_board_readme(projects=[
        {"name": "Animal Facts", "status": "active", "team": "Zookeeper, CodeMonkey",
         "repo": "s/AnimalFacts", "channel": "animal-facts"},
        {"name": "Notes", "status": "paused", "team": "Manager, Worker", "repo": "",
         "channel": "notes"},
    ], overseer="Overseer")
    assert ("| Animal Facts | active | Zookeeper, CodeMonkey | "
            "[Charter](https://github.com/s/AnimalFacts/blob/HEAD/project/charter.md)") in readme
    assert "| Notes | paused | Manager, Worker | - | - | #notes |" in readme
    assert "**Overseer** (#overseer)" in readme
    with_secretary = build_board_readme(projects=[], overseer="Overseer", secretary="Secretary")
    assert "**Secretary** (#secretary) is the overseer's copy" in with_secretary
    assert "**Secretary**" not in readme

    # A board with nothing in To Do has no next card
    board_empty = parse_board(project_pages=[{
        **project_node,
        "items": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
    }])
    assert select_next_card(board=board_empty) is None

    # A board missing a status option fails loudly and names it
    project_node_bad = {**project_node, "fields": {"nodes": [
        field for field in project_node["fields"]["nodes"] if field["name"] != FIELD_STATUS
    ] + [{"id": "F_status", "name": FIELD_STATUS, "options": [{"id": "O_0", "name": "Todo"}]}]}}
    try:
        parse_board(project_pages=[project_node_bad])
        raise AssertionError("Expected a board missing statuses to raise")
    except ValueError as error:
        assert STATUS_REVIEW in str(error)

    # Issue cards carry their open blockers and pull requests; blocked cards are not picked
    project_node_issues = {**project_node, "items": {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": [
            _make_item_node(
                item_id="I_7",
                title="December 7, 2026",
                status=STATUS_TODO,
                issue_number=7,
                blockers=[(6, "OPEN"), (5, "CLOSED")],
            ),
            _make_item_node(
                item_id="I_8",
                title="Use NOAA sources!",
                status=STATUS_TODO,
                issue_number=8,
                blockers=[(5, "CLOSED")],
                pulls=[(20, "CLOSED"), (21, "OPEN", MERGEABLE_CONFLICTING)],
                repos="ada-lovelace/site, grace/facts bad-entry",
                labels=["auto-merge"],
                base_branch="develop",
            ),
        ],
    }}
    board_issues = parse_board(project_pages=[project_node_issues])
    card_blocked, card_free = board_issues.cards
    assert card_blocked.issue is not None and card_blocked.issue.open_blockers == [6]
    assert not is_unblocked(card=card_blocked) and is_unblocked(card=card_free)
    card_next = select_next_card(board=board_issues)
    assert card_next is not None and card_next.item_id == "I_8"
    pull_open = get_open_pull(card=card_free)
    assert pull_open is not None and pull_open.number == 21
    assert (pull_open.mergeable, pull_open.head_oid) == (MERGEABLE_CONFLICTING, "sha-21")
    assert PullRef(number=1, state="OPEN", url="u").mergeable == MERGEABLE_UNKNOWN
    assert get_merged_pull(card=card_free) is None
    assert pull_open.repo == "grace/facts"

    # Other repos come from the Repos field, without the card's own repo or bad entries
    assert card_free.repos == ("ada-lovelace/site",) and card_blocked.repos == ()
    assert get_cross_branch(card=card_free, project_repo="grace/Facts") == (
        "facts/card/8-use-noaa-sources")

    # Labels and the optional base branch are read; cards without them use the defaults
    assert is_auto_merge(card=card_free) and not is_auto_merge(card=card_blocked)
    assert card_free.base_branch == "develop" and card_blocked.base_branch is None

    # Branch names come from the issue number and title
    assert get_card_branch(card=card_free) == "card/8-use-noaa-sources"
    assert get_card_slug(card=find_card(board=board, item_id="I_3")) == "draft-post-one"

    # A shared board is narrowed to one project's cards by repo, ignoring case and drafts
    assert [c.item_id for c in filter_board(board=board_issues, repo="Grace/Facts").cards] == [
        "I_7", "I_8"]
    assert filter_board(board=board_issues, repo="grace/other").cards == []
    assert filter_board(board=board, repo="grace/facts").cards == []

    # A card's pull requests are linked on the first line of its description, once: a repeat
    # call replaces the line, and a hand-written line in the same format is replaced too
    own_url = "https://github.com/grace/facts/pull/3"
    site_url = "https://github.com/grace/site/pull/9"
    linked = set_pull_links(body="Write the post.", urls=[own_url])
    assert linked == f"**Pull request: {own_url}**\n\nWrite the post."
    assert set_pull_links(body=linked, urls=[own_url]) == linked
    assert set_pull_links(body=linked, urls=[own_url, site_url]) == (
        f"**Pull requests: {own_url} · {site_url}**\n\nWrite the post.")
    hand = "**Pull request: https://github.com/grace/facts/pull/1**\n\nWrite the post."
    assert set_pull_links(body=hand, urls=[own_url]) == linked
    assert set_pull_links(body="Write the post.", urls=[]) == "Write the post."
    assert set_pull_links(body="", urls=[own_url]) == f"**Pull request: {own_url}**"

    # Only a card labeled owner-review (or the older review label) waits for the owner's review
    def labeled(labels: List[str]) -> Card:
        issue = IssueRef(node_id="N", number=1, repo="grace/facts", state="OPEN", labels=labels)
        return Card(item_id="I_L", title="L", body="", status=STATUS_TODO, done_when="x",
                    issue=issue)
    assert is_owner_review(labeled(["owner-review"])) and is_owner_review(labeled(["review"]))
    assert not is_owner_review(labeled(["auto-merge"]))
    assert not is_owner_review(Card(item_id="I_N", title="N", body="", status=STATUS_TODO,
                                    done_when="x"))

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
