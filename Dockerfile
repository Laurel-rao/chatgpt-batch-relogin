# ─── Base image ─────────────────────────────────────────────────────────────
FROM python:3.11-slim

# ─── System dependencies ─────────────────────────────────────────────────────
# xvfb + xauth  → virtual framebuffer (lets Chrome run headful without a monitor)
# ca-certificates → HTTPS trust
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb \
        xauth \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# ─── App files ───────────────────────────────────────────────────────────────
WORKDIR /app
COPY requirements.txt .
COPY browser_core.py .
COPY api.py .
COPY get_token.py .

# ─── Python dependencies + Playwright browser ────────────────────────────────
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install chromium \
    && playwright install-deps chromium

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
