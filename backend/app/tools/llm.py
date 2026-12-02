"""Google Gemini async structured-output client (Phase 2 task 3, TDR F9).

Uses `google.genai.Client.aio.models.generate_content` with `response_mime_type="application/json"`
and `response_json_schema=schema_cls.model_json_schema()`. Contract is unchanged: every call
returns a validated Pydantic v2 instance plus exact input/output token counts.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from app.config import LLM_MAX_RETRIES, LLM_TIMEOUT

T = TypeVar("T", bound=BaseModel)

try:  # google-genai may run on httpx or httpx2 depending on install
    import httpx2 as _httpx2

    _TRANSPORT_ERRORS: tuple = (httpx.HTTPError, _httpx2.HTTPError)
except ImportError:  # pragma: no cover
    _TRANSPORT_ERRORS = (httpx.HTTPError,)

_BLOCKED_FINISH_REASONS = {
    types.FinishReason.SAFETY,
    types.FinishReason.RECITATION,
    types.FinishReason.BLOCKLIST,
    types.FinishReason.PROHIBITED_CONTENT,
    types.FinishReason.SPII,
    types.FinishReason.MODEL_ARMOR,
}


class LLMClientError(RuntimeError):
    pass


LLMError = LLMClientError


@dataclass
class LLMResult(Generic[T]):
    parsed: T
    input_tokens: int
    output_tokens: int
    model: str
    repaired: bool = False

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class StructuredLLM(Protocol):
    async def generate_structured(
        self, system_prompt: str, user_prompt: str, schema_cls: type[T], max_tokens: int = 8000
    ) -> LLMResult[T]: ...


def _is_transient_api_error(exc: errors.APIError) -> bool:
    return exc.code in (429, 503) or (exc.status or "").upper() == "RESOURCE_EXHAUSTED"


class GeminiStructuredClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        timeout: float = LLM_TIMEOUT,
        max_retries: int = LLM_MAX_RETRIES,
        retry_base_delay: float = 2.0,
        http_client=None,
    ):
        if not api_key:
            raise LLMClientError("GEMINI_API_KEY is not configured")
        http_kw: dict = {"timeout": int(timeout * 1000)}
        if http_client is not None:
            http_kw["httpx_async_client"] = http_client
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(**http_kw))
        self.model = model
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay

    async def _call_with_backoff(
        self, system_prompt: str, user_prompt: str, schema_cls: type[T], max_tokens: int
    ) -> types.GenerateContentResponse:
        # Omit temperature (deprecated in Gemini 3.5/3.6 models).
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_json_schema=schema_cls.model_json_schema(),
            max_output_tokens=max_tokens,
        )
        for retry in range(self.max_retries + 1):
            try:
                return await self._client.aio.models.generate_content(
                    model=self.model,
                    contents=user_prompt,
                    config=config,
                )
            except errors.APIError as e:
                if _is_transient_api_error(e) and retry < self.max_retries:
                    await asyncio.sleep(self.retry_base_delay * (2**retry))
                    continue
                raise LLMClientError(f"Gemini API error {e.code} ({e.status}): {e.message}") from e
            except (TimeoutError, OSError, *_TRANSPORT_ERRORS) as e:
                raise LLMClientError(f"Gemini connection/timeout error: {type(e).__name__}: {e}") from e
        raise LLMClientError("Gemini API retries exhausted")

    async def generate_structured(
        self, system_prompt: str, user_prompt: str, schema_cls: type[T], max_tokens: int = 8000
    ) -> LLMResult[T]:
        in_tok = out_tok = 0
        prompt = user_prompt
        last_err: str = ""
        for attempt in range(2):  # 1 repair attempt on invalid output (TDR D2)
            resp = await self._call_with_backoff(system_prompt, prompt, schema_cls, max_tokens)
            usage = resp.usage_metadata
            if usage is not None:
                in_tok += usage.prompt_token_count or 0
                out_tok += usage.candidates_token_count or 0

            candidate = resp.candidates[0] if resp.candidates else None
            finish_reason = candidate.finish_reason if candidate is not None else None
            if finish_reason in _BLOCKED_FINISH_REASONS:
                raise LLMClientError(f"Model declined or blocked the request (finish_reason={finish_reason.name})")

            if finish_reason == types.FinishReason.MAX_TOKENS:
                last_err = "output truncated at max_tokens"
                max_tokens = min(max_tokens * 2, 32000)
            elif not resp.text:
                fr_name = finish_reason.name if finish_reason is not None else "unknown"
                last_err = f"empty response returned (finish_reason={fr_name})"
            else:
                try:
                    parsed = schema_cls.model_validate_json(resp.text)
                    return LLMResult(parsed, in_tok, out_tok, self.model, repaired=attempt > 0)
                except ValidationError as e:
                    last_err = f"schema validation failed: {e.errors()[:3]}"

            prompt = (
                f"{user_prompt}\n\nYour previous answer was rejected: {last_err}. "
                "Return output that strictly matches the schema (all scores within [0,1])."
            )
        raise LLMClientError(f"Structured output invalid after repair attempt: {last_err}")
