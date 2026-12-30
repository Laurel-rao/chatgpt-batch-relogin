#!/usr/bin/env bash
# Install Linux runtime dependencies for chatgpt-batch-relogin.
# Supports Debian/Ubuntu on amd64 and arm64.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "This installer is for Linux." >&2
  exit 1
fi

ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64) CHROME_ARCH="amd64" ;;
  aarch64|arm64) CHROME_ARCH="arm64" ;;
  *)
    echo "Unsupported architecture: $ARCH" >&2
    exit 1
    ;;
esac

if [[ "$(id -u)" -eq 0 ]]; then
  SUDO=""
else
  SUDO="sudo"
fi

export DEBIAN_FRONTEND=noninteractive
$SUDO apt-get update
$SUDO apt-get install -y --no-install-recommends \
  python3 \
  python3-venv \
  python3-pip \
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
  libxshmfence1

if ! command -v google-chrome >/dev/null 2>&1 && ! command -v google-chrome-stable >/dev/null 2>&1; then
  TMP_DEB="$(mktemp /tmp/google-chrome.XXXXXX.deb)"
  wget -q -O "$TMP_DEB" "https://dl.google.com/linux/direct/google-chrome-stable_current_${CHROME_ARCH}.deb"
  $SUDO apt-get install -y --no-install-recommends "$TMP_DEB"
  rm -f "$TMP_DEB"
fi

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
.venv/bin/patchright install chrome

if command -v pnpm >/dev/null 2>&1; then
  (cd frontend && pnpm install && pnpm build)
elif command -v corepack >/dev/null 2>&1; then
  corepack enable
  (cd frontend && pnpm install && pnpm build)
else
  echo "Node.js 22+ and pnpm are required to build frontend/. Install them, then run: cd frontend && pnpm install && pnpm build" >&2
fi

mkdir -p data
chmod 700 data

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example. Edit SUB2API_BASE and admin credentials before starting."
fi

echo
echo "Install finished."
echo "Start with:"
echo "  set -a && source .env && set +a"
echo "  xvfb-run -a .venv/bin/uvicorn api:app --host 0.0.0.0 --port 8000 --workers 1"
