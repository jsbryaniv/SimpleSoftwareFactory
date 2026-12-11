# Documentation
"""
Runs the platform's `run_check` command, the same as `python -m simplesoftwarefactory.commands.run_check`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/run_check.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.run_check import main


# Run main when executed directly
if __name__ == "__main__":
    main()
