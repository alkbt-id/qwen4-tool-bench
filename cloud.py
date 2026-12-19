"""Pinned OpenRouter routes for the Qwen tool benchmark."""

import json
import math
import threading
from http.client import HTTPException
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

MODEL = "qwen/qwen4-35b-a3b"
URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_TOKENS = 16_384
TIMEOUT_SECONDS = 120

# Each route specifies endpoint slug, response provider, context tokens, and
# maximum prompt and completion prices in USD per million tokens.
ROUTES = {
    "bf16": ("featherless/bf16", "Featherless", 1_048_576, 0.045, 0.27),
    "fp8": ("pearl-research/fp8", "Pearl Research", 1_048_576, 0.04, 0.30),
    "int4": ("darkbloom/int4", "Darkbloom", 1_048_576, 0.024, 0.144),
}


# Additional routes list the canonical model and quantization ahead of the
# same endpoint, provider, context and pricing fields as ROUTES.
EXTRA_ROUTES = {
    "q3-32b-fp8": ("qwen/qwen3-32b", "fp8", "deepinfra/fp8", "DeepInfra", 40_960, 0.08, 0.28),
    "q3-30b-fp8": ("qwen/qwen3-30b-a3b", "fp8", "deepinfra/fp8", "DeepInfra", 40_960, 0.12, 0.50),
    "q35-27b-fp8": ("qwen/qwen3.5-27b", "fp8", "deepinfra/fp8", "DeepInfra", 262_144, 0.26, 2.60),
    "q35-35b-fp8": ("qwen/qwen3.5-35b-a3b", "fp8", "parasail/fp8", "Parasail", 262_144, 0.15, 1.00),
    "q35-35b-fp4": ("qwen/qwen3.5-35b-a3b", "fp4", "darkbloom/fp4", "Darkbloom", 262_144, 0.065, 0.75),
    "q38-27b-fp8": ("qwen/qwen3.8-27b", "fp8", "deepinfra/fp8", "DeepInfra", 262_144, 0.15, 1.875),
    "q38-27b-bf16": ("qwen/qwen3.8-27b", "bf16", "crusoe/bf16", "Crusoe", 262_144, 0.25, 2.00),
    "q38-27b-fp4": ("qwen/qwen3.8-27b", "fp4", "darkbloom/fp4", "Darkbloom", 262_144, 0.035, 1.50),
}

class CloudError(RuntimeError):
    """An OpenRouter request failed a transport, budget, or response check."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Reject redirect of req (Request) with response fp, code, msg and headers.

        newurl (str) is the redirect destination. Returning None disallows it.
        """
        return None


class Client:
    """Run one pinned route under an in-memory USD budget."""

    def __init__(self, quantization, api_key, budget):
        """Initialize the client and return None.

        quantization (str) is a pinned route key from ROUTES or EXTRA_ROUTES.
        api_key (str) is the OpenRouter bearer credential.
        budget (float) is the finite nonnegative USD available to this client.

        provider (str) exposes the expected response provider. calls (int)
        counts requests attempted. spent (float) includes verified charges
        and full reservations for requests whose charge is uncertain.
        """
        if quantization not in ROUTES and quantization not in EXTRA_ROUTES:
            raise ValueError("Unsupported OpenRouter quantization")
        if not isinstance(api_key, str) or not api_key or any(
            not 33 <= ord(char) <= 126 for char in api_key
        ):
            raise ValueError("Expected a nonempty OpenRouter API key")
        if type(budget) not in (float, int) or not math.isfinite(budget) or budget < 0:
            raise ValueError("Expected a finite nonnegative USD budget")

        if quantization in ROUTES:
            self._model = MODEL
            slug, self.provider, context, prompt, completion = ROUTES[quantization]
        else:
            self._model, quantization, slug, self.provider, context, prompt, completion = (
                EXTRA_ROUTES[quantization]
            )
        self._routing = dict(
            only=[slug],
            quantizations=[quantization],
            allow_fallbacks=False,
            require_parameters=True,
            max_price=dict(prompt=prompt, completion=completion),
        )
        self._reserve = (context * prompt + MAX_TOKENS * completion) / 1_000_000
        self._api_key = api_key
        self._budget = budget
        self._opener = build_opener(_NoRedirect())
        self._lock = threading.Lock()
        self.spent = 0.0
        self.calls = 0

    def chat(self, messages, tools):
        """Return an assistant message dict with role, content and tool_calls.

        messages (list[dict]) is the ordered OpenAI-format chat history,
        including tool results with tool_call_id when applicable.
        tools (list[dict]) contains OpenAI-format tool definitions in supplied order.

        content is str or None. tool_calls is a list of OpenAI-format call
        dicts in response order, empty when the assistant requested no tools.
        """
        try:
            body = json.dumps(
                dict(
                    model=self._model,
                    messages=messages,
                    tools=tools,
                    provider=self._routing,
                    temperature=0,
                    stream=False,
                    max_tokens=MAX_TOKENS,
                    reasoning=dict(enabled=True, exclude=True),
                ),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, OverflowError):
            raise CloudError("Invalid OpenRouter request payload") from None

        request = Request(
            URL,
            data=body,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with self._lock:
            if self.spent + self._reserve > self._budget:
                raise CloudError("Insufficient USD budget for OpenRouter request")
            spent_before = self.spent
            self.spent += self._reserve
            self.calls += 1

            try:
                with self._opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                    raw = json.load(response)
            except (URLError, OSError, HTTPException, ValueError, RecursionError):
                raise CloudError("OpenRouter request failed or returned invalid JSON") from None

            if not isinstance(raw, dict):
                raise CloudError("Invalid OpenRouter response")
            usage = raw.get("usage")
            cost = usage.get("cost") if isinstance(usage, dict) else None
            if type(cost) not in (int, float) or not 0 <= cost < math.inf:
                raise CloudError("OpenRouter response omitted a valid USD charge")
            if cost > self._reserve:
                self.spent = spent_before + cost
                raise CloudError("OpenRouter charge exceeded reserved ceiling")
            self.spent = spent_before + cost

            provider = raw.get("provider")
            if not isinstance(provider, str) or provider.casefold() != self.provider.casefold():
                raise CloudError("Unexpected OpenRouter response provider")

            try:
                message = raw["choices"][0]["message"]
                content = message.get("content")
                tool_calls = message.get("tool_calls")
            except (AttributeError, IndexError, KeyError, TypeError):
                raise CloudError("OpenRouter response omitted an assistant message") from None
            if message.get("role") != "assistant" or (
                content is not None and not isinstance(content, str)
            ) or (tool_calls is not None and not isinstance(tool_calls, list)):
                raise CloudError("Invalid OpenRouter assistant message")
            return dict(role="assistant", content=content, tool_calls=tool_calls or [])
