"""Offline tests for the pinned OpenRouter client."""

import io
import json
import unittest
from unittest.mock import patch

from cloud import Client, CloudError


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.client = Client("fp8", "mock-credential", 0.10)
        self.messages = [{"role": "user", "content": "Count the records."}]
        self.tools = [
            {"type": "function", "function": {"name": "count", "parameters": {"type": "object"}}}
        ]
        self.assistant = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "test-call", "type": "function", "function": {"name": "count", "arguments": "{}"}}
            ],
        }
        self.response = {
            "provider": "Pearl Research",
            "usage": {"cost": 0.001},
            "choices": [{"message": self.assistant}],
        }

    def test_pinned_requests_and_openai_message(self):
        routes = (
            ("bf16", "featherless/bf16", "Featherless", 0.045, 0.27),
            ("fp8", "pearl-research/fp8", "Pearl Research", 0.04, 0.30),
            ("int4", "darkbloom/int4", "Darkbloom", 0.024, 0.144),
        )
        for quantization, slug, name, prompt, completion in routes:
            with self.subTest(route=quantization):
                client = Client(quantization, "mock-credential", 0.10)
                self.response["provider"] = name
                with patch.object(client._opener, "open", return_value=self.response_file()) as send:
                    self.assertEqual(client.chat(self.messages, self.tools), self.assistant)
                request = send.call_args.args[0]
                self.assertEqual(request.full_url, "https://openrouter.ai/api/v1/chat/completions")
                self.assertEqual(request.get_method(), "POST")
                self.assertEqual(request.get_header("Authorization"), "Bearer mock-credential")
                self.assertGreater(send.call_args.kwargs["timeout"], 0)
                self.assertEqual(
                    json.loads(request.data),
                    {
                        "model": "qwen/qwen4-35b-a3b",
                        "messages": self.messages,
                        "tools": self.tools,
                        "provider": {
                            "only": [slug],
                            "quantizations": [quantization],
                            "allow_fallbacks": False,
                            "require_parameters": True,
                            "max_price": {"prompt": prompt, "completion": completion},
                        },
                        "stream": False,
                        "temperature": 0,
                        "max_tokens": 16_384,
                        "reasoning": {"enabled": True, "exclude": True},
                    },
                )
                self.assertEqual((client.provider, client.calls, client.spent), (name, 1, 0.001))

    def test_extra_routes_pin_model_and_reserve(self):
        routes = (
            ("q3-32b-fp8", "qwen3-32b", "deepinfra/fp8", "DeepInfra", 40_960, 0.08, 0.28),
            ("q3-30b-fp8", "qwen3-30b-a3b", "deepinfra/fp8", "DeepInfra", 40_960, 0.12, 0.50),
            ("q35-27b-fp8", "qwen3.5-27b", "deepinfra/fp8", "DeepInfra", 262_144, 0.26, 2.60),
            ("q35-35b-fp8", "qwen3.5-35b-a3b", "parasail/fp8", "Parasail", 262_144, 0.15, 1.00),
            ("q35-35b-fp4", "qwen3.5-35b-a3b", "darkbloom/fp4", "Darkbloom", 262_144, 0.065, 0.75),
            ("q38-27b-fp8", "qwen3.8-27b", "deepinfra/fp8", "DeepInfra", 262_144, 0.15, 1.875),
            ("q38-27b-bf16", "qwen3.8-27b", "crusoe/bf16", "Crusoe", 262_144, 0.25, 2.00),
            ("q38-27b-fp4", "qwen3.8-27b", "darkbloom/fp4", "Darkbloom", 262_144, 0.035, 1.50),
        )
        for key, model, slug, name, context, prompt, completion in routes:
            with self.subTest(route=key):
                budget = (context * prompt + 16_384 * completion) / 1_000_000
                under_budget = Client(key, "mock-credential", budget - 0.000001)
                with patch.object(under_budget._opener, "open") as send:
                    with self.assertRaisesRegex(CloudError, "Insufficient USD budget"):
                        under_budget.chat(self.messages, self.tools)
                    send.assert_not_called()

                client = Client(key, "mock-credential", budget)
                self.response["provider"] = name
                with patch.object(client._opener, "open", return_value=self.response_file()) as send:
                    self.assertEqual(client.chat(self.messages, self.tools), self.assistant)
                request = json.loads(send.call_args.args[0].data)
                self.assertEqual(request["model"], f"qwen/{model}")
                self.assertEqual(
                    request["provider"],
                    {
                        "only": [slug],
                        "quantizations": [slug.rsplit("/", 1)[1]],
                        "allow_fallbacks": False,
                        "require_parameters": True,
                        "max_price": {"prompt": prompt, "completion": completion},
                    },
                )
                self.assertEqual(client.provider, name)

    def test_insufficient_reserve_prevents_request(self):
        client = Client("bf16", "mock-credential", 0.05)
        with patch.object(client._opener, "open") as send:
            with self.assertRaisesRegex(CloudError, "Insufficient USD budget"):
                client.chat(self.messages, self.tools)
            send.assert_not_called()
        self.assertEqual((client.calls, client.spent), (0, 0.0))

    def test_timeout_retains_reserve_without_retry_or_error_details(self):
        with patch.object(
            self.client._opener, "open", side_effect=TimeoutError("mock-credential")
        ) as send:
            with self.assertRaisesRegex(CloudError, "^OpenRouter request failed or returned invalid JSON$"):
                self.client.chat(self.messages, self.tools)
            send.assert_called_once()
        self.assertEqual(self.client.calls, 1)
        self.assertAlmostEqual(self.client.spent, 0.04685824)

    def test_missing_charge_retains_reserve(self):
        del self.response["usage"]
        with patch.object(self.client._opener, "open", return_value=self.response_file()):
            with self.assertRaisesRegex(CloudError, "valid USD charge"):
                self.client.chat(self.messages, self.tools)
        self.assertAlmostEqual(self.client.spent, 0.04685824)

    def test_unexpected_provider_keeps_reported_cost(self):
        self.response["provider"] = "response details"
        with patch.object(self.client._opener, "open", return_value=self.response_file()):
            with self.assertRaisesRegex(CloudError, "^Unexpected OpenRouter response provider$"):
                self.client.chat(self.messages, self.tools)
        self.assertEqual(self.client.spent, 0.001)

    def test_charge_above_ceiling_keeps_reported_cost(self):
        self.response["usage"]["cost"] = 0.06
        with patch.object(self.client._opener, "open", return_value=self.response_file()):
            with self.assertRaisesRegex(CloudError, "exceeded reserved ceiling"):
                self.client.chat(self.messages, self.tools)
        self.assertEqual(self.client.spent, 0.06)

    def response_file(self):
        """Return a BytesIO HTTP response body containing the fixture JSON."""
        return io.BytesIO(json.dumps(self.response).encode())


if __name__ == "__main__":
    unittest.main()
