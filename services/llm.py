"""OpenAI-compatible chat completions client with retries and strict JSON parsing.

The provider is deliberately not hardcoded: base URL, key, and model come from
Settings. All outbound HTTP uses one injectable httpx.AsyncClient so tests can
run offline with httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from config import Settings

MAX_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 0.25
BACKOFF_CAP_SECONDS = 2.0

ModelT = TypeVar("ModelT", bound=BaseModel)


class LLMError(RuntimeError):
    """Raised for any failure that prevents a usable model response."""


FENCE = chr(96) * 3


def strip_code_fences(text: str) -> str:
    """Remove a surrounding Markdown code fence from model output."""

    cleaned = text.strip()
    if not cleaned.startswith(FENCE):
        return cleaned
    lines = cleaned.splitlines()
    if lines and lines[0].startswith(FENCE):
        lines = lines[1:]
    if lines and lines[-1].strip() == FENCE:
        lines = lines[:-1]
    return "\n".join(lines).strip()


class AsyncLLMClient:
    """Minimal async client for an OpenAI-compatible /chat/completions endpoint."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._attempts = max(1, min(max_retries, MAX_ATTEMPTS))
        self._transport = transport
        self._sleep = sleep or asyncio.sleep
        self._client: httpx.AsyncClient | None = None

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> AsyncLLMClient:
        return cls(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            transport=transport,
            sleep=sleep,
        )

    @property
    def configured(self) -> bool:
        return bool(self._api_key and self._base_url and self._model)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def chat_text(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        temperature: float = 0.1,
        max_tokens: int = 900,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        body = await self._post(payload)
        return self._extract_content(body)

    async def chat_json(
        self,
        system: str,
        user: str,
        *,
        schema_hint: str,
        schema: type[ModelT] | None = None,
    ) -> dict[str, Any]:
        """Request a JSON object, stripping fences and optionally validating it."""

        content = await self.chat_text(
            system,
            f"{user}\n\nReturn one JSON object with this shape:\n{schema_hint}",
            json_mode=True,
        )
        cleaned = strip_code_fences(content)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            raise LLMError("LLM did not return valid JSON") from None
        if not isinstance(parsed, dict):
            raise LLMError("LLM JSON response must be an object")
        if schema is not None:
            try:
                validated = schema.model_validate(parsed)
            except ValidationError as exc:
                raise LLMError(
                    f"LLM JSON failed schema validation: {exc.error_count()} issue(s)"
                ) from None
            return validated.model_dump(mode="json")
        return parsed

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._api_key:
            raise LLMError("OPENAI_API_KEY is not configured")
        client = self._ensure_client()
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        failure: LLMError | None = None
        for attempt in range(self._attempts):
            try:
                response = await client.post(url, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                failure = LLMError(f"LLM request failed: {exc.__class__.__name__}")
            else:
                status = response.status_code
                if status == 429 or status >= 500:
                    failure = LLMError(f"LLM endpoint returned HTTP {status}")
                elif status >= 400:
                    raise LLMError(f"LLM endpoint rejected the request with HTTP {status}")
                else:
                    try:
                        body = response.json()
                    except ValueError:
                        raise LLMError("LLM endpoint returned a non-JSON body") from None
                    if not isinstance(body, dict):
                        raise LLMError("LLM endpoint returned an unexpected payload")
                    return body
            if attempt < self._attempts - 1:
                await self._sleep(self._backoff(attempt))
        raise failure or LLMError("LLM request failed")

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout),
                transport=self._transport,
                headers={"User-Agent": "tg-shared-home-bot/1.0"},
            )
        return self._client

    def _backoff(self, attempt: int) -> float:
        base = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (2**attempt))
        return base + random.uniform(0, 0.1)

    @staticmethod
    def _extract_content(body: dict[str, Any]) -> str:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("LLM response contained no choices")
        first = choices[0]
        if not isinstance(first, dict):
            raise LLMError("LLM response choice was malformed")
        message = first.get("message")
        if not isinstance(message, dict):
            raise LLMError("LLM response contained no message")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LLMError("LLM returned empty content")
        return content
