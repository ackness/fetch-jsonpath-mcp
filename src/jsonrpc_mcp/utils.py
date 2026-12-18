import asyncio
import json
import zlib
from typing import Any

import httpx
from bs4 import BeautifulSoup
from jsonpath_ng import parse
from jsonpath_ng.ext import parse as ext_parse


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
    
    if not pattern or pattern.strip() in {"", "$", "$.", "@"}:
        return [d]
    
    # Basic security: limit pattern length to prevent abuse
    if len(pattern) > 1000:
        raise ValueError("JSONPath pattern too long (max 1000 characters)")
    
    # Try extended parser first (supports all extensions)
    try:
        jsonpath_expr = ext_parse(pattern)
        return [match.value for match in jsonpath_expr.find(d)]
    except Exception as ext_error:
        # Fallback to basic parser if extended parsing fails
        try:
            jsonpath_expr = parse(pattern)
            return [match.value for match in jsonpath_expr.find(d)]
        except Exception as basic_error:
            # Report the more descriptive error from extended parser if available
            error_msg = str(ext_error) if ext_error else str(basic_error)
            raise Exception(f"Invalid JSONPath pattern '{pattern}': {error_msg}")


def extract_text_content(html_content: str, output_format: str = "markdown") -> str:
    """
    Extract text content from HTML in different formats.
    
    Args:
        html_content: Raw HTML content
        output_format: Output format - "markdown" (default), "clean_text", or "raw_html"
    
    Returns:
        Extracted content in the specified format
    """
    if output_format == "raw_html":
        return html_content
    
    try:
        from markdownify import markdownify as md
        
        if output_format == "markdown":
            # Convert HTML to Markdown
            markdown_text = md(html_content, 
                               heading_style="ATX",  # Use # for headings
                               bullets="*",          # Use * for bullets
                               strip=["script", "style", "noscript"])
            
            # Clean up extra whitespace
            lines = (line.rstrip() for line in markdown_text.splitlines())
            markdown_text = '\n'.join(line for line in lines if line.strip() or not line)
            
            return markdown_text.strip()
            
        elif output_format == "clean_text":
            # Parse HTML with BeautifulSoup
            soup = BeautifulSoup(html_content, 'html.parser')
            
            # Remove script and style elements
            for script in soup(["script", "style", "noscript"]):
                script.decompose()
            
            # Get text content
            text = soup.get_text()
            
            # Break into lines and remove leading and trailing space on each
            lines = (line.strip() for line in text.splitlines())
            
            # Break multi-headlines into a line each
            chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
            
            # Drop blank lines
            text = ' '.join(chunk for chunk in chunks if chunk)
            
            return text
            
        else:
            # Unknown format, return raw HTML
            return html_content
            
    except Exception:
        # If processing fails, return original content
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


async def get_http_client_config() -> dict[str, Any]:
    """Get HTTP client configuration from environment variables."""
    import os
    
    # Timeout (seconds)
    timeout_str = os.getenv("JSONRPC_MCP_TIMEOUT", "").strip()
    try:
        timeout = float(timeout_str) if timeout_str else 10.0
        if timeout <= 0 or timeout > 300:  # Max 5 minutes
            timeout = 10.0
    except ValueError:
        timeout = 10.0
    
    # Max response size (bytes) - default 10MB
    max_size_str = os.getenv("JSONRPC_MCP_MAX_SIZE", "").strip()
    try:
        max_size = int(max_size_str) if max_size_str else 10 * 1024 * 1024
        if max_size <= 0 or max_size > 100 * 1024 * 1024:  # Max 100MB
            max_size = 10 * 1024 * 1024
    except ValueError:
        max_size = 10 * 1024 * 1024

    # SSL verification
    verify_str = os.getenv("JSONRPC_MCP_VERIFY", "").strip().lower()
    verify = True if verify_str == "" else verify_str in {"1", "true", "yes", "on"}

    # Follow redirects
    redirects_str = os.getenv("JSONRPC_MCP_FOLLOW_REDIRECTS", "").strip().lower()
    follow_redirects = True if redirects_str == "" else redirects_str in {"1", "true", "yes", "on"}

    # Start with default browser headers
    headers = get_default_browser_headers().copy()
    
    # Optional headers as JSON string (will override defaults)
    headers_env = os.getenv("JSONRPC_MCP_HEADERS", "").strip()
    if headers_env:
        try:
            parsed = json.loads(headers_env)
            if isinstance(parsed, dict):
                custom_headers = {str(k): str(v) for k, v in parsed.items()}
                headers.update(custom_headers)
        except Exception:
            # If parsing fails, keep the default headers
            pass

    # Optional proxy configuration
    proxy_env = os.getenv("JSONRPC_MCP_PROXY", "").strip()
    if proxy_env:
        os.environ.setdefault("HTTP_PROXY", proxy_env)
        os.environ.setdefault("HTTPS_PROXY", proxy_env)

    return {
        "timeout": timeout,
        "verify": verify,
        "follow_redirects": follow_redirects,
        "headers": headers,
        "trust_env": True,
        "max_size": max_size,
    }


def validate_url(url: str) -> None:
    """Validate URL for security and format."""
    import urllib.parse
    
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string")
    
    # Parse URL
    parsed = urllib.parse.urlparse(url)
    
    # Must have valid scheme
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must use http or https protocol")
    
    # Must have hostname
    if not parsed.netloc:
        raise ValueError("URL must have a valid hostname")
    
    # Prevent local network access (basic protection)
    hostname = parsed.hostname
    if hostname:
        # Block localhost and local IPs
        if hostname.lower() in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Access to localhost is not allowed")
        
        # Block private network ranges (basic check)
        if hostname.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.", "172.19.", "172.20.", "172.21.", "172.22.", "172.23.", "172.24.", "172.25.", "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31.")):
            raise ValueError("Access to private networks is not allowed")


async def _read_response_bytes_bounded(response: httpx.Response, max_size: int) -> bytes:
    """Read response body up to max_size decompressed bytes without unbounded decompression buffers."""
    if response.is_stream_consumed:
        content = response.content
        if len(content) > max_size:
            raise ValueError(f"Response size ({len(content)} bytes) exceeds maximum allowed ({max_size} bytes)")
        return content

    raw_encoding = response.headers.get("content-encoding", "").strip().lower()
    encodings = [enc.strip() for enc in raw_encoding.split(",") if enc.strip()] if raw_encoding else []

    if not encodings or encodings == ["identity"]:
        chunks = bytearray()
        async for chunk in response.aiter_raw():
            if len(chunks) + len(chunk) > max_size:
                raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
            chunks.extend(chunk)
        return bytes(chunks)

    if len(encodings) == 1 and encodings[0] in {"gzip", "x-gzip", "deflate"}:
        enc = encodings[0]
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS if enc in {"gzip", "x-gzip"} else zlib.MAX_WBITS)
        tried_raw_deflate = False
        chunks = bytearray()
        async for raw_chunk in response.aiter_raw():
            if not raw_chunk:
                continue
            remaining = max_size - len(chunks)
            try:
                out = decompressor.decompress(raw_chunk, remaining + 1)
            except zlib.error:
                if enc == "deflate" and not tried_raw_deflate and not chunks:
                    tried_raw_deflate = True
                    decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
                    out = decompressor.decompress(raw_chunk, remaining + 1)
                else:
                    raise
            if len(out) > remaining or decompressor.unconsumed_tail:
                raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
            chunks.extend(out)
        remaining = max_size - len(chunks)
        tail = decompressor.flush(remaining + 1)
        if len(tail) > remaining:
            raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
        chunks.extend(tail)
        return bytes(chunks)

    chunks = bytearray()
    async for chunk in response.aiter_bytes():
        if len(chunks) + len(chunk) > max_size:
            raise ValueError(f"Response size exceeds maximum allowed ({max_size} bytes)")
        chunks.extend(chunk)
    return bytes(chunks)


async def fetch_url_content(
    url: str, 
    as_json: bool = True, 
    method: str = "GET", 
    data: dict | str | None = None,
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
        ValueError: If URL is invalid or unsafe
    """
    # Validate URL first
    validate_url(url)
    
    config = await get_http_client_config()
    max_size = config.pop("max_size", 10 * 1024 * 1024)  # Remove from client config
    
    # Merge additional headers with config headers (user headers override defaults)
    if headers:
        if config.get("headers"):
            config["headers"].update(headers)
        else:
            config["headers"] = headers
    
    follow_redirects = config.pop("follow_redirects", True)

    async with httpx.AsyncClient(**config, follow_redirects=False) as client:
        method = method.upper()
        request_kwargs: dict[str, Any] = {}
        if method not in {"GET", "DELETE", "HEAD", "OPTIONS"} and data is not None:
            if isinstance(data, dict):
                request_kwargs["json"] = data
            else:
                request_kwargs["content"] = data

        request = client.build_request(method, url, **request_kwargs)
        redirects = 0
        while True:
            response = await client.send(request, stream=True, follow_redirects=False)
            try:
                if follow_redirects and response.has_redirect_location:
                    if redirects >= client.max_redirects:
                        raise httpx.TooManyRedirects("Exceeded maximum allowed redirects.", request=request)
                    request = client._build_redirect_request(request, response)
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
            return "" if as_json else extract_text_content("", output_format)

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
    async def fetch_single(request: str | dict[str, Any]) -> dict[str, Any]:
        try:
            if isinstance(request, str):
                # Simple URL string
                content = await fetch_url_content(request, as_json=as_json, output_format=output_format)
                return {"url": request, "success": True, "content": content}
            else:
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
            url = request if isinstance(request, str) else request.get("url", "")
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
    # Group requests by URL and request parameters to minimize HTTP requests
    request_groups = {}
    for i, item in enumerate(url_patterns):
        url = item.get("url", "")
        pattern = item.get("pattern", "")
        method = item.get("method", "GET")
        data = item.get("data")
        headers = item.get("headers")
        
        if not url:
            # Handle missing URL case immediately
            continue
        
        # Create a unique key for the same URL with same request parameters
        import hashlib
        request_key = f"{url}:{method}:{json.dumps(data, sort_keys=True) if data else ''}:{json.dumps(headers, sort_keys=True) if headers else ''}"
        request_hash = hashlib.md5(request_key.encode()).hexdigest()
        
        if request_hash not in request_groups:
            request_groups[request_hash] = {"url": url, "method": method, "data": data, "headers": headers, "patterns": []}
        request_groups[request_hash]["patterns"].append((i, pattern))
    
    # Fetch each unique request once
    async def fetch_and_extract_for_request(request_info: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
        url = request_info["url"]
        method = request_info["method"]
        data = request_info["data"]
        headers = request_info["headers"]
        patterns_with_indices = request_info["patterns"]
        
        try:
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
    all_results = []
    for request_result_group in request_results:
        all_results.extend(request_result_group)
    
    # Handle missing URLs
    for i, item in enumerate(url_patterns):
        url = item.get("url", "")
        pattern = item.get("pattern", "")
        method = item.get("method", "GET")
        if not url:
            all_results.append((i, {
                "url": url, 
                "pattern": pattern, 
                "method": method,
                "success": False, 
                "error": "Missing URL"
            }))
    
    # Sort by index and return just the results
    all_results.sort(key=lambda x: x[0])
    return [result for _, result in all_results]
