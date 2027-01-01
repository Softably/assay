"""
Softably Assay - Layer 3 Self-Correction Loop Controller (Assay Determinism Loop)

This module implements the closed-loop feedback controller that intercepts compiler/AST
diagnostics, hides raw errors from the developer terminal, constructs self-correction
prompts, and re-queries the LLM until 100% compilation/AST validation success is achieved
or max_retries is reached.
"""

from dataclasses import dataclass, field
import logging
import time
from typing import List, Dict, Any, Optional, Callable

from assay.agent.generator import AssayCodeGenerator, AssayGeneratedCode
from assay.compiler.base import BaseCompilerEngine, CompilationResult, Diagnostic
from assay.compiler.factory import CompilerEngineFactory
from assay.compiler.security_sentry import SecuritySentry
from assay.core.config import AssayConfig
from assay.core.dataset_collector import AssayDatasetCollector

logger = logging.getLogger("Assay.DeterminismLoop")


@dataclass
class IterationRecord:
    attempt: int
    generated_code: str
    diagnostics: List[Diagnostic]
    is_success: bool
    estimated_tokens: int
    duration_ms: float


@dataclass
class AssayDeterminismResult:
    """
    Final output returned by the Assay Determinism Loop.
    """
    is_success: bool
    final_code: Optional[str]
    file_name: str
    language: str
    total_attempts: int
    total_tokens_spent: int
    total_duration_ms: float
    iteration_history: List[IterationRecord] = field(default_factory=list)
    failure_reason: Optional[str] = None


class AssayDeterminismLoop:
    """
    The main architectural engine of Softably Assay:
    Connects LLM Generator -> In-Memory AST Compiler -> Self-Correction Feedback Loop.
    """

    def __init__(
        self,
        generator: AssayCodeGenerator,
        config: Optional[AssayConfig] = None,
        status_callback: Optional[Callable[[int, str, CompilationResult], None]] = None,
        test_verifier: Optional[Callable[[str], List[Diagnostic]]] = None,
    ):
        self.generator = generator
        self.config = config or AssayConfig()
        self.status_callback = status_callback  # Callback for CLI status updates
        self.security_sentry = SecuritySentry()
        self.dataset_collector = AssayDatasetCollector()
        # Runs after the compiler and security checks pass; returns failing tests as diagnostics
        # (see assay.core.test_feedback.ProjectTestVerifier). Empty list = the tests passed.
        self.test_verifier = test_verifier

    def execute(self, user_request: str, target_language: str = "csharp") -> AssayDeterminismResult:
        """
        Executes the 4-layer closed loop until code compiles with 0 errors or max_retries hit.
        """
        start_time = time.perf_counter()
        history: List[IterationRecord] = []
        tokens_spent = 0
        current_attempt = 1
        
        compiler_engine = CompilerEngineFactory.get_engine(target_language)

        generated_code_obj: Optional[AssayGeneratedCode] = None
        error_log_for_correction: Optional[str] = None

        while current_attempt <= self.config.max_retries:
            iter_start = time.perf_counter()

            # Layer 1: Generate Code (Initial or Corrected)
            if current_attempt == 1:
                generated_code_obj = self.generator.generate_initial(user_request, target_language)
            else:
                assert error_log_for_correction is not None
                generated_code_obj = self.generator.generate_corrected(
                    error_log=error_log_for_correction,
                    attempt=current_attempt
                )

            tokens_spent += generated_code_obj.estimated_tokens

            # Check Token Budget Limit
            if tokens_spent > self.config.token_budget:
                logger.error(f"Token budget exceeded: {tokens_spent} > {self.config.token_budget}")
                return AssayDeterminismResult(
                    is_success=False,
                    final_code=None,
                    file_name=generated_code_obj.file_name,
                    language=target_language,
                    total_attempts=current_attempt,
                    total_tokens_spent=tokens_spent,
                    total_duration_ms=(time.perf_counter() - start_time) * 1000,
                    iteration_history=history,
                    failure_reason=f"Exceeded maximum token budget limit ({self.config.token_budget} tokens)."
                )

            # Layer 2: In-Memory AST & Compiler Analysis
            comp_result: CompilationResult = compiler_engine.compile_and_analyze(generated_code_obj.code)
            
            # Layer 2.5: Security & Secret Sentry Analysis
            sec_diags = self.security_sentry.scan(generated_code_obj.code, target_language)
            if sec_diags:
                comp_result.diagnostics.extend(sec_diags)
                comp_result.is_success = False

            # Layer 2.75: the project's own tests, only for code that already compiles cleanly.
            if comp_result.is_success and self.test_verifier is not None:
                test_diags = self.test_verifier(generated_code_obj.code)
                if test_diags:
                    comp_result.diagnostics.extend(test_diags)
                    comp_result.is_success = False

            iter_duration = (time.perf_counter() - iter_start) * 1000

            # Record iteration history
            record = IterationRecord(
                attempt=current_attempt,
                generated_code=generated_code_obj.code,
                diagnostics=comp_result.diagnostics,
                is_success=comp_result.is_success,
                estimated_tokens=generated_code_obj.estimated_tokens,
                duration_ms=iter_duration
            )
            history.append(record)

            # Invoke UI Callback if attached
            if self.status_callback:
                self.status_callback(current_attempt, generated_code_obj.file_name, comp_result)

            # Check compilation success
            if comp_result.is_success:
                total_time = (time.perf_counter() - start_time) * 1000
                logger.info(f"Determinism loop PASSED on attempt {current_attempt}!")

                # Log successful self-correction pair for fine-tuning dataset
                if current_attempt > 1 and error_log_for_correction:
                    self.dataset_collector.log_correction_sample(
                        language=target_language,
                        user_prompt=user_request,
                        error_log=error_log_for_correction,
                        attempt=current_attempt,
                        corrected_code=generated_code_obj.code
                    )

                return AssayDeterminismResult(
                    is_success=True,
                    final_code=generated_code_obj.code,
                    file_name=generated_code_obj.file_name,
                    language=generated_code_obj.language,
                    total_attempts=current_attempt,
                    total_tokens_spent=tokens_spent,
                    total_duration_ms=total_time,
                    iteration_history=history
                )

            # Layer 3: Self-Correction Loop Trigger
            # Build error log and prepare for next iteration
            error_log_for_correction = comp_result.get_error_log()
            logger.warning(
                f"Attempt {current_attempt} failed the checks with {len(comp_result.diagnostics)} problem(s). "
                "Triggering Self-Correction Feedback Loop..."
            )
            current_attempt += 1

        # Max Retries Reached without passing compilation
        total_time = (time.perf_counter() - start_time) * 1000
        return AssayDeterminismResult(
            is_success=False,
            final_code=None,
            file_name=generated_code_obj.file_name if generated_code_obj else "output.txt",
            language=target_language,
            total_attempts=self.config.max_retries,
            total_tokens_spent=tokens_spent,
            total_duration_ms=total_time,
            iteration_history=history,
            failure_reason=f"Failed to produce 100% valid code after maximum retries ({self.config.max_retries})."
        )
