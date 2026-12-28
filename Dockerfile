# syntax=docker/dockerfile:1.4
# Multi-stage build for smaller image
# Cache bust: 2026-02-27
ARG PYTHON_VERSION=3.12
ARG PYTHON_BASE_DIGEST=sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
# Consumed by BuildKit for reproducible layer timestamps (PR 6 release pipeline).
ARG SOURCE_DATE_EPOCH=0
# Canonical uv version: .uv-version (CI reads the file; guard keeps this ARG in sync).
ARG UV_VERSION=0.13.4
# Manifest-list digest for uv 0.13.4 (resolves per TARGETPLATFORM; do not pin a single-arch manifest).
ARG UV_IMAGE_DIGEST=sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b

FROM --platform=$TARGETPLATFORM ghcr.io/astral-sh/uv:${UV_VERSION}@${UV_IMAGE_DIGEST} AS uv

# Build supercronic from source with a current Go toolchain. Upstream release
# binaries lag the latest Go patch, so their embedded stdlib fails the release
# Trivy gate on freshly-published Go CVEs; building here keeps it current.
# Digest is the multi-arch manifest list for golang:1.26-trixie (resolves per TARGETPLATFORM).
FROM golang:1.26-trixie@sha256:cff05dd6b81c901f2e8249eb6f91c69a60451d0f12c26bfef08e476a85b32d4d AS supercronic
ENV CGO_ENABLED=0
RUN go install github.com/aptible/supercronic@v0.2.46

FROM python:${PYTHON_VERSION}-slim@${PYTHON_BASE_DIGEST} AS builder

# Disable man pages and docs to speed up apt operations
RUN echo 'path-exclude /usr/share/doc/*' > /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/man/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/groff/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/info/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/lintian/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/linda/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc

# Install build dependencies in one layer
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    git

COPY --from=uv /uv /uvx /bin/

# Set up caching for uv
ENV UV_CACHE_DIR=/cache/uv
ENV UV_TOOL_DIR=/cache/uv-tools
ENV UV_PYTHON_PREFERENCE=only-system
# Outside /app so docker-compose `.:/app` bind mounts never shadow the venv
# (anonymous /app/.venv volumes persist stale deps across image rebuilds — #1310).
ENV UV_PROJECT_ENVIRONMENT=/opt/venv

# Copy project files
WORKDIR /app
COPY pyproject.toml uv.lock ./

# Install dependencies with caching and increased timeout
# This layer will be cached as long as pyproject.toml and uv.lock don't change
ENV UV_HTTP_TIMEOUT=300
# Install runtime deps only — dev group (pytest, factory-boy, ruff, etc.) stays out
# of the production image. See [dependency-groups].dev in pyproject.toml.
RUN --mount=type=cache,target=/cache/uv,sharing=locked \
    --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    uv sync --frozen --no-dev

# Application source, with the sandbox-only compliance test controller removed unless the
# build asks for it. A stage of its own, so the runtime image COPYs the pruned tree: deleting
# the package in a runtime-stage RUN would leave it in the COPY layer beneath, still in the
# published image. Default false -- the release workflow passes no such arg, so released
# images carry none of the controller's code (comply-test-controller.mdx, Sandbox gating:
# "MUST NOT expose comply_test_controller on production deployments"). Only the CI
# storyboard server is built with true (docker-compose.e2e.yml).
FROM python:${PYTHON_VERSION}-slim@${PYTHON_BASE_DIGEST} AS source
ARG INCLUDE_COMPLY_TEST_CONTROLLER=false
WORKDIR /app
COPY . .
RUN if [ "$INCLUDE_COMPLY_TEST_CONTROLLER" != "true" ]; then rm -rf /app/src/compliance_testing; fi

# Runtime stage
FROM python:${PYTHON_VERSION}-slim@${PYTHON_BASE_DIGEST}

# OCI labels for GitHub Container Registry
LABEL org.opencontainers.image.title="AdCP Sales Agent"
LABEL org.opencontainers.image.description="Reference implementation of an AdCP (Ad Context Protocol) Sales Agent. See docs/quickstart.md for deployment options."
LABEL org.opencontainers.image.url="https://github.com/prebid/salesagent"
LABEL org.opencontainers.image.source="https://github.com/prebid/salesagent"
LABEL org.opencontainers.image.documentation="https://github.com/prebid/salesagent/blob/main/docs/quickstart.md"
LABEL org.opencontainers.image.vendor="Agentic Advertising Foundation"
LABEL org.opencontainers.image.licenses="MIT"

# Disable man pages and docs to speed up apt operations
RUN echo 'path-exclude /usr/share/doc/*' > /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/man/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/groff/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/info/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/lintian/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc && \
    echo 'path-exclude /usr/share/linda/*' >> /etc/dpkg/dpkg.cfg.d/01_nodoc

# Install runtime dependencies including nginx (no gcc/libpq-dev/git — build deps stay in builder)
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    libpq5 \
    curl \
    nginx

# The app runs from the uv-built /opt/venv; nothing in the runtime image uses the base
# image's pip, and shipping it only carries pip's own CVEs into the image scan.
RUN python -m pip uninstall -y pip

# Install supercronic for cron jobs (container-friendly cron), built from source above.
COPY --from=supercronic /go/bin/supercronic /usr/local/bin/supercronic
RUN chmod +x /usr/local/bin/supercronic

WORKDIR /app

# Cache bust for COPY layer - change this value to force rebuild
ARG CACHE_BUST=2026-02-27-GAM-API-BUMP
RUN echo "Cache bust: $CACHE_BUST"

# Non-root runtime user (D34 — issue #1234 PR 5), created before the COPYs below so
# they can set ownership with --chown. A `chown -R` in a later RUN would rewrite every
# file into a new layer, storing /app and /opt/venv in the image twice.
# The user gets a home directory (-m): the GAM SDK (googleads -> zeep) creates its
# WSDL cache under $HOME/.cache on its first service call, and a missing home makes
# every GAM call fail with PermissionError.
RUN groupadd -r -g 1001 app && useradd -r -m -d /home/app -u 1001 -g app -s /usr/sbin/nologin app

# Copy application code (pruned in the `source` stage above)
COPY --chown=app:app --from=source /app /app

# Copy pre-built virtual environment from builder stage (contains all compiled deps)
COPY --chown=app:app --from=builder /opt/venv /opt/venv

# Copy nginx configs - run_all_services.py selects based on ADCP_MULTI_TENANT
# Default: single-tenant (path-based routing, localhost upstreams)
# ADCP_MULTI_TENANT=true: multi-tenant (subdomain routing)
# Development config included for docker-compose.yml multi-container setup
COPY config/nginx/nginx-single-tenant.conf /etc/nginx/nginx-single-tenant.conf
COPY config/nginx/nginx-multi-tenant.conf /etc/nginx/nginx-multi-tenant.conf
COPY config/nginx/nginx-development.conf /etc/nginx/nginx-development.conf

# /app itself predates the COPYs (WORKDIR), so it is chowned here, non-recursively.
# /etc/nginx/nginx.conf is chowned too: run_all_services.py overwrites it at startup
# with the selected single-/multi-tenant config, and the apt-installed file is
# root-owned by default — without this, that write fails under the non-root user.
# Target /run, not /var/run: /var/run is a symlink to /run, and `chown -R`'s default
# -P mode never follows a symlink argument into its target, so chowning /var/run only
# relabels the symlink itself and leaves the real directory (where nginx writes its
# pidfile) root-owned.
RUN mkdir -p /var/log/nginx /var/run && \
    chown app:app /app /opt/venv && \
    chown -R app:app /var/log/nginx /var/lib/nginx /run /etc/nginx/nginx.conf

# Venv on PATH; PYTHONPATH points at bind-mounted source in dev compose
ENV PATH="/opt/venv/bin:$PATH"
ENV PYTHONPATH="/app"
ENV PYTHONUNBUFFERED=1

# Default port
ENV ADCP_PORT=8080
ENV ADCP_HOST=0.0.0.0

# Expose port 8000 (nginx proxy - the only external-facing port)
# Internal services (MCP:8080, Admin:8001, A2A:8091) are accessed via nginx
EXPOSE 8000

# Health check through nginx, so a dead proxy is unhealthy (nginx proxies /health to :8080).
# A deployment that sets SKIP_NGINX defines its own healthcheck, as every compose file does.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

USER app:app

# Use venv Python directly as entrypoint (prepares for hardened images that lack bash)
ENTRYPOINT ["/opt/venv/bin/python", "scripts/deploy/run_all_services.py"]
