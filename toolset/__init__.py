"""Compatibility shim so `import toolset` works from the repository root."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path


_SRC_ROOT = Path(__file__).resolve().parent / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

__all__ = ["terminal", "pentest"]


def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(name)
    module = importlib.import_module("toolset.src.toolset")
    resolved = getattr(module, name)
    globals()[name] = resolved
    return resolved
