# Documentation
"""
Runs the platform's `pages` command, the same as `python -m simplesoftwarefactory.commands.pages`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/pages.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.pages import main


# Run main when executed directly
if __name__ == "__main__":
    main()
