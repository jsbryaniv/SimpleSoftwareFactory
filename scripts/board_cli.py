# Documentation
"""
Runs the platform's `board` command, the same as `python -m simplesoftwarefactory.commands.board`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/board.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.board import main


# Run main when executed directly
if __name__ == "__main__":
    main()
