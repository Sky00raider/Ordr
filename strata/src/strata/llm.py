"""Gemini 3.8 Flash REST client with JSON/text helpers and clean offline fallback."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

DEFAULT_MODEL = "gemini-3.8-flash"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiClient:
    """Minimal REST client for Gemini generateContent; injects mock transports in tests."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        *,
        timeout: float = 15.0,
        client: httpx.Client | None = None,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        self.api_key = resolved_key.strip()
        self.model = (model or os.environ.get("STRATA_MODEL") or DEFAULT_MODEL).strip()
        self.timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout)

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> GeminiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _call(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_mode: bool = False,
        temperature: float = 0.2,
    ) -> str | None:
        if not self.api_key:
            return None
        url = GEMINI_ENDPOINT.format(model=self.model)
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature},
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if json_mode:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        try:
            resp = self._client.post(
                url,
                headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=self.timeout,
            )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        try:
            body = resp.json()
            candidates = body["candidates"]
            parts = candidates[0]["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts).strip()
            return text or None
        except (ValueError, KeyError, IndexError, TypeError):
            return None

    def generate_text(self, prompt: str, *, system: str | None = None) -> str | None:
        return self._call(prompt, system=system, json_mode=False)

    def generate_json(self, prompt: str, *, system: str | None = None) -> dict[str, Any] | None:
        raw = self._call(prompt, system=system, json_mode=True)
        if not raw:
            return None
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()
        try:
            parsed = json.loads(cleaned)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
