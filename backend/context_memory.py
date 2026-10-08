"""Compatibility alias for the archived legacy context module."""
import sys
from .alt.context import context_memory as _legacy
sys.modules[__name__] = _legacy
