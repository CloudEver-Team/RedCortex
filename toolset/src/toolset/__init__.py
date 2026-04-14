""""""
from __future__ import annotations

import importlib

from core import namespace

namespace()

__all__ = ["terminal", "pentest"]


def __getattr__(name: str):
    if name == "terminal":
        resolved = importlib.import_module(".terminal", __name__).terminal
        globals()[name] = resolved
        return resolved
    if name == "pentest":
        resolved = importlib.import_module(".pentest", __name__)
        globals()[name] = resolved
        return resolved
    raise AttributeError(name)
