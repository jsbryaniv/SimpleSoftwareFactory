# Documentation
"""
Runs the platform's `install_services` command, the same as `python -m simplesoftwarefactory.commands.install_services`.

The command, its usage and its tests are in internal/src/simplesoftwarefactory/commands/install_services.py.
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.commands.install_services import main


# Run main when executed directly
if __name__ == "__main__":
    main()
