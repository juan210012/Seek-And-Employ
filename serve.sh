#!/bin/bash
# Starts the Seek and Employ web app at http://localhost:8000
cd "$(dirname "$0")"
exec .venv/bin/python -m uvicorn seek_and_employ.web.app:app --host 127.0.0.1 --port "${PORT:-8000}"
