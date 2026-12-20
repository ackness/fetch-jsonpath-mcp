from unittest.mock import patch

import httpx
import mcp.types as types
import pytest

from jsonrpc_mcp.server import handle_call_tool, handle_get_json, handle_list_tools
from jsonrpc_mcp.utils import batch_extract_json, batch_fetch_urls, extract_json, fetch_url_content


@pytest.mark.asyncio
async def test_handle_get_json_basic():
    """Test basic JSON extraction without pattern"""
    with patch('jsonrpc_mcp.server.fetch_url_content') as mock_fetch:
        mock_fetch.return_value = '{"test": "value"}'
        result = await handle_get_json("http://example.com")
        assert result == [{"test": "value"}]
        mock_fetch.assert_called_once_with("http://example.com", as_json=True, method="GET", data=None, headers=None)


@pytest.mark.asyncio
async def test_handle_get_json_with_pattern():
    """Test JSON extraction with JSONPath pattern"""
    with patch('jsonrpc_mcp.server.fetch_url_content') as mock_fetch:
        mock_fetch.return_value = '{"data": {"items": [1, 2, 3]}}'
        result = await handle_get_json("http://example.com", "data.items[*]")
        assert result == [1, 2, 3]
        mock_fetch.assert_called_once_with("http://example.com", as_json=True, method="GET", data=None, headers=None)


@pytest.mark.asyncio
async def test_fetch_url_content_text():
    """Test fetching raw text content"""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="Hello, World!"))
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://example.com", as_json=False)
        assert result == "Hello, World!"


@pytest.mark.asyncio
async def test_batch_fetch_urls():
    """Test batch fetching multiple URLs"""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example1.com":
            return httpx.Response(200, text="Content 1")
        return httpx.Response(200, text="Content 2")

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await batch_fetch_urls(["http://example1.com", "http://example2.com"], as_json=False)

        assert len(result) == 2
        assert result[0]["url"] == "http://example1.com"
        assert result[0]["success"]
        assert result[0]["content"] == "Content 1"
        assert result[1]["url"] == "http://example2.com"
        assert result[1]["success"]
        assert result[1]["content"] == "Content 2"


@pytest.mark.asyncio
async def test_batch_extract_json():
    """Test batch JSON extraction"""
    requests = [
        {"url": "http://example1.com", "pattern": "data[*]"},
        {"url": "http://example2.com"}
    ]
    
    with patch('jsonrpc_mcp.utils.fetch_url_content') as mock_fetch:
        mock_fetch.side_effect = ['{"data": [1, 2]}', '{"value": "test"}']
        
        result = await batch_extract_json(requests)
        
        assert len(result) == 2
        assert result[0]["success"]
        assert result[0]["content"] == [1, 2]
        assert result[1]["success"]
        assert result[1]["content"] == [{"value": "test"}]


@pytest.mark.asyncio
async def test_handle_call_tool_missing_url():
    """Test tool call with missing or empty URL returns isError=True"""
    for args in ({}, {"url": ""}):
        res_json = await handle_call_tool("fetch-json", args)
        assert isinstance(res_json, types.CallToolResult)
        assert res_json.isError is True
        assert "Missing required property: url" in res_json.content[0].text

        res_text = await handle_call_tool("fetch-text", args)
        assert isinstance(res_text, types.CallToolResult)
        assert res_text.isError is True
        assert "Missing required property: url" in res_text.content[0].text


@pytest.mark.asyncio
async def test_handle_call_tool_unknown_tool():
    """Test call to unknown tool returns isError=True"""
    result = await handle_call_tool("unknown-tool", {})
    assert isinstance(result, types.CallToolResult)
    assert result.isError is True
    assert "Unknown tool: unknown-tool" in result.content[0].text


@pytest.mark.asyncio
async def test_handle_call_tool_fetch_text():
    """Test fetch-text tool"""
    with patch('jsonrpc_mcp.server.fetch_url_content') as mock_fetch:
        mock_fetch.return_value = "Plain text content"
        result = await handle_call_tool("fetch-text", {"url": "http://example.com"})
        assert len(result) == 1
        assert result[0].text == "Plain text content"
        mock_fetch.assert_called_once_with("http://example.com", as_json=False, method="GET", data=None, headers=None, output_format="markdown")


@pytest.mark.asyncio
async def test_handle_call_tool_batch_fetch_json():
    """Test batch-fetch-json tool"""
    with patch('jsonrpc_mcp.utils.batch_extract_json') as mock_batch:
        mock_batch.return_value = [{"url": "http://example.com", "success": True, "content": [1, 2, 3]}]
        result = await handle_call_tool("batch-fetch-json", {
            "requests": [{"url": "http://example.com", "pattern": "data[*]"}]
        })
        assert len(result) == 1
        assert "success" in result[0].text


@pytest.mark.asyncio
async def test_handle_call_tool_batch_fetch_text():
    """Test batch-fetch-text tool"""
    with patch('jsonrpc_mcp.utils.batch_fetch_urls') as mock_batch:
        mock_batch.return_value = [{"url": "http://example.com", "success": True, "content": "text"}]
        result = await handle_call_tool("batch-fetch-text", {
            "requests": ["http://example.com"]
        })
        assert len(result) == 1
        assert "success" in result[0].text


@pytest.mark.asyncio
async def test_handle_call_tool_batch_missing_params():
    """Test batch tools with missing or empty requests return isError=True"""
    for args in ({}, {"requests": []}):
        res_json = await handle_call_tool("batch-fetch-json", args)
        assert isinstance(res_json, types.CallToolResult)
        assert res_json.isError is True
        assert "Missing or empty 'requests' array" in res_json.content[0].text

        res_text = await handle_call_tool("batch-fetch-text", args)
        assert isinstance(res_text, types.CallToolResult)
        assert res_text.isError is True
        assert "Missing or empty 'requests' array" in res_text.content[0].text


@pytest.mark.asyncio
async def test_list_tools_schemas_and_examples():
    """Verify tool schemas expose output_format, array data, non-empty bounds, and valid examples."""
    tools = {tool.name: tool for tool in await handle_list_tools()}

    assert tools["fetch-json"].inputSchema["properties"]["url"]["minLength"] == 1
    assert "array" in tools["fetch-json"].inputSchema["properties"]["data"]["type"]
    assert tools["fetch-text"].inputSchema["properties"]["url"]["minLength"] == 1
    assert tools["batch-fetch-json"].inputSchema["properties"]["requests"]["minItems"] == 1
    assert tools["batch-fetch-text"].inputSchema["properties"]["requests"]["minItems"] == 1

    batch_text_props = tools["batch-fetch-text"].inputSchema["properties"]
    assert "output_format" in batch_text_props
    assert batch_text_props["output_format"]["enum"] == ["markdown", "clean_text", "raw_html"]

    # Ensure the split example in fetch-json schema description is valid JSONPath
    pattern_desc = tools["fetch-json"].inputSchema["properties"]["pattern"]["description"]
    assert '$.csv.`split(",", *, -1)`' in pattern_desc
    assert extract_json('{"csv": "a,b,c"}', '$.csv.`split(",", *, -1)`') == [["a", "b", "c"]]


@pytest.mark.asyncio
async def test_handle_call_tool_batch_text_invalid_output_format_sets_is_error():
    """Invalid top-level output_format on batch-fetch-text returns isError=True."""
    res = await handle_call_tool(
        "batch-fetch-text",
        {"requests": ["https://example.com"], "output_format": "bogus"},
    )
    assert isinstance(res, types.CallToolResult)
    assert res.isError is True
    assert "Unsupported output_format" in res.content[0].text


@pytest.mark.asyncio
async def test_handle_call_tool_batch_oversized_sets_is_error():
    """Test that oversized batch tool calls return CallToolResult with isError=True."""
    with patch.dict("os.environ", {"JSONRPC_MCP_MAX_BATCH_SIZE": "1"}):
        res_json = await handle_call_tool(
            "batch-fetch-json",
            {"requests": [{"url": "http://a.example"}, {"url": "http://b.example"}]},
        )
        assert isinstance(res_json, types.CallToolResult)
        assert res_json.isError is True
        assert "exceeds maximum allowed" in res_json.content[0].text

        res_text = await handle_call_tool(
            "batch-fetch-text",
            {"requests": ["http://a.example", "http://b.example"]},
        )
        assert isinstance(res_text, types.CallToolResult)
        assert res_text.isError is True
        assert "exceeds maximum allowed" in res_text.content[0].text
