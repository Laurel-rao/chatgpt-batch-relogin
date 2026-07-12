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
COPY api.py .
COPY get_token.py .

# ─── Python dependencies + SeleniumBase chromedriver ─────────────────────────
# `sbase get chromedriver` downloads the patched UC-Mode-compatible chromedriver
# that matches the installed Chrome version.
RUN pip install --no-cache-dir -r requirements.txt \
    && sbase get chromedriver latest

# ─── Expose API port ─────────────────────────────────────────────────────────
EXPOSE 8000

# ─── Environment ─────────────────────────────────────────────────────────────
# Cap concurrent browsers to avoid OOM (tune for your server RAM)
ENV MAX_CONCURRENT_BROWSERS=3
# Keep finished jobs in memory for 30 minutes
ENV JOB_TTL_SECONDS=1800

# ─── Entry point ─────────────────────────────────────────────────────────────
# Single worker is required: the semaphore lives in-process memory.
# Scale horizontally (multiple containers) rather than vertically (multiple workers).
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
