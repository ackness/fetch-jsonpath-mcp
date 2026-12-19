"""Command dispatcher and entrypoint for the fetch-jsonpath CLI."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence

import httpx

from ..utils import batch_extract_json, batch_fetch_urls, extract_json, fetch_url_content
from .errors import CliError, ExitCode, classify_exception
from .io import (
    apply_runtime_env_overrides,
    load_batch_json_requests,
    load_batch_text_requests,
    load_request_data,
    parse_headers,
    validate_jsonpath,
)
from .output import render_batch_results, render_error, render_json_result, render_text_result
from .parser import build_parser


def _validate_body_method(method: str, data: object) -> None:
    if data is not None and method.upper() in {"GET", "DELETE", "HEAD", "OPTIONS"}:
        raise CliError(
            f"{method.upper()} requests do not accept a request body.",
            code=ExitCode.USAGE,
            error_type="usage_error",
            hint="Use POST, PUT, or PATCH to send a request body.",
        )


def _merge_headers(
    default_headers: dict[str, str],
    request_headers: object,
) -> dict[str, str]:
    merged = httpx.Headers(default_headers)
    if isinstance(request_headers, dict):
        merged.update(request_headers)
    return dict(merged)


async def _run_command(args: argparse.Namespace) -> ExitCode:
    if args.command == "json":
        pattern = args.pattern_flag if args.pattern_flag is not None else args.pattern
        validate_jsonpath(pattern)
        headers = parse_headers(args.header)
        data = load_request_data(args.data, args.data_file)
        _validate_body_method(args.method, data)
        with apply_runtime_env_overrides(
            timeout=args.timeout,
            max_size=args.max_size,
            no_verify=args.no_verify,
            no_redirects=args.no_redirects,
        ):
            raw_json = await fetch_url_content(
                args.url,
                as_json=True,
                method=args.method,
                data=data,
                headers=headers,
            )
        extracted = extract_json(raw_json, pattern or "")
        render_json_result(
            url=args.url,
            pattern=pattern,
            data=extracted,
            as_json=args.as_json_output,
            raw=args.raw,
            compact=args.compact,
        )
        return ExitCode.OK

    if args.command == "text":
        headers = parse_headers(args.header)
        data = load_request_data(args.data, args.data_file)
        _validate_body_method(args.method, data)
        with apply_runtime_env_overrides(
            timeout=args.timeout,
            max_size=args.max_size,
            no_verify=args.no_verify,
            no_redirects=args.no_redirects,
        ):
            content = await fetch_url_content(
                args.url,
                as_json=False,
                method=args.method,
                data=data,
                headers=headers,
                output_format=args.output_format,
            )
        render_text_result(
            url=args.url,
            output_format=args.output_format,
            content=content,
            as_json=args.as_json_output,
            compact=args.compact,
        )
        return ExitCode.OK

    if args.command == "batch-json":
        requests = load_batch_json_requests(args.urls, args.input_source, args.pattern)
        headers = parse_headers(args.header)
        data = load_request_data(args.data, args.data_file)
        if headers or data is not None or args.method.upper() != "GET":
            for req in requests:
                req.setdefault("method", args.method)
                if data is not None:
                    req.setdefault("data", data)
                if headers:
                    req["headers"] = _merge_headers(headers, req.get("headers"))
        for req in requests:
            validate_jsonpath(req.get("pattern"))
            _validate_body_method(req.get("method", args.method), req.get("data"))
        with apply_runtime_env_overrides(
            timeout=args.timeout,
            max_size=args.max_size,
            no_verify=args.no_verify,
            no_redirects=args.no_redirects,
            max_batch=args.max_batch,
            max_concurrency=args.max_concurrency,
        ):
            results = await batch_extract_json(requests)
        render_batch_results(
            results=results,
            as_json=args.as_json_output,
            plain=args.plain,
            compact=args.compact,
            no_color=args.no_color,
        )
        return ExitCode.OK if all(r.get("success") for r in results) else ExitCode.RUNTIME

    if args.command == "batch-text":
        raw_items = load_batch_text_requests(args.urls, args.input_source)
        headers = parse_headers(args.header)
        data = load_request_data(args.data, args.data_file)
        items: list[str | dict] = []
        if headers or data is not None or args.method.upper() != "GET":
            for item in raw_items:
                req = {"url": item} if isinstance(item, str) else dict(item)
                req.setdefault("method", args.method)
                if data is not None:
                    req.setdefault("data", data)
                if headers:
                    req["headers"] = _merge_headers(headers, req.get("headers"))
                items.append(req)
        else:
            items = raw_items
        for item in items:
            if isinstance(item, dict):
                _validate_body_method(item.get("method", args.method), item.get("data"))
            else:
                _validate_body_method(args.method, data)
        with apply_runtime_env_overrides(
            timeout=args.timeout,
            max_size=args.max_size,
            no_verify=args.no_verify,
            no_redirects=args.no_redirects,
            max_batch=args.max_batch,
            max_concurrency=args.max_concurrency,
        ):
            results = await batch_fetch_urls(items, as_json=False, output_format=args.output_format)
        render_batch_results(
            results=results,
            as_json=args.as_json_output,
            plain=args.plain,
            compact=args.compact,
            no_color=args.no_color,
        )
        return ExitCode.OK if all(r.get("success") for r in results) else ExitCode.RUNTIME

    raise CliError(f"Unknown command: {args.command}", code=ExitCode.USAGE, error_type="usage_error")


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Execute the CLI and return a typed exit code without calling sys.exit."""
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv:
        parser.print_help(sys.stderr)
        return int(ExitCode.USAGE)

    try:
        args = parser.parse_args(raw_argv)
    except CliError as exc:
        render_error(exc, as_json="--json" in raw_argv, no_color=False)
        return int(exc.code)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else int(ExitCode.USAGE)
        return code

    if args.command == "serve":
        from ..server import run as run_mcp_server

        run_mcp_server()
        return int(ExitCode.OK)

    as_json = bool(getattr(args, "as_json_output", False))
    no_color = bool(getattr(args, "no_color", False))
    try:
        return int(asyncio.run(_run_command(args)))
    except KeyboardInterrupt:
        render_error(
            CliError("Interrupted by user.", code=ExitCode.RUNTIME, error_type="interrupted"),
            as_json=as_json,
            no_color=no_color,
        )
        return 130
    except Exception as exc:
        cli_err = classify_exception(exc)
        render_error(cli_err, as_json=as_json, no_color=no_color)
        return int(cli_err.code)


def main(argv: Sequence[str] | None = None) -> None:
    """Console script entrypoint registered in pyproject.toml."""
    raise SystemExit(run_cli(argv))
