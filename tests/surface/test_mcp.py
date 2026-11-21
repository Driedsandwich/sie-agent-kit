import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

from agentkit.surface import mcp_server
from agentkit.surface.registry import ValidationError


ROOT = Path(__file__).resolve().parents[2]
HAS_MCP = importlib.util.find_spec("mcp") is not None


def test_import_is_lazy_and_missing_sdk_message_is_actionable():
    code = """
import importlib.abc
import sys
class BlockMCP(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'mcp' or fullname.startswith('mcp.'):
            raise ModuleNotFoundError('SDK intentionally absent', name=fullname)
sys.meta_path.insert(0, BlockMCP())
from agentkit.surface.mcp_server import create_server, MCPUnavailableError
from agentkit.surface.registry import ToolRegistry
assert not any(name == 'mcp' or name.startswith('mcp.') for name in sys.modules)
try:
    create_server(ToolRegistry())
except MCPUnavailableError as exc:
    assert 'not installed' in str(exc)
    assert 'serve' in str(exc)
    assert 'pip install' in str(exc)
else:
    raise AssertionError('Expected missing SDK error')
"""
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.skipif(not HAS_MCP, reason="optional MCP SDK not installed")
def test_sdk_in_process_uses_registry_validation_and_preconditions(notes):
    import mcp
    if not hasattr(mcp, "Client"):
        pytest.skip("v1 SDK is exercised through stdio below")
    registry, service = notes

    async def exercise():
        async with mcp.Client(mcp_server.create_server(registry, run_id="mcp")) as client:
            listing = await client.list_tools()
            assert [t.name for t in listing.tools] == [s.name for s in registry.list_specs()]
            schema = listing.tools[1].input_schema
            assert schema == registry.list_specs()[1].input_schema
            assert schema["properties"]["dry_run"]["type"] == "boolean"
            before = service.snapshot()
            args = {"id": "a", "text": "hello", "dry_run": True}
            result = await client.call_tool("set_note", args)
            assert not result.is_error
            preview = json.loads(result.content[0].text)
            assert service.snapshot() == before
            commit = {"id": "a", "text": "hello", "preconditions": preview["preconditions"]}
            result = await client.call_tool("set_note", commit)
            assert not result.is_error and service.records["a"]["version"] == 1
            result = await client.call_tool("set_note", commit)
            assert result.is_error and "Stale preconditions" in result.content[0].text
            invalid = {"id": 3, "api_key": "sensitive"}
            result = await client.call_tool("get_note", invalid)
            assert result.is_error
            with pytest.raises(ValidationError) as direct:
                registry.call("get_note", invalid)
            assert result.content[0].text == str(direct.value)
            result = await client.call_tool("set_note", {"id": "a", "text": "x", "dry_run": "true"})
            assert result.is_error and "boolean" in result.content[0].text
            result = await client.call_tool("missing", {})
            assert result.is_error and "Unknown tool" in result.content[0].text
        assert len(registry.events("mcp")) == 6
        event = registry.events("mcp")[3]
        assert event.extra["arguments"]["api_key"] == "[redacted]"

    asyncio.run(asyncio.wait_for(exercise(), timeout=15))


@pytest.mark.skipif(not HAS_MCP, reason="optional MCP SDK not installed")
def test_sdk_client_lists_and_calls_over_stdio():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    code = (
        "from examples.surface_demo import build_registry; "
        "from agentkit.surface.mcp_server import serve; "
        "serve(build_registry()[0])"
    )

    def is_error(result):
        return getattr(result, "is_error", getattr(result, "isError", False))

    async def exercise():
        params = StdioServerParameters(command=sys.executable, args=["-B", "-c", code], cwd=str(ROOT))
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert [tool.name for tool in tools.tools] == ["get_note", "set_note"]
                preview = await client.call_tool("set_note", {"id": "a", "text": "x", "dry_run": True})
                assert not is_error(preview)
                absent = await client.call_tool("get_note", {"id": "a"})
                assert json.loads(absent.content[0].text) is None
                commit = {"id": "a", "text": "x",
                          "preconditions": json.loads(preview.content[0].text)["preconditions"]}
                assert not is_error(await client.call_tool("set_note", commit))
                assert is_error(await client.call_tool("set_note", commit))
                assert is_error(await client.call_tool("get_note", {}))
                result = await client.call_tool("get_note", {"id": "a"})
                assert json.loads(result.content[0].text) == {"text": "x", "version": 1}

    asyncio.run(asyncio.wait_for(exercise(), timeout=20))
