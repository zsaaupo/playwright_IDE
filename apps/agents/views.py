"""Compatibility import for the shared assistant module."""
import sys

from apps.common.ai import views

sys.modules[__name__] = views
