# syntax=docker/dockerfile:1

# Everything a tiered-review run needs: the tool, the Claude Code CLI, gitleaks and the review
# plugin. Base images are pinned by digest; Dependabot keeps the digests current.

ARG GITLEAKS_VERSION=8.30.1

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

# The tool and its locked dependencies, installed into a venv at the path it keeps at runtime,
# because the console scripts record that path in their shebangs.
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS venv
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/tiered-review/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

# The Claude Code CLI at the version the lockfile pins. With install scripts off the launcher is
# never linked, so only the platform package's native binary is kept.
FROM node:26-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389 AS claude
ARG TARGETARCH
WORKDIR /build
COPY .github/claude-code/package.json .github/claude-code/package-lock.json ./
RUN npm ci --ignore-scripts \
    && case "$TARGETARCH" in amd64) arch=x64 ;; arm64) arch=arm64 ;; *) exit 1 ;; esac \
    && cp "node_modules/@anthropic-ai/claude-code-linux-${arch}/claude" /claude \
    && /claude --version

# gitleaks, one stage per architecture so each download is checked against its own sha256.
FROM scratch AS gitleaks-amd64
ARG GITLEAKS_VERSION
ADD --checksum=sha256:551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb \
    https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz \
    /gitleaks.tar.gz

FROM scratch AS gitleaks-arm64
ARG GITLEAKS_VERSION
ADD --checksum=sha256:e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 \
    https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_arm64.tar.gz \
    /gitleaks.tar.gz

# The stage named for the target architecture, not an image from a registry.
# hadolint ignore=DL3006
FROM gitleaks-${TARGETARCH} AS gitleaks-archive

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS gitleaks
RUN --mount=from=gitleaks-archive,target=/archive \
    tar -xzf /archive/gitleaks.tar.gz -C /usr/local/bin gitleaks

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

# The review diffs base...head with git. Debian's archive keeps one version per release, so
# pinning it would break the build on the next security update.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

# UID 1001 matches the runner user on GitHub-hosted runners, so a container job can write to
# the workspace the runner mounts.
RUN useradd --create-home --uid 1001 --user-group --shell /bin/bash reviewer

COPY --from=venv /opt/tiered-review/venv /opt/tiered-review/venv
COPY --from=claude /claude /opt/tiered-review/bin/claude
COPY --from=gitleaks /usr/local/bin/gitleaks /opt/tiered-review/bin/gitleaks
COPY plugin /opt/tiered-review/plugin

ENV PATH=/opt/tiered-review/venv/bin:/opt/tiered-review/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    DISABLE_AUTOUPDATER=1 \
    TIERED_REVIEW_REVIEWER_PLUGIN_DIR=/opt/tiered-review/plugin \
    TIERED_REVIEW_REVIEWER_CLAUDE_BIN=/opt/tiered-review/bin/claude \
    TIERED_REVIEW_REVIEWER_GITLEAKS_BIN=/opt/tiered-review/bin/gitleaks

USER 1001:1001
WORKDIR /home/reviewer

# Last, so a new revision does not invalidate the layers above.
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="tiered-review" \
      org.opencontainers.image.description="Tiered AI pull-request reviews for GitHub" \
      org.opencontainers.image.source="https://github.com/sissythem/tiered-review" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="MIT"

ENTRYPOINT ["tiered-review"]
