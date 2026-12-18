"""OpenAI-compatible async LLM client with strict JSON validation and hard timeouts.

Designed for Groq (`https://api.groq.com/openai/v1`) or any OpenAI-compatible
endpoint. Guest and notice strings are wrapped as untrusted data, responses are
validated against Pydantic models, and failures fall back cleanly to rules.
"""

from __future__ import annotations

import json
import re
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

ModelT = TypeVar("ModelT", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


class LlmClient:
    """Bounded structured-output client with health tracking for the dashboard."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        fallback_models: tuple[str, ...] = ("qwen/qwen3.8-27b", "allam-2-7b"),
        timeout_seconds: float = 3.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._fallback_models = tuple(m for m in fallback_models if m != model)
        self._exhausted_models: set[str] = set()
        self._timeout_seconds = timeout_seconds
        self.healthy: bool = bool(api_key)
        self.last_error: str | None = None if api_key else "LLM_API_KEY not configured"
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_seconds),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            transport=transport,
        )

    async def close(self) -> None:
        """Close the HTTP connection pool."""
        await self._client.aclose()

    def _candidate_models(self) -> list[str]:
        candidates = [self._model, *self._fallback_models]
        active = [m for m in candidates if m not in self._exhausted_models]
        return active if active else [self._model]

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_content: str,
        schema_cls: type[ModelT],
        timeout_override: float | None = None,
    ) -> ModelT | None:
        """Request strict JSON matching `schema_cls`, rotating models on 429."""
        if not self._api_key:
            self.healthy = False
            self.last_error = "LLM_API_KEY missing"
            return None

        effective_timeout = (
            max(0.8, timeout_override)
            if timeout_override is not None
            else self._timeout_seconds
        )

        for model_name in self._candidate_models():
            body: dict[str, object] = {
                "model": model_name,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
            }
            try:
                response = await self._client.post(
                    "/chat/completions",
                    json=body,
                    timeout=httpx.Timeout(effective_timeout),
                )
                if response.status_code == 429:
                    self._exhausted_models.add(model_name)
                    self.last_error = f"HTTP 429 ({model_name})"
                    continue
                response.raise_for_status()
                payload = response.json()
                choices = payload.get("choices") if isinstance(payload, dict) else None
                if not isinstance(choices, list) or not choices:
                    self.last_error = "Empty LLM choices"
                    return None
                first = choices[0]
                message = first.get("message") if isinstance(first, dict) else None
                raw_content = message.get("content") if isinstance(message, dict) else None
                if not isinstance(raw_content, str):
                    self.last_error = "Missing LLM message content"
                    return None

                cleaned = _CODE_FENCE_RE.sub("", raw_content).strip()
                parsed_json = json.loads(cleaned)
                result = schema_cls.model_validate(parsed_json)
                self.healthy = True
                self.last_error = None
                return result
            except httpx.HTTPStatusError as exc:
                self.healthy = False
                self.last_error = f"HTTP {exc.response.status_code}"
                return None
            except (httpx.HTTPError, ValueError, ValidationError) as exc:
                self.healthy = False
                self.last_error = type(exc).__name__
                return None

        self.healthy = False
        return None

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_content: str,
        timeout_override: float | None = None,
    ) -> str | None:
        """Request a short plain-text guest reply, rotating models on 429."""
        if not self._api_key:
            self.healthy = False
            self.last_error = "LLM_API_KEY missing"
            return None

        effective_timeout = (
            max(0.8, timeout_override)
            if timeout_override is not None
            else self._timeout_seconds
        )
        for model_name in self._candidate_models():
            body: dict[str, object] = {
                "model": model_name,
                "temperature": 0.2,
                "max_tokens": 600,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
            }
            try:
                response = await self._client.post(
                    "/chat/completions",
                    json=body,
                    timeout=httpx.Timeout(effective_timeout),
                )
                if response.status_code == 429:
                    self._exhausted_models.add(model_name)
                    self.last_error = f"HTTP 429 ({model_name})"
                    continue
                response.raise_for_status()
                payload = response.json()
                choices = payload.get("choices") if isinstance(payload, dict) else None
                if not isinstance(choices, list) or not choices:
                    return None
                first_choice = choices[0] if isinstance(choices[0], dict) else {}
                if first_choice.get("finish_reason") == "length":
                    self.last_error = "Truncated LLM reply"
                    return None
                message = first_choice.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, str) and content.strip():
                    self.healthy = True
                    self.last_error = None
                    return content.strip()
                return None
            except httpx.HTTPStatusError as exc:
                self.healthy = False
                self.last_error = f"HTTP {exc.response.status_code}"
                return None
            except (httpx.HTTPError, ValueError) as exc:
                self.healthy = False
                self.last_error = type(exc).__name__
                return None

        self.healthy = False
        return None
