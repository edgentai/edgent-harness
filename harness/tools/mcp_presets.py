"""Ready-to-use stdio MCP server presets for browser, host filesystem, fetch & APIs.

Allows connecting standard external MCP servers with a single CLI flag such as
``--mcp-preset playwright`` or ``--mcp-preset filesystem`` without memorizing
``npx`` package arguments.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class MCPPreset:
    name: str
    description: str
    command: tuple[str, ...]
    required_env: tuple[str, ...] = ()
    notes: str = ""

    def resolve(self, workspace_path: str) -> dict[str, Any]:
        argv = [arg.replace("{workspace}", os.path.abspath(workspace_path)) for arg in self.command]
        missing_env = [k for k in self.required_env if not os.environ.get(k, "").strip()]
        return {
            "name": self.name,
            "description": self.description,
            "command": argv,
            "required_env": list(self.required_env),
            "missing_env": missing_env,
            "notes": self.notes,
        }


MCP_PRESETS: dict[str, MCPPreset] = {
    "playwright": MCPPreset(
        name="playwright",
        description="Real Chromium browser automation (navigate, click, fill, screenshot, upload Reels/forms).",
        command=("npx", "-y", "@playwright/mcp@latest"),
        notes="Requires Node.js (`npx`). Use for interactive websites, JS-rendered apps, and social publishing.",
    ),
    "filesystem": MCPPreset(
        name="filesystem",
        description="Official MCP filesystem server scoped to the workspace directory.",
        command=("npx", "-y", "@modelcontextprotocol/server-filesystem", "{workspace}"),
        notes="Requires Node.js (`npx`).",
    ),
    "fetch": MCPPreset(
        name="fetch",
        description="Official MCP web fetch server with Markdown conversion.",
        command=("uvx", "mcp-server-fetch"),
        notes="Requires `uvx` (`uv`).",
    ),
    "github": MCPPreset(
        name="github",
        description="GitHub API MCP server (issues, PRs, code search, commits).",
        command=("npx", "-y", "@modelcontextprotocol/server-github"),
        required_env=("GITHUB_PERSONAL_ACCESS_TOKEN",),
        notes="Requires Node.js (`npx`) and GITHUB_PERSONAL_ACCESS_TOKEN.",
    ),
    "brave-search": MCPPreset(
        name="brave-search",
        description="Brave Search MCP server for live web & news search.",
        command=("npx", "-y", "@modelcontextprotocol/server-brave-search"),
        required_env=("BRAVE_API_KEY",),
        notes="Requires Node.js (`npx`) and BRAVE_API_KEY (note: built-in `web_search` also supports BRAVE_API_KEY natively).",
    ),
}


def resolve_mcp_preset(name: str, workspace_path: str = ".") -> dict[str, Any]:
    """Resolve a preset name (e.g. 'playwright') into its launch command & metadata."""
    key = name.strip().lower()
    preset = MCP_PRESETS.get(key)
    if preset is None:
        raise ValueError(f"unknown MCP preset '{name}'; available: {', '.join(sorted(MCP_PRESETS))}")
    return preset.resolve(workspace_path)


def list_mcp_presets(workspace_path: Optional[str] = None) -> list[dict[str, Any]]:
    ws = workspace_path or "."
    return [MCP_PRESETS[k].resolve(ws) for k in sorted(MCP_PRESETS)]
