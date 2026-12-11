# Documentation
"""
Runs the platform's `serve` command, the same as `python -m simplesoftwarefactory.commands.serve`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/serve.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.serve import main


# Run main when executed directly
if __name__ == "__main__":
    main()
