"""Offline smoke-script checks: no servers, generated files or source execution."""

from contextlib import nullcontext
import io
import json
import subprocess
from unittest.mock import Mock

import httpx
import pytest

from capstone import local_smoke as smoke, workflow
from capstone.workflow import CHANGES_REQUESTED, READY
from test_providers import mock_http
from test_workflow import CODE, SOURCE_CODE, SOURCE_FILES


@pytest.fixture(autouse=True)
def no_saves(monkeypatch):
    monkeypatch.setattr(smoke.os, "environ", {})
    mock_http(monkeypatch,
              Mock(side_effect=AssertionError("Unexpected network request")))
    save = Mock(side_effect=AssertionError("Smoke checks must never approve/save"))
    monkeypatch.setattr(workflow, "approve", save)
    monkeypatch.setattr(workflow, "NamedTemporaryFile", save)
    yield
    save.assert_not_called()


def test_success_uses_real_workflows_without_saving_or_printing_source(monkeypatch, capsys):
    complete = Mock(side_effect=["Plan", CODE, READY, CODE, READY, "Plan", SOURCE_CODE, READY])
    preview = Mock(return_value="")
    monkeypatch.setattr(smoke, "check_preview", preview)
    assert smoke.run_checks(complete, "msedge") == 0
    assert complete.call_count == 8
    assert [call.kwargs["clear"] for call in preview.call_args_list] == [False, True]
    output = capsys.readouterr().out
    assert "structure and static layout only" in output and "behavior are untested" in output
    assert "PASS: 8/12" in output and "Source bundle (structure/syntax only): PASS" in output
    assert "<html>" not in output and "raise RuntimeError" not in output


def test_failed_initial_build_skips_revision_but_checks_source(monkeypatch, capsys):
    complete = Mock(side_effect=["Plan", "invalid", READY, "invalid", READY, "Plan", SOURCE_CODE, READY])
    preview = Mock()
    monkeypatch.setattr(smoke, "check_preview", preview)
    assert smoke.run_checks(complete, "msedge") == 1
    assert complete.call_count == 8
    preview.assert_not_called()
    output = capsys.readouterr().out
    assert "Clear revision: SKIP" in output and "Source bundle (structure/syntax only): PASS" in output


def test_maximum_budget_and_failed_revision_do_not_stop_source(monkeypatch, capsys):
    complete = Mock(side_effect=[
        "Plan", CODE, CHANGES_REQUESTED, CODE, READY,
        CODE, CHANGES_REQUESTED,
        "Plan", SOURCE_CODE, CHANGES_REQUESTED, SOURCE_CODE, READY,
    ])
    monkeypatch.setattr(smoke, "check_preview", Mock(return_value=""))
    assert smoke.run_checks(complete, "msedge") == 1
    assert complete.call_count == 12
    output = capsys.readouterr().out
    assert "Clear revision: FAIL" in output and "FAIL: 12/12" in output
    assert "Source bundle (structure/syntax only): PASS" in output


@pytest.mark.parametrize("errors", [("Missing controls.", ""), ("", "Static layout failed.")])
def test_browser_failure_is_not_hidden_by_other_successes(monkeypatch, errors):
    complete = Mock(side_effect=["Plan", CODE, READY, CODE, READY, "Plan", SOURCE_CODE, READY])
    monkeypatch.setattr(smoke, "check_preview", Mock(side_effect=errors))
    assert smoke.run_checks(complete, "chromium") == 1
    assert complete.call_count == 8


def test_source_failure_is_reported_after_passing_html(monkeypatch, capsys):
    complete = Mock(side_effect=["Plan", CODE, READY, CODE, READY, "Plan", "invalid", READY, "invalid", READY])
    monkeypatch.setattr(smoke, "check_preview", Mock(return_value=""))
    assert smoke.run_checks(complete, "msedge") == 1
    assert complete.call_count == 10
    assert "Source bundle (structure/syntax only): FAIL" in capsys.readouterr().out


def test_provider_errors_consume_calls_and_remain_failures(monkeypatch, capsys):
    complete = Mock(side_effect=ValueError("The local model timed out."))
    monkeypatch.setattr(smoke, "check_preview", Mock())
    assert smoke.run_checks(complete, "msedge") == 1
    assert complete.call_count == 2
    assert "FAIL: 2/12" in capsys.readouterr().out


CONTROLS = """
<input id="first" type="number" step="any"><input step=ANY type=NUMBER id=second>
<button id="add">Add</button><output id="result"></output>
"""
CLEAR = '<button id="clear">Clear</button>'


@pytest.mark.parametrize(("source", "clear", "valid"), [
    (CONTROLS, False, True),
    (CONTROLS + CLEAR, True, True),
    (CONTROLS + CLEAR, False, False),
    (CONTROLS, True, False),
    (CONTROLS.replace("type=NUMBER", "type=text"), False, False),
    (CONTROLS.replace("step=ANY", "step=1"), False, False),
    (CONTROLS.replace("id=second", "id=other"), False, False),
    (CONTROLS.replace("output", "div"), False, False),
    (CONTROLS.replace("button", "span"), False, False),
    (CONTROLS + '<div id="first"></div>', False, False),
    (CONTROLS + '<input id="clear">', True, False),
    (CONTROLS + f"<script>{CLEAR}</script><!--{CLEAR}-->", True, False),
    (CONTROLS + f"<template>{CLEAR}</template>", True, False),
    (CONTROLS + f"<textarea>{CLEAR}</textarea>", True, False),
])
def test_calculator_structure_uses_markup_without_running_generated_code(source, clear, valid):
    assert smoke._calculator_structure(source, clear) is valid


@pytest.mark.parametrize(("source", "valid"), [
    ("raise RuntimeError('must never run')", True),
    ("return 1", False),
    ("def broken(:", False),
    ("if 1 is 1: pass", True),  # Compiler warnings must not quote the source.
])
def test_zip_and_compilation_do_not_execute_or_print_source(source, valid, capsys):
    assert smoke.check_bundle({**SOURCE_FILES, "main.py": source}) is valid
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("files", [{}, {"README.md": "Read me", "../main.py": "pass"},
                                   {**SOURCE_FILES, "extra.txt": "Unexpected"}])
def test_bundle_requires_the_requested_safe_file_set(files):
    assert not smoke.check_bundle(files)


LM_MODEL = {"key": "fixture", "type": "llm", "format": "gguf", "size_bytes": 100,
            "loaded_instances": [{"id": "loaded-alias"}]}
OLLAMA_MODEL = {"details": {"format": "gguf"}, "capabilities": ["completion"]}


@pytest.mark.parametrize(("server", "model", "data", "valid"), [
    ("lmstudio", "fixture", {"models": [LM_MODEL]}, True),
    ("lmstudio", "loaded-alias", {"models": [LM_MODEL]}, True),
    ("lmstudio", "missing", {"models": [LM_MODEL]}, False),
    ("lmstudio", "fixture", {"models": [{**LM_MODEL, "loaded_instances": []}]}, False),
    ("lmstudio", "fixture", {"models": [{**LM_MODEL, "type": "embedding"}]}, False),
    ("lmstudio", "fixture", {"models": [{**LM_MODEL, "size_bytes": 0}]}, False),
    ("lmstudio", "fixture", {"models": [{**LM_MODEL, "remote_host": "https://remote.invalid"}]}, False),
    ("ollama", "fixture", OLLAMA_MODEL, True),
    ("ollama", "fixture", {**OLLAMA_MODEL, "remote_host": "https://remote.invalid"}, False),
    ("ollama", "fixture", {**OLLAMA_MODEL, "remote_model": "remote"}, False),
    ("ollama", "fixture", {**OLLAMA_MODEL, "capabilities": ["embedding"]}, False),
    ("ollama", "fixture", {"details": {"format": "unknown"}, "capabilities": ["completion"]}, False),
    ("ollama", "fixture", [], False),
])
def test_native_preflight_accepts_only_reported_local_chat_models(monkeypatch, server, model, data, valid):
    monkeypatch.setattr(smoke.os, "environ", {"OPENAI_API_KEY": "cloud-fixture"})
    requests = []

    def respond(_transport, request):
        requests.append(request)
        return httpx.Response(200, json=data)

    mock_http(monkeypatch, respond)
    if valid:
        smoke.verify_local_model(server, model, "http://localhost:1234/v1")
    else:
        with pytest.raises(ValueError, match="Cannot confirm a local chat model"):
            smoke.verify_local_model(server, model, "http://localhost:1234/v1")
    assert len(requests) == 1
    request = requests[0]
    assert request.url.host == "127.0.0.1"
    assert "authorization" not in request.headers
    assert request.url.path == ("/api/v1/models" if server == "lmstudio" else "/api/show")
    if server == "ollama":
        assert json.loads(request.content) == {"model": model}


@pytest.mark.parametrize("status", [302, 401, 404, 500])
def test_native_failures_do_not_redirect_retry_or_echo_server_content(monkeypatch, status):
    calls = []
    monkeypatch.setattr(smoke.os, "environ", {})

    def respond(_transport, request):
        calls.append(request)
        return httpx.Response(status, headers={"location": "https://remote.invalid"}, text="private-server-detail")

    mock_http(monkeypatch, respond)
    with pytest.raises(ValueError) as error:
        smoke.verify_local_model("ollama", "fixture", "http://127.0.0.1:11434/v1")
    assert "private-server-detail" not in str(error.value)
    assert len(calls) == 1


def test_child_environment_and_preview_subprocess_exclude_credentials(monkeypatch):
    monkeypatch.setattr(smoke.os, "environ", {
        "SYSTEMROOT": "C:/Windows", "PATH": "fixture-path", "TEMP": "fixture-temp",
        "CAPSTONE_LOCAL_API_KEY": "local-fixture", "OPENAI_API_KEY": "cloud-fixture",
        "OPENAI_CUSTOM_HEADERS": "private-header", "HTTP_PROXY": "https://proxy.invalid",
        "PYTHONPATH": "untrusted-path", "DEBUG": "pw:api",
    })
    process = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(smoke.subprocess, "run", process)
    assert smoke.check_preview("private-generated-source", clear=True, browser="msedge") == ""
    options = process.call_args.kwargs
    assert options["env"] == {"SYSTEMROOT": "C:/Windows", "PATH": "fixture-path", "TEMP": "fixture-temp"}
    assert json.loads(options["input"]) == {"source": "private-generated-source", "clear": True}
    assert "private-generated-source" not in str(process.call_args.args)
    assert options["stdout"] == options["stderr"] == subprocess.DEVNULL
    assert options["timeout"] == 60


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired("fixture", 60), OSError("private-detail")])
def test_preview_process_failure_is_sanitized(monkeypatch, failure):
    monkeypatch.setattr(smoke.subprocess, "run", Mock(side_effect=failure))
    result = smoke.check_preview("private-source", clear=False, browser="msedge")
    assert result and "private" not in result


@pytest.mark.parametrize("server", ["lmstudio", "ollama"])
def test_native_metadata_refuses_local_credentials_before_http(monkeypatch, server):
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "unusable-fixture")
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("Unexpected HTTP client"))
    with pytest.raises(ValueError, match="local HTTP") as exc:
        smoke.verify_local_model(server, "fixture", "http://127.0.0.1:1234/v1")
    assert "unusable-fixture" not in str(exc.value)


@pytest.mark.parametrize("mode", [[], ["--_worker"]])
def test_smoke_rejects_local_credentials_before_subprocess_or_http(monkeypatch, capsys, mode):
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "unusable-fixture")
    process = Mock()
    monkeypatch.setattr(smoke.subprocess, "run", process)
    assert smoke.main(["--server", "ollama", "--model", "fixture", *mode]) == 2
    process.assert_not_called()
    output = capsys.readouterr().out
    assert "local HTTP" in output and "unusable-fixture" not in output


def test_cli_parent_isolates_worker_and_preserves_caller_environment(monkeypatch):
    environment = {"OPENAI_API_KEY": "cloud-fixture", "CAPSTONE_LOCAL_API_KEY": "",
                   "CAPSTONE_LOCAL_BASE_URL": "http://127.0.0.1:9999/v1"}
    monkeypatch.setattr(smoke.os, "environ", environment.copy())
    process = Mock(return_value=subprocess.CompletedProcess([], 1))
    monkeypatch.setattr(smoke.subprocess, "run", process)
    assert smoke.main(["--server", "ollama", "--model", "fixture"]) == 1
    assert smoke.os.environ == environment
    child = process.call_args.kwargs["env"]
    assert child == {"CAPSTONE_LOCAL_BASE_URL": "http://127.0.0.1:11434/v1/"}


def test_worker_binds_verified_address_and_response_limit_before_inference(monkeypatch):
    monkeypatch.setattr(smoke.os, "environ", {"CAPSTONE_LOCAL_BASE_URL": "http://127.0.0.1:9999/v1"})
    events = []
    monkeypatch.setattr(smoke, "check_preview", lambda *a, **kw: events.append("browser") or "")
    monkeypatch.setattr(smoke, "verify_local_model", lambda *a: events.append(a))
    complete = Mock()
    factory = Mock(return_value=nullcontext(complete))
    monkeypatch.setattr(smoke, "create_provider", factory)
    monkeypatch.setattr(smoke, "run_checks", lambda *a: events.append("checks") or 0)
    assert smoke.main(["--server", "lmstudio", "--model", "fixture", "--local-response-tokens", "6000", "--_worker"]) == 0
    assert events == ["browser", ("lmstudio", "fixture", "http://127.0.0.1:1234/v1/"), "checks"]
    assert smoke.os.environ["CAPSTONE_LOCAL_BASE_URL"] == "http://127.0.0.1:1234/v1/"
    factory.assert_called_once_with("local", "fixture", local_response_tokens=6000)


@pytest.mark.parametrize("failure_stage", ["browser", "model"])
def test_worker_setup_failure_prevents_generation(monkeypatch, failure_stage):
    monkeypatch.setattr(smoke.os, "environ", {})
    monkeypatch.setattr(smoke, "check_preview", Mock(return_value="Browser unavailable." if failure_stage == "browser" else ""))
    monkeypatch.setattr(smoke, "verify_local_model", Mock(side_effect=ValueError("Cannot confirm local model.")))
    factory = Mock()
    monkeypatch.setattr(smoke, "create_provider", factory)
    assert smoke.main(["--server", "ollama", "--model", "fixture", "--_worker"]) == 2
    factory.assert_not_called()


def test_cli_rejects_remote_address_before_starting_any_process(monkeypatch, capsys):
    process = Mock()
    monkeypatch.setattr(smoke.subprocess, "run", process)
    assert smoke.main(["--server", "ollama", "--model", "fixture", "--base-url", "https://remote.invalid/v1"]) == 2
    process.assert_not_called()
    assert "remote.invalid" not in capsys.readouterr().out


def test_interrupt_has_distinct_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(smoke.subprocess, "run", Mock(side_effect=KeyboardInterrupt))
    assert smoke.main(["--server", "ollama", "--model", "fixture"]) == 130
    assert "in-flight response" in capsys.readouterr().out


@pytest.mark.parametrize(("browser", "channel"), [("msedge", "msedge"), ("chrome", "chrome"), ("chromium", None)])
def test_browser_launch_failure_keeps_sandbox_and_does_not_retry(monkeypatch, capsys, browser, channel):
    from playwright import sync_api

    playwright = Mock()
    playwright.chromium.launch.side_effect = RuntimeError("private-browser-detail")
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: nullcontext(playwright))
    monkeypatch.setattr(smoke.sys, "stdin", io.StringIO(json.dumps({"source": "", "clear": False})))
    assert smoke.main(["--_preview", browser]) == 2
    playwright.chromium.launch.assert_called_once_with(
        channel=channel, headless=True, chromium_sandbox=True, timeout=20000, env={},
    )
    assert capsys.readouterr() == ("", "")
