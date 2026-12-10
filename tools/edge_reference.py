"""Reference translations for the edge suite: the app's deterministic fallback parser.

Kept as a separate entry point so the edge runner can test the engine with no model.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.fallback import translate  # noqa: E402,F401
