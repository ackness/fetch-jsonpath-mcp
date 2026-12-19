"""Typed CLI exit codes and exception classification."""

from __future__ import annotations

import json
from enum import IntEnum

import httpx


class ExitCode(IntEnum):
    """Documented CLI exit codes for humans, scripts, and AI agents."""

    OK = 0
    RUNTIME = 1
    USAGE = 2
    NETWORK = 3


class CliError(Exception):
    """Structured CLI error carrying exit code, category, and optional hint."""

    def __init__(
        self,
        message: str,
        *,
        code: ExitCode = ExitCode.RUNTIME,
        error_type: str = "runtime_error",
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.error_type = error_type
        self.hint = hint

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "type": self.error_type,
            "code": int(self.code),
            "message": self.message,
        }
        if self.hint:
            payload["hint"] = self.hint
        return payload


def classify_exception(exc: Exception) -> CliError:
    """Map library and runtime exceptions to structured CliError instances."""
    if isinstance(exc, CliError):
        return exc

    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        url = str(exc.request.url)
        return CliError(
            f"HTTP {status} for {url}",
            code=ExitCode.NETWORK,
            error_type="http_status_error",
            hint="Verify the URL, HTTP method, and required request headers.",
        )

    if isinstance(exc, httpx.TimeoutException):
        return CliError(
            f"Request timed out: {exc}",
            code=ExitCode.NETWORK,
            error_type="timeout_error",
            hint="Retry or increase the limit with --timeout.",
        )

    if isinstance(exc, httpx.RequestError):
        return CliError(
            f"Network request failed: {exc}",
            code=ExitCode.NETWORK,
            error_type="network_error",
        )

    if isinstance(exc, json.JSONDecodeError):
        return CliError(
            f"Invalid JSON content: {exc.msg} (line {exc.lineno}, column {exc.colno})",
            code=ExitCode.RUNTIME,
            error_type="json_decode_error",
            hint="Use the 'text' subcommand if the endpoint returns HTML or plain text.",
        )

    if isinstance(exc, ValueError):
        msg = str(exc)
        hint = None
        if "exceeds maximum allowed" in msg and "bytes" in msg:
            hint = "Increase the cap with --max-size or JSONRPC_MCP_MAX_SIZE."
        elif "exceeds maximum allowed" in msg and "Batch size" in msg:
            hint = "Split the batch or raise --max-batch / JSONRPC_MCP_MAX_BATCH_SIZE."
        return CliError(
            msg,
            code=ExitCode.USAGE,
            error_type="validation_error",
            hint=hint,
        )

    return CliError(str(exc), code=ExitCode.RUNTIME, error_type="runtime_error")
