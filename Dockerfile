# =============================================================================
# Arkive — Multi-stage Dockerfile
# Stage 1: Build SvelteKit frontend with Node 22
# Stage 2: Build restic + rclone from source with a patched Go toolchain
# Stage 3: Python 3.12 runtime (multi-arch)
# =============================================================================

# ---------------------------------------------------------------------------
# Stage 1 — Frontend Builder
# ---------------------------------------------------------------------------
# The output is static files (adapter-static), identical for every target
# architecture, so build it once on the build platform. Under QEMU the arm64
# `npm ci` / `vite build` took several times longer and sometimes hung.
FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend-builder
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ .
RUN npm run build

# ---------------------------------------------------------------------------
# Stage 2 — restic + rclone
# ---------------------------------------------------------------------------
# Built from the release tags (checked against their commits) rather than
# downloaded: the published binaries lag behind Go security releases, and the
# release workflow's Trivy scan fails on fixable HIGH/CRITICAL findings. When
# a scan finds an advisory in a module a release pins, bump that module here
# with `go get <module>@<fixed version> && go mod tidy` before the build, and
# drop the bump when a restic or rclone release includes it. Both carry one
# now: golang.org/x/net 0.64.0 for CVE-2026-97044 and CVE-2026-97047.
FROM --platform=$BUILDPLATFORM golang:1.26.12-bookworm AS tools-builder
ARG TARGETARCH
ARG RESTIC_VERSION=0.20.0
ARG RESTIC_COMMIT=9c88ff768f10c192dc6a87619a65a16374080e33
ARG RCLONE_VERSION=1.76.1
ARG RCLONE_COMMIT=90b51bb9bccc1df9ab0edb9524b30345315ab00b
ENV CGO_ENABLED=0 GOOS=linux GOTOOLCHAIN=local GOFLAGS=-trimpath
WORKDIR /src
RUN git clone --depth 1 --branch "v${RESTIC_VERSION}" https://github.com/restic/restic.git && \
    cd restic && test "$(git rev-parse HEAD)" = "${RESTIC_COMMIT}" && \
    go get golang.org/x/net@v0.64.0 && \
    go mod tidy && \
    GOARCH="${TARGETARCH}" go build -tags disable_grpc_modules \
      -ldflags "-s -w -X main.version=${RESTIC_VERSION}" -o /out/restic ./cmd/restic
RUN git clone --depth 1 --branch "v${RCLONE_VERSION}" https://github.com/rclone/rclone.git && \
    cd rclone && test "$(git rev-parse HEAD)" = "${RCLONE_COMMIT}" && \
    go get golang.org/x/net@v0.64.0 && \
    go mod tidy && \
    GOARCH="${TARGETARCH}" go build -tags noselfupdate \
      -ldflags "-s -w -X github.com/rclone/rclone/fs.Version=v${RCLONE_VERSION}" -o /out/rclone .

# ---------------------------------------------------------------------------
# Stage 3 — Python Runtime
# ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime
ARG TARGETARCH
ARG VERSION=0.7.5

# OCI image metadata
LABEL org.opencontainers.image.title="Arkive" \
      org.opencontainers.image.description="Automated disaster recovery for Unraid servers" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/islamdiaa/Arkive" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.vendor="Arkive" \
      maintainer="islamdiaa"

# System dependencies (includes WeasyPrint requirements: pango, cairo, gdk-pixbuf).
# The upgrade picks up Debian security fixes newer than the base image. CI
# passes the date as APT_REFRESH, so this layer is rebuilt once a day instead
# of coming from the build cache with older packages.
ARG APT_REFRESH=
RUN echo "OS packages as of ${APT_REFRESH:-this build}" && \
    apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    sqlite3 curl tini ca-certificates \
    libpango-1.0-0 libpangocairo-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 \
    libffi-dev libglib2.0-0 && \
    rm -rf /var/lib/apt/lists/*

# restic and rclone, built in the stage above
COPY --from=tools-builder /out/restic /out/rclone /usr/local/bin/

# Python dependencies (use uv for fast installs)
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install uv && uv pip install --system --no-cache -r requirements.txt

# Copy application
COPY backend/ /app/backend/
COPY profiles/ /app/profiles/

# Copy built frontend into backend static directory for serving
COPY --from=frontend-builder /build/build/ /app/frontend/build/

# Set PYTHONPATH so `from app.xxx` imports resolve correctly
ENV PYTHONPATH=/app/backend \
    PYTHONUNBUFFERED=1 \
    ARKIVE_VERSION=${VERSION}

# Create non-root user and set ownership
RUN groupadd --system arkive && useradd --system --gid arkive --create-home arkive \
    && chown -R arkive:arkive /app
RUN mkdir -p /config /cache /data && chown -R arkive:arkive /config /cache /data

# Volumes and ports
VOLUME ["/config", "/data", "/cache"]
EXPOSE 8200

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
  CMD curl -sf http://localhost:8200/api/status || exit 1

USER arkive

# Entry point with tini for proper signal handling
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8200", "--workers", "1", "--no-server-header", "--log-config", "/app/backend/logging.json"]
