"""
Softably Assay - Layer 2 Compiler Engine Factory

Selects and instantiates the appropriate BaseCompilerEngine based on language string
or target file extension.
"""

from typing import Dict, Type
from assay.compiler.base import BaseCompilerEngine
from assay.compiler.python_engine import PythonCompilerEngine
from assay.compiler.csharp_engine import CSharpCompilerEngine
from assay.compiler.typescript_engine import TypeScriptCompilerEngine
from assay.compiler.sql_engine import SQLCompilerEngine
from assay.compiler.go_engine import GoCompilerEngine
from assay.compiler.rust_engine import RustCompilerEngine


class CompilerEngineFactory:
    """
    Factory for instantiating language-specific AST and Compiler engines.
    """

    _ENGINES: Dict[str, Type[BaseCompilerEngine]] = {
        "python": PythonCompilerEngine,
        "py": PythonCompilerEngine,
        "csharp": CSharpCompilerEngine,
        "c#": CSharpCompilerEngine,
        "cs": CSharpCompilerEngine,
        "typescript": TypeScriptCompilerEngine,
        "ts": TypeScriptCompilerEngine,
        "javascript": TypeScriptCompilerEngine,
        "js": TypeScriptCompilerEngine,
        "sql": SQLCompilerEngine,
        "go": GoCompilerEngine,
        "golang": GoCompilerEngine,
        "rust": RustCompilerEngine,
        "rs": RustCompilerEngine,
    }

    @classmethod
    def get_engine(cls, language_or_extension: str) -> BaseCompilerEngine:
        lang = language_or_extension.lower().lstrip('.')
        engine_cls = cls._ENGINES.get(lang)
        if not engine_cls:
            # Default fallback to Python engine or C# engine based on common defaults
            if lang in ("cs", "csharp"):
                return CSharpCompilerEngine()
            return PythonCompilerEngine()
        return engine_cls()
