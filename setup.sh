#!/bin/bash
# One-time setup (macOS / Linux): creates the Python environment and verifies dependencies.
#   ./setup.sh
cd "$(dirname "$0")"

PY=""
for v in python3.14 python3.13 python3.12 python3.11 python3; do
  if command -v "$v" >/dev/null && "$v" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    PY="$v"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer is needed. Install it from https://www.python.org/downloads/ and run ./setup.sh again."
  exit 1
fi
echo "Using $($PY --version)"

[ -d .venv ] || "$PY" -m venv .venv || exit 1
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt || exit 1
mkdir -p logs resumes cover_letters
echo "Python packages installed."

if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "Created .env from .env.example — add your GEMINI_API_KEY to .env."
fi

echo "Running the tests..."
.venv/bin/python -m pytest -q -p no:cacheprovider | tail -1

echo
echo "Setup done. Start the app with ./serve.sh and open http://localhost:8000"
