"""Gemini as the backup model, used only when the Claude call fails.

`FallbackClient` looks like the Anthropic client to the model loop (`beta.messages.create`), so
the loop and every check on what the model says or does stay as they are. If Claude answers with
an API error or takes too long, the same request goes to Gemini's `generateContent` REST API, and
Claude is left alone for a short while. A Claude refusal is an answer, not a failure: it does not
go to Gemini.

The history stays in Anthropic's shape. It is translated for each Gemini request, and Gemini's
answer comes back as Anthropic blocks, so either model can pick up where the other stopped, also
in the middle of a tool loop.

Gemini wants the thought signature it gave with a tool call sent back with that call. We keep
them here by call ID. A call Claude made has none: it gets the value Google documents for that.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock

log = logging.getLogger("ordr.bot.gemini")

DEFAULT_MODEL = "gemini-3.8-flash"
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
# With a backup, Claude gets less time, so that Gemini can still answer inside the turn's limit.
PRIMARY_SECONDS = 20.0
REQUEST_SECONDS = 30.0
# After a failure, go straight to Gemini for this long.
COOLDOWN_SECONDS = 60.0
SKIP_SIGNATURE = "skip_thought_signature_validator"
MAX_SIGNATURES = 500
CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class GeminiError(Exception):
    """The Gemini call failed. The message holds a status or error type, never the body."""


class Gemini:
    """`create` takes what the model loop gives Claude and answers in the same shape."""

    def __init__(self, *, api_key: str, client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key.strip()
        self._client = client or httpx.AsyncClient()
        # call ID -> signature, or None for a call Gemini made without one (parallel calls)
        self._signatures: dict[str, str | None] = {}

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
        if not model.startswith(("gemini-1", "gemini-2")):  # older models refuse thinkingLevel
            config["thinkingConfig"] = {"thinkingLevel": "LOW"}
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages),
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
        try:
            reply = await self._client.post(
                f"{BASE_URL}/models/{model}:generateContent",
                headers={"x-goog-api-key": self._api_key},
                json=body,
                timeout=min(timeout, REQUEST_SECONDS),
            )
        except httpx.HTTPError as exc:
            raise GeminiError(type(exc).__name__) from None
        if reply.status_code != 200:
            log.warning("gemini answered %s", reply.status_code)
            raise GeminiError(f"status {reply.status_code}")
        try:
            return self._response(reply.json())
        except (ValueError, KeyError, TypeError, AttributeError):
            raise GeminiError("unreadable answer") from None

    # ----- history, Anthropic to Gemini -------------------------------------------------

    def _contents(self, messages: list[Any]) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        names: dict[str, str] = {}  # call ID -> tool name: Gemini's results need the name
        for message in messages:
            blocks = message["content"]
            if isinstance(blocks, str):
                blocks = [{"type": "text", "text": blocks}]
            parts: list[dict[str, Any]] = []
            first_call = True
            for block in blocks:
                kind = _field(block, "type")
                if kind == "text":
                    if _field(block, "text"):
                        parts.append({"text": _field(block, "text")})
                elif kind == "tool_use":
                    call_id, name = _field(block, "id"), _field(block, "name")
                    names[call_id] = name
                    part: dict[str, Any] = {
                        "functionCall": {
                            "id": call_id,
                            "name": name,
                            "args": _field(block, "input"),
                        }
                    }
                    if call_id in self._signatures:
                        signature = self._signatures[call_id]
                    else:
                        signature = SKIP_SIGNATURE if first_call else None
                    if signature:
                        part["thoughtSignature"] = signature
                    first_call = False
                    parts.append(part)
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
                # Anything else (Claude's thinking blocks) means nothing to Gemini.
            if parts:
                role = "model" if message["role"] == "assistant" else "user"
                contents.append({"role": role, "parts": parts})
        return contents

    # ----- answer, Gemini to Anthropic --------------------------------------------------

    def _response(self, data: dict[str, Any]) -> SimpleNamespace:
        candidates = data.get("candidates") or []
        if not candidates:  # the prompt was blocked
            return SimpleNamespace(content=[], stop_reason="refusal")
        finish = candidates[0].get("finishReason")
        if finish == "MAX_TOKENS":
            return SimpleNamespace(content=[], stop_reason="max_tokens")
        if finish != "STOP":  # safety, a malformed call, anything unexpected
            return SimpleNamespace(content=[], stop_reason="refusal")
        content: list[Any] = []
        called = False
        for part in candidates[0]["content"].get("parts") or []:
            if part.get("thought"):
                continue  # the model's reasoning is never shown to anyone
            call = part.get("functionCall")
            if call is not None:
                called = True
                call_id = str(call.get("id") or "")
                if not CALL_ID.fullmatch(call_id) or call_id in self._signatures:
                    call_id = f"gem_{uuid.uuid4().hex}"
                self._remember(call_id, part.get("thoughtSignature"))
                content.append(
                    BetaToolUseBlock(
                        type="tool_use",
                        id=call_id,
                        name=call["name"],
                        input=call.get("args") or {},
                    )
                )
            elif part.get("text"):
                content.append(BetaTextBlock(type="text", text=part["text"]))
        return SimpleNamespace(content=content, stop_reason="tool_use" if called else "end_turn")

    def _remember(self, call_id: str, signature: str | None) -> None:
        self._signatures[call_id] = signature
        while len(self._signatures) > MAX_SIGNATURES:
            del self._signatures[next(iter(self._signatures))]


class GeminiClient:
    """Gemini as the main model (LLM_PROVIDER=gemini). Looks like the Anthropic client to `Llm`,
    so the loop and its checks are the same as with Claude."""

    def __init__(self, gemini: Gemini) -> None:
        self._gemini = gemini
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=gemini.create))

    async def close(self) -> None:
        await self._gemini.close()


class FallbackClient:
    """Claude first, Gemini when Claude fails. Looks like the Anthropic client to `Llm`."""

    def __init__(
        self,
        *,
        primary: Any,
        backup: Gemini,
        backup_model: str,
        primary_seconds: float = PRIMARY_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._primary = primary
        self._backup = backup
        self._backup_model = backup_model
        self._primary_seconds = primary_seconds
        self._clock = clock
        self._skip_primary_until: float | None = None
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def close(self) -> None:
        await self._backup.close()

    async def _create(self, **request: Any) -> Any:
        if self._skip_primary_until is None or self._clock() >= self._skip_primary_until:
            try:
                async with asyncio.timeout(self._primary_seconds):
                    return await self._primary.beta.messages.create(**request)
            except (anthropic.APIError, TimeoutError) as exc:
                # The type only: an error message could hold the parent's words.
                log.warning("claude failed (%s); using gemini", type(exc).__name__)
                self._skip_primary_until = self._clock() + COOLDOWN_SECONDS
        return await self._backup.create(**{**request, "model": self._backup_model})


def _field(block: Any, name: str) -> Any:
    """A history block is a dict (ours) or an SDK object (the model's)."""
    return block.get(name) if isinstance(block, dict) else getattr(block, name, None)


def _parsed(content: Any) -> Any:
    """A tool result's JSON text as data, or the text itself."""
    if isinstance(content, str):
        try:
            return json.loads(content)
        except (ValueError, RecursionError):
            return content
    return content
