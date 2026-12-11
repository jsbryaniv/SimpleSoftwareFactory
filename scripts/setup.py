# Documentation
"""
Runs the platform's `setup` command, the same as `python -m simplesoftwarefactory.commands.setup`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/setup.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.setup import main


# Run main when executed directly
if __name__ == "__main__":
    main()
