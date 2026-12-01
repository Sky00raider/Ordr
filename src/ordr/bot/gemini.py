"""Gemini, the bot's main model (PRD v1.5 section 11B). There is no backup model.

`Gemini` looks like the Anthropic client to the model loop (`beta.messages.create`), so the loop
and every check on what the model says or does stay as they are, whichever provider is chosen.
Each call goes to Gemini's `generateContent` REST API.

The loop keeps the history in Anthropic's shape. Our own blocks (the asker's text, the notes, tool
results) are translated for each request. The model's own turns are kept as `Part`s that hold the
part exactly as Gemini sent it, so it goes back unchanged: Google asks for every thought signature
to be returned in its original part, or a later call may fail.

Errors never hold the body, the key or the asker's words: only a status code or an error type.
"""

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx

log = logging.getLogger("ordr.bot.gemini")

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
REQUEST_SECONDS = 20.0  # one model call; the whole turn still has the loop's own limit
# Google's docs suggest MEDIUM for latency-sensitive tool turns on Gemini 4 (LOW is meant for
# classification and routing). MINIMAL and thinkingBudget are refused by Gemini 4 models.
THINKING = {"gemini-4": "MEDIUM", "gemini-3": "LOW"}
CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class GeminiError(Exception):
    """The Gemini call failed. The message holds a status or error type, never the body."""


@dataclass(frozen=True)
class Part:
    """One part of Gemini's answer. `type`, `text`, `id`, `name` and `input` are what the loop
    reads. `raw` is the part as Gemini sent it, sent back as it is in later requests."""

    type: str  # "text", "tool_use", or "other" (a thought: never shown to anyone)
    raw: dict[str, Any]
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict[str, Any] = field(default_factory=dict)


class Gemini:
    """`beta.messages.create` takes what the model loop gives Claude and answers in that shape."""

    def __init__(self, *, api_key: str, client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key.strip()
        self._client = client or httpx.AsyncClient()
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    async def close(self) -> None:
        await self._client.aclose()

    async def create(
        self,
        *,
        model: str,
        system: str,
        tools: list[dict[str, Any]],
        messages: list[Any],
        max_tokens: int,
        timeout: float = REQUEST_SECONDS,
        **_claude_only: Any,
    ) -> SimpleNamespace:
        config: dict[str, Any] = {"maxOutputTokens": max_tokens}
        level = next((v for k, v in THINKING.items() if model.startswith(k)), None)
        if level is not None:  # older models refuse thinkingLevel
            config["thinkingConfig"] = {"thinkingLevel": level}
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": _contents(messages),
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": tool["name"],
                            "description": tool["description"],
                            "parametersJsonSchema": tool["input_schema"],
                        }
                        for tool in tools
                    ]
                }
            ],
            "generationConfig": config,
        }
        seconds = min(timeout, REQUEST_SECONDS)
        try:
            async with asyncio.timeout(seconds):
                reply = await self._client.post(
                    f"{BASE_URL}/models/{model}:generateContent",
                    headers={"x-goog-api-key": self._api_key},
                    json=body,
                    timeout=seconds,
                )
        except TimeoutError:
            raise GeminiError("timeout") from None
        except httpx.HTTPError as exc:
            raise GeminiError(type(exc).__name__) from None
        if reply.status_code != 200:
            log.warning("gemini answered %s", reply.status_code)
            raise GeminiError(f"status {reply.status_code}")
        try:
            return _response(reply.json())
        except (ValueError, KeyError, TypeError, AttributeError):
            raise GeminiError("unreadable answer") from None


# ----- history, Anthropic shape to Gemini --------------------------------------------------


def _contents(messages: list[Any]) -> list[dict[str, Any]]:
    contents: list[dict[str, Any]] = []
    names: dict[str, str] = {}  # call ID -> tool name: Gemini's results need the name
    for message in messages:
        blocks = message["content"]
        if isinstance(blocks, str):
            blocks = [{"type": "text", "text": blocks}]
        parts: list[dict[str, Any]] = []
        for block in blocks:
            if isinstance(block, Part):
                if block.type == "tool_use":
                    names[block.id] = block.name
                    call = {**block.raw["functionCall"], "id": block.id}
                    parts.append({**block.raw, "functionCall": call})
                else:
                    parts.append(block.raw)
                continue
            kind = _field(block, "type")
            if kind == "text":
                if _field(block, "text"):
                    parts.append({"text": _field(block, "text")})
            elif kind == "tool_result":
                call_id = _field(block, "tool_use_id")
                key = "error" if _field(block, "is_error") else "result"
                parts.append(
                    {
                        "functionResponse": {
                            "id": call_id,
                            "name": names.get(call_id, "unknown"),
                            "response": {key: _parsed(_field(block, "content"))},
                        }
                    }
                )
        if parts:
            role = "model" if message["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": parts})
    return contents


# ----- answer, Gemini to the loop's shape ---------------------------------------------------


def _response(data: dict[str, Any]) -> SimpleNamespace:
    candidates = data.get("candidates") or []
    if not candidates:  # the prompt was blocked
        return SimpleNamespace(content=[], stop_reason="refusal")
    finish = candidates[0].get("finishReason")
    if finish == "MAX_TOKENS":
        return SimpleNamespace(content=[], stop_reason="max_tokens")
    if finish != "STOP":  # safety, a malformed call, a continuation, anything unexpected
        log.warning("gemini finished with %s", str(finish)[:40])
        return SimpleNamespace(content=[], stop_reason="refusal")
    content: list[Part] = []
    seen: set[str] = set()
    for part in candidates[0]["content"].get("parts") or []:
        if not isinstance(part, dict):
            raise TypeError("part")
        call = part.get("functionCall")
        if part.get("thought"):
            content.append(Part(type="other", raw=part))  # sent back, never shown
        elif call is not None:
            call_id = str(call.get("id") or "")
            if not CALL_ID.fullmatch(call_id) or call_id in seen:
                call_id = f"gem_{uuid.uuid4().hex}"
            seen.add(call_id)
            args = call.get("args") or {}
            content.append(
                Part(
                    type="tool_use",
                    raw=part,
                    id=call_id,
                    name=str(call["name"]),
                    input=args if isinstance(args, dict) else {},
                )
            )
        elif "text" in part or "thoughtSignature" in part:
            content.append(Part(type="text", raw=part, text=str(part.get("text") or "")))
    called = any(p.type == "tool_use" for p in content)
    return SimpleNamespace(content=content, stop_reason="tool_use" if called else "end_turn")


def _field(block: Any, name: str) -> Any:
    """A history block is a dict (ours) or an object."""
    return block.get(name) if isinstance(block, dict) else getattr(block, name, None)


def _parsed(content: Any) -> Any:
    """A tool result's JSON text as data, or the text itself."""
    if isinstance(content, str):
        try:
            return json.loads(content)
        except (ValueError, RecursionError):
            return content
    return content
