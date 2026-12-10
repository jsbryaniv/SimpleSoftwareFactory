# Documentation
"""
Install Services

Installs the platform on a Linux machine as systemd user units:
- a timer that runs `scripts/dispatch.py cycle` every 15 minutes. The dispatcher itself
  decides whether it is inside working hours, so the timer can fire around the clock.
- a sync timer (`ssf-sync`) that runs `scripts/dispatch.py sync` every 2 minutes: the review pass
  only, no worker and no self-update, so the board follows pull request changes quickly.
- the Discord bridge (`scripts/discord_bridge.py`), always running and restarted if it exits.
- the local model server, if platform.toml has a [model_server] (local_model.py): its image in
  Docker serving the model on the GPU, around the clock. It listens on localhost, and on the
  ssf-local Docker network for local workers' containers (agents/qwen_code.py). It is
  restarted only when its unit changes, since loading takes a minute or two.
- the search server: SearXNG in Docker, a free metasearch engine with no API key, on the same
  network, behind the workers' `search` command.
- the checks' proxy: tinyproxy in Docker (checks_proxy.Dockerfile), on the default bridge and on
  ssf-checks, an internal Docker network with no other way out. A check with network
  "registries" (checks.py) joins ssf-checks and reaches only the hosts in the proxy's filter:
  package registries, plus that check's extra_domains while it runs.

It writes the unit files to ~/.config/systemd/user/, reloads systemd, and (re)starts them. Every
service gets the config folder (settings.CONFIG_DIR) in SSF_CONFIG. Both the timer's service and
the bridge start agents in their own processes, so they use KillMode=process to let agents
outlive them. The timer's cycle deploys new platform code itself (self_update.py), and reruns
this installer when it changes. Running it by hand is safe too and restarts the bridge. The
timer always runs: to stop card work, pause it (board_cli.py pause), which survives reboots,
rather than stopping the timer.

Run once after cloning, creating .venv and the config folder (scripts/setup.py):
    python scripts/install_services.py           # install and start
    python scripts/install_services.py --print   # only show the unit files

Afterwards, so the timer runs while you are logged out:
    sudo loginctl enable-linger $USER
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import os
import sys
import shutil
import secrets
import argparse
import subprocess
from pathlib import Path

# Local imports
from simplesoftwarefactory.state import STATE_HOME
from simplesoftwarefactory.settings import CONFIG_DIR, REPO_ROOT
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.self_update import SELF_UPDATE_VARIABLE
from simplesoftwarefactory.agents.qwen_code import NETWORK, SEARCH_CONTAINER
from simplesoftwarefactory.local_model import MODEL_CONTAINER, ModelServer
from simplesoftwarefactory.checks import CHECKS_NETWORK, PROXY_CONTAINER, PROXY_DIR
from simplesoftwarefactory.checks import PROXY_DOCKERFILE
from simplesoftwarefactory.checks import PROXY_IMAGE, write_proxy_config


# ------------------------------------
# --- Constants
# ------------------------------------

# Unit names and location
UNIT_NAME = "ssf-dispatch"
SYNC_UNIT_NAME = "ssf-sync"
BRIDGE_UNIT_NAME = "ssf-discord"
LLM_UNIT_NAME = "ssf-local-model"
SPEECH_UNIT_NAME = "ssf-speech"
SEARCH_UNIT_NAME = "ssf-search"
PROXY_UNIT_NAME  = "ssf-checks-proxy"
UNIT_DIR = Path.home() / ".config" / "systemd" / "user"

# The search server: pinned, with its settings (and secret key) kept in the state directory
SEARCH_IMAGE    = "searxng/searxng:2026.11.20-cd6d28091"
SEARCH_SETTINGS = STATE_HOME / "simplesoftwarefactory" / "searxng" / "settings.yml"
SEARCH_SETTINGS_TEMPLATE = """\
use_default_settings: true
server:
  secret_key: "{secret}"
  limiter: false
  image_proxy: false
search:
  formats: [html, json]
"""

# Timer unit: every 15 minutes, on the quarter hour
TIMER_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory dispatcher, every 15 minutes

[Timer]
OnCalendar=*:0/15
Persistent=false

[Install]
WantedBy=timers.target
"""

# Speech server unit, present only with a [voice] table
SPEECH_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory local voice (Whisper in, Piper out)
After=network-online.target

[Service]
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SSF_CONFIG={config_dir}
ExecStart={python} {repo_root}/scripts/speech_server.py
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
"""

# Sync timer: every 2 minutes, all day, so an approval or merge shows on the board within about
# 2 minutes. It runs only the review pass (dispatch.py sync): no worker, no self-update.
SYNC_TIMER_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory board sync, every 2 minutes

[Timer]
OnCalendar=*:0/2
Persistent=false

[Install]
WantedBy=timers.target
"""

# Sync service unit: one review pass
SYNC_SERVICE_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory board sync

[Service]
Type=oneshot
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SSF_CONFIG={config_dir}
ExecStart={python} {repo_root}/scripts/dispatch.py sync
KillMode=process
"""

# The line that turns on self-update in the cycle's unit ([dispatcher] self_update)
SELF_UPDATE_LINE = f"Environment={SELF_UPDATE_VARIABLE}=1\n"

# Service unit: one cycle
SERVICE_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory dispatcher cycle

[Service]
Type=oneshot
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SSF_CONFIG={config_dir}
{self_update}ExecStart={python} {repo_root}/scripts/dispatch.py cycle
KillMode=process
"""

# Bridge service unit: always running
BRIDGE_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory Discord bridge
After=network-online.target

[Service]
Type=simple
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SSF_CONFIG={config_dir}
Environment=PYTHONUNBUFFERED=1
ExecStart={python} {repo_root}/scripts/discord_bridge.py
Restart=always
RestartSec=30
KillMode=process

[Install]
WantedBy=default.target
"""

# Local model service: the container runs in the foreground so systemd restarts it if it dies.
# The model is downloaded once beforehand, so the server runs offline.
LLM_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory local model server ({description})
After=docker.service network-online.target

[Service]
Type=simple
ExecStartPre=-/usr/bin/docker rm -f {container}
ExecStartPre=/bin/sh -c '/usr/bin/docker network inspect {network} >/dev/null 2>&1 \\
    || /usr/bin/docker network create {network}'
ExecStart=/usr/bin/docker run --rm --name {container} --gpus all -p 127.0.0.1:{port}:{port} \\
    -v {model_dir}:/models:ro {image} {arguments}
ExecStartPost=/bin/sh -c 'sleep 5; /usr/bin/docker network connect {network} {container}'
ExecStop=/usr/bin/docker stop {container}
Restart=always
RestartSec=30
TimeoutStartSec=120

[Install]
WantedBy=default.target
"""

# Search service: SearXNG on the workers' network only (nothing is published on the host)
SEARCH_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory search server (SearXNG)
After=docker.service network-online.target

[Service]
Type=simple
ExecStartPre=-/usr/bin/docker rm -f {container}
ExecStartPre=/bin/sh -c '/usr/bin/docker network inspect {network} >/dev/null 2>&1 \\
    || /usr/bin/docker network create {network}'
ExecStart=/usr/bin/docker run --rm --name {container} --network {network} \\
    -v {settings}:/etc/searxng/settings.yml:ro {image}
ExecStop=/usr/bin/docker stop {container}
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
"""


# The checks' proxy: on the default bridge (its way out) and on the internal checks network
PROXY_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory checks proxy (tinyproxy, package registries only)
After=docker.service network-online.target

[Service]
Type=simple
ExecStartPre=-/usr/bin/docker rm -f {container}
ExecStartPre=/bin/sh -c '/usr/bin/docker network inspect {network} >/dev/null 2>&1 || \\
  /usr/bin/docker network create --internal {network}'
ExecStartPre=/usr/bin/docker build -q -t {image} -f {dockerfile} {context}
ExecStart=/usr/bin/docker run --rm --name {container} -v {config}:/etc/ssf-proxy:ro {image}
ExecStartPost=/bin/sh -c 'sleep 3; /usr/bin/docker network connect {network} {container}'
ExecStop=/usr/bin/docker stop {container}
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
"""


# ------------------------------------
# --- Functions
# ------------------------------------

# Build the PATH the service runs with, so it can find claude (and qwen, for Qwen managers)
def build_service_path() -> str:
    """Return a PATH containing the claude command's folder, qwen's (if installed, which only
    Qwen Code managers need) and the standard system folders."""

    # Find claude, and qwen if it is installed
    claude_path = shutil.which("claude")
    if claude_path is None:
        raise SystemExit("Cannot find `claude`. Install Claude Code and log in first.")
    qwen_path = shutil.which("qwen") or str(Path.home() / ".local" / "bin" / "qwen")

    # Assemble PATH
    folders = [str(Path(claude_path).parent)]
    if Path(qwen_path).exists():
        folders.append(str(Path(qwen_path).parent))
    folders += ["/usr/local/bin", "/usr/bin", "/bin"]
    path = ":".join(dict.fromkeys(folders))

    # Return output
    return path


# Render the local model server's unit
def render_model_unit(server: ModelServer) -> str:
    """Return the systemd unit that runs the model server from platform.toml."""
    return LLM_TEMPLATE.format(
        description=server.description,
        container=MODEL_CONTAINER,
        network=NETWORK,
        port=server.port,
        model_dir=server.model_dir,
        image=server.image,
        arguments=server.get_server_arguments(),
    )


# Write the unit files and start the timer
def install(*, print_only: bool) -> None:
    """Write the systemd user units and enable the timer (or only print them)."""

    # Render units
    registry = load_registry()
    service = SERVICE_TEMPLATE.format(
        repo_root=REPO_ROOT,
        path=build_service_path(),
        config_dir=CONFIG_DIR,
        python=sys.executable,
        self_update=SELF_UPDATE_LINE if registry.dispatcher.self_update else "",
    )
    timer = TIMER_TEMPLATE
    sync_service = SYNC_SERVICE_TEMPLATE.format(
        repo_root=REPO_ROOT,
        path=build_service_path(),
        config_dir=CONFIG_DIR,
        python=sys.executable,
    )
    bridge = BRIDGE_TEMPLATE.format(
        repo_root=REPO_ROOT,
        path=build_service_path(),
        config_dir=CONFIG_DIR,
        python=sys.executable,
    )
    server = registry.model_server
    llm = render_model_unit(server=server) if server is not None else None
    # The speech unit's text, when there is a [voice] table
    speech = SPEECH_TEMPLATE.format(
        repo_root=REPO_ROOT,
        path=build_service_path(),
        config_dir=CONFIG_DIR,
        python=sys.executable,
    ) if registry.voice is not None else None
    search =SEARCH_TEMPLATE.format(
        container=SEARCH_CONTAINER,
        network=NETWORK,
        settings=SEARCH_SETTINGS,
        image=SEARCH_IMAGE,
    )

    proxy = PROXY_TEMPLATE.format(
        container=PROXY_CONTAINER,
        network=CHECKS_NETWORK,
        image=PROXY_IMAGE,
        dockerfile=PROXY_DOCKERFILE,
        context=PROXY_DOCKERFILE.parent,
        config=PROXY_DIR,
    )

    # Print only
    if print_only:
        print(f"# {UNIT_NAME}.service\n{service}\n# {UNIT_NAME}.timer\n{timer}")
        print(f"# {SYNC_UNIT_NAME}.service\n{sync_service}\n# {SYNC_UNIT_NAME}.timer\n"
              f"{SYNC_TIMER_TEMPLATE}")
        print(f"# {BRIDGE_UNIT_NAME}.service\n{bridge}")
        if llm is not None:
            print(f"# {LLM_UNIT_NAME}.service\n{llm}")
        if speech is not None:
            print(f"# {SPEECH_UNIT_NAME}.service\n{speech}")
        print(f"# {SEARCH_UNIT_NAME}.service\n{search}")
        print(f"# {PROXY_UNIT_NAME}.service\n{proxy}")
        return

    # Check platform
    if shutil.which("systemctl") is None:
        raise SystemExit("systemctl not found: this installer is for Linux with systemd.")

    # Write units
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    (UNIT_DIR / f"{UNIT_NAME}.service").write_text(service)
    (UNIT_DIR / f"{UNIT_NAME}.timer").write_text(timer)
    (UNIT_DIR / f"{SYNC_UNIT_NAME}.service").write_text(sync_service)
    (UNIT_DIR / f"{SYNC_UNIT_NAME}.timer").write_text(SYNC_TIMER_TEMPLATE)
    (UNIT_DIR / f"{BRIDGE_UNIT_NAME}.service").write_text(bridge)
    llm_path = UNIT_DIR / f"{LLM_UNIT_NAME}.service"
    llm_changed = llm is not None and (not llm_path.exists() or llm_path.read_text() != llm)
    if llm is not None:
        llm_path.write_text(llm)
    elif llm_path.exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", llm_path.name], check=False)
        llm_path.unlink()
    # Write the speech unit when it is wanted, and remove it when it is not
    speech_path = UNIT_DIR / f"{SPEECH_UNIT_NAME}.service"
    speech_changed = speech is not None and (not speech_path.exists()
                                             or speech_path.read_text() != speech)
    if speech is not None:
        speech_path.write_text(speech)
    elif speech_path.exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", speech_path.name], check=False)
        speech_path.unlink()
    (UNIT_DIR / f"{SEARCH_UNIT_NAME}.service").write_text(search)
    if not SEARCH_SETTINGS.exists():
        SEARCH_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SEARCH_SETTINGS.write_text(SEARCH_SETTINGS_TEMPLATE.format(secret=secrets.token_hex(32)))
    (UNIT_DIR / f"{PROXY_UNIT_NAME}.service").write_text(proxy)
    write_proxy_config()

    # Reload and start
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", f"{UNIT_NAME}.timer"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", f"{SYNC_UNIT_NAME}.timer"],
                   check=True)
    subprocess.run(["systemctl", "--user", "enable", f"{BRIDGE_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", f"{BRIDGE_UNIT_NAME}.service"], check=True)
    if llm is not None:
        subprocess.run(["systemctl", "--user", "enable", "--now", f"{LLM_UNIT_NAME}.service"],
                       check=True)
    if llm_changed:
        subprocess.run(["systemctl", "--user", "restart", f"{LLM_UNIT_NAME}.service"], check=True)
    # Start the speech unit, and restart it when its text changed
    if speech is not None:
        subprocess.run(["systemctl", "--user", "enable", "--now", f"{SPEECH_UNIT_NAME}.service"],
                       check=True)
    if speech_changed:
        subprocess.run(["systemctl", "--user", "restart", f"{SPEECH_UNIT_NAME}.service"],
                       check=True)
    subprocess.run(["systemctl", "--user", "enable", f"{SEARCH_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", f"{SEARCH_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "enable", f"{PROXY_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", f"{PROXY_UNIT_NAME}.service"], check=True)
    model_unit = f"{LLM_UNIT_NAME}.service, " if llm is not None else ""
    print(f"Installed and started {UNIT_NAME}.timer, {BRIDGE_UNIT_NAME}.service, {model_unit}"
          f"{SEARCH_UNIT_NAME}.service and {PROXY_UNIT_NAME}.service in {UNIT_DIR}")
    print(f"Next: sudo loginctl enable-linger {os.environ.get('USER', '$USER')}")

    # Done
    return


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Parse arguments
    parser = argparse.ArgumentParser(
        description="Install the dispatcher timer, Discord bridge, local model and search.")
    parser.add_argument("--print", dest="print_only", action="store_true", help="Only print units.")
    arguments = parser.parse_args()

    # Install
    install(print_only=arguments.print_only)

    # Done
    return

# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test: the units render; installing needs systemd."""

    # The model server's unit runs its image with its files and arguments, on its port
    server = ModelServer(name="gpu-box", description="test model", image="llama:server",
                         model_dir=Path("/models/m"), model_file="m.gguf", context=8192, port=8123)
    unit = render_model_unit(server=server)
    assert "-v /models/m:/models:ro llama:server " in unit and "-p 127.0.0.1:8123:8123" in unit
    assert server.get_server_arguments() in unit and "(test model)" in unit

    # The platform's services get the config folder
    rendered = SERVICE_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c", python="py",
                                       self_update="")
    assert "Environment=SSF_CONFIG=/c" in rendered and "SELF_UPDATE" not in rendered
    updating = SERVICE_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c", python="py",
                                       self_update=SELF_UPDATE_LINE)
    assert f"Environment={SELF_UPDATE_VARIABLE}=1\nExecStart=" in updating

    # The speech unit serves the speech server with the config folder, and restarts when it fails
    speaking = SPEECH_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c", python="py")
    assert "ExecStart=py /r/scripts/speech_server.py" in speaking and "Restart=always" in speaking
    assert SPEECH_UNIT_NAME == "ssf-speech"

    # The sync unit runs only the review pass, on its own timer every 2 minutes, never self-update
    syncing = SYNC_SERVICE_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c",
                                           python="py")
    assert "ExecStart=py /r/scripts/dispatch.py sync" in syncing and "SELF_UPDATE" not in syncing
    assert "OnCalendar=*:0/2" in SYNC_TIMER_TEMPLATE and SYNC_UNIT_NAME == "ssf-sync"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
