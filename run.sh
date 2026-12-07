#!/usr/bin/env bash
# Start LLM Chat server.
#
# Environment variables:
#   ADMIN_USERNAME / ADMIN_PASSWORD  - bootstrap admin account (created if missing)
#   LLMCHAT_SECRET     - secret for signing session tokens (recommended in production)
#   LLMCHAT_DB         - path to SQLite database (default: backend/llmchat.db)
#   PORT / HOST        - bind address (default: 8000 / 0.0.0.0)
set -e
cd "$(dirname "$0")"
exec python3 -m uvicorn backend.app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}"