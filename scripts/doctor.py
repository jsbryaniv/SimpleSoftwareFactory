# Documentation
"""
Runs the platform's `doctor` command, the same as `python -m simplesoftwarefactory.commands.doctor`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/doctor.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.doctor import main


# Run main when executed directly
if __name__ == "__main__":
    main()
