"""Packaged built-in SKILL.md library for teaching, study materials & video creation."""
from __future__ import annotations

import os


def builtin_skills_dir() -> str:
    """Return the absolute path to the packaged built-in skills directory."""
    return os.path.dirname(os.path.abspath(__file__))
