# ─── Frontend build ─────────────────────────────────────────────────────────
FROM node:22-bookworm-slim AS frontend
WORKDIR /frontend
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# ─── Base image ─────────────────────────────────────────────────────────────
FROM python:3.11-slim

# ─── System dependencies ─────────────────────────────────────────────────────
# SeleniumBase's SB manager auto-starts Xvfb on headless Linux when uc=True,
# so we still need the xvfb + xauth packages. Chrome also needs these libs.
# chromium-driver is NOT installed here; SeleniumBase downloads its own
# patched chromedriver via `sbase get chromedriver`.
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb \
        xauth \
        wget \
        gnupg \
        ca-certificates \
        fonts-liberation \
        libappindicator3-1 \
        libasound2 \
        libatk-bridge2.0-0 \
        libatk1.0-0 \
        libcups2 \
        libdbus-1-3 \
        libgdk-pixbuf2.0-0 \
        libnspr4 \
        libnss3 \
        libx11-xcb1 \
        libxcomposite1 \
        libxdamage1 \
        libxrandr2 \
        libgbm1 \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libgtk-3-0 \
    && rm -rf /var/lib/apt/lists/*

# Install Google Chrome (stable) — SeleniumBase UC Mode requires real Chrome,
# not Chromium, for its patched chromedriver to work correctly.
RUN wget -q -O /tmp/chrome.deb \
        "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb" \
    && apt-get update \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && rm /tmp/chrome.deb \
    && rm -rf /var/lib/apt/lists/*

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

# ─── Python dependencies + browser drivers ───────────────────────────────────
# SeleniumBase patched chromedriver (kept for backward compatibility).
# Patchright Chrome browser (required by the new OAuth flow).
RUN pip install --no-cache-dir -r requirements.txt \
    && sbase get chromedriver latest \
    && patchright install chrome

# ─── Expose API port ─────────────────────────────────────────────────────────
EXPOSE 8000

# ─── Environment ─────────────────────────────────────────────────────────────
# Cap concurrent browsers to avoid OOM (tune for your server RAM)
ENV MAX_CONCURRENT_BROWSERS=3
# Keep finished jobs in memory for 30 minutes
ENV JOB_TTL_SECONDS=1800
# Base directory for per-run Patchright browser profiles
ENV SUB2API_PROFILE_DIR=/tmp/sub2api_profiles
# Account profiles (credentials + login info + probe results); mount a volume to keep them across containers
ENV SAVED_ACCOUNTS_DIR=/app/data/saved_accounts

# ─── Entry point ─────────────────────────────────────────────────────────────
# Single worker is required: the semaphore lives in-process memory.
# Scale horizontally (multiple containers) rather than vertically (multiple workers).
# xvfb-run provides the virtual display that headed Chrome needs inside the container.
CMD ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24", "uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
