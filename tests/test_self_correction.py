"""
Astrix AI - Self-Correction Determinism Loop Integration Tests

Verifies end-to-end functionality of Layer 3 Self-Correction Loop.
Ensures that initial compilation failure triggers feedback prompt, and subsequent attempt succeeds!
"""

import unittest
from astrix.agent.generator import AstrixCodeGenerator
from astrix.agent.llm_provider import MockLLMProvider
from astrix.core.config import AstrixConfig
from astrix.core.correction_loop import AstrixDeterminismLoop


class TestSelfCorrectionLoop(unittest.TestCase):

    def test_csharp_self_correction_flow(self):
        # MockLLMProvider is configured to fail on attempt 1 (CS0246 & CS0103) and pass on attempt 2
        provider = MockLLMProvider(simulate_errors=True)
        generator = AstrixCodeGenerator(provider)
        config = AstrixConfig(max_retries=5, target_language="csharp")

        loop = AstrixDeterminismLoop(generator, config)
        result = loop.execute("Create OrderService class", target_language="csharp")

        self.assertTrue(result.is_success)
        self.assertEqual(result.total_attempts, 2)
        self.assertIsNotNone(result.final_code)
        self.assertIn("using System.Text.Json;", result.final_code)
        self.assertIn("string logMessage =", result.final_code)
        self.assertEqual(len(result.iteration_history), 2)
        self.assertFalse(result.iteration_history[0].is_success)
        self.assertTrue(result.iteration_history[1].is_success)

    def test_python_self_correction_flow(self):
        provider = MockLLMProvider(simulate_errors=True)
        generator = AstrixCodeGenerator(provider)
        config = AstrixConfig(max_retries=5, target_language="python")

        loop = AstrixDeterminismLoop(generator, config)
        result = loop.execute("Calculate total price", target_language="python")

        self.assertTrue(result.is_success)
        self.assertEqual(result.total_attempts, 2)
        self.assertIsNotNone(result.final_code)
        self.assertIn("def calculate_total", result.final_code)
        self.assertTrue(result.iteration_history[1].is_success)


class RecordingProvider(MockLLMProvider):
    """Mock that records every prompt it receives."""

    def __init__(self):
        super().__init__(simulate_errors=True)
        self.prompts = []

    def generate(self, system_prompt: str, prompt: str) -> str:
        self.prompts.append(prompt)
        return super().generate(system_prompt, prompt)


class TestCorrectionPromptContext(unittest.TestCase):

    def test_correction_prompt_carries_request_and_previous_code(self):
        # Regression: the correction prompt used to contain only the error log, so a stateless
        # real model (Ollama, Claude) never saw what it was supposed to fix.
        provider = RecordingProvider()
        loop = AstrixDeterminismLoop(AstrixCodeGenerator(provider), AstrixConfig(max_retries=3, target_language="csharp"))
        result = loop.execute("Create OrderService class", target_language="csharp")
        self.assertTrue(result.is_success)
        correction = provider.prompts[1]
        self.assertIn("Create OrderService class", correction)
        self.assertIn("csharp", correction)
        self.assertIn("Console.WriteLine(logMessage);", correction)  # the broken first attempt
        self.assertIn("logMessage", correction)                         # the diagnostic


if __name__ == "__main__":
    unittest.main()
