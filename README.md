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
- **Tools** — admin-configurable integrations (ComfyUI image generation first), invoked by trigger keywords or `/toolname` slash commands, with results rendered in chat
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

## Tools (ComfyUI integration)

Admins can connect external tools that the chat can invoke. The first
connector is **ComfyUI** for image generation.

### Setting up ComfyUI

1. Install and start ComfyUI (e.g. `python main.py --listen 0.0.0.0 --port 8188`).
2. In ComfyUI, enable **Dev Mode** (Settings → Comfy → enable "Enable Dev mode
   Options"), then build your txt2img workflow and click **Save (API Format)**
   to download the workflow JSON.
3. In the app, click 🛡 → **Tools** tab → **Add Tool**:
   - Name: `imagegen` (or any name you like)
   - Type: `ComfyUI (image generation)`
   - Description: shown to users (optional)
   - Trigger keywords: `generate image,draw` (comma-separated; the chat
     invokes the tool when a user message contains any of these)
   - Config JSON — paste the workflow JSON from step 2 and add a `base_url`:

     ```json
     {
       "base_url": "http://localhost:8188",
       "workflow": "<paste the API-format workflow JSON here as a string>",
       "width": 1024, "height": 1024, "steps": 20, "cfg": 7
     }
     ```

   The connector auto-detects the KSampler node and rewrites its positive
   prompt node with the user's text. You can also embed placeholders
   (`{prompt}`, `{negative_prompt}`, `{width}`, `{height}`, `{steps}`,
   `{cfg}`, `{seed}`) anywhere in the workflow string; the config keys above
   provide defaults.

### How it works

- When a user sends a message that matches a tool's trigger keywords, the
  tool runs **before** the LLM responds.
- The tool result (image URL, error message, etc.) is injected into the
  conversation as a system note so the LLM can acknowledge it.
- The actual result (e.g. the generated image) is displayed below the
  assistant's reply in the chat UI.
- Users can also invoke tools explicitly with `/toolname arguments` (e.g.
  `/imagegen a sunset over mountains`).

### API

- `GET /api/tools` — list active tools (all users)
- `GET /api/admin/tools` — list all tools including inactive (admin only)
- `POST /api/admin/tools` — create a tool (admin only)
- `PUT /api/admin/tools/{id}` — update a tool (admin only)
- `DELETE /api/admin/tools/{id}` — delete a tool (admin only)
- `POST /api/tools/{id}/run` — run a tool directly with explicit params (all users)

## API overview

- `POST /api/register`, `POST /api/login`, `POST /api/logout`, `GET /api/me`
- `GET /api/providers`, `GET /api/providers/{id}/models`
- `POST /api/chat` (streaming SSE)
- `GET/POST/DELETE /api/conversations[/{id}]`, `GET /api/conversations/{id}/messages`
- `PUT /api/settings`, `GET /api/usage`
- Admin: `POST/PUT/DELETE /api/admin/providers[/{id}]`, `GET/DELETE /api/admin/users[/{id}]`,
  `GET/PUT/DELETE /api/admin/limits[/{id}]`
- Tools: `GET /api/tools`, `POST/PUT/DELETE /api/admin/tools[/{id}]`, `POST /api/tools/{id}/run`

## Production notes

- Set `LLMCHAT_SECRET` to a long random string.
- Put the app behind a reverse proxy with TLS (caddy, nginx, traefik).
- Passwords are hashed with SHA-256; for hardened deployments consider
  fronting with an auth proxy or upgrading to argon2/bcrypt.