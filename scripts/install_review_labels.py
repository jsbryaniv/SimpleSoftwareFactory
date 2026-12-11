# Documentation
"""
Runs the platform's `prepare_repo` command, the same as `python -m simplesoftwarefactory.commands.prepare_repo`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/prepare_repo.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.prepare_repo import main


# Run main when executed directly
if __name__ == "__main__":
    main()
