"""Gemini REST client with nonce-tagged untrusted framing and offline error handling."""

from __future__ import annotations

import json
import os
import re
import secrets
from typing import Any

import httpx

DEFAULT_MODEL = "gemini-3.8-flash"
_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)


class LLMError(RuntimeError):
    """Raised when an LLM call cannot produce a valid structured response."""


def get_api_key() -> str:
    """Return Gemini API key from environment if configured."""
    return (os.environ.get("GEMINI_API_KEY") or os.environ.get("STRATA_API_KEY") or "").strip()


def get_model_name(override: str | None = None) -> str:
    """Resolve model name from explicit override, env, or default."""
    if override and override.strip():
        return override.strip()
    return os.environ.get("STRATA_MODEL", "").strip() or DEFAULT_MODEL


def wrap_untrusted(label: str, text: str) -> str:
    """Fence untrusted repository text inside a random-nonce XML tag."""
    safe_label = re.sub(r"[^a-zA-Z0-9_-]", "_", label)
    nonce = secrets.token_hex(6)
    closing = f"</{safe_label}>"
    sanitized = text.replace(closing, f"</{safe_label}_escaped>")
    return f'<{safe_label} nonce="{nonce}">\n{sanitized}\n{closing}'


def _strip_json_fences(raw: str) -> str:
    stripped = raw.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


class GeminiClient:
    """Minimal httpx-based Gemini JSON client supporting mock transports."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else get_api_key()
        self.model = get_model_name(model)
        if timeout is not None:
            self.timeout = timeout
        else:
            env_timeout = os.environ.get("STRATA_LLM_TIMEOUT", "").strip()
            self.timeout = float(env_timeout) if env_timeout else 15.0
        self.transport = transport

    def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        """Request structured JSON output from Gemini or raise LLMError."""
        if not self.api_key:
            raise LLMError("GEMINI_API_KEY is not set")

        url = _ENDPOINT_TEMPLATE.format(model=self.model)
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.1,
            },
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}

        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
                resp = client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise LLMError(f"Gemini request failed: {exc}") from exc

        if resp.status_code >= 400:
            raise LLMError(f"Gemini API returned HTTP {resp.status_code}")

        try:
            data = resp.json()
            candidates = data.get("candidates") or []
            parts = candidates[0]["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts)
            parsed = json.loads(_strip_json_fences(text))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Invalid Gemini JSON payload: {exc}") from exc

        if not isinstance(parsed, dict):
            raise LLMError("Expected a JSON object from Gemini")
        return parsed
