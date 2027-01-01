"""Environment variables: reads ASSAY_* names."""

import os
from typing import Optional

PREFIX = "ASSAY_"


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    """env("CSHARP_ENGINE", "auto") -> value of ASSAY_CSHARP_ENGINE, else the default."""
    return os.environ.get(PREFIX + name, default)
