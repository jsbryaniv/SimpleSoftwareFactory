# Documentation
"""
Messages

The shared vocabulary of chat, the place the owner and the agents talk: what the owner wrote, what the platform has to
post, and which chat tool carries both.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from typing import Any, Dict, List, Tuple
from dataclasses import dataclass, field


# Which chat tool the platform talks through, and how to reach it
@dataclass(frozen=True, kw_only=True)
class ChatSource:
    """
    One chat: the engine that speaks to it, and what that engine needs to reach it.

    --- Attributes ---
    engine
        The chat engine's name, as the config gives it.
    options
        What the engine needs, such as its credentials.
    """

    engine  : str
    options : Dict[str, Any] = field(default_factory=dict, repr=False)


# Something a person wrote in a channel
@dataclass(frozen=True, kw_only=True)
class ChatMessage:
    """
    One message from a person, as every chat engine reports it. Messages from the platform itself are never reported.

    --- Attributes ---
    ref
        The message's ID in its chat tool.
    channel
        The name of the channel it was written in.
    text
        What it says.
    is_owner
        Whether the platform's owner wrote it.
    reply_to
        The ID of the message it replies to, or None.
    """

    ref      : str
    channel  : str
    text     : str
    is_owner : bool = True
    reply_to : str | None = None


# Something the platform has to say in a channel
@dataclass(frozen=True, kw_only=True)
class ChatPost:
    """
    One stored post, routed and ready to send.

    --- Attributes ---
    post_id
        Its row in the state store, marked once it is sent.
    channel
        The name of the channel it goes to.
    speaker
        The name it is posted under: an agent's, or the platform's.
    text
        What it says.
    kind
        The post's kind (posts.py), so a reply can be told from other posts.
    created_at
        When it was stored, as an ISO 8601 string.
    """

    post_id    : int
    channel    : str
    speaker    : str
    text       : str
    kind       : str = ""
    created_at : str = ""


# What became of a message the bridge was handed
@dataclass(frozen=True, kw_only=True)
class Receipt:
    """
    The result of taking in one message from chat.

    --- Attributes ---
    is_taken
        Whether it was queued for an agent; a chat engine marks such a message as received.
    wakes
        The agents to start now, each as (role, project or top agent name).
    note
        A line to answer with in the same channel, or None.
    """

    is_taken : bool = False
    wakes    : List[Tuple[str, str]] = field(default_factory=list)
    note     : str | None = None


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # A message is the owner's unless an engine says otherwise, and a receipt starts empty
    message = ChatMessage(ref="1", channel="general", text="Hello")
    assert message.is_owner and message.reply_to is None
    receipt = Receipt()
    assert not receipt.is_taken and receipt.wakes == [] and receipt.note is None

    # A source keeps its credentials out of its printed form
    source = ChatSource(engine="discord", options={"token": "secret"})
    assert "secret" not in repr(source)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
