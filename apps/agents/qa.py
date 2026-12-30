"""Compatibility import for the shared assistant module."""
import sys

from apps.common.ai import qa

sys.modules[__name__] = qa
