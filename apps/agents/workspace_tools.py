"""Compatibility import for the shared assistant module."""
import sys

from apps.common.ai import workspace_tools

sys.modules[__name__] = workspace_tools
