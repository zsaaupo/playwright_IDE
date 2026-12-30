"""Compatibility import for the shared assistant module."""
import sys

from apps.common.ai import skill_files

sys.modules[__name__] = skill_files
