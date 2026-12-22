# Documentation
"""
Runs the `simplesf` command, so `python -m simplesoftwarefactory` works where the command itself is not on the path.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.cli import main


# Run main when executed directly
if __name__ == "__main__":
    main()
