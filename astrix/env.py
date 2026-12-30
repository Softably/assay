"""Ortam değişkenleri: yeni ASSAY_* adları önce okunur, eski ASTRIX_* adları da çalışmaya devam eder."""

import os
from typing import Optional

PREFIXES = ("ASSAY_", "ASTRIX_")


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    """env("CSHARP_ENGINE", "auto") -> ASSAY_CSHARP_ENGINE, yoksa ASTRIX_CSHARP_ENGINE, yoksa varsayılan."""
    for prefix in PREFIXES:
        value = os.environ.get(prefix + name)
        if value is not None:
            return value
    return default
