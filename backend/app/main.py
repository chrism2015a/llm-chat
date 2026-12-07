"""LLM Chat - a customizable OpenWebUI-like chat server.

FastAPI backend with SQLite storage, user accounts, per-user token limits,
and OpenAI-compatible provider support (paid APIs and local servers like
Ollama / LM Studio).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .database import get_db, init_db
from .tools_comfyui import ToolError, execute_tool

VERSION = "1.1.0"
FRONTEND_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "frontend")

app = FastAPI(title="LLM Chat", version=VERSION)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def create_session(user_id: int, conn) -> str:
    token = secrets.token_hex(32)
    expires = datetime.now(timezone.utc) + timedelta(days=30)
    conn.execute(
        "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)",
        (token, user_id, expires.isoformat()),
    )
    return token


def get_current_user(request: Request, response: Response) -> dict:
    token = None
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:]
    if not token and "token" in request.cookies:
        token = request.cookies["token"]
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    conn = get_db()
    row = conn.execute(
        """SELECT u.*, s.token FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token = ? AND s.expires_at > ?""",
        (token, datetime.now(timezone.utc).isoformat()),
    ).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return dict(row)


def require_admin(user: dict) -> dict:
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6)


class LoginRequest(BaseModel):
    username: str
    password: str


class ProviderRequest(BaseModel):
    name: str
    provider_type: str = "openai"  # openai | openai_local
    base_url: str
    api_key: str = ""
    model_allowlist: str = ""
    is_active: bool = True


class ConversationRequest(BaseModel):
    title: str = "New chat"


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    conversation_id: Optional[int] = None
    messages: list[ChatMessage]
    model: str
    provider_id: int
    system_prompt: str = ""
    stream: bool = True


class LimitsRequest(BaseModel):
    token_limit: int = Field(ge=0)
    period: str = "total"  # total | daily | weekly | monthly
    period_days: int = 30


class UsageLimitSelfRequest(BaseModel):
    token_limit: int = Field(ge=0)


class SettingsRequest(BaseModel):
    system_prompt: str = ""
    max_context_messages: int = Field(ge=2, le=500)


class ToolRequest(BaseModel):
    name: str
    tool_type: str  # comfyui (more types can be added)
    description: str = ""
    config: dict = Field(default_factory=dict)
    trigger_keywords: str = ""
    is_active: bool = True


# ---------------------------------------------------------------------------
# Usage limit helpers
# ---------------------------------------------------------------------------

def get_used_tokens(conn, user_id: int, period: str, period_days: int) -> int:
    if period == "total":
        row = conn.execute(
            "SELECT COALESCE(SUM(tokens),0) AS t FROM token_usage WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return row["t"]
    days = {"daily": 1, "weekly": 7, "monthly": period_days}.get(period, period_days)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    row = conn.execute(
        "SELECT COALESCE(SUM(tokens),0) AS t FROM token_usage WHERE user_id = ? AND created_at >= ?",
        (user_id, since),
    ).fetchone()
    return row["t"]


def check_usage_limit(conn, user_id: int) -> tuple[bool, int, int]:
    row = conn.execute(
        "SELECT * FROM usage_limits WHERE user_id = ?", (user_id,)
    ).fetchone()
    if not row or row["token_limit"] <= 0:
        return True, 0, 0
    used = get_used_tokens(conn, user_id, row["period"], row["period_days"])
    return used < row["token_limit"], used, row["token_limit"]


# ---------------------------------------------------------------------------
# Provider helpers
# ---------------------------------------------------------------------------

def get_provider(conn, provider_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM providers WHERE id = ? AND is_active = 1", (provider_id,)
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Provider not found or inactive")
    return dict(row)


def allowed_models(provider: dict) -> list[str]:
    return [m.strip() for m in provider["model_allowlist"].split(",") if m.strip()]


def provider_headers(provider: dict) -> dict:
    headers = {"Content-Type": "application/json"}
    if provider["api_key"]:
        headers["Authorization"] = f"Bearer {provider['api_key']}"
    return headers


def chat_url(provider: dict) -> str:
    base = provider["base_url"].rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/v1/chat/completions"


def models_url(provider: dict) -> str:
    base = provider["base_url"].rstrip("/")
    if base.endswith("/v1"):
        return base + "/models"
    return base + "/v1/models"


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.post("/api/register")
def register(body: RegisterRequest, response: Response):
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (body.username.strip(), hash_password(body.password)),
        )
        conn.execute(
            "INSERT INTO settings (user_id) VALUES ((SELECT id FROM users WHERE username = ?))",
            (body.username.strip(),),
        )
        user = conn.execute("SELECT * FROM users WHERE username = ?", (body.username.strip(),)).fetchone()
        token = create_session(user["id"], conn)
        conn.commit()
    finally:
        conn.close()
    response.set_cookie("token", token, httponly=True, samesite="lax", max_age=30 * 86400)
    return {"username": user["username"], "is_admin": bool(user["is_admin"])}


@app.post("/api/login")
def login(body: LoginRequest, response: Response):
    conn = get_db()
    try:
        user = conn.execute(
            "SELECT * FROM users WHERE username = ?", (body.username.strip(),)
        ).fetchone()
        if not user or user["password_hash"] != hash_password(body.password):
            raise HTTPException(status_code=401, detail="Invalid username or password")
        token = create_session(user["id"], conn)
        conn.commit()
    finally:
        conn.close()
    response.set_cookie("token", token, httponly=True, samesite="lax", max_age=30 * 86400)
    return {"username": user["username"], "is_admin": bool(user["is_admin"])}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get("token")
    if token:
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
        conn.close()
    response.delete_cookie("token")
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(get_current_user)):
    conn = get_db()
    allowed, used, limit = check_usage_limit(conn, user["id"])
    limit_row = conn.execute(
        "SELECT * FROM usage_limits WHERE user_id = ?", (user["id"],)
    ).fetchone()
    settings = conn.execute(
        "SELECT * FROM settings WHERE user_id = ?", (user["id"],)
    ).fetchone()
    conn.close()
    return {
        "username": user["username"],
        "is_admin": bool(user["is_admin"]),
        "usage": {
            "used": used,
            "limit": limit_row["token_limit"] if limit_row else 0,
            "period": limit_row["period"] if limit_row else "total",
            "allowed": allowed,
        },
        "settings": dict(settings) if settings else {},
    }


# ---------------------------------------------------------------------------
# Provider routes
# ---------------------------------------------------------------------------

@app.get("/api/providers")
def list_providers(user: dict = Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute("SELECT * FROM providers WHERE is_active = 1 ORDER BY name").fetchall()
    conn.close()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "provider_type": r["provider_type"],
            "base_url": r["base_url"],
            "model_allowlist": allowed_models(r),
            "is_local": r["provider_type"] == "openai_local",
        }
        for r in rows
    ]


@app.get("/api/providers/{provider_id}/models")
def provider_models(provider_id: int, user: dict = Depends(get_current_user)):
    conn = get_db()
    provider = get_provider(conn, provider_id)
    conn.close()
    allow = allowed_models(provider)
    if allow:
        return [{"id": m} for m in allow]
    try:
        resp = httpx.get(models_url(provider), headers=provider_headers(provider), timeout=10)
        resp.raise_for_status()
        data = resp.json()
        return data.get("data", [])
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not fetch models: {exc}")


@app.post("/api/admin/providers")
def add_provider(body: ProviderRequest, user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO providers (name, provider_type, base_url, api_key, model_allowlist, is_active)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (body.name, body.provider_type, body.base_url, body.api_key,
         body.model_allowlist, int(body.is_active)),
    )
    conn.commit()
    pid = cur.lastrowid
    conn.close()
    return {"id": pid}


@app.put("/api/admin/providers/{provider_id}")
def update_provider(provider_id: int, body: ProviderRequest, user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    conn.execute(
        """UPDATE providers SET name=?, provider_type=?, base_url=?, api_key=?,
           model_allowlist=?, is_active=? WHERE id=?""",
        (body.name, body.provider_type, body.base_url, body.api_key,
         body.model_allowlist, int(body.is_active), provider_id),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/admin/providers/{provider_id}")
def delete_provider(provider_id: int, user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    conn.execute("DELETE FROM providers WHERE id = ?", (provider_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Conversation routes
# ---------------------------------------------------------------------------

@app.get("/api/conversations")
def list_conversations(user: dict = Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, title, created_at FROM conversations WHERE user_id = ? ORDER BY created_at DESC",
        (user["id"],),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.post("/api/conversations")
def create_conversation(body: ConversationRequest, user: dict = Depends(get_current_user)):
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO conversations (user_id, title) VALUES (?, ?)",
        (user["id"], body.title or "New chat"),
    )
    conn.commit()
    cid = cur.lastrowid
    conn.close()
    return {"id": cid, "title": body.title or "New chat"}


@app.get("/api/conversations/{cid}/messages")
def conversation_messages(cid: int, user: dict = Depends(get_current_user)):
    conn = get_db()
    conv = conn.execute(
        "SELECT * FROM conversations WHERE id = ? AND user_id = ?", (cid, user["id"])
    ).fetchone()
    if not conv:
        conn.close()
        raise HTTPException(status_code=404, detail="Conversation not found")
    rows = conn.execute(
        "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (cid,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.delete("/api/conversations/{cid}")
def delete_conversation(cid: int, user: dict = Depends(get_current_user)):
    conn = get_db()
    conn.execute(
        "DELETE FROM conversations WHERE id = ? AND user_id = ?", (cid, user["id"])
    )
    conn.commit()
    conn.close()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Settings & limits
# ---------------------------------------------------------------------------

@app.put("/api/settings")
def update_settings(body: SettingsRequest, user: dict = Depends(get_current_user)):
    conn = get_db()
    conn.execute(
        """INSERT INTO settings (user_id, system_prompt, max_context_messages)
           VALUES (?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET system_prompt=excluded.system_prompt,
           max_context_messages=excluded.max_context_messages""",
        (user["id"], body.system_prompt, body.max_context_messages),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/admin/limits")
def list_limits(user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    rows = conn.execute(
        """SELECT u.id, u.username, l.token_limit, l.period, l.period_days,
           (SELECT COALESCE(SUM(tokens),0) FROM token_usage t WHERE t.user_id = u.id) AS used_total
           FROM users u LEFT JOIN usage_limits l ON l.user_id = u.id ORDER BY u.username"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.put("/api/admin/limits/{user_id}")
def set_limit(user_id: int, body: LimitsRequest, user: dict = Depends(get_current_user)):
    require_admin(user)
    if body.period not in ("total", "daily", "weekly", "monthly"):
        raise HTTPException(status_code=400, detail="Invalid period")
    conn = get_db()
    conn.execute(
        """INSERT INTO usage_limits (user_id, token_limit, period, period_days)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET token_limit=excluded.token_limit,
           period=excluded.period, period_days=excluded.period_days""",
        (user_id, body.token_limit, body.period, body.period_days),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/admin/limits/{user_id}")
def remove_limit(user_id: int, user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    conn.execute("DELETE FROM usage_limits WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/usage")
def my_usage(user: dict = Depends(get_current_user)):
    conn = get_db()
    limit_row = conn.execute(
        "SELECT * FROM usage_limits WHERE user_id = ?", (user["id"],)
    ).fetchone()
    allowed, used, limit = check_usage_limit(conn, user["id"])
    period = limit_row["period"] if limit_row else "total"
    period_days = limit_row["period_days"] if limit_row else 30
    total_row = conn.execute(
        "SELECT COALESCE(SUM(tokens),0) AS t FROM token_usage WHERE user_id = ?", (user["id"],)
    ).fetchone()
    conn.close()
    return {
        "used": used,
        "limit": limit,
        "period": period,
        "allowed": allowed,
        "total_all_time": total_row["t"],
    }


# ---------------------------------------------------------------------------
# Tools (external integrations, e.g. ComfyUI)
# ---------------------------------------------------------------------------

@app.get("/api/tools")
def list_tools(user: dict = Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM tools WHERE is_active = 1 ORDER BY name"
    ).fetchall()
    conn.close()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "tool_type": r["tool_type"],
            "description": r["description"],
            "trigger_keywords": [k.strip() for k in r["trigger_keywords"].split(",") if k.strip()],
        }
        for r in rows
    ]


@app.get("/api/admin/tools")
def admin_list_tools(user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    rows = conn.execute("SELECT * FROM tools ORDER BY name").fetchall()
    conn.close()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "tool_type": r["tool_type"],
            "description": r["description"],
            "config": json.loads(r["config"]),
            "trigger_keywords": r["trigger_keywords"],
            "is_active": bool(r["is_active"]),
        }
        for r in rows
    ]


@app.post("/api/admin/tools")
def add_tool(body: ToolRequest, user: dict = Depends(get_current_user)):
    require_admin(user)
    if body.tool_type not in ("comfyui",):
        raise HTTPException(status_code=400, detail=f"Unsupported tool type: {body.tool_type}")
    conn = get_db()
    try:
        cur = conn.execute(
            """INSERT INTO tools (name, tool_type, description, config, trigger_keywords, is_active)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (body.name.strip(), body.tool_type, body.description,
             json.dumps(body.config), body.trigger_keywords, int(body.is_active)),
        )
        conn.commit()
        tid = cur.lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail=f"Tool '{body.name}' already exists")
    finally:
        conn.close()
    return {"id": tid}


@app.put("/api/admin/tools/{tool_id}")
def update_tool(tool_id: int, body: ToolRequest, user: dict = Depends(get_current_user)):
    require_admin(user)
    if body.tool_type not in ("comfyui",):
        raise HTTPException(status_code=400, detail=f"Unsupported tool type: {body.tool_type}")
    conn = get_db()
    conn.execute(
        """UPDATE tools SET name=?, tool_type=?, description=?, config=?,
           trigger_keywords=?, is_active=? WHERE id=?""",
        (body.name.strip(), body.tool_type, body.description,
         json.dumps(body.config), body.trigger_keywords, int(body.is_active), tool_id),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/admin/tools/{tool_id}")
def delete_tool(tool_id: int, user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    conn.execute("DELETE FROM tools WHERE id = ?", (tool_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/tools/{tool_id}/run")
async def run_tool_direct(tool_id: int, body: dict, user: dict = Depends(get_current_user)):
    """Run a tool directly from the UI (bypasses chat detection)."""
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM tools WHERE id = ? AND is_active = 1", (tool_id,)
    ).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Tool not found")
    try:
        return await execute_tool(dict(row), body.get("params", {}))
    except ToolError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


def detect_tool_invocation(conn, text: str) -> tuple[dict | None, dict]:
    """Match a user message against active tools.

    Returns (tool_row, params). Triggers when the message contains a tool's
    trigger keyword or its name, optionally with an explicit
    ``/toolname arg`` style command.
    """
    stripped = text.strip()
    cmd_match = re.match(r"^/(\S+)\s*(.*)$", stripped, re.DOTALL)
    rows = conn.execute("SELECT * FROM tools WHERE is_active = 1").fetchall()
    tools = [dict(r) for r in rows]

    if cmd_match:
        name = cmd_match.group(1).lower()
        args = cmd_match.group(2)
        for t in tools:
            if t["name"].lower() == name:
                return t, {"prompt": args}
        return None, {}

    lowered = stripped.lower()
    for t in tools:
        keywords = [k.strip().lower() for k in t["trigger_keywords"].split(",") if k.strip()]
        if t["name"].lower() in lowered or any(k in lowered for k in keywords):
            return t, {"prompt": stripped}
    return None, {}


# ---------------------------------------------------------------------------
# Chat route (streaming SSE)
# ---------------------------------------------------------------------------

@app.post("/api/chat")
async def chat(body: ChatRequest, user: dict = Depends(get_current_user)):
    conn = get_db()
    allowed, used, limit = check_usage_limit(conn, user["id"])
    if not allowed:
        conn.close()
        raise HTTPException(
            status_code=429,
            detail=f"Token limit reached ({used}/{limit}). Contact your administrator.",
        )
    provider = get_provider(conn, body.provider_id)
    allow = allowed_models(provider)
    if allow and body.model not in allow:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Model '{body.model}' is not allowed for this provider")

    cid = body.conversation_id
    if cid:
        conv = conn.execute(
            "SELECT * FROM conversations WHERE id = ? AND user_id = ?", (cid, user["id"])
        ).fetchone()
        if not conv:
            conn.close()
            raise HTTPException(status_code=404, detail="Conversation not found")
    else:
        title = (body.messages[0].content[:50] if body.messages else "New chat") or "New chat"
        cur = conn.execute(
            "INSERT INTO conversations (user_id, title) VALUES (?, ?)", (user["id"], title)
        )
        cid = cur.lastrowid
        conn.commit()

    settings = conn.execute(
        "SELECT * FROM settings WHERE user_id = ?", (user["id"],)
    ).fetchone()
    max_ctx = settings["max_context_messages"] if settings else 40
    sys_prompt = body.system_prompt or (settings["system_prompt"] if settings else "")

    payload_messages = []
    if sys_prompt:
        payload_messages.append({"role": "system", "content": sys_prompt})
    for m in body.messages[-max_ctx:]:
        payload_messages.append({"role": m.role, "content": m.content})

    # Tool invocation: detect and run any matching tool before calling the LLM
    last_user_msg = body.messages[-1].content if body.messages else ""
    tool_row, tool_params = detect_tool_invocation(conn, last_user_msg)
    tool_result = None
    if tool_row:
        conn.close()
        try:
            tool_result = await execute_tool(tool_row, tool_params)
        except ToolError as exc:
            tool_result = {"tool": tool_row["name"], "error": str(exc)}
        conn = get_db()
    else:
        conn.close()

    if tool_result is not None:
        tool_summary = json.dumps(tool_result)
        if "error" in tool_result:
            llm_note = (
                f"[System: tool '{tool_result.get('tool', 'unknown')}' was invoked but failed: "
                f"{tool_result['error']}. Inform the user the tool call failed and why.]"
            )
        else:
            llm_note = (
                f"[System: tool '{tool_result.get('tool', 'unknown')}' ran successfully. "
                f"Result: {tool_summary}. The generated artifacts are displayed to the user "
                f"below your message. Acknowledge what you did briefly.]"
            )
        payload_messages.append({"role": "user", "content": llm_note})

    req_body = {"model": body.model, "messages": payload_messages, "stream": body.stream}
    conn.close()

    async def stream_response():
        full_content = ""
        prompt_tokens = sum(estimate_tokens(m["content"]) for m in payload_messages)
        completion_tokens = 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15)) as client:
            if body.stream:
                async with client.stream(
                    "POST", chat_url(provider), headers=provider_headers(provider),
                    json=req_body,
                ) as resp:
                    if resp.status_code != 200:
                        text = await resp.aread()
                        err = {"error": text.decode(errors="replace")[:500]}
                        yield f"data: {json.dumps(err)}\n\n"
                        yield "data: [DONE]\n\n"
                        return
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        data = line[6:]
                        if data.strip() == "[DONE]":
                            yield "data: [DONE]\n\n"
                            break
                        try:
                            chunk = json.loads(data)
                            delta = chunk["choices"][0].get("delta", {})
                            piece = delta.get("content", "")
                            if piece:
                                full_content += piece
                                completion_tokens += estimate_tokens(piece)
                                yield f"data: {json.dumps({'content': piece})}\n\n"
                            if "usage" in chunk and chunk["usage"]:
                                completion_tokens = chunk["usage"].get("completion_tokens", completion_tokens)
                        except (json.JSONDecodeError, KeyError, IndexError):
                            continue
            else:
                resp = await client.post(
                    chat_url(provider), headers=provider_headers(provider), json=req_body
                )
                if resp.status_code != 200:
                    err = {"error": resp.text[:500]}
                    yield f"data: {json.dumps(err)}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                data = resp.json()
                full_content = data["choices"][0]["message"]["content"]
                usage = data.get("usage", {})
                prompt_tokens = usage.get("prompt_tokens", prompt_tokens)
                completion_tokens = usage.get("completion_tokens", completion_tokens)
                yield f"data: {json.dumps({'content': full_content})}\n\n"
                yield "data: [DONE]\n\n"

        total_tokens = prompt_tokens + completion_tokens
        conn = get_db()
        stored = conn.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?", (cid,)
        ).fetchone()["n"]
        if stored == 0:
            # First turn: persist the whole client-sent history (assistant
            # message appended after it).
            for m in body.messages:
                conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, model, prompt_tokens, completion_tokens) VALUES (?, ?, ?, ?, ?, ?)",
                    (cid, m.role, m.content, "", estimate_tokens(m.content) if m.role == "user" else 0, 0),
                )
        else:
            # Subsequent turns: only the latest user message is new.
            if body.messages and body.messages[-1].role == "user":
                conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, model, prompt_tokens, completion_tokens) VALUES (?, ?, ?, ?, ?, ?)",
                    (cid, "user", body.messages[-1].content, "", estimate_tokens(body.messages[-1].content), 0),
                )
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, model, prompt_tokens, completion_tokens) VALUES (?, ?, ?, ?, ?, ?)",
            (cid, "assistant", full_content, body.model, prompt_tokens, completion_tokens),
        )
        conn.execute(
            "INSERT INTO token_usage (user_id, tokens) VALUES (?, ?)",
            (user["id"], total_tokens),
        )
        conn.commit()
        usage_row = conn.execute(
            "SELECT COALESCE(SUM(tokens),0) AS t FROM token_usage WHERE user_id = ?",
            (user["id"],),
        ).fetchone()
        conn.close()
        done_payload = {
            "done": True,
            "conversation_id": cid,
            "usage": {"total": usage_row["t"], "prompt": prompt_tokens, "completion": completion_tokens},
        }
        if tool_result is not None:
            done_payload["tool_result"] = tool_result
        yield f"data: {json.dumps(done_payload)}\n\n"

    return StreamingResponse(
        stream_response(),
        media_type="text/event-stream",
        headers={
            "X-Conversation-Id": str(cid),
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


# ---------------------------------------------------------------------------
# Admin: users
# ---------------------------------------------------------------------------

@app.get("/api/admin/users")
def list_users(user: dict = Depends(get_current_user)):
    require_admin(user)
    conn = get_db()
    rows = conn.execute(
        """SELECT u.id, u.username, u.is_admin, u.created_at,
           (SELECT COALESCE(SUM(tokens),0) FROM token_usage t WHERE t.user_id = u.id) AS used
           FROM users u ORDER BY u.username"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.delete("/api/admin/users/{user_id}")
def delete_user(user_id: int, user: dict = Depends(get_current_user)):
    require_admin(user)
    if user["id"] == user_id:
        raise HTTPException(status_code=400, detail="Cannot delete yourself")
    conn = get_db()
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Health & version
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {"status": "ok", "version": VERSION}


@app.on_event("startup")
def startup():
    init_db()
    # Bootstrap admin if ADMIN_USERNAME env var is set
    admin_user = os.environ.get("ADMIN_USERNAME")
    admin_pass = os.environ.get("ADMIN_PASSWORD")
    if admin_user and admin_pass:
        conn = get_db()
        existing = conn.execute(
            "SELECT id FROM users WHERE username = ?", (admin_user,)
        ).fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, 1)",
                (admin_user, hash_password(admin_pass)),
            )
            conn.execute("INSERT INTO settings (user_id) VALUES ((SELECT id FROM users WHERE username = ?))", (admin_user,))
            conn.commit()
        conn.close()


# ---------------------------------------------------------------------------
# Static frontend
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    return FileResponse(os.path.join(FRONTEND_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")