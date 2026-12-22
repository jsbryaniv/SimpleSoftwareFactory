# Documentation
"""
Speech Server

The local voice service: Whisper turns voice notes into text, and Piper turns replies into clips
(internal/src/simplesoftwarefactory/speech.py). It serves on 127.0.0.1 at the port in the [voice]
table of platform.toml. install_services.py runs it as the ssf-speech user service when that table
is there.

Usage:
    python scripts/speech_server.py          # serve until stopped (the service runs this)
    curl http://127.0.0.1:8190/health        # check it is up, and what it can do
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.speech import serve


# ------------------------------------
# --- Main
# ------------------------------------

# Serve the speech endpoints with the platform's voice settings
def main() -> None:
    """
    Serve the speech endpoints with the [voice] table of platform.toml. Exits with a message if
    the table is missing.
    """

    # Read the voice settings
    settings = load_registry().voice

    # Nothing to serve without a [voice] table
    if settings is None:
        raise SystemExit("platform.toml has no [voice] table, so there is nothing to serve.")

    # Serve until stopped
    serve(settings=settings)

    # Done
    print(f"Finished executing {__file__}")
    return


# Run main when executed directly
if __name__ == "__main__":
    main()
