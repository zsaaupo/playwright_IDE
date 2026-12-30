"""Compatibility import for the shared assistant module."""
import sys

from apps.common.ai import services

sys.modules[__name__] = services
