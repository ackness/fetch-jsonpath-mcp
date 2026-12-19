import asyncio
import gzip
import json
import os
import socket
import zlib
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from jsonrpc_mcp.utils import (
    _get_batch_limits,
    _origin,
    _SSRFProtectedNetworkBackend,
    batch_extract_json,
    batch_fetch_urls,
    extract_json,
    extract_text_content,
    fetch_url_content,
    get_default_browser_headers,
    get_http_client_config,
    validate_url,
)


def _mock_client_factory(transport: httpx.MockTransport):
    real_async_client = httpx.AsyncClient

    def factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    return factory


@pytest.mark.asyncio
async def test_get_http_client_config():
    """Test HTTP client configuration from environment without mutating process proxy env."""
    with patch.dict('os.environ', {
        'JSONRPC_MCP_TIMEOUT': '30.0',
        'JSONRPC_MCP_VERIFY': 'false',
        'JSONRPC_MCP_FOLLOW_REDIRECTS': 'true',
        'JSONRPC_MCP_HEADERS': '{"Authorization": "Bearer token"}',
        'JSONRPC_MCP_PROXY': 'http://proxy:8080'
    }, clear=True):
        config = await get_http_client_config()
        
        assert config['timeout'] == 30.0
        assert not config['verify']
        assert config['follow_redirects']
        # Check that custom headers are present and default headers exist
        assert "Authorization" in config['headers']
        assert config['headers']["Authorization"] == "Bearer token"
        assert "User-Agent" in config['headers']  # Default browser header
        assert "Accept" in config['headers']      # Default browser header
        assert config['trust_env']
        assert config['proxy'] == 'http://proxy:8080'
        assert "HTTP_PROXY" not in os.environ
        assert "HTTPS_PROXY" not in os.environ


@pytest.mark.asyncio
async def test_get_http_client_config_headers_merge_case_insensitively():
    """Lowercase JSONRPC_MCP_HEADERS keys replace default browser headers without duplicates."""
    with patch.dict(
        "os.environ",
        {"JSONRPC_MCP_HEADERS": '{"user-agent": "MyBot/1.0", "accept": "application/vnd.api+json"}'},
        clear=True,
    ):
        config = await get_http_client_config()

    headers = httpx.Headers(config["headers"])
    assert headers.get_list("user-agent") == ["MyBot/1.0"]
    assert headers.get_list("accept") == ["application/vnd.api+json"]


@pytest.mark.asyncio
async def test_get_http_client_config_proxy_changes_and_clears_cleanly():
    """Updating or unsetting JSONRPC_MCP_PROXY takes effect immediately without leaking into os.environ."""
    with patch.dict("os.environ", {"JSONRPC_MCP_PROXY": "http://proxy1.example:8080"}, clear=True):
        cfg1 = await get_http_client_config()
        assert cfg1["proxy"] == "http://proxy1.example:8080"

        os.environ["JSONRPC_MCP_PROXY"] = "http://proxy2.example:9090"
        cfg2 = await get_http_client_config()
        assert cfg2["proxy"] == "http://proxy2.example:9090"

        os.environ.pop("JSONRPC_MCP_PROXY")
        cfg3 = await get_http_client_config()
        assert "proxy" not in cfg3
        assert "HTTP_PROXY" not in os.environ
        assert "HTTPS_PROXY" not in os.environ


@pytest.mark.asyncio
async def test_fetch_url_content_json():
    """Test fetching JSON content with validation"""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text='{"valid": "json"}'))
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://example.com", as_json=True)
        assert result == '{"valid": "json"}'


@pytest.mark.asyncio
async def test_fetch_url_content_invalid_json():
    """Test fetching invalid JSON content raises error"""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="not valid json"))
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        with pytest.raises(json.JSONDecodeError):
            await fetch_url_content("http://example.com", as_json=True)


@pytest.mark.asyncio
async def test_fetch_url_content_rejects_oversized_content_length_without_reading_body():
    """Test that oversized Content-Length is rejected before consuming the response stream."""
    chunks_yielded = 0

    class CountingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal chunks_yielded
            chunks_yielded += 1
            yield b"x" * 100

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Length": "999999"},
            stream=CountingStream(),
        )
    )
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await fetch_url_content("http://example.com", as_json=False)

    assert chunks_yielded == 0


@pytest.mark.asyncio
async def test_fetch_url_content_aborts_oversized_stream_early():
    """Test that chunked streams exceeding max_size abort before reading the full body."""
    chunks_yielded = 0

    class LargeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal chunks_yielded
            for _ in range(100):
                chunks_yielded += 1
                yield b"a" * 30

    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=LargeStream()))
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await fetch_url_content("http://example.com", as_json=False)

    assert chunks_yielded < 10


@pytest.mark.asyncio
async def test_fetch_url_content_blocks_decompression_bomb():
    """Test that decompressed response size is enforced without allocating full expanded output."""
    compressed = gzip.compress(b"A" * 1_000_000)

    class ChunkedBytes(httpx.AsyncByteStream):
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        async def __aiter__(self):
            yield self._payload

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=ChunkedBytes(compressed),
        )
    )
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await fetch_url_content("http://example.com", as_json=False)

    deflate_bomb = zlib.compress(b"B" * 1_000_000)
    deflate_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "deflate"},
            stream=ChunkedBytes(deflate_bomb),
        )
    )

    def deflate_factory(**kwargs):
        kwargs["transport"] = deflate_transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=deflate_factory),
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await fetch_url_content("http://example.com", as_json=False)

    stacked_bomb = gzip.compress(gzip.compress(b"C" * 1_000_000))
    stacked_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip, gzip"},
            stream=ChunkedBytes(stacked_bomb),
        )
    )

    def stacked_factory(**kwargs):
        kwargs["transport"] = stacked_transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=stacked_factory),
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await fetch_url_content("http://example.com", as_json=False)


@pytest.mark.asyncio
async def test_fetch_url_content_stops_reading_trailing_bytes_after_gzip_eof():
    """Test that trailing bytes after gzip EOF are not buffered in zlib.unused_data."""
    chunks_read = 0
    valid_gzip = gzip.compress(b'{"ok": true}')

    class TrailingGarbageStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal chunks_read
            chunks_read += 1
            yield valid_gzip
            for _ in range(50):
                chunks_read += 1
                yield b"Z" * 10_000

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "x-gzip"},
            stream=TrailingGarbageStream(),
        )
    )
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://example.com", as_json=True)
        assert result == '{"ok": true}'

    # Stops on the first non-gzip trailing chunk without buffering the remaining 49 chunks.
    assert chunks_read == 2


@pytest.mark.asyncio
async def test_fetch_url_content_decodes_concatenated_gzip_members():
    """Test that RFC 1952 multi-member gzip responses are decoded completely (same chunk and across chunks)."""
    part1 = gzip.compress(b'{"part1": 1, ')
    part2 = gzip.compress(b'"part2": 2}')

    class ByteChunksStream(httpx.AsyncByteStream):
        def __init__(self, *chunks: bytes) -> None:
            self._chunks = chunks

        async def __aiter__(self):
            for chunk in self._chunks:
                yield chunk

    # Case 1: Both members in a single chunk
    transport_single = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=ByteChunksStream(part1 + part2),
        )
    )
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "1024"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport_single)),
    ):
        result = await fetch_url_content("http://example.com", as_json=True)
        assert json.loads(result) == {"part1": 1, "part2": 2}

    # Case 2: Split right inside the 2-byte gzip magic header between members
    transport_split = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=ByteChunksStream(part1 + part2[:1], part2[1:]),
        )
    )
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "1024"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport_split)),
    ):
        result = await fetch_url_content("http://example.com", as_json=True)
        assert json.loads(result) == {"part1": 1, "part2": 2}

    # Case 3: Decompression bomb hidden in the second gzip member is still blocked
    bomb_second = part1 + gzip.compress(b"A" * 100_000)
    transport_bomb = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=ByteChunksStream(bomb_second),
        )
    )
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport_bomb)),
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await fetch_url_content("http://example.com", as_json=False)

    # Case 4: Excessive empty gzip members are capped to prevent CPU amplification
    empty_members = gzip.compress(b"") * 1030
    transport_many = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=ByteChunksStream(empty_members),
        )
    )
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "1024"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport_many)),
    ):
        with pytest.raises(ValueError, match="Too many concatenated gzip members"):
            await fetch_url_content("http://example.com", as_json=False)


def test_extract_text_content_strips_script_style_and_preserves_word_boundaries():
    """Markdown and clean_text remove script/style/noscript contents and keep adjacent blocks separated."""
    html = (
        "<html><head><title>Example Domain</title>"
        "<style>body { color: red; }</style>"
        "<script>alert('xss'); var secret = 1;</script></head>"
        "<body><h1>Heading</h1><p>Paragraph text</p><noscript>Enable JS</noscript></body></html>"
    )

    md_out = extract_text_content(html, "markdown")
    assert "color: red" not in md_out
    assert "alert(" not in md_out
    assert "Enable JS" not in md_out
    assert "# Heading" in md_out
    assert "Paragraph text" in md_out

    clean_out = extract_text_content(html, "clean_text")
    assert "color: red" not in clean_out
    assert "alert(" not in clean_out
    assert "Enable JS" not in clean_out
    assert "Heading Paragraph text" in clean_out

    with pytest.raises(ValueError, match="Unsupported output_format"):
        extract_text_content(html, "invalid_format")


@pytest.mark.asyncio
async def test_fetch_url_content_post_json_array_and_empty_json_error():
    """POST with list data sends JSON with application/json, and empty 204 fails as_json=True."""
    seen: list[tuple[str | None, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers.get("content-type"), request.content))
        if request.url.path == "/empty":
            return httpx.Response(204)
        return httpx.Response(200, json={"received": json.loads(request.content)})

    transport = httpx.MockTransport(handler)
    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        res = await fetch_url_content("http://example.com/list", as_json=True, method="POST", data=[1, 2, 3])
        assert json.loads(res) == {"received": [1, 2, 3]}
        assert seen[0] == ("application/json", b"[1,2,3]")

        with pytest.raises(json.JSONDecodeError, match="empty"):
            await fetch_url_content("http://example.com/empty", as_json=True)

        with pytest.raises(ValueError, match="Unsupported request data type"):
            await fetch_url_content("http://example.com/bad", as_json=True, method="POST", data=123)  # type: ignore[arg-type]

        with pytest.raises(ValueError, match="Unsupported output_format"):
            await fetch_url_content("http://example.com/text", as_json=False, output_format="nope")


@pytest.mark.asyncio
async def test_batch_helpers_handle_malformed_items_and_normalize_dedup_key():
    """Batch helpers isolate invalid items instead of crashing and deduplicate case-insensitively."""
    bad_text = await batch_fetch_urls([123], as_json=False)  # type: ignore[list-item]
    assert len(bad_text) == 1
    assert bad_text[0]["success"] is False
    assert "URL string or a request object" in bad_text[0]["error"]

    with pytest.raises(ValueError, match="Unsupported output_format"):
        await batch_fetch_urls(["https://example.com"], as_json=False, output_format="nope")

    with patch("jsonrpc_mcp.utils.fetch_url_content", return_value='{"a": 1, "b": 2}') as mock_fetch:
        res = await batch_extract_json([
            {"url": "https://example.com/data", "method": "get", "headers": {"Accept": "application/json"}, "pattern": "$.a"},
            {"url": "https://example.com/data", "method": "GET", "headers": {"accept": "application/json"}, "pattern": "$.b"},
            "not-a-dict",  # type: ignore[list-item]
        ])
    assert mock_fetch.call_count == 1
    assert res[0]["success"] and res[0]["content"] == [1]
    assert res[1]["success"] and res[1]["content"] == [2]
    assert res[2]["success"] is False


def test_extract_json_rejects_non_string_pattern():
    with pytest.raises(ValueError, match="must be a string"):
        extract_json('{"a": 1}', 123)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_fetch_url_content_allows_head_with_large_content_length():
    """Test that HEAD responses advertising a large GET Content-Length are not falsely rejected."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"Content-Length": "999999"}, content=b"")
    )
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://example.com", as_json=False, method="HEAD")
        assert result == ""


@pytest.mark.asyncio
async def test_fetch_url_content_allows_compressed_response_whose_decoded_body_fits():
    """Test that compressed responses are checked by decoded size, not encoded Content-Length."""
    raw = b'{"ok": true}'
    compressed = gzip.compress(raw)
    assert len(compressed) > len(raw)

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Length": str(len(compressed))},
            content=compressed,
        )
    )
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": str(len(raw))}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://example.com", as_json=True)
        assert result == '{"ok": true}'


@pytest.mark.asyncio
async def test_fetch_url_content_preserves_valid_non_utf8_text_with_invalid_byte():
    """Test that a malformed byte in a non-UTF-8 response does not garble valid characters."""
    # GBK for "你好" is b"\xc4\xe3\xba\xc3"; append an invalid trailing lead byte b"\xff"
    body = "你好".encode("gbk") + b"\xff"
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Type": "text/plain; charset=gbk"},
            content=body,
        )
    )
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://example.com", as_json=False, output_format="raw_html")
        assert result.startswith("你好")


@pytest.mark.asyncio
async def test_fetch_url_content_does_not_buffer_redirect_body():
    """Test that intermediate redirect response bodies are closed without reading into memory."""
    redirect_chunks_read = 0

    class HugeRedirectBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal redirect_chunks_read
            redirect_chunks_read += 1
            yield b"x" * 10_000

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "http://example.com/final"}, stream=HugeRedirectBody())
        return httpx.Response(200, text='{"ok": true}')

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_SIZE": "100"}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://example.com/redirect", as_json=True)
        assert result == '{"ok": true}'

    assert redirect_chunks_read == 0


@pytest.mark.asyncio
async def test_batch_fetch_urls_mixed_results():
    """Test batch fetching with some failures"""
    
    async def mock_fetch(url, as_json=True, output_format="markdown"):
        if "fail" in url:
            raise Exception("Network error")
        return f"content from {url}"
    
    with patch('jsonrpc_mcp.utils.fetch_url_content', side_effect=mock_fetch):
        urls = ["http://success.com", "http://fail.com"]
        results = await batch_fetch_urls(urls, as_json=False)
        
        assert len(results) == 2
        assert results[0]["success"]
        assert results[0]["content"] == "content from http://success.com"
        assert not results[1]["success"]
        assert "error" in results[1]


@pytest.mark.asyncio
async def test_batch_extract_json_mixed_results():
    """Test batch JSON extraction with some failures"""
    
    async def mock_fetch(url, as_json=True, method="GET", data=None, headers=None, output_format="markdown"):
        if "fail" in url:
            raise Exception("Network error")
        if "invalid" in url:
            return "not json"
        return '{"data": [1, 2, 3]}'
    
    with patch('jsonrpc_mcp.utils.fetch_url_content', side_effect=mock_fetch):
        requests = [
            {"url": "http://success.com", "pattern": "data[*]"},
            {"url": "http://fail.com"},
            {"url": "http://invalid.com"},
            {"url": ""},  # Missing URL
        ]
        results = await batch_extract_json(requests)
        
        assert len(results) == 4
        assert results[0]["success"]
        assert results[0]["content"] == [1, 2, 3]
        assert not results[1]["success"]
        assert not results[2]["success"]
        assert not results[3]["success"]
        assert results[3]["error"] == "Missing URL"


@pytest.mark.asyncio
async def test_batch_extract_json_no_pattern():
    """Test batch JSON extraction without patterns"""
    with patch('jsonrpc_mcp.utils.fetch_url_content') as mock_fetch:
        mock_fetch.return_value = '{"full": "document"}'
        
        requests = [{"url": "http://example.com"}]
        results = await batch_extract_json(requests)
        
        assert len(results) == 1
        assert results[0]["success"]
        assert results[0]["content"] == [{"full": "document"}]


@pytest.mark.asyncio
async def test_batch_extract_json_same_url_optimization():
    """Test that same URL is only fetched once when multiple patterns are requested"""
    with patch('jsonrpc_mcp.utils.fetch_url_content') as mock_fetch:
        mock_fetch.return_value = '{"data": {"users": [{"name": "John"}, {"name": "Jane"}], "count": 2}}'
        
        # Multiple requests for the same URL with different patterns
        requests = [
            {"url": "http://127.0.0.1:8080", "pattern": "data.users[*].name"},
            {"url": "http://127.0.0.1:8080", "pattern": "data.count"},
            {"url": "http://other.com", "pattern": "data.users"},
            {"url": "http://127.0.0.1:8080", "pattern": "data.users"},
        ]
        results = await batch_extract_json(requests)
        
        # Verify fetch_url_content was called only twice (once for each unique URL)
        assert mock_fetch.call_count == 2
        
        # Verify all results are present and in the same order as requests
        assert len(results) == 4
        
        # First request: extract names
        assert results[0]["success"]
        assert results[0]["url"] == "http://127.0.0.1:8080"
        assert results[0]["pattern"] == "data.users[*].name"
        assert results[0]["content"] == ["John", "Jane"]
        
        # Second request: extract count
        assert results[1]["success"]
        assert results[1]["url"] == "http://127.0.0.1:8080"
        assert results[1]["pattern"] == "data.count"
        assert results[1]["content"] == [2]
        
        # Third request: different URL
        assert results[2]["success"]
        assert results[2]["url"] == "http://other.com"
        assert results[2]["pattern"] == "data.users"
        
        # Fourth request: same URL as first two
        assert results[3]["success"]
        assert results[3]["url"] == "http://127.0.0.1:8080"
        assert results[3]["pattern"] == "data.users"
        assert results[3]["content"] == [[{"name": "John"}, {"name": "Jane"}]]


@pytest.mark.asyncio
async def test_batch_extract_json_distinguishes_absent_and_empty_body():
    with patch("jsonrpc_mcp.utils.fetch_url_content") as mock_fetch:
        mock_fetch.return_value = '{"value": true}'

        results = await batch_extract_json([
            {"url": "http://example.com", "pattern": "$.value"},
            {"url": "http://example.com", "pattern": "$.value", "data": {}},
        ])

    assert all(result["success"] for result in results)
    assert mock_fetch.call_count == 2


@pytest.mark.asyncio
async def test_extract_json_extensions():
    """Test JSONPath extensions like len, keys, arithmetic, filtering"""
    from jsonrpc_mcp.utils import extract_json
    
    test_data = json.dumps({
        "users": [
            {"name": "John", "age": 30, "city": "NYC"},
            {"name": "Jane", "age": 25, "city": "LA"},
            {"name": "Bob", "age": 35, "city": "NYC"}
        ],
        "metadata": {
            "total": 3,
            "source": "api_v1"
        },
        "tags": "user,profile,test"
    })
    
    # Test len extension
    result = extract_json(test_data, "$.users.`len`")
    assert result == [3]
    
    # Test keys extension  
    result = extract_json(test_data, "$.metadata.`keys`")
    assert set(result) == {"total", "source"}
    
    # Test filtering
    result = extract_json(test_data, "$.users[?(@.age > 28)].name")
    assert set(result) == {"John", "Bob"}
    
    # Test arithmetic operations
    result = extract_json(test_data, "$.metadata.total + 1")
    assert result == [4]
    
    # Test string operations (split requires 3 params: separator, segment_index, max_splits)
    result = extract_json(test_data, "$.tags.`split(\",\", *, -1)`")
    assert result == [["user", "profile", "test"]]
    
    # Test multiple conditions filtering
    result = extract_json(test_data, "$.users[?(@.age > 25 && @.city = \"NYC\")].name")
    assert set(result) == {"John", "Bob"}  # Both John (30) and Bob (35) are > 25 and in NYC


@pytest.mark.asyncio  
async def test_extract_json_complex_extensions():
    """Test more complex JSONPath extension scenarios"""
    from jsonrpc_mcp.utils import extract_json
    
    test_data = json.dumps({
        "products": [
            {"name": "Apple", "price": 1.5, "category": "fruit", "stock": 100},
            {"name": "Banana", "price": 0.8, "category": "fruit", "stock": 150},
            {"name": "Carrot", "price": 2.0, "category": "vegetable", "stock": 80},
            {"name": "Broccoli", "price": 3.5, "category": "vegetable", "stock": 60}
        ],
        "store_info": {
            "name": "Fresh Market",
            "location": "Downtown_Plaza"
        }
    })
    
    # Test arithmetic with arrays
    result = extract_json(test_data, "$.products[*].price + $.products[*].stock")
    expected = [101.5, 150.8, 82.0, 63.5]  # price + stock for each item
    assert result == expected
    
    # Test string replacement - skip for now due to syntax complexity
    # result = extract_json(test_data, "$.store_info.location.`sub(/_/, \" \")`")
    # assert result == ["Downtown Plaza"]
    
    # Test filtering with complex conditions
    result = extract_json(test_data, "$.products[?(@.category = \"fruit\" && @.price < 1.0)].name")
    assert result == ["Banana"]
    
    # Test str() conversion
    result = extract_json(test_data, "$.products[0].price.`str()`")
    assert result == ["1.5"]
    
    # Test length of array
    result = extract_json(test_data, "$.products.`len`")
    assert result == [4]


@pytest.mark.asyncio
async def test_extract_json_fallback_to_basic_parser():
    """Test that basic patterns still work and fallback works correctly"""
    from jsonrpc_mcp.utils import extract_json
    
    test_data = json.dumps({
        "simple": {"nested": {"value": 42}},
        "array": [1, 2, 3, 4, 5]
    })
    
    # Basic patterns should work with both parsers
    result = extract_json(test_data, "$.simple.nested.value")
    assert result == [42]
    
    result = extract_json(test_data, "$.array[2:4]")
    assert result == [3, 4]
    
    result = extract_json(test_data, "$.array[*]")
    assert result == [1, 2, 3, 4, 5]


def test_get_batch_limits_env_and_defaults():
    """Test batch limit configuration parsing and fallback defaults."""
    with patch.dict("os.environ", {"JSONRPC_MCP_MAX_BATCH_SIZE": "25", "JSONRPC_MCP_MAX_CONCURRENCY": "4"}):
        assert _get_batch_limits() == (25, 4)

    with patch.dict("os.environ", {"JSONRPC_MCP_MAX_BATCH_SIZE": "invalid", "JSONRPC_MCP_MAX_CONCURRENCY": "0"}):
        assert _get_batch_limits() == (50, 10)

    with patch.dict("os.environ", {"JSONRPC_MCP_MAX_BATCH_SIZE": "9999", "JSONRPC_MCP_MAX_CONCURRENCY": "999"}):
        assert _get_batch_limits() == (50, 10)


@pytest.mark.asyncio
async def test_batch_fetch_urls_rejects_oversized_batch():
    """Test that batch_fetch_urls rejects batches larger than JSONRPC_MCP_MAX_BATCH_SIZE."""
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_BATCH_SIZE": "2"}),
        patch("jsonrpc_mcp.utils.fetch_url_content") as mock_fetch,
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await batch_fetch_urls(["http://a.example", "http://b.example", "http://c.example"])
        mock_fetch.assert_not_called()


@pytest.mark.asyncio
async def test_batch_extract_json_rejects_oversized_batch():
    """Test that batch_extract_json rejects batches larger than JSONRPC_MCP_MAX_BATCH_SIZE."""
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_BATCH_SIZE": "2"}),
        patch("jsonrpc_mcp.utils.fetch_url_content") as mock_fetch,
    ):
        with pytest.raises(ValueError, match="exceeds maximum allowed"):
            await batch_extract_json([
                {"url": "http://a.example"},
                {"url": "http://b.example"},
                {"url": "http://c.example"},
            ])
        mock_fetch.assert_not_called()


@pytest.mark.asyncio
async def test_batch_fetch_urls_enforces_concurrency_limit():
    """Test that batch_fetch_urls caps concurrent in-flight requests."""
    active = 0
    peak = 0

    async def slow_fetch(url, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return f"ok:{url}"

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_CONCURRENCY": "2"}),
        patch("jsonrpc_mcp.utils.fetch_url_content", side_effect=slow_fetch),
    ):
        results = await batch_fetch_urls([f"http://u{i}.example" for i in range(6)], as_json=False)

    assert len(results) == 6
    assert all(r["success"] for r in results)
    assert peak <= 2


@pytest.mark.asyncio
async def test_batch_extract_json_enforces_concurrency_limit():
    """Test that batch_extract_json caps concurrent in-flight requests."""
    active = 0
    peak = 0

    async def slow_fetch(url, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return '{"v": 1}'

    with (
        patch.dict("os.environ", {"JSONRPC_MCP_MAX_CONCURRENCY": "2"}),
        patch("jsonrpc_mcp.utils.fetch_url_content", side_effect=slow_fetch),
    ):
        results = await batch_extract_json([{"url": f"http://u{i}.example", "pattern": "v"} for i in range(6)])

    assert len(results) == 6
    assert all(r["success"] for r in results)
    assert peak <= 2


@pytest.mark.parametrize(
    "blocked_url",
    [
        "",
        "ftp://example.com/resource",
        "file:///etc/passwd",
        "http://:8080/",
        "http://example.com:99999/",
        "http://localhost:18180/",
        "http://localhost.:18180/",
        "http://sub.localhost:18180/",
        "http://127.0.0.1:18180/",
        "http://127.1:18180/",
        "http://127.0.0.2:18180/",
        "http://0:18180/",
        "http://0.0.0.0:18180/",
        "http://0x7f000001:18180/",
        "http://2130706433:18180/",
        "http://[::1]:18180/",
        "http://[::]:18180/",
        "http://[::ffff:127.0.0.1]:18180/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[64:ff9b::7f00:1]/",
        "http://[64:ff9b::a9fe:a9fe]/latest/meta-data/",
        "http://[fe80::1]/",
        "http://[fec0::1]/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://172.31.255.254/",
        "http://192.168.1.1/",
        "http://100.64.0.1/",
        "http://[fc00::1]/",
        "http://[fd12:3456::1]/",
        "http://224.0.0.1/",
        "http://[ff02::1]/",
        "http://240.0.0.1/",
    ],
)
def test_validate_url_blocks_unsafe_targets(blocked_url: str):
    """Test that loopback, shorthand IPs, cloud metadata, private, and non-global URLs are blocked."""
    with pytest.raises(ValueError):
        validate_url(blocked_url)


@pytest.mark.parametrize(
    "allowed_url",
    [
        "https://93.184.216.34/",
        "https://[2606:2800:220:1:248:1893:25c8:1946]/",
        "https://[64:ff9b::5db8:d822]/",
    ],
)
def test_validate_url_allows_public_ip_literals(allowed_url: str):
    """Test that public IP literals pass validation."""
    validate_url(allowed_url)


def test_validate_url_blocks_domain_resolving_to_internal_ip():
    """Test that hostnames resolving to internal or mixed internal/public IPs are blocked."""
    fake_internal = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
    with patch("socket.getaddrinfo", return_value=fake_internal):
        with pytest.raises(ValueError, match="loopback"):
            validate_url("http://internal.example.test/")

    fake_metadata = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]
    with patch("socket.getaddrinfo", return_value=fake_metadata):
        with pytest.raises(ValueError, match="link-local"):
            validate_url("http://metadata.example.test/")

    fake_mixed = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", 80)),
    ]
    with patch("socket.getaddrinfo", return_value=fake_mixed):
        with pytest.raises(ValueError, match="loopback"):
            validate_url("http://mixed.example.test/")

    with patch("socket.getaddrinfo", side_effect=socket.gaierror("name not known")):
        with pytest.raises(ValueError, match="Failed to resolve"):
            validate_url("http://nonexistent.invalid/")


@pytest.mark.asyncio
async def test_fetch_url_content_blocks_loopback_canary_server():
    """End-to-end check against a real loopback HTTP server with shorthand and alternate loopback hosts."""
    received_requests = 0

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal received_requests
        received_requests += 1
        await reader.read(1024)
        body = b'{"canary": "secret"}'
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        for host in ("localhost", "127.0.0.1", "127.1", "127.0.0.2", "0"):
            with pytest.raises(ValueError):
                await fetch_url_content(f"http://{host}:{port}/", as_json=True)
        assert received_requests == 0
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://127.0.0.1:18180/canary",
        "http://127.1:18180/canary",
        "http://127.0.0.2:18180/canary",
        "http://0:18180/canary",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
    ],
)
async def test_fetch_url_content_blocks_redirect_to_internal_target(redirect_target: str):
    """Test that redirects from a public URL to an internal/unsafe URL are blocked before connecting."""
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.host == "public.example.test":
            return httpx.Response(302, headers={"Location": redirect_target})
        return httpx.Response(200, text='{"canary": "leaked"}')

    mock_transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = mock_transport
        return real_async_client(**kwargs)

    async def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "public.example.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return socket.getaddrinfo(host, port, *args, **kwargs)

    loop = asyncio.get_running_loop()
    with (
        patch.object(loop, "getaddrinfo", side_effect=fake_getaddrinfo),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        with pytest.raises(ValueError):
            await fetch_url_content("http://public.example.test/start", as_json=True)

    assert seen_urls == ["http://public.example.test/start"]


@pytest.mark.asyncio
async def test_fetch_url_content_allows_redirect_to_public_target():
    """Test that redirects between public URLs continue to work."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "http://public2.example.test/final"})
        return httpx.Response(200, text='{"ok": true}')

    mock_transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = mock_transport
        return real_async_client(**kwargs)

    async def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    loop = asyncio.get_running_loop()
    with (
        patch.object(loop, "getaddrinfo", side_effect=fake_getaddrinfo),
        patch("httpx.AsyncClient", side_effect=client_factory),
    ):
        result = await fetch_url_content("http://public1.example.test/start", as_json=True)

    assert result == '{"ok": true}'


@pytest.mark.asyncio
async def test_fetch_url_content_strips_user_headers_on_cross_origin_redirect():
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.url.host == "origin-a.example.test":
            return httpx.Response(302, headers={"Location": "http://origin-b.example.test/final"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_HEADERS": '{"X-Env-Token": "t"}'}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        result = await fetch_url_content(
            "http://origin-a.example.test/start",
            as_json=True,
            headers={"X-API-Key": "secret", "Accept": "text/plain"},
        )

    assert result == '{"ok":true}'
    first, second = seen_headers
    assert first["x-api-key"] == "secret"
    assert first["x-env-token"] == "t"
    assert first["accept"] == "text/plain"
    assert "x-api-key" not in second
    assert "x-env-token" not in second
    assert second["accept"] == get_default_browser_headers()["Accept"]


@pytest.mark.asyncio
async def test_cross_origin_307_keeps_redirect_transport_headers_and_body():
    seen_requests: list[tuple[dict[str, str], bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((dict(request.headers), request.content))
        if request.url.host == "a.example":
            return httpx.Response(307, headers={"Location": "http://b.example/final"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_HEADERS": ""}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        result = await fetch_url_content(
            "http://a.example/start",
            as_json=True,
            method="POST",
            data={"value": "payload"},
            headers={
                "Host": "a.example",
                "Content-Type": "application/json",
                "X-API-Key": "s",
            },
        )

    assert result == '{"ok":true}'
    (first_headers, first_body), (second_headers, second_body) = seen_requests
    assert first_headers["host"] == "a.example"
    assert second_headers["host"] == "b.example"
    assert second_body == first_body
    assert second_headers["content-type"] == "application/json"
    assert int(second_headers["content-length"]) == len(second_body)
    assert "x-api-key" not in second_headers


@pytest.mark.asyncio
async def test_cross_origin_redirect_drops_caller_cookie_but_keeps_destination_cookie():
    seen_cookies: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(
            (request.url.host, request.url.path, request.headers.get("cookie"))
        )
        if request.url.host == "a.example":
            return httpx.Response(302, headers={"Location": "http://b.example/first"})
        if request.url.path == "/first":
            return httpx.Response(
                302,
                headers={"Location": "/final", "Set-Cookie": "sess=b; Path=/"},
            )
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_HEADERS": ""}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        result = await fetch_url_content(
            "http://a.example/start",
            as_json=True,
            headers={"Cookie": "caller=1"},
        )

    assert result == '{"ok":true}'
    assert seen_cookies[0] == ("a.example", "/start", "caller=1")
    assert "caller=1" not in (seen_cookies[1][2] or "")
    assert seen_cookies[2] == ("b.example", "/final", "sess=b")


@pytest.mark.asyncio
async def test_fetch_url_content_keeps_user_headers_on_same_origin_redirect():
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/final"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_HEADERS": '{"X-Env-Token": "t"}'}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        result = await fetch_url_content(
            "http://origin-a.example.test/start",
            as_json=True,
            headers={"X-API-Key": "secret", "Accept": "text/plain"},
        )

    assert result == '{"ok":true}'
    assert seen_headers[1]["x-api-key"] == "secret"
    assert seen_headers[1]["x-env-token"] == "t"
    assert seen_headers[1]["accept"] == "text/plain"


@pytest.mark.asyncio
async def test_fetch_url_content_does_not_restore_user_headers_after_returning_to_origin():
    seen_requests: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.url.host, dict(request.headers)))
        if request.url.host == "origin-a.example.test" and request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "http://origin-b.example.test/middle"})
        if request.url.host == "origin-b.example.test":
            return httpx.Response(302, headers={"Location": "http://origin-a.example.test/final"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_HEADERS": '{"X-Env-Token": "t"}'}),
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        result = await fetch_url_content(
            "http://origin-a.example.test/start",
            as_json=True,
            headers={"X-API-Key": "secret", "Accept": "text/plain"},
        )

    assert result == '{"ok":true}'
    assert len(seen_requests) == 3
    _, final_headers = seen_requests[-1]
    assert "x-api-key" not in final_headers
    assert "x-env-token" not in final_headers
    assert final_headers["accept"] == get_default_browser_headers()["Accept"]


def test_origin_normalizes_default_ports_and_includes_scheme():
    assert _origin(httpx.URL("http://a.com")) == _origin(httpx.URL("http://a.com:80"))
    assert _origin(httpx.URL("https://a.com")) != _origin(httpx.URL("http://a.com"))


@pytest.mark.asyncio
async def test_ssrf_network_backend_pins_resolved_ip_and_blocks_rebinding():
    """Test that _SSRFProtectedNetworkBackend pins connections to validated IPs and blocks rebinding."""
    inner_backend = AsyncMock()
    inner_backend.connect_tcp.return_value = "stream"
    backend = _SSRFProtectedNetworkBackend(inner_backend)

    # First call resolves to a public IP -> inner backend receives the IP literal, not the hostname
    with patch(
        "jsonrpc_mcp.utils._async_resolve_and_validate_host",
        return_value=["93.184.216.34"],
    ):
        stream = await backend.connect_tcp("rebind.example.test", 443)
        assert stream == "stream"
        inner_backend.connect_tcp.assert_awaited_once_with(
            host="93.184.216.34",
            port=443,
            timeout=None,
            local_address=None,
            socket_options=None,
        )

    inner_backend.connect_tcp.reset_mock()

    # Simulated DNS rebinding to loopback -> blocked before connecting
    async def rebind_to_loopback(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    loop = asyncio.get_running_loop()
    with patch.object(loop, "getaddrinfo", side_effect=rebind_to_loopback):
        with pytest.raises(ValueError, match="loopback"):
            await backend.connect_tcp("rebind.example.test", 80)
        inner_backend.connect_tcp.assert_not_awaited()

    with pytest.raises(ValueError, match="Unix domain sockets"):
        await backend.connect_unix_socket("/var/run/docker.sock")


@pytest.mark.asyncio
async def test_fetch_url_content_dns_respects_timeout():
    """Test that slow DNS lookups honor the configured request timeout."""
    async def slow_getaddrinfo(host, port, *args, **kwargs):
        await asyncio.sleep(5)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    loop = asyncio.get_running_loop()
    with (
        patch.dict("os.environ", {"JSONRPC_MCP_TIMEOUT": "0.05"}),
        patch.object(loop, "getaddrinfo", side_effect=slow_getaddrinfo),
    ):
        with pytest.raises(httpx.ConnectTimeout):
            await fetch_url_content("http://slow-dns.example.test/", as_json=True)
