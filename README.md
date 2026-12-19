# Fetch JSONPath MCP

[![PyPI Downloads](https://img.shields.io/pypi/dm/fetch-jsonpath-mcp)](https://pypi.org/project/fetch-jsonpath-mcp/)
[![简体中文](https://img.shields.io/badge/docs-简体中文-red)](./docs/README.zh-CN.md)

A Model Context Protocol (MCP) server that provides tools for fetching JSON data and web content from URLs. Features intelligent content extraction, multiple HTTP methods, and browser-like headers for reliable web scraping.

## 🎯 Why Use This?

**Reduce LLM Token Usage & Hallucination** - Instead of fetching entire JSON responses and wasting tokens, extract only the data you need.

### Traditional Fetch vs JSONPath Extract

**❌ Traditional fetch (wasteful):**
```json
// API returns 2000+ tokens
{
  "data": [
    {
      "id": 1,
      "name": "Alice",
      "email": "alice@example.com", 
      "avatar": "https://...",
      "profile": {
        "bio": "Long bio text...",
        "settings": {...},
        "preferences": {...},
        "metadata": {...}
      },
      "posts": [...],
      "followers": [...],
      "created_at": "2023-01-01",
      "updated_at": "2024-01-01"
    },
    // ... 50 more users
  ],
  "pagination": {...},
  "meta": {...}
}
```

**✅ JSONPath extract (efficient):**
```json
// Only 10 tokens - exactly what you need!
["Alice", "Bob", "Charlie"]
```

Using pattern: `data[*].name` saves **99% tokens** and eliminates model hallucination from irrelevant data.

## Installation

For most IDEs, use the `uvx` tool to run the server.

```json
{
  "mcpServers": {
    "fetch-jsonpath-mcp": {
      "command": "uvx",
      "args": [
        "fetch-jsonpath-mcp"
      ]
    }
  }
}
```

<details>
<summary><b>Install in Claude Code</b></summary>

```bash
claude mcp add fetch-jsonpath-mcp -- uvx fetch-jsonpath-mcp
```

</details>

<details>
<summary><b>Install in Cursor</b></summary>

```json
{
  "mcpServers": {
    "fetch-jsonpath-mcp": {
      "command": "uvx",
      "args": ["fetch-jsonpath-mcp"]
    }
  }
}
```

</details>

<details>
<summary><b>Install in Windsurf</b></summary>

Add this to your Windsurf MCP config file. See [Windsurf MCP docs](https://docs.windsurf.com/windsurf/cascade/mcp) for more info.

#### Windsurf Local Server Connection

```json
{
  "mcpServers": {
    "fetch-jsonpath-mcp": {
      "command": "uvx",
      "args": ["fetch-jsonpath-mcp"]
    }
  }
}
```

</details>

<details>
<summary><b>Install in VS Code</b></summary>

```json
"mcp": {
  "servers": {
    "fetch-jsonpath-mcp": {
      "type": "stdio",
      "command": "uvx",
      "args": ["fetch-jsonpath-mcp"]
    }
  }
}
```

</details>

## CLI Mode (`uv tool` / `uvx`)

Use the standalone `fetch-jsonpath` CLI directly from your terminal or AI agent shell without running an MCP server:

```bash
# Install globally as a uv tool (exposes both `fetch-jsonpath` and `fetch-jsonpath-mcp`)
uv tool install fetch-jsonpath-mcp

# Or run on demand with uvx
uvx --from fetch-jsonpath-mcp fetch-jsonpath json https://api.github.com/repos/ackness/fetch-jsonpath-mcp '$.stargazers_count'
```

Common commands (every command supports `--json` for deterministic machine-readable output on `stdout` and structured errors on `stderr`):

```bash
# Extract JSON with JSONPath (human-readable by default, --json for agents, --raw for jq)
fetch-jsonpath json https://api.example.com/users '$.items[*].name' --json
fetch-jsonpath json https://api.example.com/items -X POST -d '{"name":"demo"}' -H 'Accept: application/json' --raw

# Fetch web page content as Markdown, clean_text, or raw_html
fetch-jsonpath text https://example.com --format markdown

# Concurrent batch extraction from args, file, or stdin ('-')
printf 'https://a.example\nhttps://b.example\n' | fetch-jsonpath batch-text -i - --json
fetch-jsonpath batch-json -i requests.json --max-concurrency 5 --json
```

Typed exit codes: `0` success, `1` runtime / JSON decode / partial batch failure, `2` usage / validation / blocked SSRF target, `3` network / timeout / HTTP 4xx–5xx error.

## Development Setup

### 1. Install Dependencies

```bash
# Installs the project plus dev tools (pytest, ruff) and demo server deps
uv sync
```

### 2. Run MCP Server

```bash
uv run fetch-jsonpath-mcp
```

> **SSRF protection note:** Outbound requests to `localhost`, loopback, link-local, and private network addresses are blocked by default for security. The sample server in `demo/demo_server.py` is kept as a reference payload fixture; use public HTTPS/HTTP endpoints when testing the CLI or MCP server.

## Sample JSON Payload

Suppose an API endpoint at `https://api.example.com/data` returns:

```json
{
  "foo": [{"baz": 1, "qux": "a"}, {"baz": 2, "qux": "b"}],
  "bar": {
    "items": [10, 20, 30], 
    "config": {"enabled": true, "name": "example"}
  },
  "metadata": {"version": "1.0.0"}
}
```

## Available Tools

### `fetch-json`
Extract JSON data using JSONPath patterns with support for all HTTP methods.

```json
{
  "name": "fetch-json",
  "arguments": {
    "url": "https://api.example.com/data",
    "pattern": "foo[*].baz",
    "method": "GET"
  }
}
```
Returns: `[1, 2]`

**Parameters:**
- `url` (required): Target URL
- `pattern` (optional): JSONPath pattern for data extraction
- `method` (optional): HTTP method (GET, POST, PUT, DELETE, etc.) - Default: "GET"
- `data` (optional): Request body for POST/PUT/PATCH requests (JSON object, array, or string)
- `headers` (optional): Additional HTTP headers

### `fetch-text`
Fetch web content with intelligent text extraction. **Defaults to Markdown format** for better readability.

```json
{
  "name": "fetch-text",
  "arguments": {
    "url": "https://example.com",
    "output_format": "clean_text"
  }
}
```
Returns: Clean text representation of the page content

**Output Formats:**
- `"markdown"` (default): Converts HTML to clean Markdown format
- `"clean_text"`: Pure text with HTML tags removed  
- `"raw_html"`: Original HTML content

**Parameters:**
- `url` (required): Target URL
- `method` (optional): HTTP method - Default: "GET"
- `data` (optional): Request body for POST/PUT/PATCH requests (JSON object, array, or string)
- `headers` (optional): Additional HTTP headers
- `output_format` (optional): Output format - Default: "markdown"

### `batch-fetch-json`
Process multiple URLs with different JSONPath patterns concurrently.

```json
{
  "name": "batch-fetch-json",
  "arguments": {
    "requests": [
      {"url": "https://api.example.com/data", "pattern": "foo[*].baz"},
      {"url": "https://api.example.com/data", "pattern": "bar.items[*]"}
    ]
  }
}
```
Returns: `[{"url": "https://api.example.com/data", "pattern": "foo[*].baz", "method": "GET", "success": true, "content": [1, 2]}, {"url": "https://api.example.com/data", "pattern": "bar.items[*]", "method": "GET", "success": true, "content": [10, 20, 30]}]`

**Request Object Parameters:**
- `url` (required): Target URL
- `pattern` (optional): JSONPath pattern
- `method` (optional): HTTP method - Default: "GET" 
- `data` (optional): Request body (JSON object, array, or string)
- `headers` (optional): Additional HTTP headers

### `batch-fetch-text`
Fetch content from multiple URLs with intelligent text extraction.

```json
{
  "name": "batch-fetch-text",
  "arguments": {
    "requests": [
      "https://example.com",
      {"url": "https://example.com", "output_format": "raw_html"}
    ],
    "output_format": "markdown"
  }
}
```
Returns: `[{"url": "https://example.com", "success": true, "content": "Example Domain\n\n..."}, {"url": "https://example.com", "success": true, "content": "<!doctype html>..."}]`

**Supports:**
- Simple URL strings
- Full request objects with custom methods and headers
- Mixed input types in the same batch

## JSONPath Examples

This project uses [jsonpath-ng](https://github.com/h2non/jsonpath-ng) for JSONPath implementation.

| Pattern | Result | Description | 
|---------|--------|-------------|
| `foo[*].baz` | `[1, 2]` | Get all baz values | 
| `bar.items[*]` | `[10, 20, 30]` | Get all items | 
| `metadata.version` | `["1.0.0"]` | Get version | 

For complete JSONPath syntax reference, see the [jsonpath-ng documentation](https://github.com/h2non/jsonpath-ng#jsonpath-syntax).

## 🚀 Performance Benefits

- **Token Efficiency**: Extract only needed data, not entire JSON responses
- **Faster Processing**: Smaller payloads = faster LLM responses  
- **Reduced Hallucination**: Less irrelevant data = more accurate outputs
- **Cost Savings**: Fewer tokens = lower API costs
- **Better Focus**: Clean data helps models stay on task
- **Smart Headers**: Default browser headers prevent blocking and improve access
- **Markdown Conversion**: Clean, readable format that preserves structure

## Configuration

Set environment variables to customize behavior:

```bash
# Request timeout in seconds (default: 10.0)
export JSONRPC_MCP_TIMEOUT=30

# SSL verification (default: true)
export JSONRPC_MCP_VERIFY=false

# Follow redirects (default: true)
export JSONRPC_MCP_FOLLOW_REDIRECTS=true

# Custom headers (will be merged with default browser headers)
export JSONRPC_MCP_HEADERS='{"Authorization": "Bearer token"}'

# HTTP proxy configuration
export JSONRPC_MCP_PROXY="http://proxy.example.com:8080"
```

**Default Browser Headers**: The server automatically includes realistic browser headers to prevent blocking:
- User-Agent: Chrome browser simulation
- Accept: Standard browser content types
- Accept-Language, Accept-Encoding: Browser defaults
- Security headers: Sec-Fetch-* headers for modern browsers

Custom headers in `JSONRPC_MCP_HEADERS` will override defaults when there are conflicts.
Custom headers (from `JSONRPC_MCP_HEADERS` or per-request `headers`) are only sent to the original origin and are dropped when a redirect leaves it.

## Development

```bash
# Run tests
uv run pytest

# Check code quality
uv run ruff check --fix

# Build and test locally
uv build
```

## Releasing

Releases are published to PyPI via [Trusted Publishing](https://docs.pypi.org/trusted-publishers/) — no API tokens. Bump `version` in `pyproject.toml`, then push a matching tag:

```bash
git tag v1.2.0 && git push origin v1.2.0
```

`.github/workflows/release.yml` verifies the tag matches the project version, runs lint and tests, builds the distributions, publishes to PyPI, and creates a GitHub release with the artifacts attached.

## What's New in v1.1.0

- ✨ **Multi-Method HTTP Support**: GET, POST, PUT, DELETE, PATCH, HEAD, OPTIONS
- 🔄 **Tool Renaming**: `get-json` → `fetch-json`, `get-text` → `fetch-text` 
- 📄 **Markdown Conversion**: Default HTML to Markdown conversion with `markdownify`
- 🌐 **Smart Browser Headers**: Automatic browser simulation headers
- 🎛️ **Format Control**: Three output formats for text content (markdown, clean_text, raw_html)
- 🚀 **Enhanced Batch Processing**: Support for different methods in batch operations