# Documentation
"""
Runs the platform's `grant_access` command, the same as `python -m simplesoftwarefactory.commands.grant_access`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/grant_access.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.grant_access import main


# Run main when executed directly
if __name__ == "__main__":
    main()
