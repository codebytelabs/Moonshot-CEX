"""
ChatLLM provider abstraction.
Implements OpenRouter, OpenAI, Anthropic, Ollama, and Stub providers via httpx.
No LLM SDK dependency — pure httpx calls.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, runtime_checkable

import httpx
from loguru import logger


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ChatResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage_input_tokens: int = 0
    usage_output_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""
    latency_ms: int = 0


# ── Per-model cost table (USD per 1k tokens) ─────────────────────────────────
_COST_TABLE: dict[str, tuple[float, float]] = {
    "anthropic/claude-haiku-4.5": (0.00080, 0.00400),
    "anthropic/claude-3-5-haiku": (0.00080, 0.00400),
    "google/gemini-2.5-flash-lite-preview-09-2025": (0.00010, 0.00040),
    "google/gemini-flash-1.5": (0.000075, 0.0003),
    "openai/gpt-4o-mini": (0.00015, 0.0006),
    "openai/gpt-4o": (0.0025, 0.01),
    "deepseek/deepseek-v3": (0.00014, 0.00028),
}

_DEFAULT_COST = (0.0002, 0.0008)  # fallback per 1k tokens


def _estimate_cost(model: str, in_tok: int, out_tok: int) -> float:
    in_rate, out_rate = _COST_TABLE.get(model, _DEFAULT_COST)
    return (in_tok / 1000 * in_rate) + (out_tok / 1000 * out_rate)


@runtime_checkable
class ChatLLM(Protocol):
    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> ChatResponse: ...


class OpenRouterChatLLM:
    """OpenRouter-compatible ChatLLM via httpx."""

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = "https://openrouter.ai/api/v1",
        timeout: float = 60.0,
    ):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> ChatResponse:
        t0 = time.monotonic()
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                json=body,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "HTTP-Referer": "https://moonshot-cex.local",
                    "X-Title": "Moonshot-CEX Swarm",
                },
            )
            resp.raise_for_status()
            data = resp.json()

        latency_ms = int((time.monotonic() - t0) * 1000)
        choice = data["choices"][0]
        msg = choice["message"]

        text = msg.get("content") or ""
        tool_calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            args = tc["function"].get("arguments", "{}")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            tool_calls.append(ToolCall(id=tc["id"], name=tc["function"]["name"], arguments=args))

        usage = data.get("usage", {})
        in_tok = usage.get("prompt_tokens", 0)
        out_tok = usage.get("completion_tokens", 0)

        return ChatResponse(
            text=text,
            tool_calls=tool_calls,
            usage_input_tokens=in_tok,
            usage_output_tokens=out_tok,
            cost_usd=_estimate_cost(self.model, in_tok, out_tok),
            model=self.model,
            latency_ms=latency_ms,
        )


class OllamaChatLLM(OpenRouterChatLLM):
    """Ollama via its OpenAI-compatible /api/chat endpoint."""

    def __init__(self, model: str, base_url: str = "http://localhost:11434/v1", timeout: float = 120.0):
        super().__init__(api_key="ollama", model=model, base_url=base_url, timeout=timeout)

    async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
        resp = await super().chat(messages, tools=tools, temperature=temperature, max_tokens=max_tokens)
        resp.cost_usd = 0.0
        return resp


class StubChatLLM:
    """Deterministic stub for tests. Returns canned responses."""

    def __init__(self, responses: list[str] | None = None):
        self._responses = responses or []
        self._idx = 0

    async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
        if self._responses:
            text = self._responses[self._idx % len(self._responses)]
            self._idx += 1
        else:
            text = "Stub response: proceed with caution."
        return ChatResponse(text=text, model="stub", latency_ms=1)


def build_provider(cfg) -> ChatLLM:
    """Build the right ChatLLM from config."""
    provider = cfg.agent_provider.lower()
    model = cfg.agent_model or cfg.openrouter_primary_model

    if provider in ("openrouter", "openai", "anthropic"):
        return OpenRouterChatLLM(
            api_key=cfg.openrouter_api_key or "",
            model=model,
            base_url=cfg.openrouter_base_url,
        )
    elif provider == "ollama":
        return OllamaChatLLM(model=model)
    elif provider == "stub":
        return StubChatLLM()
    else:
        logger.warning(f"[providers] Unknown provider '{provider}', falling back to OpenRouter")
        return OpenRouterChatLLM(
            api_key=cfg.openrouter_api_key or "",
            model=model,
            base_url=cfg.openrouter_base_url,
        )
