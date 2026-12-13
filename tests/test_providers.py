"""Exercise the real SDK with HTTP requests intercepted at its transport boundary."""

import json

import httpx
import pytest

from capstone.providers import create_provider, default_model, default_provider, discover_models
from capstone.workflow import Message, approve, run_workflow


def mock_http(monkeypatch, handler):
    async def respond(transport, request):
        return handler(transport, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)


def chat_response(text="Reviewed", finish="stop"):
    return {
        "id": "local-example",
        "object": "chat.completion",
        "created": 1,
        "model": "test-chat",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": finish}
        ],
    }


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    for name in (
        "CAPSTONE_PROVIDER", "OPENAI_MODEL", "OPENAI_CUSTOM_HEADERS",
        "OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT",
        "AZURE_OPENAI_DEPLOYMENT_NAME", "AZURE_OPENAI_CHAT_DEPLOYMENT_NAME",
    ):
        monkeypatch.delenv(name, raising=False)

    def reject_network(*args):
        pytest.fail("Unexpected network request")

    mock_http(monkeypatch, reject_network)


def test_server_defaults(monkeypatch):
    assert default_provider() == "azure"
    assert default_model("azure") == ""
    assert default_model("openai") == "gpt-5.4-mini"
    monkeypatch.setenv("CAPSTONE_PROVIDER", "OpenAI")
    monkeypatch.setenv("OPENAI_MODEL", "custom")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", "legacy")
    assert default_provider() == "openai"
    assert default_model("openai") == "custom"
    assert default_model("azure") == "legacy"
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "selected")
    assert default_model("azure") == "selected"
    monkeypatch.setenv("CAPSTONE_PROVIDER", "unsupported")
    with pytest.raises(ValueError, match="CAPSTONE_PROVIDER"):
        default_provider()


def test_model_discovery_is_one_hardened_request_and_keeps_catalog_ids(monkeypatch):
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "unusable-fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unexpected.invalid/v1")
    requests = []
    identifiers = ["text-embedding-3-small", "gpt-5.4-mini", "gpt-5.4-mini", "new-family-1"]

    def respond(transport, request):
        requests.append(request)
        data = [{"id": name, "created": 1, "object": "model", "owned_by": "provider"} for name in identifiers]
        return httpx.Response(200, json={"object": "list", "data": data})

    mock_http(monkeypatch, respond)
    assert discover_models("openai") == ["gpt-5.4-mini", "new-family-1", "text-embedding-3-small"]
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url) == "https://api.openai.com/v1/models"
    assert request.headers["Authorization"] == "Bearer test-openai"
    assert not request.content
    assert request.extensions["timeout"] == {"connect": 15.0, "read": 15.0, "write": 15.0, "pool": 15.0}


@pytest.mark.parametrize("status", [401, 403, 429, 500, 307])
def test_model_lookup_errors_are_safe_without_retries_or_redirects(monkeypatch, status):
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    requests = []

    def respond(transport, request):
        requests.append(request)
        return httpx.Response(status, headers={"location": "https://unexpected.invalid"},
                              json={"error": {"message": "private-provider-detail"}})

    mock_http(monkeypatch, respond)
    with pytest.raises(ValueError, match="Model lookup") as error:
        discover_models("openai")
    assert "private-provider-detail" not in str(error.value)
    assert len(requests) == 1


@pytest.mark.parametrize("data", [None, [{"id": "line\nbreak"}], [{"id": "x" * 257}],
                                  [{"id": "gpt-5.4-mini"}] * 2001])
def test_malformed_model_lists_are_rejected(monkeypatch, data):
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    mock_http(monkeypatch,
              lambda *args: httpx.Response(200, json={"object": "list", "data": data}))
    with pytest.raises(ValueError, match="model list"):
        discover_models("openai")


def test_empty_catalog_and_lookup_timeout(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    mock_http(monkeypatch,
              lambda *args: httpx.Response(200, json={"object": "list", "data": []}))
    assert discover_models("openai") == []

    def time_out(transport, request):
        raise httpx.ReadTimeout("private connection details", request=request)

    mock_http(monkeypatch, time_out)
    with pytest.raises(ValueError, match="timed out"):
        discover_models("openai")


def test_unreadable_model_response_is_sanitized(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    mock_http(monkeypatch,
              lambda *args: httpx.Response(200, content="private invalid response",
                                            headers={"content-type": "application/json"}))
    with pytest.raises(ValueError, match="unreadable model list") as error:
        discover_models("openai")
    assert "private" not in str(error.value)


def test_azure_discovery_does_not_confuse_catalog_models_with_deployments():
    with pytest.raises(ValueError, match="deployment name"):
        discover_models("azure")


@pytest.mark.parametrize(("provider", "target"), [
    ("azure", "https://sample.services.ai.azure.com/openai/v1/chat/completions"),
    ("openai", "https://api.openai.com/v1/chat/completions"),
])
def test_sdk_request(monkeypatch, provider, target):
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "unusable-fixture")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://sample.services.ai.azure.com/openai/v1/")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test-azure")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unexpected.invalid/v1")
    monkeypatch.setenv("OPENAI_ORG_ID", "test-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "test-project")
    monkeypatch.setenv("OPENAI_ADMIN_KEY", "unused-admin")
    monkeypatch.setenv("OPENAI_WEBHOOK_SECRET", "unused-webhook")
    requests = []

    def respond(transport, request):
        requests.append(request)
        return httpx.Response(200, json=chat_response())

    mock_http(monkeypatch, respond)
    with create_provider(provider, "selected-model") as complete:
        assert not complete.__self__.client.admin_api_key
        assert not complete.__self__.client.webhook_secret
        assert complete("QA", "Review.", [Message("User", "Build it"), Message("Engineer", "Done")]) == "Reviewed"
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == target
    assert request.headers["Authorization"] == f"Bearer test-{provider}"
    if provider == "azure":
        assert "OpenAI-Organization" not in request.headers
        assert "OpenAI-Project" not in request.headers
    else:
        assert request.headers["OpenAI-Organization"] == "test-org"
        assert request.headers["OpenAI-Project"] == "test-project"
    assert request.extensions["timeout"] == {"connect": 30.0, "read": 120.0, "write": 30.0, "pool": 30.0}
    body = json.loads(request.content)
    assert body["model"] == "selected-model"
    assert body["max_completion_tokens"] == 3000
    assert body["messages"] == [
        {"role": "system", "content": "You are QA.\nReview."},
        {"role": "user", "content": "Build it"},
        {"role": "assistant", "content": "Engineer:\nDone"},
    ]


@pytest.mark.parametrize("endpoint", [
    "http://demo.openai.azure.com", "https://demo.openai.azure.com.invalid",
    "https://demo.openai.azure.com@bad.invalid", "https://demo.services.ai.azure.com/path",
    "https://demo.openai.azure.com/?resource=query", "https://demo.openai.azure.com:9999",
])
def test_azure_endpoint_rejected(monkeypatch, endpoint):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", endpoint)
    with pytest.raises(ValueError, match="AZURE_OPENAI_ENDPOINT"), create_provider("azure", "demo"):
        pytest.fail("Endpoint accepted")


def test_key_and_model_validation(monkeypatch):
    for provider, model in [("azure", ""), ("azure", "bad/name"), ("openai", "line\nbreak")]:
        with pytest.raises(ValueError, match="Enter an"), create_provider(provider, model):
            pytest.fail("Model accepted")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"), create_provider("openai", "demo"):
        pytest.fail("Missing credential accepted")
    monkeypatch.setenv("OPENAI_API_KEY", "example")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Host: unexpected.invalid")
    with pytest.raises(ValueError, match="CUSTOM_HEADERS"), create_provider("openai", "demo"):
        pytest.fail("Unexpected headers accepted")


@pytest.mark.parametrize(("status", "expected"), [
    (400, "text chat"), (401, "Authentication"), (403, "access"), (404, "unavailable"),
    (429, "quota"), (500, "HTTP 500"), (307, "HTTP 307"),
])
def test_errors_are_safe_and_have_no_retries(monkeypatch, status, expected):
    calls = []

    def respond(transport, request):
        calls.append(request.url)
        return httpx.Response(
            status,
            headers={"location": "https://unexpected.invalid"},
            json={"error": {"message": "private-provider-detail"}},
        )

    mock_http(monkeypatch, respond)
    monkeypatch.setenv("OPENAI_API_KEY", "example")
    with create_provider("openai", "example") as complete, pytest.raises(ValueError, match=expected) as exc:
        complete("QA", "Review", [])
    assert "private-provider-detail" not in str(exc.value)
    assert len(calls) == 1


@pytest.mark.parametrize(("response", "expected"), [
    (chat_response(finish="length"), "output limit"),
    (chat_response(finish="content_filter"), "declined"),
    (chat_response("", "stop"), "complete text"),
    ({"choices": []}, "no choices"),
])
def test_incomplete_response_fails(monkeypatch, response, expected):
    monkeypatch.setenv("OPENAI_API_KEY", "example")
    mock_http(monkeypatch, lambda *args: httpx.Response(200, json=response))
    with create_provider("openai", "test") as complete, pytest.raises(ValueError, match=expected):
        complete("QA", "Review", [])


def test_timeout(monkeypatch):
    def time_out(transport, request):
        raise httpx.ReadTimeout("private connection details", request=request)

    monkeypatch.setenv("OPENAI_API_KEY", "example")
    mock_http(monkeypatch, time_out)
    with create_provider("openai", "test") as complete, pytest.raises(ValueError, match="timed out"):
        complete("QA", "Review", [])


def test_three_agent_workflow_through_sdk(monkeypatch, tmp_path):
    artifact = "<html><body><button>Count</button><script>let count=0;</script></body></html>"
    replies = iter((
        "Plan a standalone counter and verify its click handler.",
        f"```html\n{artifact}\n```",
        "Reviewed against the plan.\nREADY FOR USER APPROVAL",
    ))
    contexts = []

    def respond(request):
        contexts.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json=chat_response(next(replies)))

    transport = httpx.MockTransport(respond)
    mock_http(monkeypatch, lambda self, request: transport.handle_request(request))
    monkeypatch.setenv("OPENAI_API_KEY", "example")
    with create_provider("openai", "offline-test") as complete:
        run = run_workflow("Build an interactive counter", complete)

    assert run.status == "awaiting_approval", run.error
    assert [len(context) for context in contexts] == [2, 3, 4]
    assert [message.role for message in run.messages] == ["User", "BusinessAnalyst", "SoftwareEngineer", "ProductOwner"]
    assert not list(tmp_path.iterdir())
    assert approve(run, tmp_path).read_text(encoding="utf-8") == artifact
