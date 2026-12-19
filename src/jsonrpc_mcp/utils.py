import asyncio
import hashlib
import ipaddress
import json
import os
import socket
import urllib.parse
import zlib
from typing import Any

import httpcore
import httpx
from bs4 import BeautifulSoup
from jsonpath_ng import parse
from jsonpath_ng.ext import parse as ext_parse

VALID_OUTPUT_FORMATS = frozenset({"markdown", "clean_text", "raw_html"})
BODY_DISALLOWED_METHODS = frozenset({"GET", "DELETE", "HEAD", "OPTIONS"})
MAX_TIMEOUT_SECONDS = 300.0
MAX_RESPONSE_SIZE_BYTES = 100 * 1024 * 1024
MAX_BATCH_SIZE_LIMIT = 500
MAX_CONCURRENCY_LIMIT = 100
_MAX_GZIP_MEMBERS = 1024
_GZIP_MAGIC = b"\x1f\x8b"

_REDIRECT_PRESERVED_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "cookie", "content-type"}
)


def _validate_output_format(output_format: str) -> None:
    if output_format not in VALID_OUTPUT_FORMATS:
        allowed = ", ".join(sorted(VALID_OUTPUT_FORMATS))
        raise ValueError(f"Unsupported output_format '{output_format}'. Expected one of: {allowed}")


def merge_headers_case_insensitive(
    base: dict[str, str],
    override: dict[str, str] | None,
) -> dict[str, str]:
    """Merge HTTP header dicts case-insensitively, letting override replace matching keys."""
    merged: dict[str, str] = {}
    key_map: dict[str, str] = {}
    for source in (base, override or {}):
        for key, value in source.items():
            lowered = key.lower()
            existing_key = key_map.get(lowered)
            if existing_key is not None and existing_key != key:
                del merged[existing_key]
            key_map[lowered] = key
            merged[key] = value
    return merged


def extract_json(json_str: str, pattern: str) -> list:
    """
    Extract JSON values from a JSON string using a JSONPath pattern.
    
    Supports both standard JSONPath and extended JSONPath features including:
    - Extensions: len, keys, str(), sub(), split(), sorted, filter
    - Arithmetic operations: +, -, *, /
    - Advanced filtering: [?(@.field > value)]
    - And more extended features from jsonpath-ng.ext

    If the pattern is empty or refers to the root ("$", "$.", or "@"),
    the entire JSON document is returned as a single-element list.
    
    Args:
        json_str: JSON string to parse
        pattern: JSONPath pattern to extract data (supports extensions)
        
    Returns:
        List of extracted values
        
    Raises:
        json.JSONDecodeError: If json_str is not valid JSON
        Exception: If JSONPath pattern is invalid
    """
    try:
        d = json.loads(json_str)
    except json.JSONDecodeError as e:
        raise json.JSONDecodeError(f"Invalid JSON: {e.msg}", e.doc, e.pos)
    
    if not pattern:
        return [d]
    if not isinstance(pattern, str):
        raise ValueError("JSONPath pattern must be a string")
    if pattern.strip() in {"", "$", "$.", "@"}:
        return [d]
    
    # Basic security: limit pattern length to prevent abuse
    if len(pattern) > 1000:
        raise ValueError("JSONPath pattern too long (max 1000 characters)")
    
    # Try extended parser first (supports all extensions), falling back to basic parser only on parse errors.
    try:
        jsonpath_expr = ext_parse(pattern)
    except Exception as ext_error:
        try:
            jsonpath_expr = parse(pattern)
        except Exception as basic_error:
            # Report the more descriptive error from extended parser if available
            error_msg = str(ext_error) if ext_error else str(basic_error)
            raise ValueError(f"Invalid JSONPath pattern '{pattern}': {error_msg}") from basic_error

    try:
        return [match.value for match in jsonpath_expr.find(d)]
    except Exception as eval_error:
        raise RuntimeError(f"Failed to evaluate JSONPath pattern '{pattern}': {eval_error}") from eval_error


def extract_text_content(html_content: str, output_format: str = "markdown") -> str:
    """
    Extract text content from HTML in different formats.
    
    Args:
        html_content: Raw HTML content
        output_format: Output format - "markdown" (default), "clean_text", or "raw_html"
    
    Returns:
        Extracted content in the specified format

    Raises:
        ValueError: If output_format is not one of "markdown", "clean_text", or "raw_html"
    """
    _validate_output_format(output_format)

    if output_format == "raw_html":
        return html_content

    try:
        soup = BeautifulSoup(html_content, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()

        if output_format == "markdown":
            from markdownify import MarkdownConverter

            # Use convert_soup after decomposing non-content tags because markdownify's
            # `strip` option drops only the wrapper tags while preserving inner JS/CSS text.
            converter = MarkdownConverter(
                heading_style="ATX",
                bullets="*",
            )
            markdown_text = converter.convert_soup(soup)
            lines = [line.rstrip() for line in markdown_text.splitlines()]
            return "\n".join(lines).strip()

        # output_format == "clean_text"
        text = soup.get_text(separator="\n")
        lines = (line.strip() for line in text.splitlines())
        chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
        return " ".join(chunk for chunk in chunks if chunk)
    except Exception:
        # If HTML parsing/conversion fails unexpectedly, return original content
        return html_content


def get_default_browser_headers() -> dict[str, str]:
    """Get default browser headers to simulate real browser access."""
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
        # Removed Accept-Encoding to avoid compression issues
        "DNT": "1",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Cache-Control": "max-age=0"
    }


def _get_env_custom_headers() -> dict[str, str]:
    """Parse custom request headers from the environment."""
    headers_env = os.getenv("JSONRPC_MCP_HEADERS", "").strip()
    if not headers_env:
        return {}
    try:
        parsed = json.loads(headers_env)
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(key): str(value) for key, value in parsed.items()}


async def get_http_client_config() -> dict[str, Any]:
    """Get HTTP client configuration from environment variables."""
    # Timeout (seconds)
    timeout_str = os.getenv("JSONRPC_MCP_TIMEOUT", "").strip()
    try:
        timeout = float(timeout_str) if timeout_str else 10.0
        if timeout <= 0 or timeout > MAX_TIMEOUT_SECONDS:  # Max 5 minutes
            timeout = 10.0
    except ValueError:
        timeout = 10.0
    
    # Max response size (bytes) - default 10MB
    max_size_str = os.getenv("JSONRPC_MCP_MAX_SIZE", "").strip()
    try:
        max_size = int(max_size_str) if max_size_str else 10 * 1024 * 1024
        if max_size <= 0 or max_size > MAX_RESPONSE_SIZE_BYTES:  # Max 100MB
            max_size = 10 * 1024 * 1024
    except ValueError:
        max_size = 10 * 1024 * 1024

    # SSL verification
    verify_str = os.getenv("JSONRPC_MCP_VERIFY", "").strip().lower()
    verify = True if verify_str == "" else verify_str in {"1", "true", "yes", "on"}

    # Follow redirects
    redirects_str = os.getenv("JSONRPC_MCP_FOLLOW_REDIRECTS", "").strip().lower()
    follow_redirects = True if redirects_str == "" else redirects_str in {"1", "true", "yes", "on"}

    # Merge custom headers case-insensitively over default browser headers
    headers = merge_headers_case_insensitive(
        get_default_browser_headers(),
        _get_env_custom_headers(),
    )

    config: dict[str, Any] = {
        "timeout": timeout,
        "verify": verify,
        "follow_redirects": follow_redirects,
        "headers": headers,
        "trust_env": True,
        "max_size": max_size,
    }

    # Optional proxy configuration (pass directly to httpx instead of mutating process env)
    proxy_env = os.getenv("JSONRPC_MCP_PROXY", "").strip()
    if proxy_env:
        config["proxy"] = proxy_env

    return config


_NAT64_WELL_KNOWN_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")


def _check_ip_allowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    """Raise ValueError if the IP address is not a globally routable unicast address."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64_WELL_KNOWN_PREFIX:
            embedded_ipv4 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            _check_ip_allowed(embedded_ipv4)
            return
        if ip.is_site_local:
            raise ValueError(f"Access to site-local address '{ip}' is not allowed")
        if ip.ipv4_mapped is not None:
            _check_ip_allowed(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            _check_ip_allowed(ip.sixtofour)
        if ip.teredo is not None:
            for embedded in ip.teredo:
                _check_ip_allowed(embedded)

    if ip.is_loopback:
        raise ValueError(f"Access to loopback address '{ip}' is not allowed")
    if ip.is_unspecified:
        raise ValueError(f"Access to unspecified address '{ip}' is not allowed")
    if ip.is_link_local:
        raise ValueError(f"Access to link-local address '{ip}' is not allowed")
    if ip.is_private:
        raise ValueError(f"Access to private network address '{ip}' is not allowed")
    if ip.is_multicast:
        raise ValueError(f"Access to multicast address '{ip}' is not allowed")
    if ip.is_reserved:
        raise ValueError(f"Access to reserved address '{ip}' is not allowed")
    if not ip.is_global:
        raise ValueError(f"Access to non-global address '{ip}' is not allowed")


def _parse_and_check_url(url: str) -> tuple[str, int]:
    """Parse URL and validate scheme, hostname, and port."""
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string")

    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("URL must use http or https protocol")

    hostname = parsed.hostname
    if not parsed.netloc or not hostname:
        raise ValueError("URL must have a valid hostname")

    normalized = hostname.rstrip(".").lower()
    if not normalized:
        raise ValueError("URL must have a valid hostname")

    if normalized == "localhost" or normalized.endswith(".localhost"):
        raise ValueError("Access to localhost is not allowed")

    port = parsed.port or (443 if scheme == "https" else 80)
    return hostname, port


def _validate_addr_infos(hostname: str, addr_infos: list[Any]) -> list[str]:
    """Validate all resolved IP addresses and return deduplicated IP strings."""
    if not addr_infos:
        raise ValueError(f"Failed to resolve hostname '{hostname}'")

    resolved_ips: list[str] = []
    seen: set[str] = set()
    for info in addr_infos:
        ip_str = info[4][0]
        if ip_str not in seen:
            seen.add(ip_str)
            _check_ip_allowed(ipaddress.ip_address(ip_str))
            resolved_ips.append(ip_str)
    return resolved_ips


def _try_parse_ip_literal(hostname: str) -> str | None:
    """If hostname is a strict IP literal, validate and return it; otherwise return None."""
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return None
    _check_ip_allowed(ip)
    return str(ip)


def validate_url(url: str) -> None:
    """Validate URL for security and format, resolving the host and checking all resulting IPs."""
    hostname, port = _parse_and_check_url(url)

    if _try_parse_ip_literal(hostname) is not None:
        return

    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Failed to resolve hostname '{hostname}': {exc}") from exc

    _validate_addr_infos(hostname, addr_infos)


async def _async_resolve_and_validate_host(
    hostname: str,
    port: int,
    timeout: float | None = None,
) -> list[str]:
    """Asynchronously resolve hostname and validate every resulting IP address."""
    normalized = hostname.rstrip(".").lower()
    if normalized == "localhost" or normalized.endswith(".localhost"):
        raise ValueError("Access to localhost is not allowed")

    ip_literal = _try_parse_ip_literal(hostname)
    if ip_literal is not None:
        return [ip_literal]

    loop = asyncio.get_running_loop()
    try:
        coro = loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        addr_infos = await asyncio.wait_for(coro, timeout=timeout) if timeout is not None else await coro
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise httpx.ConnectTimeout(f"Timed out resolving hostname '{hostname}'") from exc
    except OSError as exc:
        raise ValueError(f"Failed to resolve hostname '{hostname}': {exc}") from exc

    return _validate_addr_infos(hostname, addr_infos)


async def _async_validate_url(url: str, timeout: float | None = None) -> list[str]:
    """Asynchronously validate a URL and all IP addresses its hostname resolves to."""
    hostname, port = _parse_and_check_url(url)
    return await _async_resolve_and_validate_host(hostname, port, timeout=timeout)


class _SSRFProtectedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Network backend that resolves DNS, validates all IPs, and pins the connection to a validated IP."""

    def __init__(self, backend: httpcore.AsyncNetworkBackend) -> None:
        self._backend = backend

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        resolved_ips = await _async_resolve_and_validate_host(host, port, timeout=timeout)
        last_exc: Exception | None = None
        for ip in resolved_ips:
            try:
                return await self._backend.connect_tcp(
                    host=ip,
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        raise ValueError("Access to Unix domain sockets is not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def _make_zlib_decompressor(encoding: str, raw_deflate: bool = False) -> Any:
    if encoding in {"gzip", "x-gzip"}:
        return zlib.decompressobj(16 + zlib.MAX_WBITS)
    return zlib.decompressobj(-zlib.MAX_WBITS if raw_deflate else zlib.MAX_WBITS)


async def _read_response_bytes_bounded(response: httpx.Response, max_size: int) -> bytes:
    """Read response body up to max_size decompressed bytes without unbounded decompression buffers."""
    if response.is_stream_consumed:
        content = response.content
        if len(content) > max_size:
            raise ValueError(f"Response size ({len(content)} bytes) exceeds maximum allowed ({max_size} bytes)")
        return content

    raw_encoding = response.headers.get("content-encoding", "").strip().lower()
    encodings = [enc.strip() for enc in raw_encoding.split(",") if enc.strip()] if raw_encoding else []
    active_encodings = [enc for enc in encodings if enc != "identity"]

    if not active_encodings:
        chunks = bytearray()
        async for chunk in response.aiter_raw():
            if len(chunks) + len(chunk) > max_size:
                raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
            chunks.extend(chunk)
        return bytes(chunks)

    # RFC 9110: Content-Encoding values are applied in order, so decode in reverse order.
    if all(enc in {"gzip", "x-gzip", "deflate"} for enc in active_encodings):
        # Cap stacked encoding depth to prevent CPU/memory amplification.
        if len(active_encodings) > 4:
            raise ValueError("Too many Content-Encoding layers")
        stages: list[dict[str, Any]] = [
            {
                "enc": enc,
                "decompressor": _make_zlib_decompressor(enc),
                "tried_raw_deflate": False,
                "produced": 0,
                "members": 1,
                "pending_magic": b"",
                "stopped": False,
            }
            for enc in reversed(active_encodings)
        ]

        def _feed_stage(stage: dict[str, Any], data: bytes) -> bytes:
            if not data or stage["stopped"]:
                return b""

            is_gzip = stage["enc"] in {"gzip", "x-gzip"}
            produced_parts = bytearray()

            while data:
                if stage["decompressor"].eof:
                    if not is_gzip:
                        stage["stopped"] = True
                        break
                    candidate = stage["pending_magic"] + data
                    stage["pending_magic"] = b""
                    if candidate == _GZIP_MAGIC[:1]:
                        stage["pending_magic"] = candidate
                        break
                    if not candidate.startswith(_GZIP_MAGIC):
                        stage["stopped"] = True
                        break
                    if stage["members"] >= _MAX_GZIP_MEMBERS:
                        raise ValueError("Too many concatenated gzip members")
                    stage["members"] += 1
                    stage["decompressor"] = _make_zlib_decompressor(stage["enc"])
                    data = candidate

                remaining = max_size - stage["produced"]
                if remaining < 0:
                    raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
                try:
                    out = stage["decompressor"].decompress(data, remaining + 1)
                except zlib.error:
                    if stage["enc"] == "deflate" and not stage["tried_raw_deflate"] and stage["produced"] == 0:
                        stage["tried_raw_deflate"] = True
                        stage["decompressor"] = _make_zlib_decompressor("deflate", raw_deflate=True)
                        out = stage["decompressor"].decompress(data, remaining + 1)
                    else:
                        raise
                if len(out) > remaining or stage["decompressor"].unconsumed_tail:
                    raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
                stage["produced"] += len(out)
                produced_parts.extend(out)

                if stage["decompressor"].eof:
                    data = stage["decompressor"].unused_data
                    if not data:
                        if not is_gzip:
                            stage["stopped"] = True
                        break
                else:
                    break

            return bytes(produced_parts)

        chunks = bytearray()
        async for raw_chunk in response.aiter_raw():
            if not raw_chunk:
                continue
            data = raw_chunk
            for stage in stages:
                data = _feed_stage(stage, data)
                if not data:
                    break
            if data:
                if len(chunks) + len(data) > max_size:
                    raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
                chunks.extend(data)
            if stages[0]["stopped"]:
                break

        # Flush each stage in order with default small buffer (flush's arg is initial buffer size, not a cap).
        for idx, stage in enumerate(stages):
            tail = stage["decompressor"].flush()
            remaining = max_size - stage["produced"]
            if len(tail) > remaining:
                raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
            stage["produced"] += len(tail)
            data = tail
            for next_stage in stages[idx + 1 :]:
                data = _feed_stage(next_stage, data)
                if not data:
                    break
            if data:
                if len(chunks) + len(data) > max_size:
                    raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
                chunks.extend(data)
        return bytes(chunks)

    raise ValueError(f"Unsupported Content-Encoding: {raw_encoding}")


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    """Return the normalized origin tuple for a URL."""
    scheme = url.scheme.lower()
    port = url.port
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return scheme, url.host.lower(), port


def _strip_user_headers(request: httpx.Request, names: set[str]) -> None:
    defaults = {
        name.lower(): (name, value)
        for name, value in get_default_browser_headers().items()
    }
    for name in names:
        normalized = name.lower()
        if normalized in _REDIRECT_PRESERVED_HEADERS:
            continue
        if normalized in request.headers:
            del request.headers[normalized]
        if normalized in defaults:
            default_name, default_value = defaults[normalized]
            request.headers[default_name] = default_value


async def fetch_url_content(
    url: str, 
    as_json: bool = True, 
    method: str = "GET", 
    data: dict | list | str | bytes | None = None,
    headers: dict[str, str] | None = None,
    output_format: str = "markdown"
) -> str:
    """
    Fetch content from a URL using different HTTP methods.
    
    Args:
        url: URL to fetch content from
        as_json: If True, validates content as JSON; if False, returns text content
        method: HTTP method (GET, POST, PUT, DELETE, etc.)
        data: Request body data (for POST/PUT requests)
        headers: Additional headers to include in the request
        output_format: If as_json=False, output format - "markdown", "clean_text", or "raw_html"
        
    Returns:
        String content from the URL (JSON, Markdown, clean text, or raw HTML)
        
    Raises:
        httpx.RequestError: For network-related errors
        json.JSONDecodeError: If as_json=True and content is not valid JSON
        ValueError: If URL, method, headers, data, or output_format is invalid or unsafe
    """
    if not isinstance(method, str) or not method.strip():
        raise ValueError("HTTP method must be a non-empty string")
    if headers is not None and not isinstance(headers, dict):
        raise ValueError("HTTP headers must be a mapping of string keys and values")
    if not as_json:
        _validate_output_format(output_format)

    # Fast local URL/IP validation before creating the HTTP client; DNS resolution
    # is enforced per hop in `_validate_hop` and pinned at connect time on direct TCP sockets.
    hostname, _ = _parse_and_check_url(url)
    _try_parse_ip_literal(hostname)

    config = await get_http_client_config()
    max_size = config.pop("max_size", 10 * 1024 * 1024)  # Remove from client config
    timeout = config.get("timeout")

    original_origin = _origin(httpx.URL(url))
    user_header_names = {
        name.lower() for name in _get_env_custom_headers()
    } | {name.lower() for name in (headers or {})}

    # Merge additional headers case-insensitively over config headers
    if headers:
        config["headers"] = merge_headers_case_insensitive(
            config.get("headers") or {},
            headers,
        )
    follow_redirects = config.pop("follow_redirects", True)

    # Validate every request hop (including initial request and redirects)
    async def _validate_hop(request: httpx.Request) -> None:
        await _async_validate_url(str(request.url), timeout=timeout)

    existing_hooks = config.get("event_hooks") or {}
    request_hooks = list(existing_hooks.get("request", []))
    request_hooks.insert(0, _validate_hop)
    config["event_hooks"] = {**existing_hooks, "request": request_hooks}

    async with httpx.AsyncClient(**config, follow_redirects=False) as client:
        # Pin DNS resolution at TCP connect time on direct connections to prevent DNS rebinding
        transport = getattr(client, "_transport", None)
        if isinstance(transport, httpx.AsyncHTTPTransport) and isinstance(transport._pool, httpcore.AsyncConnectionPool):
            transport._pool._network_backend = _SSRFProtectedNetworkBackend(transport._pool._network_backend)
        # Handle different HTTP methods
        method = method.strip().upper()
        request_kwargs: dict[str, Any] = {}
        if method not in BODY_DISALLOWED_METHODS and data is not None:
            if isinstance(data, (dict, list)):
                request_kwargs["json"] = data
            elif isinstance(data, (str, bytes)):
                request_kwargs["content"] = data
            else:
                raise ValueError(f"Unsupported request data type: {type(data).__name__}")

        request = client.build_request(method, url, **request_kwargs)
        redirects = 0
        while True:
            response = await client.send(request, stream=True, follow_redirects=False)
            try:
                if follow_redirects and response.has_redirect_location:
                    if redirects >= client.max_redirects:
                        raise httpx.TooManyRedirects("Exceeded maximum allowed redirects.", request=request)
                    request = client._build_redirect_request(request, response)
                    if _origin(request.url) != original_origin:
                        _strip_user_headers(request, user_header_names)
                    redirects += 1
                    continue

                response.raise_for_status()

                # Reject oversized uncompressed non-HEAD responses early if Content-Length is declared
                if request.method != "HEAD" and not response.headers.get("content-encoding"):
                    content_length_header = response.headers.get("content-length")
                    if content_length_header is not None:
                        try:
                            declared_size = int(content_length_header)
                        except ValueError:
                            declared_size = None
                        if declared_size is not None and declared_size > max_size:
                            raise ValueError(f"Response size ({declared_size} bytes) exceeds maximum allowed ({max_size} bytes)")

                raw_bytes = await _read_response_bytes_bounded(response, max_size)
                encoding = response.encoding or "utf-8"
                break
            finally:
                await response.aclose()

        if not raw_bytes:
            if as_json:
                raise json.JSONDecodeError("Response body is empty", "", 0)
            return extract_text_content("", output_format)

        try:
            text_content = raw_bytes.decode(encoding, errors="replace")
        except LookupError:
            text_content = raw_bytes.decode("utf-8", errors="replace")

        if as_json:
            try:
                json.loads(text_content)
                return text_content
            except json.JSONDecodeError:
                if encoding.lower() != "utf-8":
                    try:
                        fallback_content = raw_bytes.decode("utf-8")
                        json.loads(fallback_content)
                        return fallback_content
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        pass
                raise json.JSONDecodeError("Response is not valid JSON", text_content, 0)
        else:
            return extract_text_content(text_content, output_format)


def _get_batch_limits() -> tuple[int, int]:
    """Get batch request count and concurrency limits from environment variables."""
    max_batch_str = os.getenv("JSONRPC_MCP_MAX_BATCH_SIZE", "").strip()
    try:
        max_batch_size = int(max_batch_str) if max_batch_str else 50
        if max_batch_size <= 0 or max_batch_size > MAX_BATCH_SIZE_LIMIT:
            max_batch_size = 50
    except ValueError:
        max_batch_size = 50

    max_concurrency_str = os.getenv("JSONRPC_MCP_MAX_CONCURRENCY", "").strip()
    try:
        max_concurrency = int(max_concurrency_str) if max_concurrency_str else 10
        if max_concurrency <= 0 or max_concurrency > MAX_CONCURRENCY_LIMIT:
            max_concurrency = 10
    except ValueError:
        max_concurrency = 10

    return max_batch_size, max_concurrency


async def batch_fetch_urls(requests: list[str | dict[str, Any]], as_json: bool = True, output_format: str = "markdown") -> list[dict[str, Any]]:
    """
    Batch fetch content from multiple URLs concurrently.
    
    Args:
        requests: List of URLs (strings) or request objects with url, method, data, headers, output_format
        as_json: If True, validates content as JSON; if False, returns text content
        output_format: Default output format - "markdown", "clean_text", or "raw_html" (can be overridden per request)
        
    Returns:
        List of dictionaries with 'url', 'success', 'content', and optional 'error' keys
    """
    if not as_json:
        _validate_output_format(output_format)

    max_batch_size, max_concurrency = _get_batch_limits()
    if len(requests) > max_batch_size:
        raise ValueError(f"Batch size ({len(requests)}) exceeds maximum allowed ({max_batch_size})")

    semaphore = asyncio.Semaphore(max_concurrency)

    async def fetch_single(request: str | dict[str, Any]) -> dict[str, Any]:
        try:
            async with semaphore:
                if isinstance(request, str):
                    # Simple URL string
                    content = await fetch_url_content(request, as_json=as_json, output_format=output_format)
                    return {"url": request, "success": True, "content": content}
                if not isinstance(request, dict):
                    raise ValueError("Each request must be a URL string or a request object")

                # Request object with additional parameters
                url = request.get("url", "")
                method = request.get("method", "GET")
                data = request.get("data")
                headers = request.get("headers")
                request_output_format = request.get("output_format", output_format)
                
                content = await fetch_url_content(
                    url, as_json=as_json, method=method, data=data, headers=headers, 
                    output_format=request_output_format
                )
                return {"url": url, "success": True, "content": content}
        except Exception as e:
            url = request if isinstance(request, str) else (request.get("url", "") if isinstance(request, dict) else "")
            return {"url": url, "success": False, "error": str(e)}
    
    tasks = [fetch_single(request) for request in requests]
    results = await asyncio.gather(*tasks)
    return list(results)


async def batch_extract_json(url_patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Batch extract JSON data from multiple URLs with different patterns.
    Optimized to fetch each unique URL only once for the same method/data combination.
    
    Args:
        url_patterns: List of dicts with 'url', optional 'pattern', 'method', 'data', 'headers' keys
        
    Returns:
        List of dictionaries with extraction results
    """
    max_batch_size, max_concurrency = _get_batch_limits()
    if len(url_patterns) > max_batch_size:
        raise ValueError(f"Batch size ({len(url_patterns)}) exceeds maximum allowed ({max_batch_size})")

    semaphore = asyncio.Semaphore(max_concurrency)

    # Group requests by URL and normalized request parameters to minimize HTTP requests
    request_groups: dict[str, dict[str, Any]] = {}
    immediate_failures: list[tuple[int, dict[str, Any]]] = []

    def _record_failure(index: int, url: str, pattern: Any, method: Any, error: str) -> None:
        immediate_failures.append((index, {
            "url": url,
            "pattern": pattern if isinstance(pattern, str) else "",
            "method": method if isinstance(method, str) else str(method),
            "success": False,
            "error": error,
        }))

    for i, item in enumerate(url_patterns):
        if not isinstance(item, dict):
            _record_failure(i, "", "", "GET", "Each request must be an object with a 'url' key")
            continue

        url = item.get("url", "")
        pattern = item.get("pattern", "")
        raw_method = item.get("method", "GET")
        data = item.get("data")
        headers = item.get("headers")

        if not url or not isinstance(url, str):
            _record_failure(i, url if isinstance(url, str) else "", pattern, raw_method if isinstance(raw_method, str) else "GET", "Missing URL")
            continue
        if not isinstance(raw_method, str) or not raw_method.strip():
            _record_failure(i, url, pattern, raw_method, "HTTP method must be a non-empty string")
            continue
        if headers is not None and not isinstance(headers, dict):
            _record_failure(i, url, pattern, raw_method.strip().upper(), "HTTP headers must be a mapping of string keys and values")
            continue

        method = raw_method.strip().upper()
        normalized_headers = (
            {str(k).lower(): str(v) for k, v in headers.items()}
            if headers
            else None
        )
        # Create a unique key for the same URL with same normalized request parameters
        request_key = (
            f"{url}:{method}:"
            f"{json.dumps(data, sort_keys=True) if data is not None else ''}:"
            f"{json.dumps(normalized_headers, sort_keys=True) if normalized_headers else ''}"
        )
        request_hash = hashlib.md5(request_key.encode()).hexdigest()

        if request_hash not in request_groups:
            request_groups[request_hash] = {
                "url": url,
                "method": method,
                "data": data,
                "headers": headers,
                "patterns": [],
            }
        request_groups[request_hash]["patterns"].append((i, pattern))
    
    # Fetch each unique request once
    async def fetch_and_extract_for_request(request_info: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
        url = request_info["url"]
        method = request_info["method"]
        data = request_info["data"]
        headers = request_info["headers"]
        patterns_with_indices = request_info["patterns"]
        
        try:
            async with semaphore:
                content = await fetch_url_content(url, as_json=True, method=method, data=data, headers=headers)
            results = []
            
            for index, pattern in patterns_with_indices:
                try:
                    extracted = extract_json(content, pattern)
                    results.append((index, {
                        "url": url, 
                        "pattern": pattern, 
                        "method": method,
                        "success": True, 
                        "content": extracted
                    }))
                except Exception as e:
                    results.append((index, {
                        "url": url, 
                        "pattern": pattern, 
                        "method": method,
                        "success": False, 
                        "error": str(e)
                    }))
            return results
        except Exception as e:
            # If URL fetch fails, all patterns for this request fail
            results = []
            for index, pattern in patterns_with_indices:
                results.append((index, {
                    "url": url, 
                    "pattern": pattern, 
                    "method": method,
                    "success": False, 
                    "error": str(e)
                }))
            return results
    
    # Create tasks for each unique request
    tasks = [fetch_and_extract_for_request(request_info) for request_info in request_groups.values()]
    request_results = await asyncio.gather(*tasks)
    
    # Flatten results and sort by original index to maintain order
    all_results: list[tuple[int, dict[str, Any]]] = list(immediate_failures)
    for request_result_group in request_results:
        all_results.extend(request_result_group)
    
    # Sort by index and return just the results
    all_results.sort(key=lambda x: x[0])
    return [result for _, result in all_results]
