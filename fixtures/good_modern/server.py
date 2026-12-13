#!/usr/bin/env python3
"""A well-behaved MCP server built on the 2026-07-28 SDK. MCP Doctor should score this high.

It is the control: if MCP Doctor reports serious problems here, the rules are wrong.
All logging goes to stderr; stdout belongs to the protocol.
"""
import logging
import sys

from mcp.server.caching import CacheHint
from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

mcp = MCPServer(
    "unit-tools",
    instructions="Small, safe unit conversion helpers.",
    version="1.0.0",
    cache_hints={"tools/list": CacheHint(ttl_ms=60_000, scope="public")},
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

_LENGTH = {"m": 1.0, "km": 1000.0, "cm": 0.01, "mi": 1609.344, "ft": 0.3048}


@mcp.tool(annotations=READ_ONLY)
def convert_length(value: float, from_unit: str, to_unit: str) -> str:
    """Convert a length between units. Supported units: m, km, cm, mi, ft.

    Args:
        value: The number to convert.
        from_unit: Unit of the input value, for example "km".
        to_unit: Unit to convert to, for example "mi".
    """
    for unit in (from_unit, to_unit):
        if unit not in _LENGTH:
            raise ValueError(f"Unknown unit {unit!r}. Use one of: {', '.join(sorted(_LENGTH))}.")
    return f"{value * _LENGTH[from_unit] / _LENGTH[to_unit]:.6g} {to_unit}"


@mcp.tool(annotations=READ_ONLY)
def celsius_to_fahrenheit(celsius: float) -> str:
    """Convert a temperature from degrees Celsius to degrees Fahrenheit.

    Args:
        celsius: Temperature in degrees Celsius.
    """
    return f"{celsius * 9 / 5 + 32:.1f} F"


if __name__ == "__main__":
    mcp.run("stdio")
