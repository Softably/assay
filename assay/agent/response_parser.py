"""
Extracts generated code from an LLM response.

The primary protocol is a ``File: <name>`` line followed by one fenced code block. Code is
never embedded in a JSON string: models routinely leave quotes unescaped in code such as
C# interpolated strings, and under a JSON grammar (Ollama ``format: json``) that silently
ends the string and truncates the file. The legacy JSON object
``{"file_name", "language", "code"}`` is still accepted for providers that return it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

_FENCE = re.compile(
    r"^[ \t]*(`{3,}|~{3,})[ \t]*([\w#+.\-]*)[^\n]*\n(.*?)\n[ \t]*\1[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
_OPEN_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([\w#+.\-]*)[^\n]*\n(.*)\Z", re.MULTILINE | re.DOTALL)
_FILE_LINE = re.compile(
    r"^[ \t>*#]*(?:file(?:[ _]?name)?|path)[ \t*]*[:=][ \t`'\"*]*([\w./\\\-]+\.\w+)",
    re.IGNORECASE | re.MULTILINE,
)

_LANGUAGE_ALIASES = {
    "cs": "csharp", "c#": "csharp", "csharp": "csharp",
    "py": "python", "python": "python", "python3": "python",
    "ts": "typescript", "typescript": "typescript", "tsx": "typescript",
    "js": "javascript", "javascript": "javascript",
    "sql": "sql", "tsql": "sql", "t-sql": "sql",
}

_DEFAULT_FILE_NAMES = {
    "csharp": "Program.cs",
    "python": "main.py",
    "typescript": "index.ts",
    "javascript": "index.js",
    "sql": "script.sql",
}


@dataclass
class ParsedCode:
    code: str
    file_name: Optional[str] = None
    language: Optional[str] = None
    protocol: str = "fence"  # fence | json | json-salvage | raw


def normalize_language(tag: Optional[str]) -> Optional[str]:
    if not tag:
        return None
    tag = tag.strip().lower()
    return _LANGUAGE_ALIASES.get(tag, tag or None)


def default_file_name(language: Optional[str]) -> str:
    return _DEFAULT_FILE_NAMES.get(normalize_language(language) or "", "output.txt")


def _try_json(text: str) -> Optional[ParsedCode]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if isinstance(data, dict) and isinstance(data.get("code"), str):
        return ParsedCode(
            code=data["code"].strip("\n"),
            file_name=data.get("file_name") or None,
            language=normalize_language(data.get("language")),
            protocol="json",
        )
    return None


def _salvage_json(text: str) -> Optional[ParsedCode]:
    """Best effort for a JSON-looking response that does not parse."""
    if '"code"' not in text:
        return None
    match = re.search(r'"code"\s*:\s*"(.*)', text, re.DOTALL)
    if not match:
        return None
    body = re.sub(r'"\s*\}\s*$', "", match.group(1).rstrip())
    try:
        code = json.loads(f'"{body}"')
    except ValueError:
        code = body.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t").replace("\\\\", "\\")
    name = re.search(r'"file_name"\s*:\s*"([^"]+)"', text)
    lang = re.search(r'"language"\s*:\s*"([^"]+)"', text)
    return ParsedCode(
        code=code.strip("\n"),
        file_name=name.group(1) if name else None,
        language=normalize_language(lang.group(1)) if lang else None,
        protocol="json-salvage",
    )


def parse_code_response(raw: str) -> ParsedCode:
    """Returns the code in ``raw``. Raises ValueError when the response holds no code at all."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("The model returned an empty response.")

    if text.startswith("{"):
        parsed = _try_json(text)
        if parsed:
            return parsed

    blocks = [(m.start(), normalize_language(m.group(2)), m.group(3)) for m in _FENCE.finditer(text)]
    if not blocks:
        opened = _OPEN_FENCE.search(text)  # response cut off before the closing fence
        if opened:
            blocks = [(opened.start(), normalize_language(opened.group(2)), opened.group(3))]

    code_blocks = [b for b in blocks if b[1] != "json"]
    if code_blocks:
        start, language, code = max(code_blocks, key=lambda b: len(b[2]))
        name_match = None
        for name_match in _FILE_LINE.finditer(text[:start]):
            pass  # the File line closest to the chosen block
        return ParsedCode(
            code=code.strip("\n"),
            file_name=name_match.group(1) if name_match else None,
            language=language,
            protocol="fence",
        )

    for _, _, body in blocks:  # ```json fenced legacy object
        parsed = _try_json(body.strip())
        if parsed:
            return parsed

    salvaged = _salvage_json(text)
    if salvaged:
        return salvaged

    return ParsedCode(code=text, protocol="raw")
