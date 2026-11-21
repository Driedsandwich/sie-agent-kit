"""Expose the same tools to people (REST + simple screen) and to other agents (MCP)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: Mapping[str, Any]     # JSON Schema
    writes: bool                        # write tools must support dry_run=True with no state change
