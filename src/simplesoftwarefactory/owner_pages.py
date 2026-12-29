# Documentation
"""
Owner pages

The project page's buttons on a worker's session: take it for hands-on work ("open") and give it back ("hand-back").
Both change things on this machine, so they are answered only to a request from this machine. A phone reading the
pages gets a plain refusal and nothing changes. The reply is the lines to show, and for "open" the VS Code link, which
the browser on this machine follows to open the worker's checkout.

    POST /api/owner/open       {"project": "...", "worker": "..."}
    POST /api/owner/hand-back  {"project": "...", "worker": "..."}
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import List, Tuple
    from simplesoftwarefactory.utils.web_pages import Route

# Regular imports
from typing import Callable

# Local imports
from simplesoftwarefactory.utils.web_pages import METHOD_POST, PageReply, PageRequest, reply_json


# ------------------------------------
# --- Constants
# ------------------------------------

# The address prefix of the actions, and the two actions
OWNER_PATH = "/api/owner/"
ACTION_OPEN = "open"
ACTION_HAND_BACK = "hand-back"

# What one action does: (action, project, worker) -> the lines to show, and the VS Code link for "open" (or None)
OwnerAction = Callable[[str, str, str], "Tuple[List[str], str | None]"]


# ------------------------------------
# --- Route
# ------------------------------------

# Answer the owner's actions on a worker's session
def build_owner_route(act: OwnerAction) -> Route:
    """
    Return the route for the owner's actions. Only a request from this machine is acted on; any other gets 403 and
    nothing changes. An unknown project or worker gets 404 with the reason.

    --- Arguments ---
    act
        Carries out an action on a worker's session and returns the lines to show, and the VS Code link for "open".
    --- Returns ---
        The route, for `start_pages`.
    """

    # Only the two actions, and only as POST
    def route(request: PageRequest) -> PageReply | None:
        if request.method != METHOD_POST or not request.path.startswith(OWNER_PATH):
            return None
        action = request.path[len(OWNER_PATH):].strip("/")
        if action not in (ACTION_OPEN, ACTION_HAND_BACK):
            return None

        # A phone or any other machine on the network is refused, and nothing is changed
        if not request.is_local:
            text = "Open this on the machine itself: a worker's session can only be taken there."
            return reply_json({"ok": False, "lines": [text]}, status=403)

        # Name the project and the worker
        document = request.document or {}
        project, worker = document.get("project"), document.get("worker")
        if not isinstance(project, str) or not isinstance(worker, str) or worker.strip() == "":
            return reply_json({"ok": False, "lines": ["Name the project and the worker."]}, status=400)

        # Carry it out
        try:
            lines, link = act(action, project, worker)
        except ValueError as error:
            return reply_json({"ok": False, "lines": [str(error)]}, status=404)
        return reply_json({"ok": True, "lines": lines, "link": link or ""})

    # Return output
    return route


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. A fake action stands in; the refusal from another machine is checked first."""

    # Import test tools
    import json

    # The action is carried out only for this machine, with the project and worker named
    calls: List[Tuple[str, str, str]] = []
    def fake_act(action: str, project: str, worker: str) -> Tuple[List[str], str | None]:
        calls.append((action, project, worker))
        if worker == "Nobody":
            raise ValueError("No worker named 'Nobody'.")
        link = "vscode://file/srv/Garden" if action == ACTION_OPEN else None
        return [f"{action} {worker}"], link
    route = build_owner_route(fake_act)
    body: dict[str, object] = {"project": "Garden", "worker": "Rake"}

    # From another machine: refused, and the action is not run
    from_phone = PageRequest(method=METHOD_POST, path="/api/owner/open", query={}, document=body, is_local=False)
    refused = route(from_phone)
    assert refused is not None and refused.status == 403 and calls == []

    # From this machine: the action runs, and the reply carries the lines and the link
    opened = route(PageRequest(method=METHOD_POST, path="/api/owner/open", query={}, document=body, is_local=True))
    assert opened is not None and opened.status == 200
    reply = json.loads(opened.body)
    assert reply == {"ok": True, "lines": ["open Rake"], "link": "vscode://file/srv/Garden"}
    assert calls == [(ACTION_OPEN, "Garden", "Rake")]

    # Hand-back has no link; an unknown worker is 404 with the reason; a missing name is 400; other paths are left alone
    back = PageRequest(method=METHOD_POST, path="/api/owner/hand-back", query={}, document=body, is_local=True)
    handed = route(back)
    assert handed is not None and json.loads(handed.body)["link"] == ""
    missing = route(PageRequest(method=METHOD_POST, path="/api/owner/open", query={}, document={}, is_local=True))
    assert missing is not None and missing.status == 400
    nobody = PageRequest(method=METHOD_POST, path="/api/owner/open", query={},
                         document={"project": "Garden", "worker": "Nobody"}, is_local=True)
    unknown = route(nobody)
    assert unknown is not None and unknown.status == 404 and "Nobody" in json.loads(unknown.body)["lines"][0]
    other_path = PageRequest(method=METHOD_POST, path="/api/owner/other", query={}, document=body, is_local=True)
    assert route(other_path) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
