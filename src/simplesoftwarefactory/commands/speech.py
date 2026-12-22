# Documentation
"""
Speech Command

Serves the local voice service until stopped: Whisper turns voice notes into text, and Piper turns replies into clips
(speech.py). It listens on 127.0.0.1 at the port of config.toml's [voice] table, and it refuses to start without that
table. `install_services` runs it as the simplesf-speech service when the table is there.

Usage:
    python -m simplesoftwarefactory.commands.speech     # serve until stopped (the service runs this)
    curl http://127.0.0.1:8190/health                    # check it is up, and what it can do
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.speech import VoiceSettings

# Local imports
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.speech import serve


# ------------------------------------
# --- Main
# ------------------------------------

# Read the voice settings, or say why there are none
def get_voice_settings(registry: Registry) -> VoiceSettings:
    """
    Return the registry's [voice] settings. Exits with a message when the config has no [voice] table, since there is
    nothing to serve then.

    --- Arguments ---
    registry
        The platform's settings, as load_registry reads them.
    --- Returns ---
        The voice settings.
    """

    # Nothing to serve without a [voice] table
    if registry.voice is None:
        raise SystemExit("config.toml has no [voice] table, so there is nothing to serve.")

    # Return output
    return registry.voice


# Serve the speech endpoints with the platform's voice settings
def main() -> None:
    """Serve the speech endpoints until stopped, with the [voice] table of config.toml."""

    # Serve until stopped
    serve(settings=get_voice_settings(load_registry()))

    # Done
    print(f"Finished executing {__file__}")
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Checks the refusal without a [voice] table; the server itself is tested in speech.py."""

    # Import test tools
    from types import SimpleNamespace
    from simplesoftwarefactory.speech import VoiceSettings

    # Without a [voice] table the command refuses to start, and with one it serves those settings
    try:
        get_voice_settings(SimpleNamespace(voice=None))  # type: ignore[arg-type]
        raise AssertionError("Expected a refusal without a [voice] table")
    except SystemExit as error:
        assert "no [voice] table" in str(error)
    settings = VoiceSettings(port=8191)
    assert get_voice_settings(SimpleNamespace(voice=settings)) is settings  # type: ignore[arg-type]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
