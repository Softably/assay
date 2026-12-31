"""
Astrix AI - Layer 1 Generator Component

Handles generation requests, string cleaning, and code extraction from LLM
responses (see response_parser).
"""

from dataclasses import dataclass
import logging
from typing import Dict, Any, Optional
from astrix.agent.llm_provider import BaseLLMProvider
from astrix.agent.response_parser import default_file_name, parse_code_response
from astrix.agent.prompt import ASTRIX_SYSTEM_PROMPT, build_initial_prompt, build_self_correction_prompt

logger = logging.getLogger("Astrix.Generator")


@dataclass
class AstrixGeneratedCode:
    file_name: str
    language: str
    code: str
    raw_response: str
    estimated_tokens: int = 0


class AstrixCodeGenerator:
    """
    Agent Layer class responsible for managing LLM interactions and code extraction.
    """

    def __init__(self, provider: BaseLLMProvider):
        self.provider = provider
        # Context for self-correction: providers are stateless, so the correction prompt
        # must resend the original request and the code being fixed.
        self._last_request = ""
        self._last_language = ""
        self._last_code = ""

    def generate_initial(self, user_request: str, target_language: str) -> AstrixGeneratedCode:
        self._last_request = user_request
        self._last_language = target_language
        prompt = build_initial_prompt(user_request, target_language)
        raw_response = self.provider.generate(ASTRIX_SYSTEM_PROMPT, prompt)
        result = self._parse_json_response(raw_response)
        self._last_code = result.code
        return result

    def generate_corrected(self, error_log: str, attempt: int) -> AstrixGeneratedCode:
        prompt = build_self_correction_prompt(
            error_log,
            attempt,
            user_request=self._last_request,
            target_language=self._last_language,
            previous_code=self._last_code,
        )
        raw_response = self.provider.generate(ASTRIX_SYSTEM_PROMPT, prompt)
        result = self._parse_json_response(raw_response)
        self._last_code = result.code
        return result

    def _parse_json_response(self, raw_response: str) -> AstrixGeneratedCode:
        """Extracts the file from the model response (fenced block; legacy JSON is accepted)."""
        try:
            parsed = parse_code_response(raw_response)
        except ValueError as e:
            raise ValueError(f"Astrix parse error: {e}") from e
        if parsed.protocol in ("raw", "json-salvage"):
            logger.warning("Model response did not follow the output format (parsed as %s).", parsed.protocol)
        language = parsed.language or (self._last_language or "generic").lower()
        return AstrixGeneratedCode(
            file_name=parsed.file_name or default_file_name(language),
            language=language,
            code=parsed.code,
            raw_response=raw_response,
            estimated_tokens=len(raw_response) // 4,  # rough: 1 token ~ 4 chars
        )
