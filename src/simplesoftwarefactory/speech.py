# Documentation
"""
Speech

Local voice for the platform, on the machine that runs the local model server. A Whisper engine
turns a voice message into text, and a Piper engine turns a reply into a voice clip. Both run in one
small HTTP server on this machine (commands/speech.py, bound to 127.0.0.1), so no speech
leaves the machine and no paid speech API is used. Voice is off unless config.toml has a [voice]
table.

The server has three endpoints:
- GET  /health      {"ok": true, "whisper": "<model>", "tts": true or false}
- POST /transcribe  the audio file's bytes (Content-Type: the file's type) -> {"text": "..."}
- POST /speak       {"text": "..."} -> the clip as audio/wav

The heavy packages (faster-whisper, piper-tts) come from the `voice` extra and load only on first
use, so the rest of the platform never imports them.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict

# Regular imports
from typing import Protocol
import io
import os
import re
import json
import wave
import tempfile
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# External imports
import requests


# ------------------------------------
# --- Constants
# ------------------------------------

# The most of a reply read aloud, in characters
SPOKEN_CHARS = 1000

# Limits on text spoken and audio taken, per request
MAX_SPEAK_CHARS = 2000
MAX_AUDIO_BYTES = 50 * 1024 * 1024

# Audio file suffixes that count as a voice note
AUDIO_SUFFIXES = (".ogg", ".oga", ".opus", ".mp3", ".wav", ".m4a", ".webm", ".flac")


# ------------------------------------
# --- Data structures
# ------------------------------------

# The local voice service, from config.toml's [voice] table
@dataclass(frozen=True, kw_only=True)
class VoiceSettings:
    """
    The local voice service. Read from the [voice] table by parse_voice.

    --- Attributes ---
    port
        The port the speech server listens on, on 127.0.0.1.
    whisper_model
        The faster-whisper model name or path, such as small or large-v3-turbo.
    whisper_device
        The device Whisper runs on: cpu or cuda.
    whisper_compute
        The compute type, such as int8 on the CPU or int8_float16 on the GPU.
    tts_model
        The Piper voice file (.onnx). Empty means no spoken replies, only transcription.
    timeout_seconds
        How long the bridge waits for the server.
    """

    port            : int = 8190
    whisper_model   : str = "small"
    whisper_device  : str = "cpu"
    whisper_compute : str = "int8"
    tts_model       : str = ""
    timeout_seconds : float = 120.0

    # The base address the bridge calls
    @property
    def url(self) -> str:
        """
        The address of the speech server on this machine.

        --- Returns ---
        The base URL, http://127.0.0.1 and the port.
        """

        # Build the address from the port
        return f"http://127.0.0.1:{self.port}"


# ------------------------------------
# --- Helpers
# ------------------------------------

# Read a [voice] table into settings
def parse_voice(section: Dict[str, Any]) -> VoiceSettings:
    """
    Return the voice settings a [voice] table describes, and refuse bad values.

    --- Arguments ---
    section
        The [voice] table as read from config.toml, with any keys left out using defaults.

    --- Returns ---
        The settings; a ValueError is raised for a port or type that is not valid.
    """

    # Check the port is a usable number
    port = section.get("port", 8190)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError(f"[voice] port must be a number from 1024 to 65535, got {port!r}")

    # Check the text settings are strings
    for key in ("whisper_model", "whisper_device", "whisper_compute", "tts_model"):
        if key in section and not isinstance(section[key], str):
            raise ValueError(f"[voice] {key} must be a string")

    # Check the timeout is a positive number
    timeout = section.get("timeout_seconds", 120.0)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise ValueError("[voice] timeout_seconds must be a positive number")

    # Build the settings
    return VoiceSettings(
        port=port,
        whisper_model=section.get("whisper_model", "small"),
        whisper_device=section.get("whisper_device", "cpu"),
        whisper_compute=section.get("whisper_compute", "int8"),
        tts_model=section.get("tts_model", ""),
        timeout_seconds=float(timeout),
    )


# Say whether a file is audio, by its type or name
def is_audio_file(content_type: str | None, filename: str) -> bool:
    """
    Return True for an audio content type, or a file name with an audio suffix.

    --- Arguments ---
    content_type
        The attachment's MIME type, or None if Discord gave none.
    filename
        The attachment's file name.

    --- Returns ---
        True if the file is audio (a voice note), otherwise False.
    """

    # An audio MIME type is enough
    if (content_type or "").lower().startswith("audio/"):
        return True

    # Otherwise an audio suffix on the name
    return filename.lower().endswith(AUDIO_SUFFIXES)


# Turn a reply into the words to speak
def speakable(text: str, limit: int = SPOKEN_CHARS) -> str:
    """
    Return the reply as plain words, cut at a word boundary to the limit. Links and markup are not
    read aloud.

    --- Arguments ---
    text
        The reply as posted, with its markdown.
    limit
        The most characters to keep.

    --- Returns ---
        The plain words, at most limit characters.
    """

    # Drop links, then markup
    plain = re.sub(r"https?://\S+", "", text)
    plain = re.sub(r"[*_`#>|\[\]]+", "", plain)

    # Collapse the whitespace left behind
    plain = re.sub(r"\s+", " ", plain).strip()

    # Keep it within the limit, at a word boundary
    if len(plain) <= limit:
        return plain
    cut = plain[:limit]
    return cut.rsplit(" ", 1)[0] if " " in cut else cut


# ------------------------------------
# --- Client
# ------------------------------------

# Transcribe audio bytes with the speech server
def transcribe_audio(settings: VoiceSettings, audio: bytes, content_type: str) -> str:
    """
    Send an audio file to the speech server and return the words in it. Raises on failure.

    --- Arguments ---
    settings
        The voice settings, which give the server's address and timeout.
    audio
        The audio file's bytes.
    content_type
        The audio file's MIME type, sent with it.

    --- Returns ---
        The transcript, stripped of surrounding space.
    """

    # Post the audio to the server
    response = requests.post(f"{settings.url}/transcribe", data=audio,
                             headers={"Content-Type": content_type or "audio/ogg"},
                             timeout=settings.timeout_seconds)
    response.raise_for_status()

    # Return the transcript
    return str(response.json()["text"]).strip()


# Turn text into a WAV clip with the speech server
def synthesize_speech(settings: VoiceSettings, text: str) -> bytes:
    """
    Ask the speech server for a voice clip of the text. Raises on failure, including when no voice
    model is configured.

    --- Arguments ---
    settings
        The voice settings, which give the server's address and timeout.
    text
        The words to speak; the server takes at most MAX_SPEAK_CHARS of them.

    --- Returns ---
        The clip as WAV bytes.
    """

    # Post the text to the server
    response = requests.post(f"{settings.url}/speak", json={"text": text[:MAX_SPEAK_CHARS]},
                             timeout=settings.timeout_seconds)
    response.raise_for_status()

    # Return the clip
    return response.content


# ------------------------------------
# --- Engines
# ------------------------------------

# What the server needs from an engine
class Engines(Protocol):
    """
    The speech engines the server calls. Transcription and speech are separate, so either can be
    replaced, for example by a stub in a test.

    --- Arguments ---
    None: an implementation is built with whatever it needs.
    """

    # Transcribe a file on disk
    def transcribe(self, audio_path: str) -> str:
        """
        Return the speech in an audio file.

        --- Arguments ---
        audio_path
            The path of the audio file on disk.

        --- Returns ---
            The transcript.
        """
        ...

    # Speak text as a clip, or None if no voice model is set
    def speak(self, text: str) -> bytes | None:
        """
        Return a WAV clip of the text, or None when speech is not set up.

        --- Arguments ---
        text
            The words to speak.

        --- Returns ---
            The WAV bytes, or None.
        """
        ...

    # Describe the engines for the health check
    def describe(self) -> Dict[str, Any]:
        """
        Say what the engines can do.

        --- Returns ---
            A dictionary for the health check, such as the Whisper model and whether speech works.
        """
        ...


# Speech to text with faster-whisper, loaded on first use
class Transcriber:
    """
    Speech to text with faster-whisper. The model loads on the first transcription.

    --- Arguments ---
    settings
        The voice settings: the Whisper model, device and compute type.

    --- Attributes ---
    settings
        The voice settings this transcriber was built with.
    model
        The loaded faster-whisper model, or None until the first use.
    lock
        Serializes model loading and use, since the server runs requests on threads.
    """

    # Keep the settings; the model waits for its first use
    def __init__(self, settings: VoiceSettings) -> None:
        """Keep the settings; the model loads on first use."""
        self.settings = settings
        self.model: Any = None
        self.lock = threading.Lock()

    # Return the speech in a file, as one line of text
    def transcribe(self, audio_path: str) -> str:
        """
        Return the speech in the file, its segments joined into one line.

        --- Arguments ---
        audio_path
            The path of the audio file on disk.

        --- Returns ---
            The transcript.
        """

        # Load the model on first use, one request at a time
        with self.lock:
            if self.model is None:
                from faster_whisper import WhisperModel  # pyright: ignore[reportMissingImports] (the voice extra)
                self.model = WhisperModel(self.settings.whisper_model,
                                          device=self.settings.whisper_device,
                                          compute_type=self.settings.whisper_compute)

        # Transcribe, skipping silence
        segments, _ = self.model.transcribe(audio_path, vad_filter=True)

        # Join the segments into one line
        return " ".join(segment.text.strip() for segment in segments).strip()


# Text to speech with Piper, loaded on first use
class Speaker:
    """
    Text to speech with Piper. The voice loads on the first clip.

    --- Arguments ---
    model_path
        The Piper voice file (.onnx).

    --- Attributes ---
    model_path
        The voice file this speaker loads.
    voice
        The loaded Piper voice, or None until the first clip.
    lock
        Serializes loading and synthesis, since the server runs requests on threads.
    """

    # Keep the voice file's path; the voice loads on first use
    def __init__(self, model_path: str) -> None:
        """Keep the voice file's path; the voice loads on first use."""
        self.model_path = model_path
        self.voice: Any = None
        self.lock = threading.Lock()

    # Return a WAV clip of the text
    def speak(self, text: str) -> bytes:
        """
        Synthesize the text as a WAV clip.

        --- Arguments ---
        text
            The words to speak.

        --- Returns ---
            The clip as WAV bytes.
        """

        # Load the voice on first use, one clip at a time
        with self.lock:
            if self.voice is None:

                # Package is piper_tts; older releases use piper
                try:
                    from piper_tts import PiperVoice  # pyright: ignore[reportMissingImports] (the voice extra)
                except ImportError:
                    from piper import PiperVoice  # pyright: ignore[reportMissingImports]
                self.voice = PiperVoice.load(self.model_path)

            # Synthesize into an in-memory WAV file
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:

                # Piper 1.3 renamed synthesize to synthesize_wav
                synthesize = getattr(self.voice, "synthesize_wav", None) or self.voice.synthesize
                synthesize(text, wav)

        # Return the clip
        return buffer.getvalue()


# The engines the server uses: Whisper, and Piper when set
class SpeechEngines:
    """
    The two engines behind the server's endpoints, built from the voice settings.

    --- Arguments ---
    settings
        The voice settings, which name the Whisper model and the Piper voice file.

    --- Attributes ---
    settings
        The voice settings the engines were built with.
    transcriber
        The Whisper engine.
    speaker
        The Piper engine, or None when no voice model is set.
    """

    # Build both engines; the models load on first use
    def __init__(self, settings: VoiceSettings) -> None:
        """Build both engines; the models load on first use."""
        self.settings = settings
        self.transcriber = Transcriber(settings=settings)
        self.speaker = Speaker(model_path=settings.tts_model) if settings.tts_model else None

    # Transcribe a file with Whisper
    def transcribe(self, audio_path: str) -> str:
        """
        Return the speech in the file, through the transcriber.

        --- Arguments ---
        audio_path
            The path of the audio file on disk.

        --- Returns ---
            The transcript.
        """

        # Hand the file to Whisper
        return self.transcriber.transcribe(audio_path=audio_path)

    # Speak text with Piper, if a voice is set
    def speak(self, text: str) -> bytes | None:
        """
        Return a WAV clip of the text, or None when no voice model is set.

        --- Arguments ---
        text
            The words to speak.

        --- Returns ---
            The WAV bytes, or None.
        """

        # Speak only when a voice model is set
        return self.speaker.speak(text=text) if self.speaker is not None else None

    # Describe the engines for the health check
    def describe(self) -> Dict[str, Any]:
        """
        Say which models are set up, for the health check.

        --- Returns ---
            The Whisper model name, and whether speech output works.
        """

        # Report the models
        return {"whisper": self.settings.whisper_model, "tts": self.speaker is not None}


# ------------------------------------
# --- Server
# ------------------------------------

# Build the HTTP handler class for some engines
def make_handler(engines: Engines) -> type[BaseHTTPRequestHandler]:
    """
    Return a request handler class that serves /health, /transcribe and /speak with the engines.

    --- Arguments ---
    engines
        The speech engines the handler calls for each request.

    --- Returns ---
        The handler class, to hand to ThreadingHTTPServer.
    """

    # The handler class, which closes over the engines
    class Handler(BaseHTTPRequestHandler):
        """
        Serves the three endpoints. Errors are answered as JSON with a status code.
        """

        # Stay quiet: the bridge logs what matters
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            """
            Drop the request log line.

            --- Arguments ---
            format
                The log format, unused.
            args
                The log arguments, unused.
            """
            return

        # Answer with a JSON body
        def send_json(self, status: int, payload: Dict[str, Any]) -> None:
            """
            Send a JSON response.

            --- Arguments ---
            status
                The HTTP status code.
            payload
                The body, as a dictionary.
            """

            # Encode the body
            body = json.dumps(payload).encode()

            # Send the headers and the body
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        # Read the request body, refusing a huge one
        def read_body(self) -> bytes | None:
            """
            Read the request body, or answer 413 and return None if it is too large.

            --- Returns ---
                The body's bytes, or None after an error answer.
            """

            # Refuse a body above the limit
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > MAX_AUDIO_BYTES:
                self.send_json(413, {"error": "the file is too large"})
                return None

            # Read the body
            return self.rfile.read(length)

        # GET: the health check
        def do_GET(self) -> None:  # noqa: N802
            """
            Answer GET /health with the engines' description, and anything else with 404.
            """

            # Health check
            if self.path == "/health":
                self.send_json(200, {"ok": True, **engines.describe()})
            else:
                self.send_json(404, {"error": "not found"})

        # POST: transcribe or speak
        def do_POST(self) -> None:  # noqa: N802
            """
            Answer POST /transcribe with the transcript, and POST /speak with a WAV clip.
            """

            # Read the body first, so no request is left unread
            body = self.read_body()
            if body is None:
                return

            # Transcribe the uploaded audio
            if self.path == "/transcribe":
                self.transcribe_upload(body=body)

            # Speak the text
            elif self.path == "/speak":
                self.speak_text(body=body)

            # Anything else is not found
            else:
                self.send_json(404, {"error": "not found"})

        # Write the upload to a temporary file and transcribe it
        def transcribe_upload(self, body: bytes) -> None:
            """
            Write the audio to a temporary file, transcribe it, and answer with the text.

            --- Arguments ---
            body
                The uploaded audio's bytes.
            """

            # Choose the file suffix from the upload's type
            suffix = ".ogg"
            content_type = self.headers.get("Content-Type", "")
            for known in AUDIO_SUFFIXES:
                if known.lstrip(".") in content_type:
                    suffix = known
                    break

            # Save the upload where Whisper can read it
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
                handle.write(body)
                path = handle.name

            # Transcribe, and answer; the file is removed either way
            try:
                self.send_json(200, {"text": engines.transcribe(path)})
            except Exception as error:  # noqa: BLE001 (the bridge reports it in the channel)
                self.send_json(500, {"error": str(error)[:300]})
            finally:
                os.unlink(path)

        # Read the text and answer with a WAV clip
        def speak_text(self, body: bytes) -> None:
            """
            Parse the JSON text, speak it, and answer with the WAV clip.

            --- Arguments ---
            body
                The request body, JSON with a "text" key.
            """

            # Read the text from the JSON body
            try:
                text = str(json.loads(body or b"{}").get("text", "")).strip()
            except ValueError:
                self.send_json(400, {"error": "the body is not JSON"})
                return
            if text == "":
                self.send_json(400, {"error": "no text"})
                return

            # Make the clip, capped in length
            try:
                clip = engines.speak(text[:MAX_SPEAK_CHARS])
            except Exception as error:  # noqa: BLE001
                self.send_json(500, {"error": str(error)[:300]})
                return
            if clip is None:
                self.send_json(503, {"error": "no voice model is configured"})
                return

            # Send the clip
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(clip)))
            self.end_headers()
            self.wfile.write(clip)

    # Return the class for the server to use
    return Handler


# Serve the speech endpoints until interrupted
def serve(settings: VoiceSettings, engines: Engines | None = None) -> None:
    """
    Serve the speech endpoints on 127.0.0.1 at the configured port, until interrupted.

    --- Arguments ---
    settings
        The voice settings, which give the port and the models.
    engines
        The engines to serve with; None builds them from the settings.
    """

    # Build the server, with the engines it needs
    server = ThreadingHTTPServer(("127.0.0.1", settings.port),
                                 make_handler(engines or SpeechEngines(settings=settings)))

    # Serve until stopped
    server.serve_forever()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Stubs the engines: no model loads, nothing leaves localhost."""

    # The [voice] table: defaults, and bad values are refused
    settings = parse_voice(section={})
    assert settings.port == 8190 and settings.whisper_model == "small"
    assert settings.tts_model == "" and settings.url == "http://127.0.0.1:8190"
    voiced = parse_voice(section={"whisper_device": "cuda", "tts_model": "v.onnx"})
    assert voiced.tts_model == "v.onnx"
    for bad in ({"port": 80}, {"port": True}, {"whisper_model": 3}, {"timeout_seconds": 0}):
        try:
            parse_voice(section=bad)
            raise AssertionError(f"Expected {bad} to be refused")
        except ValueError:
            pass

    # Which uploads are audio, and what is said aloud
    assert is_audio_file("audio/ogg", "voice-message.ogg") and is_audio_file(None, "note.MP3")
    assert not is_audio_file("image/png", "photo.png")
    assert speakable("See **this** at https://x.example/a now") == "See this at now"
    long_reply = speakable("word " * 400)
    assert long_reply.endswith("word") and len(long_reply) <= SPOKEN_CHARS

    # A stub engine behind the real server, on a free port
    class Stub:
        """A stand-in for the engines: fixed text, and a clip unless the text is "silent"."""

        # Check the file arrived, and give fixed words
        def transcribe(self, audio_path: str) -> str:
            """Return a fixed transcript for an uploaded .ogg file."""
            assert os.path.exists(audio_path) and audio_path.endswith(".ogg")
            return "hello overseer"

        # Give a clip unless asked to be silent
        def speak(self, text: str) -> bytes | None:
            """Return a fake clip, or None for the text "silent"."""
            return None if text == "silent" else b"RIFFstub" + text.encode()

        # Describe the stub
        def describe(self) -> Dict[str, Any]:
            """Describe the stub for the health check."""
            return {"whisper": "stub", "tts": True}

    # Start the server on a free port, in a thread
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Stub()))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:

        # Transcribe and speak through the client
        local = VoiceSettings(port=port, timeout_seconds=10)
        assert transcribe_audio(settings=local, audio=b"ogg-bytes",
                                content_type="audio/ogg") == "hello overseer"
        assert synthesize_speech(settings=local, text="Done.") == b"RIFFstubDone."

        # A reply with no clip is answered 503
        try:
            synthesize_speech(settings=local, text="silent")
            raise AssertionError("Expected a 503 for a reply with no clip")
        except requests.HTTPError as error:
            assert error.response is not None and error.response.status_code == 503

        # The health check reports the stub
        health = requests.get(f"{local.url}/health", timeout=10).json()
        assert health["ok"] and health["whisper"] == "stub"
    finally:

        # Stop the server
        server.shutdown()
        server.server_close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
