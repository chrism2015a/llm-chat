# LLM Chat

A customizable, self-hosted chat web app (similar to OpenWebUI) for talking to
LLMs through any OpenAI-compatible API — paid services (OpenAI, Azure,
OpenRouter, Together, …) and local servers (Ollama, LM Studio, vLLM, llama.cpp).

## Features

- **User accounts** — register/sign in, per-user conversation history and settings
- **Token usage limits** — per-user caps with total / daily / weekly / monthly periods, enforced server-side
- **Multiple providers** — admin can add any number of OpenAI-compatible endpoints, paid or local, with optional model allowlists
- **Streaming chat** — Server-Sent Events for token-by-token responses
- **Conversation management** — create, browse, delete chats; auto-titled from first message
- **Per-user settings** — system prompt and max context window length
- **Admin panel** — manage providers, users, and usage limits from the UI
- **Single dependency stack** — FastAPI + SQLite + vanilla JS frontend

## Quick start

```bash
pip install fastapi "uvicorn[standard]" httpx

# With a bootstrap admin account:
ADMIN_USERNAME=admin ADMIN_PASSWORD=your-secure-password ./run.sh
```

Then open http://localhost:8000 and register or sign in.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | — | Creates an admin account on first start |
| `LLMCHAT_SECRET` | random per boot | Set a fixed value so sessions survive restarts |
| `LLMCHAT_DB` | `backend/llmchat.db` | SQLite database location |
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Bind address |

## Connecting providers

Sign in as an admin and click the 🛡 button:

- **Paid API** — e.g. name `OpenAI`, base URL `https://api.openai.com`, API key `sk-...`.
  Works with any OpenAI-compatible endpoint (OpenRouter, Together, Azure-facing
  gateways, etc.). Leave the model allowlist blank to accept all models the
  endpoint reports, or list specific ones (comma-separated).
- **Local** — e.g. name `Ollama`, type *Local*, base URL `http://localhost:11434`.
  No API key needed. LM Studio (`http://localhost:1234`), vLLM
  (`http://localhost:8000/v1`) and llama.cpp server work the same way.

Users then pick a provider + model in the chat header.

## Token limits

In **Admin → Users & Limits**, set a token limit and period for any user.
`0` means unlimited. When a user hits their cap the server rejects new chat
requests with a clear message; the usage bar in the sidebar shows progress.
Token counts come from the provider's `usage` field when available, with a
length-based estimate as fallback.

## API overview

- `POST /api/register`, `POST /api/login`, `POST /api/logout`, `GET /api/me`
- `GET /api/providers`, `GET /api/providers/{id}/models`
- `POST /api/chat` (streaming SSE)
- `GET/POST/DELETE /api/conversations[/{id}]`, `GET /api/conversations/{id}/messages`
- `PUT /api/settings`, `GET /api/usage`
- Admin: `POST/PUT/DELETE /api/admin/providers[/{id}]`, `GET/DELETE /api/admin/users[/{id}]`,
  `GET/PUT/DELETE /api/admin/limits[/{id}]`

## Production notes

- Set `LLMCHAT_SECRET` to a long random string.
- Put the app behind a reverse proxy with TLS (caddy, nginx, traefik).
- Passwords are hashed with SHA-256; for hardened deployments consider
  fronting with an auth proxy or upgrading to argon2/bcrypt.