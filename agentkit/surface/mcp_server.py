"""Optional official MCP SDK adapter, with no SDK import at module import time.

Target: MCP Python SDK 2.3.0 (also supports the v1 low-level server API).
Official documentation and README consulted for tool definitions:
https://modelcontextprotocol.io/docs/develop/build-server
https://github.com/modelcontextprotocol/python-sdk/blob/main/README.md
https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/

The current high-level API uses MCPServer.tool(). The documented low-level
Server is appropriate here because ToolSpec already supplies the exact schema
and the registry must own validation. v2 takes on_list_tools/on_call_tool
handlers; v1 uses decorators with its duplicate input validation disabled.
Nothing is printed to stdout except protocol traffic from the SDK.
"""
from __future__ import annotations

import asyncio
import inspect
import json

from .registry import PreconditionError, ToolExecutionError, UnknownToolError
from .validation import ValidationError


class MCPUnavailableError(RuntimeError):
    pass


def _sdk():
    try:
        from mcp.server import Server
        from mcp.server.stdio import stdio_server
        import mcp.types as types
    except ImportError:
        raise MCPUnavailableError(
            "MCP SDK is not installed or is incomplete. Install the optional serve extra: "
            "pip install '.[serve]' (or pip install mcp). Target SDK: 2.3.0."
        ) from None
    return Server, stdio_server, types


def create_server(registry, *, name="agentkit", sink=None, run_id=None):
    Server, _, types = _sdk()
    modern = "on_list_tools" in inspect.signature(Server).parameters

    def specs():
        return [types.Tool(name=spec.name, description=spec.description,
                           **{"input_schema" if modern else "inputSchema": spec.input_schema})
                for spec in registry.list_specs()]

    def invoke(tool_name, arguments):
        try:
            result = registry.call(tool_name, {} if arguments is None else arguments,
                                   sink=sink, run_id=run_id)
            content = json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True)
            failed = False
        except (ValidationError, PreconditionError, UnknownToolError, ToolExecutionError) as exc:
            content = str(exc)
            failed = True
        return types.CallToolResult(content=[types.TextContent(type="text", text=content)],
                                    **{"is_error" if modern else "isError": failed})

    if modern:
        async def list_tools(ctx, params):
            return types.ListToolsResult(tools=specs())

        async def call_tool(ctx, params):
            return invoke(params.name, params.arguments)

        return Server(name, on_list_tools=list_tools, on_call_tool=call_tool)

    server = Server(name)

    @server.list_tools()
    async def list_tools():
        return specs()

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        return invoke(name, arguments)

    return server


async def serve_stdio(registry, *, name="agentkit", sink=None, run_id=None):
    server = create_server(registry, name=name, sink=sink, run_id=run_id)
    _, stdio_server, _ = _sdk()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def serve(registry, **kwargs):
    """Blocking stdio entry point for a caller's populated registry."""
    asyncio.run(serve_stdio(registry, **kwargs))
