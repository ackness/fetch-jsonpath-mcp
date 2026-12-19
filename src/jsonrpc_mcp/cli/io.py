"""Input parsing and scoped runtime configuration for the CLI."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from jsonpath_ng import parse
from jsonpath_ng.ext import parse as ext_parse

from .errors import CliError, ExitCode


def parse_headers(header_args: list[str] | None) -> dict[str, str] | None:
    """Parse repeatable 'Name: Value' CLI header arguments."""
    if not header_args:
        return None

    headers = httpx.Headers()
    for raw in header_args:
        if ":" not in raw:
            raise CliError(
                "Invalid header format; expected 'Name: Value'.",
                code=ExitCode.USAGE,
                error_type="usage_error",
                hint="Pass headers as -H 'Accept: application/json'.",
            )
        name, value = raw.split(":", 1)
        name = name.strip()
        if not name:
            raise CliError(
                "Header name must not be empty.",
                code=ExitCode.USAGE,
                error_type="usage_error",
            )
        headers[name] = value.strip()
    return dict(headers)


def validate_jsonpath(pattern: str | None) -> None:
    """Validate a JSONPath expression using the same parser fallback as extraction."""
    if not pattern or pattern.strip() in {"", "$", "$.", "@"}:
        return
    if len(pattern) > 1000:
        raise CliError(
            "JSONPath pattern too long (max 1000 characters)",
            code=ExitCode.USAGE,
            error_type="usage_error",
        )

    try:
        ext_parse(pattern)
    except Exception as ext_error:
        try:
            parse(pattern)
        except Exception as basic_error:
            error_msg = str(ext_error) if ext_error else str(basic_error)
            raise CliError(
                f"Invalid JSONPath pattern '{pattern}': {error_msg}",
                code=ExitCode.USAGE,
                error_type="usage_error",
            ) from basic_error


def _read_text_source(source: str) -> str:
    """Read UTF-8 text from '-' (stdin) or a filesystem path."""
    if source == "-":
        if sys.stdin.isatty():
            raise CliError(
                "Cannot read from stdin ('-') when stdin is an interactive terminal with no piped input.",
                code=ExitCode.USAGE,
                error_type="usage_error",
                hint="Pipe input via stdin or pass a file path instead.",
            )
        return sys.stdin.read()

    path = Path(source)
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(
            f"Failed to read input file '{source}': {exc.strerror or exc}",
            code=ExitCode.USAGE,
            error_type="input_error",
        ) from exc


def load_request_data(data: str | None, data_file: str | None) -> dict[str, Any] | str | None:
    """Load request body from inline string or file/stdin, auto-decoding JSON objects."""
    if data is not None and data_file is not None:
        raise CliError(
            "Pass either --data or --data-file, not both.",
            code=ExitCode.USAGE,
            error_type="usage_error",
        )

    raw = _read_text_source(data_file) if data_file is not None else data
    if raw is None:
        return None

    stripped = raw.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return raw


def load_batch_json_requests(
    urls: list[str],
    input_source: str | None,
    default_pattern: str | None,
) -> list[dict[str, Any]]:
    """Build batch JSON extraction requests from positional URLs and/or a file or stdin."""
    requests: list[dict[str, Any]] = []

    if input_source is not None:
        text = _read_text_source(input_source).strip()
        if not text:
            raise CliError("Batch input is empty.", code=ExitCode.USAGE, error_type="usage_error")
        if text.startswith("["):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError as exc:
                raise CliError(
                    f"Invalid JSON array in batch input: {exc.msg}",
                    code=ExitCode.USAGE,
                    error_type="usage_error",
                ) from exc
            if not isinstance(loaded, list):
                raise CliError(
                    "JSON batch input must be an array of request objects or URL strings.",
                    code=ExitCode.USAGE,
                    error_type="usage_error",
                )
            for item in loaded:
                if isinstance(item, str):
                    req: dict[str, Any] = {"url": item}
                    if default_pattern:
                        req["pattern"] = default_pattern
                    requests.append(req)
                elif isinstance(item, dict) and item.get("url"):
                    req = dict(item)
                    if default_pattern and "pattern" not in req:
                        req["pattern"] = default_pattern
                    requests.append(req)
                else:
                    raise CliError(
                        "Each batch-json item must be a URL string or an object with a 'url' key.",
                        code=ExitCode.USAGE,
                        error_type="usage_error",
                    )
        else:
            for line in text.splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    req = {"url": line}
                    if default_pattern:
                        req["pattern"] = default_pattern
                    requests.append(req)

    for url in urls:
        req = {"url": url}
        if default_pattern:
            req["pattern"] = default_pattern
        requests.append(req)

    if not requests:
        raise CliError(
            "Provide at least one URL or --input <file|->.",
            code=ExitCode.USAGE,
            error_type="usage_error",
        )
    return requests


def load_batch_text_requests(
    urls: list[str],
    input_source: str | None,
) -> list[str | dict[str, Any]]:
    """Build a list of URLs or request objects for batch text fetching."""
    collected: list[str | dict[str, Any]] = []

    if input_source is not None:
        text = _read_text_source(input_source).strip()
        if not text:
            raise CliError("Batch input is empty.", code=ExitCode.USAGE, error_type="usage_error")
        if text.startswith("["):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError as exc:
                raise CliError(
                    f"Invalid JSON array in batch input: {exc.msg}",
                    code=ExitCode.USAGE,
                    error_type="usage_error",
                ) from exc
            if not isinstance(loaded, list):
                raise CliError(
                    "JSON batch-text input must be an array of URL strings or request objects.",
                    code=ExitCode.USAGE,
                    error_type="usage_error",
                )
            for item in loaded:
                if isinstance(item, str):
                    collected.append(item)
                elif isinstance(item, dict) and item.get("url"):
                    collected.append(dict(item))
                else:
                    raise CliError(
                        "Each batch-text item must be a URL string or an object with a 'url' key.",
                        code=ExitCode.USAGE,
                        error_type="usage_error",
                    )
        else:
            for line in text.splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    collected.append(line)

    collected.extend(urls)
    if not collected:
        raise CliError(
            "Provide at least one URL or --input <file|->.",
            code=ExitCode.USAGE,
            error_type="usage_error",
        )
    return collected


@contextmanager
def apply_runtime_env_overrides(
    *,
    timeout: float | None = None,
    max_size: int | None = None,
    no_verify: bool = False,
    no_redirects: bool = False,
    max_batch: int | None = None,
    max_concurrency: int | None = None,
) -> Iterator[None]:
    """Temporarily apply CLI overrides to JSONRPC_MCP_* environment variables."""
    overrides: dict[str, str] = {}
    if timeout is not None:
        overrides["JSONRPC_MCP_TIMEOUT"] = str(timeout)
    if max_size is not None:
        overrides["JSONRPC_MCP_MAX_SIZE"] = str(max_size)
    if no_verify:
        overrides["JSONRPC_MCP_VERIFY"] = "false"
    if no_redirects:
        overrides["JSONRPC_MCP_FOLLOW_REDIRECTS"] = "false"
    if max_batch is not None:
        overrides["JSONRPC_MCP_MAX_BATCH_SIZE"] = str(max_batch)
    if max_concurrency is not None:
        overrides["JSONRPC_MCP_MAX_CONCURRENCY"] = str(max_concurrency)

    previous = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)
    try:
        yield
    finally:
        for key, old_val in previous.items():
            if old_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_val
