"""Human- and agent-friendly output renderers for stdout and stderr."""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, TextIO

from .errors import CliError

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _sanitize_for_tty(text: str, stream: TextIO) -> str:
    """Strip ANSI escape sequences and control characters when writing to an interactive TTY."""
    if not bool(getattr(stream, "isatty", lambda: False)()):
        return text
    cleaned = _ANSI_ESCAPE_RE.sub("", text.replace("\r\n", "\n"))
    return _CONTROL_CHARS_RE.sub("", cleaned)


def _supports_color(stream: TextIO, no_color: bool) -> bool:
    if no_color or os.getenv("NO_COLOR") is not None:
        return False
    if os.getenv("TERM", "").lower() == "dumb":
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def _style(text: str, code: str, enabled: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if enabled else text


def _dump_json(payload: Any, *, compact: bool) -> str:
    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def render_json_result(
    *,
    url: str,
    pattern: str | None,
    data: list[Any],
    as_json: bool,
    raw: bool,
    compact: bool,
    stdout: TextIO | None = None,
) -> None:
    """Render single-URL JSON extraction result to stdout."""
    out = stdout or sys.stdout
    if as_json:
        envelope = {
            "ok": True,
            "url": url,
            "pattern": pattern or "$",
            "count": len(data),
            "data": data,
        }
        out.write(_dump_json(envelope, compact=compact) + "\n")
        return

    if raw:
        out.write(_dump_json(data, compact=compact) + "\n")
        return

    # Human default: unwrap single-item root match for readability; keep list for multi-match.
    value = data[0] if len(data) == 1 and not pattern else data
    use_compact = compact or not bool(getattr(out, "isatty", lambda: False)())
    out.write(_dump_json(value, compact=use_compact) + "\n")


def render_text_result(
    *,
    url: str,
    output_format: str,
    content: str,
    as_json: bool,
    compact: bool,
    stdout: TextIO | None = None,
) -> None:
    """Render single-URL text/HTML extraction result to stdout."""
    out = stdout or sys.stdout
    if as_json:
        envelope = {
            "ok": True,
            "url": url,
            "format": output_format,
            "content": content,
        }
        out.write(_dump_json(envelope, compact=compact) + "\n")
        return

    rendered = _sanitize_for_tty(content, out)
    out.write(rendered)
    if rendered and not rendered.endswith("\n"):
        out.write("\n")


def render_batch_results(
    *,
    results: list[dict[str, Any]],
    as_json: bool,
    plain: bool,
    compact: bool,
    no_color: bool,
    stdout: TextIO | None = None,
) -> None:
    """Render batch JSON or text results to stdout."""
    out = stdout or sys.stdout
    succeeded = sum(1 for item in results if item.get("success"))
    failed = len(results) - succeeded

    if as_json:
        envelope = {
            "ok": failed == 0,
            "total": len(results),
            "succeeded": succeeded,
            "failed": failed,
            "results": results,
        }
        out.write(_dump_json(envelope, compact=compact) + "\n")
        return

    if plain:
        for item in results:
            status = "OK" if item.get("success") else "ERR"
            url = item.get("url", "")
            if item.get("success"):
                content = item.get("content")
                serialized = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                serialized = serialized.replace("\n", "\\n")
                out.write(f"{status}\t{url}\t{serialized}\n")
            else:
                error = str(item.get("error", "")).replace("\n", " ")
                out.write(f"{status}\t{url}\t{error}\n")
        return

    color = _supports_color(out, no_color)
    for idx, item in enumerate(results):
        if idx > 0:
            out.write("\n")
        url = item.get("url", "")
        if item.get("success"):
            badge = _style("[OK]", "32", color)
            out.write(f"{badge} {url}\n")
            content = item.get("content")
            if isinstance(content, str):
                rendered = _sanitize_for_tty(content, out)
                out.write(rendered)
                if rendered and not rendered.endswith("\n"):
                    out.write("\n")
            else:
                out.write(_sanitize_for_tty(_dump_json(content, compact=compact), out) + "\n")
        else:
            badge = _style("[ERR]", "31", color)
            err_msg = _sanitize_for_tty(str(item.get("error", "unknown error")), out)
            out.write(f"{badge} {url}: {err_msg}\n")


def render_error(
    error: CliError,
    *,
    as_json: bool,
    no_color: bool,
    stderr: TextIO | None = None,
) -> None:
    """Write structured or human-readable errors strictly to stderr."""
    err = stderr or sys.stderr
    if as_json:
        payload = {"ok": False, "error": error.to_dict()}
        err.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return

    color = _supports_color(err, no_color)
    prefix = _style(f"error[{error.error_type}]", "31", color)
    err.write(f"{prefix}: {error.message}\n")
    if error.hint:
        err.write(f"hint: {error.hint}\n")
