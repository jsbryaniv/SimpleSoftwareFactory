# Documentation
"""
Runs the platform's `new_project` command, the same as `python -m simplesoftwarefactory.commands.new_project`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/new_project.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.new_project import main


# Run main when executed directly
if __name__ == "__main__":
    main()
