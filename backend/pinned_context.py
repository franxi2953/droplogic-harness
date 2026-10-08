"""Compatibility alias for the archived legacy context module."""
import sys
from .alt.context import pinned_context as _legacy
sys.modules[__name__] = _legacy
