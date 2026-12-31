"""
Softably Assay - Layer 1 System Prompt & Prompt Construction Engine

This module defines the strict system prompt enforced on connected LLMs
(OpenAI, Claude, Ollama) and builds the self-correction feedback prompts
when compilation or AST checks fail.
"""

from typing import List, Dict, Any

ASSAY_SYSTEM_PROMPT = """You are the code generator inside Softably Assay, a verification loop: every file you return is
compiled, scanned for security issues and, where possible, executed. Any diagnostics are sent
back to you until the code passes.

OUTPUT FORMAT (follow exactly):
File: <file name with extension, e.g. OrderService.cs or service.py>
```<language>
<the complete file>
```

- Exactly one code block holding the complete file, written exactly as it should be saved
  (no escaping, no line numbers).
- No text before the File line or after the closing fence.

CODE REQUIREMENTS:
- Every import / using directive the code needs.
- No undefined variables, symbols, types or methods.
- No placeholders ('// TODO', 'pass', '...', truncated blocks).
- Fully declared types, method signatures and namespaces.
"""

ASSAY_SELF_CORRECTION_TEMPLATE = """The code you generated failed the Assay compiler and security checks.

ORIGINAL REQUEST:
{user_request}

TARGET LANGUAGE: {target_language}

YOUR PREVIOUS CODE (attempt {previous_attempt}, line numbers added for reference only):
--------------------------------------------------------------------------------
{previous_code}
--------------------------------------------------------------------------------

DIAGNOSTICS FROM THE COMPILER / SECURITY SENTRY:
--------------------------------------------------------------------------------
{error_log}
--------------------------------------------------------------------------------

HOW TO FIX:
- Fix every diagnostic above at the line it points to; keep everything that already works.
- Add missing 'using' / 'import' directives at the top.
- Declare or correctly spell undefined variables, types and methods.
- Replace insecure constructs flagged by the security sentry with safe equivalents
  (e.g. parameterized SQL instead of string-built queries).
- Return the COMPLETE corrected file (not a diff, no line numbers) in the same format:
  a File line followed by one code block. No explanations.
"""


def build_initial_prompt(user_request: str, target_language: str = "csharp") -> str:
    """
    Constructs the initial user prompt.
    """
    return (
        f"Request: {user_request}\n"
        f"Target Language: {target_language}\n"
        f"Return the complete solution as a File line followed by one ```{target_language} code block."
    )


def _number_lines(code: str) -> str:
    lines = code.splitlines() or [""]
    width = len(str(len(lines)))
    return "\n".join(f"{i:>{width}} | {line}" for i, line in enumerate(lines, start=1))


def build_self_correction_prompt(
    error_log: str,
    attempt: int,
    user_request: str = "",
    target_language: str = "",
    previous_code: str = "",
) -> str:
    """
    Constructs the self-correction feedback prompt passed to the LLM during the determinism loop.

    Providers are stateless (each call is a fresh request), so the prompt must carry the original
    request and the previous code; the diagnostics alone do not say what to fix.
    """
    return ASSAY_SELF_CORRECTION_TEMPLATE.format(
        error_log=error_log.strip(),
        user_request=user_request.strip() or "(not provided)",
        target_language=target_language or "(not provided)",
        previous_code=_number_lines(previous_code) if previous_code else "(not provided)",
        previous_attempt=max(attempt - 1, 1),
    )
