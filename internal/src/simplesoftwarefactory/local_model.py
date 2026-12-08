# Documentation
"""
Local Model

A local model server this machine runs for the platform, set up in platform.toml's optional
[model_server] section: llama.cpp (or any server image that takes llama.cpp's arguments) in
Docker, on the GPU, serving one model to agents over the OpenAI API. scripts/install_services.py
starts it as a service, and the registry turns it into a local account (accounts.py) named after
it, the default for `billing = "local"`, so the server and Qwen Code always agree on its context
window.

    [model_server]
    name = "gpu-box"                    # The account members run on: billing = "local"
    description = "llama.cpp, Qwen3 30B-A3B Q4_K_M"
    image = "ghcr.io/ggml-org/llama.cpp:server-cuda"   # Pin a digest to keep it stable
    model_dir = "~/models/qwen3"        # Downloaded once beforehand; mounted read-only
    model_file = "Qwen3-30B-A3B-Q4_K_M.gguf"
    context = 131072                    # The longest request, in tokens: what the GPU holds
    arguments = "-ngl 99 --parallel 1 -fa on --jinja"   # Optional: more server arguments
    port = 8000                         # Optional: its port on this machine

The platform adds the arguments that must agree with the rest of it: the model file, the context
window, the name agents ask for (MODEL_NAME), and the address. Agents' containers reach the
server by its container's name on the workers' Docker network; processes on the machine itself
(managers, the health check) through the published port. With `--parallel 1` one request gets
the whole window and a second waits for it, rather than splitting the window.

Measure the window on the real GPU: load the server with a candidate -c, check its memory use
(nvidia-smi), and leave a little headroom.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict

# Regular imports
from pathlib import Path
from dataclasses import dataclass


# ------------------------------------
# --- Constants
# ------------------------------------

# The server's container, and the name it serves its model under
MODEL_CONTAINER = "ssf-local-model"
MODEL_NAME      = "local"

# Its port on this machine when platform.toml sets none
DEFAULT_PORT = 8000

# Keys the [model_server] section may set, and those it must
SERVER_KEYS   = ("name", "description", "image", "model_dir", "model_file", "context",
                 "arguments", "port")
REQUIRED_KEYS = ("name", "image", "model_dir", "model_file", "context")


# ------------------------------------
# --- Data structures
# ------------------------------------

# A local model server this machine runs
@dataclass(frozen=True)
class ModelServer:
    """
    A local model server, from platform.toml's [model_server] section.

    Attributes
    ----------
    name : str
        Its account's name (accounts.py), and how it is named in pings.
    description : str
        What it runs, for its service's description.
    image : str
        The server's Docker image.
    model_dir : Path
        The folder holding the model files, mounted read-only at /models.
    model_file : str
        The model file to load, in model_dir (the first split, for a split model).
    context : int
        The longest request it serves, in tokens.
    arguments : str
        More server arguments, such as GPU layers and flash attention.
    port : int
        Its port on this machine.
    """

    name        : str
    description : str
    image       : str
    model_dir   : Path
    model_file  : str
    context     : int
    arguments   : str = ""
    port        : int = DEFAULT_PORT

    def get_url(self) -> str:
        """Return the address agents' containers reach it at, on the workers' network."""
        return f"http://{MODEL_CONTAINER}:{self.port}/v1"

    def get_host_url(self) -> str:
        """Return the address processes on this machine reach it at."""
        return f"http://127.0.0.1:{self.port}/v1"

    def get_server_arguments(self) -> str:
        """Return the server's full arguments: the configured ones, then the model file, the
        window, the served name and the address, which must agree with the platform."""
        own = self.arguments.strip()
        return (f"{own + ' ' if own else ''}-m /models/{self.model_file} -c {self.context} "
                f"--alias {MODEL_NAME} --host 0.0.0.0 --port {self.port}")


# ------------------------------------
# --- Functions
# ------------------------------------

# Build the model server from platform.toml's section
def parse_model_server(section: Dict[str, Any]) -> ModelServer:
    """
    Return the model server a [model_server] section describes.

    Raises
    ------
    ValueError
        If a key is unknown or a required one is missing.
    """
    unknown = [key for key in section if key not in SERVER_KEYS]
    if len(unknown) > 0:
        raise ValueError(f"[model_server]: unknown keys {unknown}. "
                         f"Known keys: {list(SERVER_KEYS)}")
    missing = [key for key in REQUIRED_KEYS if key not in section]
    if len(missing) > 0:
        raise ValueError(f"[model_server] needs {missing}.")
    server = ModelServer(
        name=str(section["name"]),
        description=str(section.get("description", section["model_file"])),
        image=str(section["image"]),
        model_dir=Path(str(section["model_dir"])).expanduser(),
        model_file=str(section["model_file"]),
        context=int(section["context"]),
        arguments=str(section.get("arguments", "")),
        port=int(section.get("port", DEFAULT_PORT)),
    )
    return server


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # A server parses, and is started with the window and the name agents use, on its port
    server = parse_model_server(section={
        "name": "gpu-box", "image": "llama:server", "model_dir": "~/models/m",
        "model_file": "m.gguf", "context": 131072, "arguments": "-ngl 99 --jinja"})
    arguments = server.get_server_arguments()
    assert arguments.startswith("-ngl 99 --jinja -m /models/m.gguf ")
    assert f"-c 131072 --alias {MODEL_NAME} " in arguments
    assert arguments.endswith(f"--port {DEFAULT_PORT}")
    assert server.model_dir.is_absolute() and server.description == "m.gguf"
    assert server.get_url() == f"http://{MODEL_CONTAINER}:{DEFAULT_PORT}/v1"
    assert "127.0.0.1" in server.get_host_url()

    # Unknown and missing keys are refused
    for section, expected in (({"name": "x", "colour": 1}, "unknown"), ({"name": "x"}, "needs")):
        try:
            parse_model_server(section=section)
            raise AssertionError(f"Expected {section} to raise")
        except ValueError as error:
            assert expected in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
