"""Read-only environment & toolchain doctor (never mutates the host)."""
from __future__ import annotations

import os
import platform
import shutil
import sys
from typing import Any

from ..sandbox.runner import _can_sandbox_exec, _can_unshare
from ..tools.mcp_presets import MCP_PRESETS

BINARIES = (
    "git",
    "bash",
    "python3",
    "rg",
    "ffmpeg",
    "ffprobe",
    "tesseract",
    "pdftotext",
    "pandoc",
    "manim",
    "whisper",
    "node",
    "npx",
    "docker",
    "say",
)
API_KEYS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "TAVILY_API_KEY",
    "BRAVE_API_KEY",
)


def run_doctor() -> dict[str, Any]:
    bins = {name: shutil.which(name) for name in BINARIES}
    keys = {name: bool(os.environ.get(name, "").strip()) for name in API_KEYS}
    sandbox_mode = "unshare" if _can_unshare() else ("sandbox-exec" if _can_sandbox_exec() else "rlimits+scrubbed_env")
    hints: list[str] = []
    if not bins["git"]:
        hints.append("git missing: automatic git checkpointing unavailable (file snapshots still work)")
    if not bins["bash"]:
        hints.append("bash missing: falling back to /bin/sh for shell tool")
    if not bins["ffmpeg"]:
        hints.append("ffmpeg missing: optional video/audio tools and video_assemble unavailable")
    if not bins["pdftotext"]:
        hints.append("pdftotext missing: install poppler (or pymupdf/pypdf) for PDF ingestion; DOCX/PPTX/EPUB work natively")
    if not bins["npx"]:
        hints.append("npx missing: Node-based MCP presets (playwright, filesystem, github) require Node.js")
    if not keys["TAVILY_API_KEY"] and not keys["BRAVE_API_KEY"]:
        hints.append("no search API key set: web_search will use DuckDuckGo HTML fallback (set TAVILY_API_KEY or BRAVE_API_KEY for API search)")
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "sandbox_isolation": sandbox_mode,
        "binaries": {k: {"available": bool(v), "path": v} for k, v in bins.items()},
        "api_keys_configured": keys,
        "mcp_presets": sorted(MCP_PRESETS),
        "hints": hints,
        "ok": True,
    }
