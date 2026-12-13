"""Local compatibility requests traverse the SDK with no live model or credentials."""

import json
import os

import httpx
import pytest

from capstone.providers import create_provider, default_model, default_provider, discover_models, local_base_url
from capstone.workflow import Message, approve, run_workflow
from test_providers import chat_response, mock_http


@pytest.fixture(autouse=True)
def isolated_local_config(monkeypatch):
    monkeypatch.setattr(os, "environ", {})

    def reject_network(*args):
        pytest.fail("Unexpected network request")

    mock_http(monkeypatch, reject_network)


@pytest.mark.parametrize(("address", "expected"), [
    ("http://localhost:1234/v1", "http://127.0.0.1:1234/v1/"),
    ("HTTP://LOCALHOST:1234/v1/", "http://127.0.0.1:1234/v1/"),
    ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1/"),
    ("http://[::1]:1234/v1/", "http://[::1]:1234/v1/"),
])
def test_canonical_loopback_addresses(address, expected):
    assert local_base_url(address) == expected


@pytest.mark.parametrize("address", [
    "https://127.0.0.1:1234/v1", "http://remote.example:1234/v1", "http://192.168.1.2:1234/v1",
    "http://127.0.0.1.remote.example:1234/v1", "http://localhost.:1234/v1",
    "http://localhoſt:1234/v1", "http://127.1:1234/v1", "http://2130706433:1234/v1",
    "http://[::ffff:127.0.0.1]:1234/v1", "http://[::1%25zone]:1234/v1",
    "http://user:fixture-secret@127.0.0.1:1234/v1", "http://127.0.0.1:1234/v1?token=fixture-secret",
    "http://127.0.0.1:1234/v1#fragment", "http://127.0.0.1:1234/v1/../admin",
    "http://127.0.0.1:1234/%76%31", "http://127.0.0.1:1234/v1\n", "http://127.0.0.1:\t1234/v1",
    "http://127.0.0.1/v1", "http://127.0.0.1:0/v1", "http://127.0.0.1:65536/v1",
])
def test_unsafe_addresses_fail_before_network_without_echo(monkeypatch, address):
    monkeypatch.setenv("CAPSTONE_LOCAL_BASE_URL", address)
    with pytest.raises(ValueError, match="loopback") as error:
        with create_provider("local", "namespace/model:tag"):
            pytest.fail("Invalid address accepted")
    assert "fixture-secret" not in str(error.value)
    assert "remote.example" not in str(error.value)


def test_local_defaults(monkeypatch):
    monkeypatch.setenv("CAPSTONE_PROVIDER", "LOCAL")
    monkeypatch.setenv("OPENAI_MODEL", "unrelated-cloud-model")
    assert default_provider() == "local"
    assert default_model("local") == ""
    assert local_base_url() == "http://127.0.0.1:1234/v1/"
    monkeypatch.setenv("CAPSTONE_LOCAL_MODEL", "namespace/model:tag@q4")
    assert default_model("local") == "namespace/model:tag@q4"


@pytest.mark.parametrize("value", ["unusable-fixture", " "], ids=["set", "whitespace"])
def test_local_credentials_rejected_before_client_creation(monkeypatch, value):
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", value)
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("Unexpected HTTP client"))
    with pytest.raises(ValueError, match="local HTTP") as lookup:
        discover_models("local")
    with pytest.raises(ValueError, match="local HTTP") as chat, create_provider("local", "fixture"):
        pytest.fail("Unexpected local provider")
    assert str(lookup.value) == str(chat.value)
    assert "unusable-fixture" not in str(chat.value)


def test_local_call_rechecks_before_inference(monkeypatch):
    with create_provider("local", "fixture") as complete:
        monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "unusable-fixture")
        with pytest.raises(ValueError, match="local HTTP"):
            complete("QA", "Review", [])


@pytest.mark.parametrize("port", [1234, 11434])
def test_local_catalog_lists_ids_without_generation_or_cloud_credentials(monkeypatch, port):
    monkeypatch.setenv("CAPSTONE_LOCAL_BASE_URL", f"http://localhost:{port}/v1")
    for name in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.setenv(name, "cloud-fixture")
    requests = []
    identifiers = ["namespace/model:tag", "model@q4", "namespace/model:tag", "unsupported?"]

    def respond(transport, request):
        requests.append(request)
        return httpx.Response(200, json={"object": "list", "data": [{"id": value} for value in identifiers]})

    mock_http(monkeypatch, respond)
    assert discover_models("local") == ["model@q4", "namespace/model:tag"]
    request, = requests
    assert request.method == "GET" and not request.content
    assert str(request.url) == f"http://127.0.0.1:{port}/v1/models"
    assert request.headers["Authorization"] == "Bearer local"
    assert "OpenAI-Organization" not in request.headers and "OpenAI-Project" not in request.headers
    assert "cloud-fixture" not in str(request.headers)
    assert request.extensions["timeout"] == {"connect": 15.0, "read": 15.0, "write": 15.0, "pool": 15.0}


def test_empty_local_catalog_can_fall_back_to_manual_entry(monkeypatch):
    mock_http(monkeypatch,
              lambda *args: httpx.Response(200, json={"object": "list", "data": []}))
    assert discover_models("local") == []


@pytest.mark.parametrize("data", [None, [{"id": "namespace/model:tag"}] * 2001], ids=["missing", "oversized"])
def test_invalid_local_catalog_is_rejected(monkeypatch, data):
    mock_http(monkeypatch,
              lambda *args: httpx.Response(200, json={"object": "list", "data": data}))
    with pytest.raises(ValueError, match="model list"):
        discover_models("local")


def test_local_catalog_omits_unsupported_ids_and_allows_empty_fallback(monkeypatch):
    entries = [{"id": value} for value in ("bad\nmodel", "", "x" * 257, "unsupported?", None)]
    mock_http(monkeypatch,
              lambda *args: httpx.Response(200, json={"object": "list", "data": entries}))
    assert discover_models("local") == []


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 307])
def test_local_catalog_errors_are_safe_without_retries_or_redirects(monkeypatch, status):
    requests = []

    def respond(transport, request):
        requests.append(request)
        return httpx.Response(status, headers={"location": "https://unexpected.invalid"},
                              json={"error": {"message": "private-provider-detail"}})

    mock_http(monkeypatch, respond)
    with pytest.raises(ValueError, match="[Mm]odel lookup") as error:
        discover_models("local")
    assert "private-provider-detail" not in str(error.value)
    assert len(requests) == 1


@pytest.mark.parametrize(("exception", "expected"), [(httpx.ConnectError, "local server"),
                                                    (httpx.ReadTimeout, "timed out")])
def test_local_catalog_connection_errors_are_safe(monkeypatch, exception, expected):
    def fail(transport, request):
        raise exception("private-provider-detail", request=request)

    mock_http(monkeypatch, fail)
    with pytest.raises(ValueError, match=expected) as error:
        discover_models("local")
    assert "private-provider-detail" not in str(error.value)


@pytest.mark.parametrize("model", ["", "two words", "bad\nmodel", "x" * 257, "model?token=x"])
def test_invalid_local_model_never_reaches_transport(model):
    with pytest.raises(ValueError, match="local model ID"):
        with create_provider("local", model):
            pytest.fail("Invalid model accepted")


@pytest.mark.parametrize("response_tokens", [3000, 6000])
def test_anonymous_local_request_uses_compatible_options(monkeypatch, response_tokens):
    for name in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_ADMIN_KEY", "OPENAI_WEBHOOK_SECRET",
                 "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.setenv(name, "cloud-fixture")
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "")
    monkeypatch.setenv("CAPSTONE_LOCAL_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unexpected.invalid/v1")
    monkeypatch.setenv("HTTP_PROXY", "http://unexpected.invalid:8123")
    requests, transports = [], []
    original_init = httpx.Client.__init__

    def initialize(client, *args, **kwargs):
        transports.append(kwargs)
        original_init(client, *args, **kwargs)

    def respond(transport, request):
        requests.append(request)
        return httpx.Response(200, json=chat_response())

    monkeypatch.setattr(httpx.Client, "__init__", initialize)
    mock_http(monkeypatch, respond)
    with create_provider("local", "namespace/model:tag@q4", local_response_tokens=response_tokens) as complete:
        assert complete("ProductOwner", "Review", [Message("User", "Build a calculator")]) == "Reviewed"
    request, = requests
    assert str(request.url) == "http://127.0.0.1:11434/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer local"
    assert "OpenAI-Organization" not in request.headers and "OpenAI-Project" not in request.headers
    assert "cloud-fixture" not in str(request.headers)
    body = json.loads(request.content)
    assert body["model"] == "namespace/model:tag@q4"
    assert body["max_tokens"] == response_tokens and "max_completion_tokens" not in body and "n" not in body
    assert body["messages"] == [
        {"role": "system", "content": "You are ProductOwner.\nReview"},
        {"role": "user", "content": "Build a calculator"},
    ]
    assert request.extensions["timeout"] == {"connect": 5.0, "read": 300.0, "write": 30.0, "pool": 30.0}
    assert transports[0]["trust_env"] is False and transports[0]["follow_redirects"] is False


@pytest.mark.parametrize("tokens", [None, True, 3000.0, "6000", 0, 2999, 6001, 1000000])
def test_invalid_response_limit_is_rejected_before_client_creation(monkeypatch, tokens):
    def unexpected_client(*args):
        pytest.fail("Invalid response limit reached client configuration")

    monkeypatch.setattr("capstone.providers._create_client", unexpected_client)
    with pytest.raises(ValueError, match="3,000 or 6,000"):
        with create_provider("local", "example", local_response_tokens=tokens):
            pytest.fail("Invalid response limit accepted")


@pytest.mark.parametrize("provider", ["openai", "azure"])
def test_larger_local_limit_cannot_change_cloud_requests(monkeypatch, provider):
    def unexpected_client(*args):
        pytest.fail("Local-only option reached cloud client configuration")

    monkeypatch.setattr("capstone.providers._create_client", unexpected_client)
    with pytest.raises(ValueError, match="only available for local"):
        with create_provider(provider, "example", local_response_tokens=6000):
            pytest.fail("Local response limit accepted for a cloud provider")


@pytest.mark.parametrize("tokens", [3000, 6000])
def test_local_truncation_reports_the_selected_response_limit(monkeypatch, tokens):
    requests = []

    def respond(transport, request):
        requests.append(request)
        return httpx.Response(200, json=chat_response(finish="length"))

    mock_http(monkeypatch, respond)
    with create_provider("local", "example", local_response_tokens=tokens) as complete:
        with pytest.raises(ValueError, match=f"{tokens:,}-token response limit") as error:
            complete("SoftwareEngineer", "Build", [Message("User", "Small app")])
    assert len(requests) == 1
    assert ("Choose 6,000" in str(error.value)) == (tokens == 3000)


def test_headless_local_rejects_sdk_custom_headers(monkeypatch):
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "X-Credential: fixture-secret")
    with pytest.raises(ValueError, match="OPENAI_CUSTOM_HEADERS") as error:
        with create_provider("local", "example"):
            pytest.fail("Inherited custom headers accepted")
    assert "fixture-secret" not in str(error.value)


@pytest.mark.parametrize(("status", "expected"), [
    (401, "authentication"), (403, "authentication"), (404, "model or API"),
    (400, "context limit"), (422, "context limit"), (429, "busy"),
    (500, "memory"), (503, "memory"), (307, "HTTP 307"),
])
def test_local_errors_are_sanitized_without_retries_or_redirects(monkeypatch, status, expected):
    requests = []

    def respond(transport, request):
        requests.append(request)
        return httpx.Response(status, headers={"location": "https://unexpected.invalid"},
                              json={"error": {"message": "private-provider-detail"}})

    mock_http(monkeypatch, respond)
    with create_provider("local", "example") as complete, pytest.raises(ValueError, match=expected) as error:
        complete("ProductOwner", "Review", [])
    assert "private-provider-detail" not in str(error.value)
    assert len(requests) == 1


@pytest.mark.parametrize(("exception", "expected"), [(httpx.ConnectError, "Start LM Studio or Ollama"),
                                                    (httpx.ReadTimeout, "server may still be working")])
def test_local_connection_errors_and_timeouts(monkeypatch, exception, expected):
    def fail(transport, request):
        raise exception("private-provider-detail", request=request)

    mock_http(monkeypatch, fail)
    with create_provider("local", "example") as complete, pytest.raises(ValueError, match=expected) as error:
        complete("ProductOwner", "Review", [])
    assert "private-provider-detail" not in str(error.value)


def test_three_local_roles_through_sdk_keep_approval_boundary(monkeypatch, tmp_path):
    artifact = "<html><body><button>Count</button><script>let count=0;</script></body></html>"
    replies = iter(("Plan a counter", f"```html\n{artifact}\n```", "READY FOR USER APPROVAL"))
    contexts = []

    def respond(transport, request):
        contexts.append(json.loads(request.content)["messages"])
        # Some local chat templates treat a final assistant message as a prefill
        # and immediately end the turn instead of answering as the next agent.
        if contexts[-1][-1]["role"] == "assistant":
            return httpx.Response(200, json=chat_response(""))
        return httpx.Response(200, json=chat_response(next(replies)))

    mock_http(monkeypatch, respond)
    with create_provider("local", "example:tag") as complete:
        run = run_workflow("Build an interactive counter", complete)
    assert run.status == "awaiting_approval", run.error
    assert [len(context) for context in contexts] == [2, 4, 5]
    for context, role in zip(contexts[1:], ("SoftwareEngineer", "ProductOwner")):
        assert context[-1]["role"] == "user" and role in context[-1]["content"]
    assert [message.role for message in run.messages] == ["User", "BusinessAnalyst", "SoftwareEngineer", "ProductOwner"]
    assert not list(tmp_path.iterdir())
    assert approve(run, tmp_path).read_text(encoding="utf-8") == artifact
