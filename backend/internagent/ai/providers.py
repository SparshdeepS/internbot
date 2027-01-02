"""Model providers. Each takes a prompt plus a JSON schema and returns raw JSON text with token counts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from internagent.config import AIProvider

# USD per million tokens, used when the applicant has not entered prices. Source: Anthropic list prices, Dec 2026.
ANTHROPIC_PRICES = {
    "claude-opus-5-6": (4.0, 20.0),
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-haiku-5-5": (0.1, 0.5),
}


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class RawCompletion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class Provider(Protocol):
    config: AIProvider

    async def complete(self, system: str, user: str, schema: dict[str, Any], max_tokens: int) -> RawCompletion: ...

    async def health(self) -> str: ...


def wire_schema(schema: dict[str, Any], *, keep_lengths: bool = False) -> dict[str, Any]:
    """Inline $refs and drop keywords providers reject. Bounds are still enforced after parsing.

    `keep_lengths` keeps maxLength/maxItems. Ollama compiles them into its grammar, which is what stops
    small models from thinking out loud inside a string field until they hit the token limit.
    """
    defs = schema.get("$defs", {})
    drop = {
        "$defs",
        "title",
        "default",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    }

    if keep_lengths:
        drop -= {"maxLength", "maxItems"}

    def walk(node: Any, in_properties: bool = False) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
        out = {k: walk(v, k == "properties") for k, v in node.items() if in_properties or k not in drop}
        if not in_properties and out.get("type") == "object":
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}))
        return out

    return walk(schema)


class _HTTPProvider:
    def __init__(
        self, config: AIProvider, api_key: str | None = None, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.config, self._key, self._transport = config, api_key, transport

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        return httpx.AsyncClient(
            timeout=timeout or self.config.timeout_seconds, headers=headers, transport=self._transport
        )

    async def _post(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            async with self._client() as client:
                resp = await client.post(url, json=body)
        except httpx.ReadTimeout as exc:
            raise ProviderError(
                f"{self.config.model} needed more than {self.config.timeout_seconds} seconds on this computer. "
                "Raise the time limit or choose a smaller model under Settings, AI models"
            ) from exc
        except httpx.TransportError as exc:
            raise ProviderError(
                f"cannot reach {self.config.kind} at {self.config.base_url}: {type(exc).__name__}"
            ) from exc
        if resp.status_code >= 400:
            raise ProviderError(
                f"{self.config.kind} returned {resp.status_code}: {resp.text[:200]}",
                retryable=resp.status_code in (408, 409, 429) or resp.status_code >= 500,
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise ProviderError(f"{self.config.kind} returned invalid JSON") from exc


class OllamaProvider(_HTTPProvider):
    """Native Ollama API: supports schema-constrained decoding and switching Qwen's thinking off."""

    async def complete(self, system: str, user: str, schema: dict[str, Any], max_tokens: int) -> RawCompletion:
        data = await self._post(
            f"{self.config.base_url or 'http://localhost:11434'}/api/chat",
            {
                "model": self.config.model,
                "stream": False,
                "think": False,
                "format": wire_schema(schema, keep_lengths=True),
                "keep_alive": "30m",
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "options": {"temperature": 0, "num_ctx": self.config.context_tokens, "num_predict": max_tokens},
            },
        )
        return RawCompletion(data["message"]["content"], data.get("prompt_eval_count", 0), data.get("eval_count", 0))

    async def health(self) -> str:
        try:
            async with self._client(5) as client:
                resp = await client.get(f"{self.config.base_url or 'http://localhost:11434'}/api/tags")
                names = [m["name"] for m in resp.json().get("models", [])]
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"Ollama is not reachable: {type(exc).__name__}") from exc
        wanted = self.config.model if ":" in self.config.model else self.config.model + ":latest"
        if wanted not in names:
            raise ProviderError(
                f"Model {self.config.model} is not installed. Run: ollama pull {self.config.model}", retryable=False
            )
        return f"{self.config.model} is ready"


class OpenAICompatibleProvider(_HTTPProvider):
    """vLLM, llama.cpp, LM Studio, hosted Qwen, or any other /v1/chat/completions endpoint."""

    async def complete(self, system: str, user: str, schema: dict[str, Any], max_tokens: int) -> RawCompletion:
        data = await self._post(
            f"{self.config.base_url}/chat/completions",
            {
                "model": self.config.model,
                "temperature": 0,
                "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "result", "strict": True, "schema": wire_schema(schema)},
                },
            },
        )
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("endpoint returned no choices") from exc
        usage = data.get("usage") or {}
        return RawCompletion(text, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))

    async def health(self) -> str:
        try:
            async with self._client(8) as client:
                resp = await client.get(f"{self.config.base_url}/models")
        except httpx.HTTPError as exc:
            raise ProviderError(f"endpoint is not reachable: {type(exc).__name__}") from exc
        if resp.status_code in (401, 403):
            raise ProviderError("endpoint rejected the API key", retryable=False)
        return f"endpoint responded with {resp.status_code}"


class AnthropicProvider:
    """Optional paid fallback through the official SDK (`pip install internagent[claude]`)."""

    def __init__(self, config: AIProvider, api_key: str | None = None, client: Any = None):
        self.config = config
        if client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise ProviderError(
                    "install the Claude extra: pip install 'internagent[claude]'", retryable=False
                ) from exc
            # Without an explicit key the SDK resolves its own credentials (environment or `ant auth login`).
            client = anthropic.AsyncAnthropic(api_key=api_key, timeout=config.timeout_seconds)
        self._client = client

    async def complete(self, system: str, user: str, schema: dict[str, Any], max_tokens: int) -> RawCompletion:
        import anthropic

        try:
            resp = await self._client.messages.create(
                model=self.config.model,
                max_tokens=max(max_tokens, 16000),
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": wire_schema(schema)}},
            )
        except anthropic.AuthenticationError as exc:
            raise ProviderError("Claude API rejected the credentials", retryable=False) from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError("Claude API rate limit reached") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Claude API returned {exc.status_code}", retryable=exc.status_code >= 500) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError("cannot reach the Claude API") from exc
        usage = (resp.usage.input_tokens, resp.usage.output_tokens)
        if resp.stop_reason != "end_turn":  # refusal, max_tokens, schema_enforcement_failed
            return RawCompletion("", *usage)
        text = next((b.text for b in reversed(resp.content) if b.type == "text"), "")
        return RawCompletion(text, *usage)

    async def health(self) -> str:
        import anthropic

        try:
            await self._client.models.retrieve(self.config.model)
        except anthropic.APIError as exc:
            raise ProviderError(f"Claude API check failed: {type(exc).__name__}") from exc
        return f"{self.config.model} is available"


def build_provider(config: AIProvider, api_key: str | None) -> Provider:
    if config.kind == "ollama":
        return OllamaProvider(config, api_key)
    if config.kind == "openai_compatible":
        if not config.base_url:
            raise ProviderError("an OpenAI-compatible provider needs a base URL", retryable=False)
        return OpenAICompatibleProvider(config, api_key)
    return AnthropicProvider(config, api_key)


def cost_usd(config: AIProvider, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = config.input_cost_per_mtok, config.output_cost_per_mtok
    if not (price_in or price_out) and config.kind == "anthropic":
        price_in, price_out = ANTHROPIC_PRICES.get(config.model, (10.0, 50.0))  # unknown model: assume expensive
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


def loads_object(text: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating code fences and leading prose from weaker servers."""
    text = text.strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the response")
    value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("response is not a JSON object")
    return value
