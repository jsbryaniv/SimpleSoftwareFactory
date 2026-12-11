# Documentation
"""
Runs the platform's `usage_report` command, the same as `python -m simplesoftwarefactory.commands.usage_report`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/usage_report.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.usage_report import main


# Run main when executed directly
if __name__ == "__main__":
    main()
