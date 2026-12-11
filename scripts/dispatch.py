# Documentation
"""
Runs the platform's `dispatch` command, the same as `python -m simplesoftwarefactory.commands.dispatch`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/dispatch.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.dispatch import main


# Run main when executed directly
if __name__ == "__main__":
    main()
