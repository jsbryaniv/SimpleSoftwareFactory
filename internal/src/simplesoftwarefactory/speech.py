# Documentation
"""
Speech

Local voice for the platform, on the machine that runs the local model server. A Whisper service
turns a voice message into text, and a Piper service turns a reply into a voice clip. Both run in
one small HTTP server on this machine (scripts/speech_server.py, bound to 127.0.0.1), so no speech
leaves the machine and no paid speech API is used. Voice is off unless platform.toml has a [voice]
table.

The server's endpoints:
- GET  /health      {"ok": true, "whisper": "<model>", "tts": true or false}
- POST /transcribe  the audio file's bytes (Content-Type: the file's type) -> {"text": "..."}
- POST /speak       {"text": "..."} -> the clip, audio/wav

The heavy packages (faster-whisper, piper-tts) are installed with `internal[voice]` and loaded
only when first used, so the rest of the platform never needs them.
"""

# Annotation imports
from __future__ import annotations

# Regular imports
from typing import Any, Dict, Protocol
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

# The most of a reply that is read aloud, in characters; the rest stays text only
SPOKEN_CHARS = 1000

# The most of a request's text the server will speak, and the most audio it will take
MAX_SPEAK_CHARS = 2000
MAX_AUDIO_BYTES = 50 * 1024 * 1024

# Audio file types a Discord attachment may have to count as a voice note
AUDIO_SUFFIXES = (".ogg", ".oga", ".opus", ".mp3", ".wav", ".m4a", ".webm", ".flac")


# ------------------------------------
# --- Data structures
# ------------------------------------

# How the speech server runs, from platform.toml's [voice] table
@dataclass(frozen=True)
class VoiceSettings:
    """
    The local voice service.

    Attributes
    ----------
    port : int
        The port the speech server listens on, on 127.0.0.1.
    whisper_model : str
        The faster-whisper model name or path (small, medium, large-v3-turbo, ...).
    whisper_device : str
        cpu or cuda.
    whisper_compute : str
        The compute type, such as int8 (CPU) or int8_float16 (GPU).
    tts_model : str
        The Piper voice file (an .onnx path). Empty for no speech output (transcription only).
    timeout_seconds : float
        How long the bridge waits for the server.
    """

    port            : int = 8190
    whisper_model   : str = "small"
    whisper_device  : str = "cpu"
    whisper_compute : str = "int8"
    tts_model       : str = ""
    timeout_seconds : float = 120.0

    @property
    def url(self) -> str:
        """The base address the bridge calls."""
        return f"http://127.0.0.1:{self.port}"


# ------------------------------------
# --- Helpers
# ------------------------------------

# Read a [voice] table
def parse_voice(section: Dict[str, Any]) -> VoiceSettings:
    """
    Return the voice settings a [voice] section describes.

    Raises
    ------
    ValueError
        If the port is not a number between 1024 and 65535, or a setting has the wrong type.
    """
    port = section.get("port", 8190)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError(f"[voice] port must be a number from 1024 to 65535, got {port!r}")
    for key in ("whisper_model", "whisper_device", "whisper_compute", "tts_model"):
        if key in section and not isinstance(section[key], str):
            raise ValueError(f"[voice] {key} must be a string")
    timeout = section.get("timeout_seconds", 120.0)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise ValueError("[voice] timeout_seconds must be a positive number")
    return VoiceSettings(
        port=port,
        whisper_model=section.get("whisper_model", "small"),
        whisper_device=section.get("whisper_device", "cpu"),
        whisper_compute=section.get("whisper_compute", "int8"),
        tts_model=section.get("tts_model", ""),
        timeout_seconds=float(timeout),
    )


# Say whether a file is an audio file (a voice note, from Discord)
def is_audio_file(content_type: str | None, filename: str) -> bool:
    """Return True for an audio content type, or an audio file name."""
    if (content_type or "").lower().startswith("audio/"):
        return True
    return filename.lower().endswith(AUDIO_SUFFIXES)


# Turn a reply into plain text for the voice: links and markup are not read aloud
def speakable(text: str, limit: int = SPOKEN_CHARS) -> str:
    """Return the reply as plain words, cut at a word boundary to the limit."""
    plain = re.sub(r"https?://\S+", "", text)
    plain = re.sub(r"[*_`#>|\[\]]+", "", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) <= limit:
        return plain
    cut = plain[:limit]
    return cut.rsplit(" ", 1)[0] if " " in cut else cut


# ------------------------------------
# --- Client (the bridge's side)
# ------------------------------------

# Transcribe an audio file's bytes with the speech server
def transcribe_audio(settings: VoiceSettings, audio: bytes, content_type: str) -> str:
    """Return the words in an audio file, transcribed by the local server. Raises on failure."""
    response = requests.post(f"{settings.url}/transcribe", data=audio,
                             headers={"Content-Type": content_type or "audio/ogg"},
                             timeout=settings.timeout_seconds)
    response.raise_for_status()
    return str(response.json()["text"]).strip()


# Turn text into a voice clip with the speech server
def synthesize_speech(settings: VoiceSettings, text: str) -> bytes:
    """Return a WAV clip of the text, made by the local server. Raises on failure."""
    response = requests.post(f"{settings.url}/speak", json={"text": text[:MAX_SPEAK_CHARS]},
                             timeout=settings.timeout_seconds)
    response.raise_for_status()
    return response.content


# ------------------------------------
# --- Engines (the server's side)
# ------------------------------------

# What the server needs from an engine: transcribe a file, or speak text
class Engines(Protocol):
    """The speech engines the server calls."""

    def transcribe(self, audio_path: str) -> str: ...
    def speak(self, text: str) -> bytes | None: ...
    def describe(self) -> Dict[str, Any]: ...


# Whisper, through faster-whisper, loaded on first use
class Transcriber:
    """Speech to text with faster-whisper."""

    def __init__(self, settings: VoiceSettings):
        self.settings = settings
        self.model: Any = None
        self.lock = threading.Lock()

    def transcribe(self, audio_path: str) -> str:
        """Return the speech in the file, joined into one line."""
        with self.lock:
            if self.model is None:
                from faster_whisper import WhisperModel
                self.model = WhisperModel(self.settings.whisper_model,
                                          device=self.settings.whisper_device,
                                          compute_type=self.settings.whisper_compute)
        segments, _ = self.model.transcribe(audio_path, vad_filter=True)
        return " ".join(segment.text.strip() for segment in segments).strip()


# Piper, loaded on first use: a WAV clip of the text
class Speaker:
    """Text to speech with Piper."""

    def __init__(self, model_path: str):
        self.model_path = model_path
        self.voice: Any = None
        self.lock = threading.Lock()

    def speak(self, text: str) -> bytes:
        """Return a WAV clip of the text."""
        with self.lock:
            if self.voice is None:
                # The package is piper_tts now; piper is the name older releases used
                try:
                    from piper_tts import PiperVoice
                except ImportError:
                    from piper import PiperVoice
                self.voice = PiperVoice.load(self.model_path)
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:
                # Piper 1.3 renamed synthesize to synthesize_wav; both take a wave writer
                synthesize = getattr(self.voice, "synthesize_wav", None) or self.voice.synthesize
                synthesize(text, wav)
            return buffer.getvalue()


# The engines the server uses: Whisper always; Piper only when a voice model is configured
class SpeechEngines:
    """The two engines behind the server's endpoints."""

    def __init__(self, settings: VoiceSettings):
        self.settings = settings
        self.transcriber = Transcriber(settings=settings)
        self.speaker = Speaker(model_path=settings.tts_model) if settings.tts_model else None

    def transcribe(self, audio_path: str) -> str:
        """Return the speech in the file."""
        return self.transcriber.transcribe(audio_path=audio_path)

    def speak(self, text: str) -> bytes | None:
        """Return a WAV clip, or None if no voice model is configured."""
        return self.speaker.speak(text=text) if self.speaker is not None else None

    def describe(self) -> Dict[str, Any]:
        """Say what the server can do, for its health check."""
        return {"whisper": self.settings.whisper_model, "tts": self.speaker is not None}


# Build the HTTP handler class for some engines
def make_handler(engines: Engines) -> type[BaseHTTPRequestHandler]:
    """Return a request handler class that serves the three endpoints with the given engines."""

    class Handler(BaseHTTPRequestHandler):
        """Serves /health, /transcribe and /speak."""

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Quiet: the bridge logs what matters

        def send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def read_body(self) -> bytes | None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > MAX_AUDIO_BYTES:
                self.send_json(413, {"error": "the file is too large"})
                return None
            return self.rfile.read(length)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self.send_json(200, {"ok": True, **engines.describe()})
            else:
                self.send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            body = self.read_body()
            if body is None:
                return
            if self.path == "/transcribe":
                suffix = ".ogg"
                content_type = self.headers.get("Content-Type", "")
                for known in AUDIO_SUFFIXES:
                    if known.lstrip(".") in content_type:
                        suffix = known
                        break
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
                    handle.write(body)
                    path = handle.name
                try:
                    self.send_json(200, {"text": engines.transcribe(path)})
                except Exception as error:  # Reported to the bridge, which tells the channel
                    self.send_json(500, {"error": str(error)[:300]})
                finally:
                    os.unlink(path)
            elif self.path == "/speak":
                try:
                    text = str(json.loads(body or b"{}").get("text", "")).strip()
                except ValueError:
                    self.send_json(400, {"error": "the body is not JSON"})
                    return
                if text == "":
                    self.send_json(400, {"error": "no text"})
                    return
                try:
                    clip = engines.speak(text[:MAX_SPEAK_CHARS])
                except Exception as error:
                    self.send_json(500, {"error": str(error)[:300]})
                    return
                if clip is None:
                    self.send_json(503, {"error": "no voice model is configured"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(clip)))
                self.end_headers()
                self.wfile.write(clip)
            else:
                self.send_json(404, {"error": "not found"})

    return Handler


# Start the server and serve until stopped
def serve(settings: VoiceSettings, engines: Engines | None = None) -> None:
    """Serve the speech endpoints on 127.0.0.1 at the configured port, until interrupted."""
    server = ThreadingHTTPServer(("127.0.0.1", settings.port),
                                 make_handler(engines or SpeechEngines(settings=settings)))
    server.serve_forever()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Stubs the engines: no model is loaded, nothing leaves localhost."""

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

    # A stub engine behind the real server, on an ephemeral port: transcribe and speak round-trip
    class Stub:
        def transcribe(self, audio_path: str) -> str:
            assert os.path.exists(audio_path) and audio_path.endswith(".ogg")
            return "hello overseer"

        def speak(self, text: str) -> bytes | None:
            return None if text == "silent" else b"RIFFstub" + text.encode()

        def describe(self) -> Dict[str, Any]:
            return {"whisper": "stub", "tts": True}

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Stub()))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        local = VoiceSettings(port=port, timeout_seconds=10)
        assert transcribe_audio(settings=local, audio=b"ogg-bytes",
                                content_type="audio/ogg") == "hello overseer"
        assert synthesize_speech(settings=local, text="Done.") == b"RIFFstubDone."
        try:
            synthesize_speech(settings=local, text="silent")
            raise AssertionError("Expected a 503 for a reply with no clip")
        except requests.HTTPError as error:
            assert error.response is not None and error.response.status_code == 503
        health = requests.get(f"{local.url}/health", timeout=10).json()
        assert health["ok"] and health["whisper"] == "stub"
    finally:
        server.shutdown()
        server.server_close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
