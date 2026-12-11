# Documentation
"""
Runs the platform's `chat` command, the same as `python -m simplesoftwarefactory.commands.chat`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/chat.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.chat import main


# Run main when executed directly
if __name__ == "__main__":
    main()
