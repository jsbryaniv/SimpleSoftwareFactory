# The local worker's container: Qwen Code plus the tools a card needs (git, Python, uv, ripgrep).
# Each run mounts one worker's clone of the project at /work and that worker's Qwen Code home
# (sessions, settings) at /home/worker, and joins the simplesf-local Docker network, where the local
# model (simplesf-llm) and the search server (simplesf-search) answer. It has the internet but no
# credentials and nothing else from the host.
#
# Built by agents/engines/qwen_code/core.py (build_image), with this folder as the build context; the tag
# carries the hash of this file and the search script, so a change builds a new image.

FROM node:22-bookworm-slim

# Tools for working on cards
RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3 python3-venv ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /uvx /usr/local/bin/

# Content tools: Quarto (rendering documents and slides) and the system libraries a browser
# needs (Debian's chromium pulls them in, so a project's own Playwright browser runs too)
ADD https://github.com/quarto-dev/quarto-cli/releases/download/v1.11.9/quarto-1.11.9-linux-amd64.deb /tmp/quarto.deb
RUN apt-get update \
    && apt-get install -y --no-install-recommends /tmp/quarto.deb chromium fonts-liberation \
    && rm -rf /var/lib/apt/lists/* /tmp/quarto.deb

# The agent, pinned
RUN npm install -g @qwen-code/qwen-code@0.28.4 && npm cache clean --force

# Web search through the platform's SearXNG server
COPY qwen_code_search.py /usr/local/bin/search
RUN chmod 755 /usr/local/bin/search && sed -i '1i #!/usr/bin/env python3' /usr/local/bin/search

# Run as the host user, so files written to the clone stay theirs
ARG UID=1000
ARG GID=1000
RUN userdel -r node \
    && groupadd -g ${GID} worker \
    && useradd -m -u ${UID} -g ${GID} -d /home/worker worker
USER worker
WORKDIR /work

# No bytecode clutter in the clone; the container is the sandbox, so yolo mode's warning is noise
ENV PYTHONDONTWRITEBYTECODE=1 \
    QWEN_CODE_SUPPRESS_YOLO_WARNING=1
