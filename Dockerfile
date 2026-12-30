# ─── Frontend build ─────────────────────────────────────────────────────────
FROM node:22-bookworm-slim AS frontend
WORKDIR /frontend
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# ─── Base image ─────────────────────────────────────────────────────────────
FROM python:3.11-slim-bookworm

ARG TARGETARCH

# Chrome + Xvfb runtime libraries for Debian/Ubuntu Linux containers.
# Headed Chrome runs through xvfb-run; headless still needs these shared libs.
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb \
        xauth \
        wget \
        gnupg \
        ca-certificates \
        fonts-liberation \
        fonts-noto-color-emoji \
        fonts-noto-cjk \
        libasound2 \
        libatk-bridge2.0-0 \
        libatk1.0-0 \
        libatspi2.0-0 \
        libcairo2 \
        libcups2 \
        libdbus-1-3 \
        libdrm2 \
        libgbm1 \
        libglib2.0-0 \
        libgtk-3-0 \
        libnspr4 \
        libnss3 \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libx11-6 \
        libx11-xcb1 \
        libxcb1 \
        libxcomposite1 \
        libxdamage1 \
        libxext6 \
        libxfixes3 \
        libxkbcommon0 \
        libxrandr2 \
        libxshmfence1 \
    && rm -rf /var/lib/apt/lists/*

# Google Chrome stable. channel="chrome" requires real Chrome, not Chromium.
# TARGETARCH is amd64 or arm64 on Linux Docker builds.
RUN set -eux; \
    arch="${TARGETARCH:-amd64}"; \
    case "$arch" in \
        amd64|arm64) ;; \
        *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    wget -q -O /tmp/chrome.deb \
        "https://dl.google.com/linux/direct/google-chrome-stable_current_${arch}.deb"; \
    apt-get update; \
    apt-get install -y --no-install-recommends /tmp/chrome.deb; \
    rm /tmp/chrome.deb; \
    rm -rf /var/lib/apt/lists/*; \
    google-chrome --version

# ─── App files ───────────────────────────────────────────────────────────────
WORKDIR /app
COPY requirements.txt .
COPY browser_core.py .
COPY oauth_core.py .
COPY account_store.py .
COPY account_probe.py .
COPY auth.py .
COPY login_log.py .
COPY credential_parse.py .
COPY job_store.py .
COPY notify.py .
COPY auto_relogin.py .
COPY auto_probe_runtime.py .
COPY api.py .
COPY get_token.py .
COPY admin_ui/ ./admin_ui/
COPY --from=frontend /frontend/dist ./frontend/dist/

# Patchright uses the system Google Chrome installed above.
RUN pip install --no-cache-dir -r requirements.txt \
    && sbase get chromedriver latest \
    && patchright install chrome \
    && mkdir -p /app/data /app/data/sub2api_profiles \
    && chmod 700 /app/data

EXPOSE 8000

ENV MAX_CONCURRENT_BROWSERS=3
ENV JOB_TTL_SECONDS=604800
ENV SAVED_ACCOUNTS_DIR=/app/data/saved_accounts
ENV JOBS_PATH=/app/data/jobs.json
ENV LOGIN_LOG_PATH=/app/data/login_logs.jsonl
ENV ADMIN_AUTH_PATH=/app/data/admin_auth.json
ENV SUB2API_CONFIG_PATH=/app/data/sub2api_config.json
ENV NOTIFY_CONFIG_PATH=/app/data/notify_config.json
ENV SUB2API_HEADLESS=false

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

# Single worker is required: the browser semaphore lives in-process memory.
# xvfb-run provides the virtual display that headed Chrome needs on Linux.
CMD ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24", "uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
