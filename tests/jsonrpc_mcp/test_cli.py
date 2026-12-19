"""Unit tests for the fetch-jsonpath CLI."""

from __future__ import annotations

import io
import json
from unittest.mock import AsyncMock, patch

import httpx

from jsonrpc_mcp.cli.app import run_cli
from jsonrpc_mcp.cli.errors import ExitCode
from jsonrpc_mcp.cli.io import parse_headers


def _mock_client_factory(transport: httpx.MockTransport):
    real_async_client = httpx.AsyncClient

    def factory(**kwargs):
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    return factory


def test_cli_no_args_prints_help_and_exits_usage(capsys):
    code = run_cli([])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert "usage: fetch-jsonpath" in captured.err
    assert "Exit codes:" in captured.err
    assert captured.out == ""


def test_cli_version(capsys):
    code = run_cli(["--version"])
    captured = capsys.readouterr()
    assert code == ExitCode.OK
    assert captured.out.startswith("fetch-jsonpath ")


def test_cli_json_human_and_machine_modes(capsys):
    payload = {"items": [{"name": "alpha"}, {"name": "beta"}]}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        # Machine --json envelope
        code = run_cli(["json", "https://api.example.com/items", "$.items[*].name", "--json"])
        captured = capsys.readouterr()
        assert code == ExitCode.OK
        assert captured.err == ""
        parsed = json.loads(captured.out)
        assert parsed == {
            "ok": True,
            "url": "https://api.example.com/items",
            "pattern": "$.items[*].name",
            "count": 2,
            "data": ["alpha", "beta"],
        }

        # --raw for direct jq piping
        code = run_cli(["json", "https://api.example.com/items", "$.items[*].name", "--raw", "--compact"])
        captured = capsys.readouterr()
        assert code == ExitCode.OK
        assert captured.out.strip() == '["alpha","beta"]'

        # Human default without pattern unwraps root document
        code = run_cli(["json", "https://api.example.com/items"])
        captured = capsys.readouterr()
        assert code == ExitCode.OK
        assert json.loads(captured.out) == payload


def test_cli_json_post_with_headers_and_data(capsys):
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["header"] = request.headers.get("X-Custom")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"created": True})

    transport = httpx.MockTransport(handler)
    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli([
            "json",
            "https://api.example.com/create",
            "-X",
            "POST",
            "-H",
            "X-Custom: ok",
            "-d",
            '{"name": "demo"}',
            "--json",
        ])
        captured = capsys.readouterr()

    assert code == ExitCode.OK
    assert seen == {"method": "POST", "header": "ok", "body": {"name": "demo"}}
    assert json.loads(captured.out)["data"] == [{"created": True}]


def test_cli_text_markdown_and_json_mode(capsys):
    html = "<html><body><h1>Hello</h1><p>World</p></body></html>"
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=html))

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli(["text", "https://example.com", "--format", "clean_text"])
        captured = capsys.readouterr()
        assert code == ExitCode.OK
        assert "Hello" in captured.out
        assert "World" in captured.out

        code = run_cli(["text", "https://example.com", "--format", "raw_html", "--json"])
        captured = capsys.readouterr()
        assert code == ExitCode.OK
        envelope = json.loads(captured.out)
        assert envelope["ok"] is True
        assert envelope["format"] == "raw_html"
        assert envelope["content"] == html


def test_cli_batch_json_from_stdin_and_partial_failure(capsys, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ok":
            return httpx.Response(200, json={"v": 42})
        return httpx.Response(500, text="server error")

    transport = httpx.MockTransport(handler)
    stdin_payload = json.dumps([
        {"url": "https://api.example.com/ok", "pattern": "$.v"},
        {"url": "https://api.example.com/fail", "pattern": "$.v"},
    ])
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_payload))

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli(["batch-json", "-i", "-", "--json"])
        captured = capsys.readouterr()

    assert code == ExitCode.RUNTIME
    assert captured.err == ""
    data = json.loads(captured.out)
    assert data["ok"] is False
    assert data["total"] == 2
    assert data["succeeded"] == 1
    assert data["failed"] == 1
    assert data["results"][0]["content"] == [42]
    assert data["results"][1]["success"] is False


def test_cli_batch_text_plain_output(capsys):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=f"body:{req.url.path}"))

    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli([
            "batch-text",
            "https://example.com/a",
            "https://example.com/b",
            "--format",
            "raw_html",
            "--plain",
        ])
        captured = capsys.readouterr()

    assert code == ExitCode.OK
    lines = captured.out.strip().splitlines()
    assert lines == [
        "OK\thttps://example.com/a\tbody:/a",
        "OK\thttps://example.com/b\tbody:/b",
    ]


def test_cli_ssrf_block_returns_usage_exit_code_and_json_error(capsys):
    code = run_cli(["json", "http://127.0.0.1:8080/secret", "--json"])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert captured.out == ""
    err_payload = json.loads(captured.err)
    assert err_payload["ok"] is False
    assert err_payload["error"]["type"] == "validation_error"
    assert err_payload["error"]["code"] == int(ExitCode.USAGE)


def test_cli_http_error_returns_network_exit_code(capsys):
    transport = httpx.MockTransport(lambda req: httpx.Response(404, text="not found"))
    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli(["json", "https://api.example.com/missing", "--no-color"])
        captured = capsys.readouterr()

    assert code == ExitCode.NETWORK
    assert captured.out == ""
    assert "error[http_status_error]: HTTP 404" in captured.err


def test_cli_oversized_batch_returns_usage_exit_code(capsys):
    code = run_cli([
        "batch-text",
        "https://a.example",
        "https://b.example",
        "--max-batch",
        "1",
        "--json",
    ])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert captured.out == ""
    err_payload = json.loads(captured.err)
    assert err_payload["ok"] is False
    assert err_payload["error"]["type"] == "validation_error"
    assert "hint" in err_payload["error"]


def test_cli_sanitizes_ansi_escapes_on_tty_only():
    from jsonrpc_mcp.cli.output import render_text_result

    class FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty_out = FakeTTY()
    render_text_result(
        url="https://example.com",
        output_format="raw_html",
        content="ok \x1b[31mspoofed\x1b[0m \x1b]0;title\x07text",
        as_json=False,
        compact=False,
        stdout=tty_out,
    )
    assert "\x1b" not in tty_out.getvalue()
    assert "ok spoofed text" in tty_out.getvalue()

    pipe_out = io.StringIO()
    render_text_result(
        url="https://example.com",
        output_format="raw_html",
        content="raw \x1b[31mkept\x1b[0m",
        as_json=False,
        compact=False,
        stdout=pipe_out,
    )
    assert "\x1b[31m" in pipe_out.getvalue()

    cr_out = FakeTTY()
    render_text_result(
        url="https://example.com",
        output_format="text",
        content="line1\r\nreal\rFAKE\x9b31m",
        as_json=False,
        compact=False,
        stdout=cr_out,
    )
    assert cr_out.getvalue() == "line1\nrealFAKE31m\n"


def test_cli_argument_errors_honor_json_mode(capsys):
    code = run_cli(["json", "--json"])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["ok"] is False
    assert error["error"]["type"] == "usage_error"

    code = run_cli(["json"])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert captured.out == ""


def test_cli_invalid_jsonpath_does_not_fetch(capsys):
    with patch("jsonrpc_mcp.cli.app.fetch_url_content", new_callable=AsyncMock) as fetch:
        code = run_cli(["json", "https://example.com", "$[", "-X", "POST"])
        captured = capsys.readouterr()

    assert code == ExitCode.USAGE
    assert captured.out == ""
    assert fetch.await_count == 0


def test_cli_batch_invalid_jsonpath_does_not_fetch(capsys, monkeypatch):
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps([{"url": "https://example.com", "pattern": "$["}])),
    )
    with patch("jsonrpc_mcp.cli.app.batch_extract_json", new_callable=AsyncMock) as extract:
        code = run_cli(["batch-json", "-i", "-"])
        captured = capsys.readouterr()

    assert code == ExitCode.USAGE
    assert captured.out == ""
    assert extract.await_count == 0


def test_cli_rejects_body_for_delete_without_fetch(capsys):
    with patch("jsonrpc_mcp.cli.app.fetch_url_content", new_callable=AsyncMock) as fetch:
        code = run_cli(["json", "https://example.com", "-X", "DELETE", "-d", "{}"])
        captured = capsys.readouterr()

    assert code == ExitCode.USAGE
    assert captured.out == ""
    assert fetch.await_count == 0


def test_cli_accept_header_replaces_default_and_duplicate(capsys):
    seen_accept: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_accept.extend(request.headers.get_list("accept"))
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli([
            "json",
            "https://api.example.com/items",
            "-H",
            "accept: text/plain",
            "--json",
        ])
        captured = capsys.readouterr()

    assert code == ExitCode.OK
    assert captured.err == ""
    assert seen_accept == ["text/plain"]
    assert parse_headers(["Accept: first", "accept: second"]) == {"accept": "second"}


def test_cli_batch_request_headers_override_cli_headers_case_insensitively(
    capsys, monkeypatch
):
    seen_accept: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_accept.extend(request.headers.get_list("accept"))
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps([{
            "url": "https://api.example.com/items",
            "headers": {"accept": "application/json"},
        }])),
    )
    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli([
            "batch-json",
            "-i",
            "-",
            "-H",
            "Accept: text/plain",
            "--json",
        ])
        captured = capsys.readouterr()

    assert code == ExitCode.OK
    assert captured.err == ""
    assert seen_accept == ["application/json"]


def test_cli_rejects_out_of_range_numeric_flags(capsys):
    with (
        patch("jsonrpc_mcp.cli.app.fetch_url_content", new_callable=AsyncMock) as fetch,
        patch("jsonrpc_mcp.cli.app.batch_extract_json", new_callable=AsyncMock) as batch,
    ):
        for argv in [
            ["json", "https://example.com", "--timeout", "0", "--json"],
            ["json", "https://example.com", "--timeout", "-1", "--json"],
            ["json", "https://example.com", "--timeout", "301", "--json"],
            ["json", "https://example.com", "--max-size", "0", "--json"],
            ["json", "https://example.com", "--max-size", "999999999", "--json"],
            ["batch-json", "https://example.com", "--max-batch", "0", "--json"],
            ["batch-json", "https://example.com", "--max-batch", "501", "--json"],
            ["batch-json", "https://example.com", "--max-concurrency", "0", "--json"],
            ["batch-json", "https://example.com", "--max-concurrency", "101", "--json"],
        ]:
            code = run_cli(argv)
            captured = capsys.readouterr()
            assert code == ExitCode.USAGE, f"Expected USAGE for {argv}"
            assert captured.out == ""
            assert json.loads(captured.err)["error"]["type"] == "usage_error"

    assert fetch.await_count == 0
    assert batch.await_count == 0


def test_cli_batch_rejects_json_object_and_invalid_item_fields(capsys, monkeypatch):
    bad_inputs = [
        '{"url": "https://example.com"}',
        '[{"url": "https://example.com", "method": null}]',
        '[{"url": "https://example.com", "pattern": 123}]',
        '[{"url": "https://example.com", "headers": "not-a-dict"}]',
        '[{"url": "https://example.com", "headers": {"X-Num": 1}}]',
    ]
    for payload in bad_inputs:
        monkeypatch.setattr("sys.stdin", io.StringIO(payload))
        code = run_cli(["batch-json", "-i", "-", "--json"])
        captured = capsys.readouterr()
        assert code == ExitCode.USAGE, f"Expected USAGE for {payload}"
        assert captured.out == ""
        assert json.loads(captured.err)["error"]["type"] == "usage_error"

    monkeypatch.setattr("sys.stdin", io.StringIO('[{"url": "https://example.com", "output_format": "bogus"}]'))
    code = run_cli(["batch-text", "-i", "-", "--json"])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert json.loads(captured.err)["error"]["type"] == "usage_error"


def test_cli_batch_post_data_not_injected_into_explicit_get_item(capsys, monkeypatch):
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.method, request.content))
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps([
            {"url": "https://api.example.com/get-item", "method": "GET"},
            {"url": "https://api.example.com/post-item"},
        ])),
    )
    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli(["batch-json", "-i", "-", "-X", "POST", "-d", '{"k": 1}', "--json"])
        captured = capsys.readouterr()

    assert code == ExitCode.OK
    assert captured.err == ""
    seen_by_path = {path: (method, body) for path, method, body in seen}
    assert seen_by_path["/get-item"] == ("GET", b"")
    assert seen_by_path["/post-item"] == ("POST", b'{"k":1}')


def test_cli_json_post_array_data_sets_json_content_type(capsys):
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["content_type"] = request.headers.get("content-type")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"count": len(seen["body"])})

    transport = httpx.MockTransport(handler)
    with (
        patch("jsonrpc_mcp.utils._async_resolve_and_validate_host", return_value=["93.184.216.34"]),
        patch("httpx.AsyncClient", side_effect=_mock_client_factory(transport)),
    ):
        code = run_cli(["json", "https://api.example.com/bulk", "-X", "POST", "-d", "[1, 2, 3]", "--json"])
        captured = capsys.readouterr()

    assert code == ExitCode.OK
    assert seen == {"content_type": "application/json", "body": [1, 2, 3]}
    assert json.loads(captured.out)["data"] == [{"count": 3}]


def test_cli_rejects_conflicting_pattern_and_double_stdin_and_honors_no_color(capsys, monkeypatch):
    code = run_cli(["json", "https://example.com", "$.a", "-p", "$.b", "--json"])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert "not both" in json.loads(captured.err)["error"]["message"]

    monkeypatch.setattr("sys.stdin", io.StringIO('[{"url": "https://example.com"}]'))
    code = run_cli(["batch-json", "-i", "-", "--data-file", "-", "-X", "POST", "--json"])
    captured = capsys.readouterr()
    assert code == ExitCode.USAGE
    assert "stdin" in json.loads(captured.err)["error"]["message"]

    class FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    fake_err = FakeTTY()
    monkeypatch.setattr("sys.stderr", fake_err)
    code = run_cli(["json", "--no-color"])
    assert code == ExitCode.USAGE
    assert "\x1b[" not in fake_err.getvalue()
