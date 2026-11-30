"""Anthropic async structured-output client (Phase 2 task 3, TDR F9).

The SRS asks for forced tool use (tool_choice={"type":"tool"}); Claude Sonnet 5.5 rejects forced
tool choice with HTTP 400, so we use the SDK's structured outputs (`messages.parse` with a Pydantic
`output_format`). Contract is unchanged: every call returns a validated Pydantic v2 instance plus
exact input/output token counts.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from app.config import LLM_MAX_RETRIES, LLM_TIMEOUT

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    pass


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
    async def generate_structured(self, system_prompt: str, user_prompt: str, schema_cls: type[T], max_tokens: int = 8000) -> LLMResult[T]: ...


class AnthropicStructuredClient:
    def __init__(self, api_key: str, model: str, timeout: float = LLM_TIMEOUT, max_retries: int = LLM_MAX_RETRIES, http_client=None):
        if not api_key:
            raise LLMError("ANTHROPIC_API_KEY is not configured")
        kw = dict(api_key=api_key, timeout=timeout, max_retries=max_retries)
        if http_client is not None:
            kw["http_client"] = http_client
        self._client = anthropic.AsyncAnthropic(**kw)
        self.model = model

    async def _call(self, system_prompt: str, user_prompt: str, schema_cls: type[T], max_tokens: int):
        return await self._client.beta.messages.parse(
            model=self.model,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
            output_format=schema_cls,
            betas=[FALLBACK_BETA],
            fallbacks="default",  # server-side refusal fallback
        )

    async def generate_structured(self, system_prompt: str, user_prompt: str, schema_cls: type[T], max_tokens: int = 8000) -> LLMResult[T]:
        in_tok = out_tok = 0
        prompt = user_prompt
        last_err: str = ""
        for attempt in range(2):  # 1 repair attempt on invalid output (TDR D2)
            try:
                msg = await self._call(system_prompt, prompt, schema_cls, max_tokens)
            except ValidationError as e:
                last_err = f"schema validation failed: {e.errors()[:3]}"
            except anthropic.APITimeoutError as e:
                raise LLMError(f"Anthropic API timeout after retries: {e}") from e
            except anthropic.RateLimitError as e:
                raise LLMError(f"Anthropic rate limited (429) after retries: {e.message}") from e
            except anthropic.APIStatusError as e:
                raise LLMError(f"Anthropic API error {e.status_code}: {e.message}") from e
            except anthropic.APIConnectionError as e:
                raise LLMError(f"Anthropic connection error: {e}") from e
            else:
                in_tok += msg.usage.input_tokens or 0
                out_tok += msg.usage.output_tokens or 0
                if msg.stop_reason == "refusal":
                    raise LLMError("Model declined the request (refusal)")
                if msg.stop_reason == "max_tokens":
                    last_err = "output truncated at max_tokens"
                    max_tokens = min(max_tokens * 2, 32000)
                elif msg.parsed_output is not None:
                    return LLMResult(msg.parsed_output, in_tok, out_tok, msg.model, repaired=attempt > 0)
                else:
                    last_err = "no parsed output returned"
            prompt = (
                f"{user_prompt}\n\nYour previous answer was rejected: {last_err}. "
                "Return output that strictly matches the schema (all scores within [0,1])."
            )
        raise LLMError(f"Structured output invalid after repair attempt: {last_err}")
