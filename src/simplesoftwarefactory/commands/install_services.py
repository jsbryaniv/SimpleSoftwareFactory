# Documentation
"""
Install Services

Installs the platform on a Linux machine as systemd user units:
- a timer that runs `commands.dispatch cycle` every 15 minutes. The dispatcher itself
  decides whether it is inside working hours, so the timer can fire around the clock.
- a sync timer (`simplesf-sync`) that runs `commands.dispatch sync` every 2 minutes: the review pass
  only, no worker and no self-update, so the board follows pull request changes quickly.
- the chat bridge (`commands.chat`), always running and restarted if it exits.
- the platform's own pages (`commands.pages`): the pages the owner reviews finished work on, always
  running, unless the chat is the web one, whose bridge serves them itself.
- the local model server, if config.toml has a [model_server] (local_model.py): its image in
  Docker serving the model on the GPU, around the clock. It listens on localhost, and on the
  simplesf-local Docker network for local workers' containers (agents/qwen_code.py). It is
  restarted only when its unit changes, since loading takes a minute or two.
- the local voice service, if config.toml has a [voice] table (speech.py): Whisper turns voice notes into text and
  Piper speaks replies, both on this machine, on 127.0.0.1. Restarted on a platform update, like the pages.
- the search server: SearXNG in Docker, a free metasearch engine with no API key, on the same
  network, behind the workers' `search` command.
- the checks' proxy: tinyproxy in Docker (checks_proxy.Dockerfile), on the default bridge and on
  simplesf-checks, an internal Docker network with no other way out. A check with network
  "registries" (checks.py) joins simplesf-checks and reaches only the hosts in the proxy's filter:
  package registries, plus that check's extra_domains while it runs.

It writes the unit files to ~/.config/systemd/user/, reloads systemd, and (re)starts them. Every
service gets the config folder (settings.CONFIG_DIR) in SIMPLESF_CONFIG. Both the timer's service and
the bridge start agents in their own processes, so they use KillMode=process to let agents
outlive them. The timer's cycle deploys new platform code itself (self_update.py): it restarts the
bridge and the pages in the new code, and reruns this installer when it changes. Running it by
hand is safe too and restarts them. The timer always runs: to stop card work, pause it (the board
command's `pause`), which survives reboots, rather than stopping the timer.

Run once after cloning, creating .venv and the config folder (`commands.setup`):
    python -m simplesoftwarefactory.commands.install_services           # install and start
    python -m simplesoftwarefactory.commands.install_services --print   # only show the unit files

Afterwards, so the timer runs while you are logged out:
    sudo loginctl enable-linger $USER
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Sequence

# Regular imports
import os
import sys
import shutil
import secrets
import argparse
import subprocess
from pathlib import Path

# Local imports
from simplesoftwarefactory.folders import CLONE_ROOT, CONFIG_PATH, STATE_DIR
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.self_update import RESTART_UNITS, SELF_UPDATE_VARIABLE
from simplesoftwarefactory.agents.engines.qwen_code.core import NETWORK, SEARCH_CONTAINER
from simplesoftwarefactory.local_model import MODEL_CONTAINER, ModelServer
from simplesoftwarefactory.checks.engines.docker import CHECKS_NETWORK, PROXY_CONTAINER, PROXY_DIR
from simplesoftwarefactory.checks.engines.docker import PROXY_DOCKERFILE
from simplesoftwarefactory.checks.engines.docker import PROXY_IMAGE, write_proxy_config


# ------------------------------------
# --- Constants
# ------------------------------------

# Unit names and location
UNIT_NAME = "simplesf-dispatch"
SYNC_UNIT_NAME = "simplesf-sync"
BACKUP_UNIT_NAME = "simplesf-backup"
BRIDGE_UNIT_NAME = "simplesf-discord"
PAGES_UNIT_NAME = "simplesf-pages"
LLM_UNIT_NAME = "simplesf-local-model"
SPEECH_UNIT_NAME = "simplesf-speech"
SEARCH_UNIT_NAME = "simplesf-search"
PROXY_UNIT_NAME  = "simplesf-checks-proxy"
UNIT_DIR = Path.home() / ".config" / "systemd" / "user"

# The search server: pinned, with its settings (and secret key) kept in the state directory
SEARCH_IMAGE    = "searxng/searxng:2026.11.20-cd6d28091"
SEARCH_SETTINGS = STATE_DIR / "searxng" / "settings.yml"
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

# Sync timer: every 2 minutes, all day, so an approval or merge shows on the board within about
# 2 minutes. It runs only the review pass (`dispatch sync`): no worker, no self-update.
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
Environment=SIMPLESF_CONFIG={config_dir}
ExecStart={python} -m simplesoftwarefactory.commands.dispatch sync
KillMode=process
"""

# Backup timer: once a day. Persistent catches up a run the machine missed while it was off, so a copy is never more
# than about a day old. It is installed only when config.toml has a [backup] folder (backup.py).
BACKUP_TIMER_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory state and reviews backup, daily

[Timer]
OnCalendar=*-*-* 03:30
Persistent=true

[Install]
WantedBy=timers.target
"""

# Backup service unit: one copy of the state database and the reviews into the configured folder
BACKUP_SERVICE_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory state and reviews backup

[Service]
Type=oneshot
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SIMPLESF_CONFIG={config_dir}
ExecStart={python} -m simplesoftwarefactory.commands.backup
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
Environment=SIMPLESF_CONFIG={config_dir}
{self_update}ExecStart={python} -m simplesoftwarefactory.commands.dispatch cycle
KillMode=process
"""

# Bridge service unit: always running
BRIDGE_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory chat bridge
After=network-online.target

[Service]
Type=simple
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SIMPLESF_CONFIG={config_dir}
Environment=PYTHONUNBUFFERED=1
ExecStart={python} -m simplesoftwarefactory.commands.chat
Restart=always
RestartSec=30
KillMode=process

[Install]
WantedBy=default.target
"""

# Pages service unit: always running. It starts no agents, so it needs no KillMode of its own.
PAGES_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory pages
After=network-online.target

[Service]
Type=simple
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SIMPLESF_CONFIG={config_dir}
Environment=PYTHONUNBUFFERED=1
ExecStart={python} -m simplesoftwarefactory.commands.pages
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
"""

# The voice service's unit, present only with a [voice] table: it runs the platform's speech code
SPEECH_TEMPLATE = """\
[Unit]
Description=SimpleSoftwareFactory local voice (Whisper in, Piper out)
After=network-online.target

[Service]
Type=simple
WorkingDirectory={repo_root}
Environment=PATH={path}
Environment=SIMPLESF_CONFIG={config_dir}
Environment=PYTHONUNBUFFERED=1
ExecStart={python} -m simplesoftwarefactory.commands.speech
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
"""

# The chat engine whose bridge serves the platform's pages itself
CHAT_ENGINE_WEB = "web"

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
    --health-cmd "curl -fsS http://localhost:{port}/health || exit 1" --health-interval 30s \\
    --health-timeout 10s --health-start-period 300s --health-retries 3 \\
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
ExecStart=/usr/bin/docker run --rm --name {container} -v {config}:/etc/simplesf-proxy:ro {image}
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

    # Assemble PATH, with uv's folder too, so a reinstall without pip can find uv (self_update.py)
    folders = [str(Path(claude_path).parent)]
    if Path(qwen_path).exists():
        folders.append(str(Path(qwen_path).parent))
    uv_path = shutil.which("uv")
    if uv_path is not None:
        folders.append(str(Path(uv_path).parent))
    folders += ["/usr/local/bin", "/usr/bin", "/bin"]
    path = ":".join(dict.fromkeys(folders))

    # Return output
    return path


# Render the local model server's unit
def render_model_unit(server: ModelServer) -> str:
    """Return the systemd unit that runs the model server from config.toml."""
    return LLM_TEMPLATE.format(
        description=server.description,
        container=MODEL_CONTAINER,
        network=NETWORK,
        port=server.port,
        model_dir=server.model_dir,
        image=server.image,
        arguments=server.get_server_arguments(),
    )


# Choose the folder the services run in
def get_working_dir() -> Path:
    """
    Return the folder the services start in: the clone the code runs from, or the state folder when the platform
    is an installed package and has no folder of its own.

    --- Returns ---
        The folder, made if it was missing.
    """

    # A clone's root, as before; otherwise somewhere that always exists
    working_dir = CLONE_ROOT if CLONE_ROOT is not None else STATE_DIR
    working_dir.mkdir(parents=True, exist_ok=True)

    # Return output
    return working_dir


# Write the unit files and start the timer
def install(*, print_only: bool) -> None:
    """Write the systemd user units and enable the timer (or only print them)."""

    # Render units
    registry = load_registry()
    service = SERVICE_TEMPLATE.format(
        repo_root=get_working_dir(),
        path=build_service_path(),
        config_dir=CONFIG_PATH,
        python=sys.executable,
        self_update=SELF_UPDATE_LINE if registry.dispatcher.self_update else "",
    )
    timer = TIMER_TEMPLATE
    sync_service = SYNC_SERVICE_TEMPLATE.format(
        repo_root=get_working_dir(),
        path=build_service_path(),
        config_dir=CONFIG_PATH,
        python=sys.executable,
    )
    # The backup unit is written only when config.toml names a backup folder: with none, nothing is installed
    backup_service = None if registry.backup is None else BACKUP_SERVICE_TEMPLATE.format(
        repo_root=get_working_dir(),
        path=build_service_path(),
        config_dir=CONFIG_PATH,
        python=sys.executable,
    )
    bridge = BRIDGE_TEMPLATE.format(
        repo_root=get_working_dir(),
        path=build_service_path(),
        config_dir=CONFIG_PATH,
        python=sys.executable,
    )
    pages = None
    if load_settings().chat.engine != CHAT_ENGINE_WEB:
        pages = PAGES_TEMPLATE.format(
            repo_root=get_working_dir(),
            path=build_service_path(),
            config_dir=CONFIG_PATH,
            python=sys.executable,
        )
    server = registry.model_server
    llm = render_model_unit(server=server) if server is not None else None
    speech = SPEECH_TEMPLATE.format(
        repo_root=get_working_dir(),
        path=build_service_path(),
        config_dir=CONFIG_PATH,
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
        if backup_service is not None:
            print(f"# {BACKUP_UNIT_NAME}.service\n{backup_service}\n"
                  f"# {BACKUP_UNIT_NAME}.timer\n{BACKUP_TIMER_TEMPLATE}")
        print(f"# {BRIDGE_UNIT_NAME}.service\n{bridge}")
        if pages is not None:
            print(f"# {PAGES_UNIT_NAME}.service\n{pages}")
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
    if backup_service is not None:
        (UNIT_DIR / f"{BACKUP_UNIT_NAME}.service").write_text(backup_service)
        (UNIT_DIR / f"{BACKUP_UNIT_NAME}.timer").write_text(BACKUP_TIMER_TEMPLATE)
    (UNIT_DIR / f"{BRIDGE_UNIT_NAME}.service").write_text(bridge)
    if pages is not None:
        (UNIT_DIR / f"{PAGES_UNIT_NAME}.service").write_text(pages)
    llm_path = UNIT_DIR / f"{LLM_UNIT_NAME}.service"
    llm_changed = llm is not None and (not llm_path.exists() or llm_path.read_text() != llm)
    if llm is not None:
        llm_path.write_text(llm)
    elif llm_path.exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", llm_path.name], check=False)
        llm_path.unlink()
    # Write the voice unit when it is wanted, and remove it when it is not
    speech_path = UNIT_DIR / f"{SPEECH_UNIT_NAME}.service"
    speech_changed = speech is not None and (not speech_path.exists() or speech_path.read_text() != speech)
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
    subprocess.run(["systemctl", "--user", "enable", "--now", f"{SYNC_UNIT_NAME}.timer"], check=True)
    if backup_service is not None:
        subprocess.run(["systemctl", "--user", "enable", "--now", f"{BACKUP_UNIT_NAME}.timer"], check=True)
    subprocess.run(["systemctl", "--user", "enable", f"{BRIDGE_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", f"{BRIDGE_UNIT_NAME}.service"], check=True)
    if pages is not None:
        subprocess.run(["systemctl", "--user", "enable", f"{PAGES_UNIT_NAME}.service"], check=True)
        subprocess.run(["systemctl", "--user", "restart", f"{PAGES_UNIT_NAME}.service"], check=True)
    if llm is not None:
        subprocess.run(["systemctl", "--user", "enable", "--now", f"{LLM_UNIT_NAME}.service"], check=True)
    if llm_changed:
        subprocess.run(["systemctl", "--user", "restart", f"{LLM_UNIT_NAME}.service"], check=True)
    if speech is not None:
        subprocess.run(["systemctl", "--user", "enable", "--now", f"{SPEECH_UNIT_NAME}.service"], check=True)
    if speech_changed:
        subprocess.run(["systemctl", "--user", "restart", f"{SPEECH_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "enable", f"{SEARCH_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", f"{SEARCH_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "enable", f"{PROXY_UNIT_NAME}.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", f"{PROXY_UNIT_NAME}.service"], check=True)
    model_unit = f"{LLM_UNIT_NAME}.service, " if llm is not None else ""
    model_unit += f"{PAGES_UNIT_NAME}.service, " if pages is not None else ""
    model_unit += f"{SPEECH_UNIT_NAME}.service, " if speech is not None else ""
    print(f"Installed and started {UNIT_NAME}.timer, {BRIDGE_UNIT_NAME}.service, {model_unit}"
          f"{SEARCH_UNIT_NAME}.service and {PROXY_UNIT_NAME}.service in {UNIT_DIR}")
    print(f"Next: sudo loginctl enable-linger {os.environ.get('USER', '$USER')}")

    # Done
    return


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """Entrypoint for this script."""

    # Parse arguments
    parser = argparse.ArgumentParser(
        description="Install the dispatcher timer, chat bridge, local model and search.",
    )
    parser.add_argument("--print", dest="print_only", action="store_true", help="Only print units.")
    arguments = parser.parse_args(arguments_line)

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
    server = ModelServer(
        name="gpu-box",
        description="test model",
        image="llama:server",
        model_dir=Path("/models/m"),
        model_file="m.gguf",
        context=8192,
        port=8123,
    )
    unit = render_model_unit(server=server)
    assert "-v /models/m:/models:ro llama:server " in unit and "-p 127.0.0.1:8123:8123" in unit
    assert server.get_server_arguments() in unit and "(test model)" in unit

    # The container's health check asks the server on its own port (the image's default is 8080, which the server
    # does not listen on, so the container showed unhealthy while the server was fine)
    health = '--health-cmd "curl -fsS http://localhost:8123/health || exit 1"'
    assert health in unit and "localhost:8080" not in unit
    assert "--health-start-period 300s" in unit

    # The platform's services get the config folder
    rendered = SERVICE_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c", python="py", self_update="")
    assert "Environment=SIMPLESF_CONFIG=/c" in rendered and "SELF_UPDATE" not in rendered
    updating = SERVICE_TEMPLATE.format(
        repo_root="/r",
        path="/bin",
        config_dir="/c",
        python="py",
        self_update=SELF_UPDATE_LINE,
    )
    assert f"Environment={SELF_UPDATE_VARIABLE}=1\nExecStart=" in updating

    # The sync unit runs only the review pass, on its own timer every 2 minutes, never self-update
    syncing = SYNC_SERVICE_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c", python="py")
    assert "ExecStart=py -m simplesoftwarefactory.commands.dispatch sync" in syncing and "SELF_UPDATE" not in syncing
    assert "OnCalendar=*:0/2" in SYNC_TIMER_TEMPLATE and SYNC_UNIT_NAME == "simplesf-sync"

    # The backup unit runs one copy a day, and is installed only with a backup folder
    assert "commands.backup" in BACKUP_SERVICE_TEMPLATE and "Persistent=true" in BACKUP_TIMER_TEMPLATE
    assert BACKUP_UNIT_NAME == "simplesf-backup"

    # The pages unit serves the platform's own pages with the same config
    serving = PAGES_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c", python="py")
    assert "ExecStart=py -m simplesoftwarefactory.commands.pages" in serving
    assert "Environment=SIMPLESF_CONFIG=/c" in serving

    # The voice unit serves the speech command with the same config, and restarts when it fails
    speaking = SPEECH_TEMPLATE.format(repo_root="/r", path="/bin", config_dir="/c", python="py")
    assert "ExecStart=py -m simplesoftwarefactory.commands.speech" in speaking and "Restart=always" in speaking
    assert "Environment=SIMPLESF_CONFIG=/c" in speaking and SPEECH_UNIT_NAME == "simplesf-speech"

    # An update restarts exactly the services that keep running the platform's code
    assert RESTART_UNITS == (f"{BRIDGE_UNIT_NAME}.service", f"{PAGES_UNIT_NAME}.service", f"{SPEECH_UNIT_NAME}.service")

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
