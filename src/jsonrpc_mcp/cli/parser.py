"""Argument parser definition for the fetch-jsonpath CLI."""

from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version

from .errors import CliError, ExitCode


class _CliArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliError(
            message,
            code=ExitCode.USAGE,
            error_type="usage_error",
            hint=f"Run '{self.prog} --help' for usage.",
        )


def _get_version() -> str:
    try:
        return version("fetch-jsonpath-mcp")
    except PackageNotFoundError:
        return "dev"


def _add_http_options(parser: argparse.ArgumentParser) -> None:
    http_group = parser.add_argument_group("HTTP options")
    http_group.add_argument(
        "-X",
        "--method",
        default="GET",
        help="HTTP method (GET, POST, PUT, DELETE, PATCH, HEAD, OPTIONS; default: GET).",
    )
    http_group.add_argument(
        "-d",
        "--data",
        default=None,
        help="Inline request body (JSON objects and arrays are auto-detected and sent as JSON).",
    )
    http_group.add_argument(
        "--data-file",
        default=None,
        metavar="PATH",
        help="Read request body from PATH, or '-' for stdin.",
    )
    http_group.add_argument(
        "-H",
        "--header",
        action="append",
        default=None,
        metavar="NAME:VALUE",
        help="Custom HTTP header (repeatable). Prefer JSONRPC_MCP_HEADERS env for secrets.",
    )
    http_group.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Request timeout in seconds (overrides JSONRPC_MCP_TIMEOUT).",
    )
    http_group.add_argument(
        "--max-size",
        type=int,
        default=None,
        help="Maximum response size in bytes (overrides JSONRPC_MCP_MAX_SIZE).",
    )
    http_group.add_argument(
        "--no-verify",
        action="store_true",
        help="Disable TLS certificate verification.",
    )
    http_group.add_argument(
        "--no-redirects",
        action="store_true",
        help="Do not follow HTTP redirects.",
    )


def _add_output_options(parser: argparse.ArgumentParser, *, allow_plain: bool = False, allow_raw: bool = False) -> None:
    out_group = parser.add_argument_group("Output options")
    out_group.add_argument(
        "--json",
        dest="as_json_output",
        action="store_true",
        help="Emit a deterministic machine-readable JSON envelope on stdout (and JSON errors on stderr).",
    )
    if allow_raw:
        out_group.add_argument(
            "--raw",
            action="store_true",
            help="Print only the extracted JSON array without envelope or unwrapping (ideal for jq).",
        )
    if allow_plain:
        out_group.add_argument(
            "--plain",
            action="store_true",
            help="Emit one tab-separated record per line (STATUS\\tURL\\tCONTENT_OR_ERROR).",
        )
    out_group.add_argument(
        "--compact",
        action="store_true",
        help="Emit single-line compact JSON.",
    )
    out_group.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color output (also honors NO_COLOR and TERM=dumb).",
    )


def _add_batch_limits(parser: argparse.ArgumentParser) -> None:
    limit_group = parser.add_argument_group("Batch options")
    limit_group.add_argument(
        "-i",
        "--input",
        dest="input_source",
        default=None,
        metavar="PATH",
        help="Read URLs (newline-delimited) or a JSON array from PATH, or '-' for stdin.",
    )
    limit_group.add_argument(
        "--max-batch",
        type=int,
        default=None,
        help="Maximum requests allowed per batch (overrides JSONRPC_MCP_MAX_BATCH_SIZE).",
    )
    limit_group.add_argument(
        "--max-concurrency",
        type=int,
        default=None,
        help="Maximum concurrent in-flight requests (overrides JSONRPC_MCP_MAX_CONCURRENCY).",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level ArgumentParser with example-led help and exit codes."""
    epilog = (
        "Examples:\n"
        "  fetch-jsonpath json https://api.github.com/repos/ackness/fetch-jsonpath-mcp '$.stargazers_count'\n"
        "  fetch-jsonpath json https://httpbin.org/post -X POST -d '{\"hello\":\"world\"}' --json\n"
        "  fetch-jsonpath text https://example.com --format markdown\n"
        "  printf 'https://a.example\\nhttps://b.example\\n' | fetch-jsonpath batch-text -i - --json\n"
        "\n"
        "Exit codes:\n"
        f"  {int(ExitCode.OK)}  Success\n"
        f"  {int(ExitCode.RUNTIME)}  Runtime, JSON decode, or partial batch failure\n"
        f"  {int(ExitCode.USAGE)}  Invalid arguments, blocked SSRF target, or validation error\n"
        f"  {int(ExitCode.NETWORK)}  Network, DNS timeout, or HTTP 4xx/5xx error\n"
    )
    parser = _CliArgumentParser(
        prog="fetch-jsonpath",
        description="Fetch web pages and extract JSON via JSONPath from the command line (human- & agent-friendly).",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {_get_version()}",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # json
    json_parser = subparsers.add_parser(
        "json",
        help="Fetch JSON from a URL and optionally extract values with JSONPath.",
        description="Fetch JSON from a URL and optionally filter it with a JSONPath expression.",
    )
    json_parser.add_argument("url", help="Target HTTP/HTTPS URL.")
    json_parser.add_argument(
        "pattern",
        nargs="?",
        default=None,
        help="Optional JSONPath expression (e.g. '$.items[*].name').",
    )
    json_parser.add_argument(
        "-p",
        "--pattern",
        dest="pattern_flag",
        default=None,
        help="JSONPath expression (alternative to positional pattern).",
    )
    _add_http_options(json_parser)
    _add_output_options(json_parser, allow_raw=True)

    # text
    text_parser = subparsers.add_parser(
        "text",
        help="Fetch a webpage or text endpoint as Markdown, clean text, or raw HTML.",
        description="Fetch text or HTML from a URL and convert it to Markdown, clean text, or raw HTML.",
    )
    text_parser.add_argument("url", help="Target HTTP/HTTPS URL.")
    text_parser.add_argument(
        "-f",
        "--format",
        dest="output_format",
        choices=("markdown", "clean_text", "raw_html"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    _add_http_options(text_parser)
    _add_output_options(text_parser)

    # batch-json
    batch_json_parser = subparsers.add_parser(
        "batch-json",
        help="Concurrently fetch and extract JSON from multiple URLs.",
        description="Concurrently fetch multiple JSON URLs and extract data with JSONPath.",
    )
    batch_json_parser.add_argument("urls", nargs="*", help="One or more target HTTP/HTTPS URLs.")
    batch_json_parser.add_argument(
        "-p",
        "--pattern",
        default=None,
        help="Default JSONPath expression applied to URLs without an explicit pattern.",
    )
    _add_batch_limits(batch_json_parser)
    _add_http_options(batch_json_parser)
    _add_output_options(batch_json_parser, allow_plain=True)

    # batch-text
    batch_text_parser = subparsers.add_parser(
        "batch-text",
        help="Concurrently fetch text/HTML from multiple URLs.",
        description="Concurrently fetch text or HTML from multiple URLs.",
    )
    batch_text_parser.add_argument("urls", nargs="*", help="One or more target HTTP/HTTPS URLs.")
    batch_text_parser.add_argument(
        "-f",
        "--format",
        dest="output_format",
        choices=("markdown", "clean_text", "raw_html"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    _add_batch_limits(batch_text_parser)
    _add_http_options(batch_text_parser)
    _add_output_options(batch_text_parser, allow_plain=True)

    # serve
    subparsers.add_parser(
        "serve",
        help="Start the stdio MCP server (equivalent to running fetch-jsonpath-mcp).",
        description="Start the fetch-jsonpath-mcp stdio Model Context Protocol server.",
    )

    return parser
