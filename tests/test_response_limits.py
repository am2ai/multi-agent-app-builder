"""Exercise response limits through the SDK without network or artifact writes."""

import json
import os
from unittest.mock import Mock

import httpx
import pytest

from capstone import cli
from capstone.providers import create_provider
from capstone.web_work import WebWork
from capstone.workflow import READY, revise_workflow, run_workflow
from test_providers import chat_response, mock_http
from test_workflow import CODE, SOURCE_CODE


@pytest.fixture
def requests(monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    calls = []

    def respond(transport, request):
        assert str(request.url) == "http://127.0.0.1:1234/v1/chat/completions"
        body = json.loads(request.content)
        calls.append(body)
        instructions = body["messages"][0]["content"]
        if instructions.startswith("You are BusinessAnalyst."):
            content = "Plan"
        elif instructions.startswith("You are SoftwareEngineer."):
            content = SOURCE_CODE if "source project" in instructions else CODE
        else:
            assert instructions.startswith("You are ProductOwner.")
            content = READY
        return httpx.Response(200, json=chat_response(content))

    mock_http(monkeypatch, respond)
    return calls


@pytest.mark.parametrize("kind", ["html", "source"])
@pytest.mark.parametrize("tokens", [3000, 6000])
def test_worker_sends_limit_for_all_roles_and_can_change_it_for_revision(requests, kind, tokens):
    initial = WebWork()
    initial.start(create_provider, "local", "fixture", "Small app", output_kind=kind,
                  local_response_tokens=tokens)
    initial._thread.join(10)
    assert initial.finished and not initial.error
    assert initial.result.status == "awaiting_approval"
    assert initial.calls == 3 and [call["max_tokens"] for call in requests] == [tokens] * 3
    previous = initial.result
    original_messages = previous.messages.copy()
    revised_tokens = 6000 if tokens == 3000 else 3000
    revision = WebWork()
    revision.start(create_provider, "local", "fixture", "Improve it", previous,
                   local_response_tokens=revised_tokens)
    revision._thread.join(10)
    assert revision.finished and not revision.error
    assert revision.result.status == "awaiting_approval" and revision.calls == 2
    assert [call["max_tokens"] for call in requests[3:]] == [revised_tokens] * 2
    assert previous.messages == original_messages
    assert all("max_completion_tokens" not in call for call in requests)


@pytest.mark.parametrize(("provider", "tokens"), [("local", 3000.0), ("local", 6001), ("openai", 6000), ("azure", 6000)])
def test_worker_rejects_invalid_or_nonlocal_override_before_start(provider, tokens):
    factory = Mock()
    work = WebWork()
    with pytest.raises(ValueError):
        work.start(factory, provider, "fixture", "Small app", local_response_tokens=tokens)
    assert not work.started and work.calls == 0
    factory.assert_not_called()


@pytest.mark.parametrize("tokens", [None, 3000, 6000])
def test_cli_uses_the_limit_without_saving(requests, monkeypatch, capsys, tokens):
    save = Mock(side_effect=AssertionError("The test must not save a project"))
    monkeypatch.setattr(cli, "approve", save)
    monkeypatch.setattr("builtins.input", lambda *_: "")
    args = ["--provider", "local", "--model", "fixture", "Small app"]
    if tokens is not None:
        args += ["--local-response-tokens", str(tokens)]
    assert cli.main(args) == 0
    expected = tokens or 3000
    assert [call["max_tokens"] for call in requests] == [expected] * 3
    assert f"Response limit: {expected:,} tokens per agent call." in capsys.readouterr().out
    save.assert_not_called()


def test_cli_rejects_larger_limit_for_cloud_before_any_request(requests, capsys):
    assert cli.main(["--provider", "openai", "--model", "fixture", "--local-response-tokens", "6000", "App"]) == 1
    assert "only available for local" in capsys.readouterr().err
    assert not requests


def test_cli_accepts_only_the_two_documented_choices(requests):
    with pytest.raises(SystemExit) as error:
        cli.main(["--provider", "local", "--model", "fixture", "--local-response-tokens", "12000", "App"])
    assert error.value.code == 2 and not requests


def test_truncated_larger_local_revision_preserves_the_previous_draft(monkeypatch):
    previous = run_workflow("App", Mock(side_effect=["Plan", CODE, READY]))
    snapshot = (previous.html, previous.messages.copy())
    monkeypatch.setattr(os, "environ", {})
    mock_http(monkeypatch,
              lambda *args: httpx.Response(200, json=chat_response(finish="length")))
    with create_provider("local", "fixture", local_response_tokens=6000) as complete:
        with pytest.raises(ValueError, match="6,000-token response limit"):
            revise_workflow(previous, "Improve it", complete)
    assert previous.status == "awaiting_approval"
    assert (previous.html, previous.messages) == snapshot
