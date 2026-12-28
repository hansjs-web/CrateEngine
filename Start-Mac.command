#!/bin/zsh
# CrateEngine — 1-Click macOS Launcher
cd "$(dirname "$0")" || exit 1

echo "========================================================"
echo "  ◉ CrateEngine — Music Discovery & Sonic DNA Studio"
echo "========================================================"

if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ Python 3 was not found on this Mac."
  echo "   Install Python 3 from https://www.python.org/downloads/macos/ (or 'brew install python') and re-run."
  read -r "?Press Enter to close..."
  exit 1
fi

if [ ! -x "./.venv/bin/python" ]; then
  echo "📦 First-time setup: creating isolated Python environment (.venv)..."
  python3 -m venv .venv || exit 1
  echo "⬇️  Installing audio DSP & discovery packages (numpy, scipy, yt-dlp, certifi)..."
  ./.venv/bin/pip install --upgrade pip >/dev/null 2>&1
  ./.venv/bin/pip install -r requirements.txt || exit 1
  echo "✅ Setup complete!"
fi

./.venv/bin/python app.py
