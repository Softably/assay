"""
Provider defaults and request shapes (no network: requests.post is mocked).
"""

import unittest
from unittest import mock

from astrix.agent import llm_provider
from astrix.agent.consensus_arbiter import AstrixConsensusArbiter
from astrix.agent.llm_provider import AnthropicProvider, MockLLMProvider, get_provider


def fake_response(status=200, body=None):
    res = mock.Mock()
    res.status_code = status
    res.json.return_value = body or {}
    res.text = str(body)
    return res


class TestProviderDefaults(unittest.TestCase):

    def test_ollama_and_anthropic_have_defaults(self):
        self.assertEqual(get_provider("ollama").model_name, "qwen2.5-coder:1.5b")
        self.assertEqual(get_provider("anthropic", api_key="k").model_name, "claude-opus-5-6")

    def test_model_name_is_not_leaked_across_providers(self):
        # Regression: the CLI used to send the Ollama default to every provider.
        self.assertNotEqual(get_provider("anthropic", api_key="k").model_name, "qwen2.5-coder:1.5b")

    def test_hosted_providers_without_known_default_require_model(self):
        for name in ("openai", "gemini", "generic"):
            with self.subTest(name), self.assertRaises(ValueError) as ctx:
                get_provider(name)
            self.assertIn("--model", str(ctx.exception))

    def test_explicit_model_is_kept(self):
        self.assertEqual(get_provider("openai", model_name="my-model", api_key="k").model_name, "my-model")


class TestAnthropicRequest(unittest.TestCase):

    def call(self, body, status=200):
        with mock.patch.object(llm_provider.requests, "post", return_value=fake_response(status, body)) as post:
            try:
                return AnthropicProvider(api_key="test-key").generate("sys", "prompt"), post
            except RuntimeError as exc:
                return exc, post

    def test_payload_shape(self):
        _, post = self.call({"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]})
        payload = post.call_args.kwargs["json"]
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(payload["model"], "claude-opus-5-6")
        self.assertNotIn("temperature", payload)  # rejected by current models
        self.assertGreaterEqual(payload["max_tokens"], 16000)
        self.assertEqual(payload["fallbacks"], "default")
        self.assertEqual(headers["anthropic-beta"], "server-side-fallback-2026-07-01")

    def test_reads_text_after_thinking_block(self):
        text, _ = self.call({"stop_reason": "end_turn", "content": [
            {"type": "thinking", "thinking": ""}, {"type": "text", "text": "{\"code\": 1}"}]})
        self.assertEqual(text, "{\"code\": 1}")

    def test_refusal_and_http_errors_raise(self):
        err, _ = self.call({"stop_reason": "refusal", "content": []})
        self.assertIsInstance(err, RuntimeError)
        err, _ = self.call({"error": {"message": "bad"}}, status=400)
        self.assertIn("400", str(err))


class TestConsensus(unittest.TestCase):

    def test_candidates_are_labelled_by_model(self):
        a, b = MockLLMProvider(model_name="m1"), MockLLMProvider(model_name="m2")
        decision = AstrixConsensusArbiter(providers=[a, b]).evaluate_candidates("Create OrderService class", "csharp")
        names = sorted(e.provider_name for e in decision.evaluations)
        self.assertEqual(names, ["MockLLMProvider:m1", "MockLLMProvider:m2"])

    def test_picks_the_candidate_that_compiles(self):
        # Regression: the arbiter called APIs that do not exist and crashed on every run.
        good = MockLLMProvider(model_name="good", simulate_errors=False)
        bad = MockLLMProvider(model_name="bad", simulate_errors=True)
        decision = AstrixConsensusArbiter(providers=[bad, good]).evaluate_candidates("Create OrderService class", "csharp")
        self.assertIsNotNone(decision.winner)
        self.assertEqual(decision.winner.provider_name, "MockLLMProvider:good")
        loser = next(e for e in decision.evaluations if e.provider_name.endswith(":bad"))
        self.assertFalse(loser.compilation_passed)
        self.assertTrue(loser.compiler_errors)


if __name__ == "__main__":
    unittest.main()
