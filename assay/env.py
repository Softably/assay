"""Ortam değişkenleri: ASSAY_* adları okunur."""

import os
from typing import Optional

PREFIX = "ASSAY_"


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    """env("CSHARP_ENGINE", "auto") -> ASSAY_CSHARP_ENGINE, yoksa varsayılan."""
    return os.environ.get(PREFIX + name, default)
