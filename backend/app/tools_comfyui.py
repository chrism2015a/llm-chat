"""ComfyUI tool connector.

Submits a workflow (stored as JSON in the tool config) to a ComfyUI server,
polls for completion, and returns generated image URLs served from the
ComfyUI server itself.

Tool config keys:
  base_url       ComfyUI server URL, e.g. http://127.0.0.1:8188
  workflow       ComfyUI API-format workflow JSON as a string. May contain
                 placeholders {prompt} and optionally {negative_prompt},
                 {width}, {height}, {steps}, {cfg}, {seed} which are filled
                 from the user's request when present.
  positive_node  Optional: node id containing the positive prompt input
                 (auto-detected if omitted)
  negative_node  Optional: node id containing the negative prompt input
  width/height/steps/cfg/seed  Optional defaults for placeholders
  timeout        Max seconds to wait for generation (default 300)
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any

import httpx


class ToolError(Exception):
    pass


PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _fill_placeholders(workflow_text: str, params: dict[str, Any], defaults: dict) -> str:
    def repl(match):
        key = match.group(1)
        if key in params:
            return str(params[key])
        if key in defaults:
            return str(defaults[key])
        return match.group(0)

    return PLACEHOLDER_RE.sub(repl, workflow_text)


def _find_prompt_nodes(workflow: dict) -> tuple[str | None, str | None]:
    """Locate KSampler positive/negative input nodes heuristically."""
    pos_id = neg_id = None
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        class_type = node.get("class_type", "")
        inputs = node.get("inputs", {})
        if class_type in ("KSampler", "KSamplerAdvanced"):
            if "positive" in inputs:
                pos_id = str(node_id)
            if "negative" in inputs:
                neg_id = str(node_id)
    return pos_id, neg_id


def _resolve_linked_prompt(workflow: dict, node_id: str, prompt_text: str) -> dict:
    """Follow CLIPTextEncode links from the sampler input and rewrite text."""
    wf = json.loads(json.dumps(workflow))  # deep copy
    node = wf.get(node_id)
    if not node:
        return wf
    positive = node.get("inputs", {}).get("positive") or node.get("inputs", {}).get("negative")
    if isinstance(positive, list) and len(positive) == 2:
        text_node_id = str(positive[0])
        text_node = wf.get(text_node_id)
        if isinstance(text_node, dict):
            text_node["inputs"]["text"] = prompt_text
    return wf


async def run_comfyui(config: dict, params: dict[str, Any]) -> dict:
    base_url = config.get("base_url", "").rstrip("/")
    if not base_url:
        raise ToolError("ComfyUI tool has no base_url configured")
    workflow_text = config.get("workflow", "")
    if not workflow_text:
        raise ToolError("ComfyUI tool has no workflow configured")

    defaults = {
        k: config[k]
        for k in ("width", "height", "steps", "cfg", "seed", "model", "checkpoint")
        if k in config
    }
    filled = _fill_placeholders(workflow_text, params, defaults)
    try:
        workflow = json.loads(filled)
    except json.JSONDecodeError as exc:
        raise ToolError(f"Workflow JSON invalid after placeholder fill: {exc}")

    prompt = params.get("prompt", "")
    if prompt:
        pos_id = config.get("positive_node") or None
        neg_id = config.get("negative_node") or None
        if not pos_id and not neg_id:
            pos_id, neg_id = _find_prompt_nodes(workflow)
        if pos_id:
            workflow = _resolve_linked_prompt(workflow, pos_id, prompt)
        if neg_id and params.get("negative_prompt"):
            workflow = _resolve_linked_prompt(workflow, neg_id, params["negative_prompt"])

    client_id = str(uuid.uuid4())
    timeout = float(config.get("timeout", 300))

    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10)) as client:
        try:
            resp = await client.post(
                f"{base_url}/prompt",
                json={"prompt": workflow, "client_id": client_id},
            )
        except httpx.HTTPError as exc:
            raise ToolError(f"Could not reach ComfyUI at {base_url}: {exc}")
        if resp.status_code != 200:
            raise ToolError(f"ComfyUI rejected the prompt ({resp.status_code}): {resp.text[:300]}")
        prompt_id = resp.json().get("prompt_id")
        if not prompt_id:
            raise ToolError("ComfyUI did not return a prompt id")

        deadline = asyncio.get_event_loop().time() + timeout
        images: list[dict] = []
        error_msg = ""
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(1.5)
            try:
                hist = await client.get(f"{base_url}/history/{prompt_id}")
            except httpx.HTTPError:
                continue
            if hist.status_code != 200:
                continue
            entry = hist.json().get(prompt_id)
            if not entry:
                continue
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                error_msg = json.dumps(status.get("messages", []))[:300]
                break
            outputs = entry.get("outputs", {})
            for node_out in outputs.values():
                for img in node_out.get("images", []) or []:
                    images.append(
                        {
                            "filename": img.get("filename"),
                            "subfolder": img.get("subfolder", ""),
                            "type": img.get("type", "output"),
                        }
                    )
            if images:
                break

    if error_msg:
        raise ToolError(f"ComfyUI generation failed: {error_msg}")
    if not images:
        raise ToolError(f"ComfyUI generation timed out after {timeout:.0f}s")

    results = []
    for img in images:
        url = f"{base_url}/view?filename={img['filename']}&subfolder={img['subfolder']}&type={img['type']}"
        results.append({"type": "image", "url": url, "filename": img["filename"]})
    return {"tool": "comfyui", "results": results, "params_used": {k: v for k, v in params.items() if k != "negative_prompt"}}


TOOL_TYPES = {"comfyui": run_comfyui}


async def execute_tool(tool: dict, params: dict[str, Any]) -> dict:
    tool_type = tool["tool_type"]
    runner = TOOL_TYPES.get(tool_type)
    if not runner:
        raise ToolError(f"Unknown tool type: {tool_type}")
    config = json.loads(tool["config"]) if isinstance(tool["config"], str) else tool["config"]
    return await runner(config, params)