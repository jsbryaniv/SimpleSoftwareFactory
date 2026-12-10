#!/usr/bin/env python3
# Documentation
"""
The local voice service: Whisper turns voice notes into text, Piper turns replies into clips
(internal/src/simplesoftwarefactory/speech.py). It serves on 127.0.0.1 at the port in
platform.toml's [voice] table, and install_services.py runs it as the ssf-speech user service
when that table is there.

    python scripts/speech_server.py          # serve until stopped (the service runs this)
    curl http://127.0.0.1:8190/health        # check it is up, and what it can do
"""

# Regular imports
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.speech import serve


# Define main entry point
def main() -> None:
    """Serve the speech endpoints with the platform's [voice] settings."""
    settings = load_registry().voice
    if settings is None:
        raise SystemExit("platform.toml has no [voice] table, so there is nothing to serve.")
    serve(settings=settings)


# Run main when executed directly
if __name__ == "__main__":
    main()
