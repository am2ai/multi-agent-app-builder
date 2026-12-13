"""Server-side clients for the text generation used by each agent."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import logging
import os
import re

import httpx
import openai

from capstone.provider_http import ProviderTransport, ResponseRejected
from capstone.workflow import Complete, Message


_OPENAI_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.:_-]{0,255}")
_LOCAL_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}")
DEFAULT_LOCAL_RESPONSE_TOKENS = 3000
LOCAL_RESPONSE_TOKEN_OPTIONS = (3000, 6000)


def validate_local_response_tokens(provider: str, tokens: int) -> None:
    if type(tokens) is not int or tokens not in LOCAL_RESPONSE_TOKEN_OPTIONS:
        raise ValueError("Choose a local response limit of 3,000 or 6,000 tokens.")
    if provider != "local" and tokens != DEFAULT_LOCAL_RESPONSE_TOKENS:
        raise ValueError("The adjustable response limit is only available for local models.")


def default_provider() -> str:
    provider = os.getenv("CAPSTONE_PROVIDER", "azure").strip().lower()
    if provider not in ("azure", "openai", "local"):
        raise ValueError("Set CAPSTONE_PROVIDER to azure, openai or local on the server.")
    return provider


def default_model(provider: str) -> str:
    if provider == "azure":
        return (os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME")
                or os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", "")).strip()
    if provider == "openai":
        return os.getenv("OPENAI_MODEL", "gpt-5.4-mini").strip()
    if provider == "local":
        return os.getenv("CAPSTONE_LOCAL_MODEL", "").strip()
    raise ValueError("Choose Azure OpenAI, OpenAI or Local server.")


def require_anonymous_local() -> None:
    if os.getenv("CAPSTONE_LOCAL_API_KEY"):
        raise ValueError("Remove CAPSTONE_LOCAL_API_KEY before using a local server. "
                         "The app cannot verify the server's identity over local HTTP. "
                         "Only anonymous local access is supported.")


def local_base_url(value: str | None = None) -> str:
    """Accept only explicit loopback API addresses; never echo rejected input."""
    if value is None:
        value = os.getenv("CAPSTONE_LOCAL_BASE_URL", "http://127.0.0.1:1234/v1")
    match = re.fullmatch(r"(?i:http://(localhost|127\.0\.0\.1|\[::1\])):([0-9]{1,5})/v1/?", value, flags=re.ASCII)
    if not match or not 1 <= int(match.group(2)) <= 65535:
        raise ValueError("Use a local API address such as http://127.0.0.1:1234/v1 (LM Studio) or "
                         "http://127.0.0.1:11434/v1 (Ollama), with a loopback host, port and /v1 path.")
    host = match.group(1).lower()
    if host == "localhost":
        host = "127.0.0.1"  # Avoid DNS resolution of a configurable host name.
    return f"http://{host}:{int(match.group(2))}/v1/"


def _azure_url() -> str:
    endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "").strip()
    match = re.fullmatch(
        r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\."
        r"(?:openai\.azure\.com|services\.ai\.azure\.com))(?:/openai/v1)?/?",
        endpoint, flags=re.ASCII | re.IGNORECASE,
    )
    if not match:
        raise ValueError(
            "Set AZURE_OPENAI_ENDPOINT on the server to your HTTPS resource endpoint "
            "under openai.azure.com or services.ai.azure.com."
        )
    return f"https://{match.group(1).lower()}/openai/v1/"


class ChatProvider:
    def __init__(self, client: openai.OpenAI, model: str, *, local: bool = False,
                 local_response_tokens: int = DEFAULT_LOCAL_RESPONSE_TOKENS) -> None:
        self.client = client
        self.model = model
        self.local = local
        self.local_response_tokens = local_response_tokens

    def complete(self, role: str, instructions: str, messages: Sequence[Message]) -> str:
        if self.local:
            require_anonymous_local()
        history = [{"role": "system", "content": f"You are {role}.\n{instructions}"}]
        for item in messages:
            if item.role == "User":
                history.append({"role": "user", "content": item.content})
            else:
                history.append({"role": "assistant", "content": f"{item.role}:\n{item.content}"})
        if self.local and history[-1]["role"] == "assistant":
            # Local chat templates may otherwise continue the prior agent's answer
            # and immediately end the turn. Keep this handoff out of the transcript.
            history.append({"role": "user", "content": (
                f"Continue as {role}. Follow your system instructions and exact output format. "
                "Do not add punctuation to a required final verdict."
            )})
        try:
            # Local compatibility APIs commonly support max_tokens, not max_completion_tokens.
            options = ({"max_tokens": self.local_response_tokens} if self.local
                       else {"max_completion_tokens": 3000, "n": 1})
            response = self.client.chat.completions.create(
                model=self.model,
                messages=history,
                **options,
            )
        except ResponseRejected as error:
            raise ValueError(str(error)) from None
        except openai.APITimeoutError:
            if self.local:
                raise ValueError("The local model timed out. The server may still be working; check it before retrying.") from None
            raise ValueError("The provider timed out. Check provider usage before starting another run.") from None
        except openai.APIConnectionError:
            if self.local:
                raise ValueError("Could not reach the local server. Start LM Studio or Ollama and check its API address.") from None
            raise ValueError("Could not reach the provider. Check the server endpoint and connection.") from None
        except openai.APIStatusError as error:
            status = error.status_code
            if self.local:
                if status in (401, 403):
                    message = "Local server authentication failed. This app supports anonymous local access only."
                elif status == 404:
                    message = "Local model or API unavailable. Check the exact model ID, its availability in the server and the /v1 address."
                elif status in (400, 422):
                    message = ("Local request rejected. Use a chat model supporting system messages and max_tokens. "
                               "Check the server's context limit or shorten the request.")
                elif status == 429:
                    message = "The local server is busy or limited. Check it before retrying."
                elif status in (500, 503):
                    message = "The local server could not run the model. Check its status, available memory and context settings."
                else:
                    message = f"The local server returned HTTP {status}. Check its availability and API configuration."
                raise ValueError(message) from None
            if status in (401, 403):
                message = "Authentication or access failed. Check the server credential and model access."
            elif status == 404:
                message = "Model or deployment unavailable. Check its name, endpoint and access."
            elif status == 429:
                message = "Provider rate limit or quota reached. Check quota and retry later."
            elif status in (400, 422):
                message = ("Request rejected. Use a text chat model supporting system messages "
                           "and max_completion_tokens, or shorten the request.")
            else:
                message = f"The provider returned HTTP {status}. Check its availability and configuration."
            raise ValueError(message) from None
        except (openai.OpenAIError, ValueError):
            raise ValueError("The provider returned an unreadable chat response.") from None

        choices = getattr(response, "choices", None)
        if not choices:
            raise ValueError("The provider returned no choices. Choose a text chat model.")
        choice = choices[0]
        reason = getattr(choice, "finish_reason", None)
        message = getattr(choice, "message", None)
        if reason == "length":
            if self.local:
                next_step = ("Choose 6,000 tokens or narrow the request and retry."
                             if self.local_response_tokens == DEFAULT_LOCAL_RESPONSE_TOKENS
                             else "Narrow the request and retry.")
                raise ValueError(f"The local model reached the {self.local_response_tokens:,}-token response limit. "
                                 + next_step)
            raise ValueError("The model reached the output limit. Narrow the request and retry.")
        if reason == "content_filter" or getattr(message, "refusal", None):
            raise ValueError("The provider declined this request. Revise the request and retry.")
        content = getattr(message, "content", None)
        if reason != "stop" or not isinstance(content, str) or not content.strip():
            raise ValueError("Expected a complete text response. Choose a compatible text chat model.")
        return content.strip()


@contextmanager
def create_provider(provider: str, model: str, *,
                    local_response_tokens: int = DEFAULT_LOCAL_RESPONSE_TOKENS) -> Iterator[Complete]:
    if provider not in ("azure", "openai", "local"):
        raise ValueError("Choose Azure OpenAI, OpenAI or Local server.")
    validate_local_response_tokens(provider, local_response_tokens)
    if provider == "azure":
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", model):
            raise ValueError("Enter an Azure deployment name (1–64 letters, digits, dots, underscores or hyphens).")
    elif provider == "local":
        if not _LOCAL_MODEL_ID.fullmatch(model):
            raise ValueError("Enter a local model ID (1–256 letters, digits, dots, underscores, hyphens, colons, slashes or @).")
    else:
        if not _OPENAI_MODEL_ID.fullmatch(model):
            raise ValueError("Enter an OpenAI model ID using letters, digits, dots, colons, underscores or hyphens.")
    with _create_client(provider) as client:
        yield ChatProvider(client, model, local=provider == "local", local_response_tokens=local_response_tokens).complete


def discover_models(provider: str) -> list[str]:
    """List models from the configured OpenAI or local server without generating text."""
    if provider == "azure":
        raise ValueError("Azure requires a deployment name. Its model catalog does not list your deployment names.")
    if provider not in ("openai", "local"):
        raise ValueError("Choose Azure OpenAI, OpenAI or Local server.")
    with _create_client(provider) as client:
        try:
            response = client.models.list(timeout=15.0)
        except ResponseRejected as error:
            raise ValueError(str(error)) from None
        except openai.APITimeoutError:
            raise ValueError("Model lookup timed out. Try refreshing the model list.") from None
        except openai.APIConnectionError:
            if provider == "local":
                raise ValueError("Could not reach the local server to list models. Start LM Studio or Ollama and check its API address.") from None
            raise ValueError("Could not reach OpenAI to list models. Check the server connection.") from None
        except openai.APIStatusError as error:
            if error.status_code in (401, 403):
                if provider == "local":
                    raise ValueError("Local model lookup was denied. This app supports anonymous local access only.") from None
                raise ValueError("Model lookup was denied. Check the server key and its permission to list models.") from None
            raise ValueError(f"Model lookup returned HTTP {error.status_code}. Try refreshing the model list later.") from None
        except (openai.OpenAIError, ValueError):
            raise ValueError("The provider returned an unreadable model list.") from None

    models = getattr(response, "data", None)
    if not isinstance(models, list) or len(models) > 2000:
        raise ValueError("The provider returned an unreadable or oversized model list.")
    identifiers = [getattr(model, "id", None) for model in models]
    if provider == "local":
        # A server may expose aliases this app cannot submit. Keep the usable IDs.
        return sorted({identifier for identifier in identifiers
                       if isinstance(identifier, str) and _LOCAL_MODEL_ID.fullmatch(identifier)})
    if any(not isinstance(identifier, str) or not _OPENAI_MODEL_ID.fullmatch(identifier)
           for identifier in identifiers):
        raise ValueError("The provider returned an unreadable model list.")
    # The endpoint supplies no reliable text-chat capability field.
    return sorted(set(identifiers))


@contextmanager
def _create_client(provider: str) -> Iterator[openai.OpenAI]:
    if provider == "azure":
        key_name = "AZURE_OPENAI_API_KEY"
        base_url = _azure_url()
    elif provider == "openai":
        key_name = "OPENAI_API_KEY"
        base_url = "https://api.openai.com/v1/"
    elif provider == "local":
        require_anonymous_local()
        base_url = local_base_url()
    else:
        raise ValueError("Choose Azure OpenAI, OpenAI or Local server.")
    if provider == "local":
        key = "local"  # Explicit nonsecret value prevents SDK fallback to OPENAI_API_KEY.
    else:
        key = os.getenv(key_name, "").strip()
        if not key or not key.isascii() or any(char.isspace() or not char.isprintable() for char in key):
            raise ValueError(f"Set a valid {key_name} in the server environment.")
    if os.getenv("OPENAI_CUSTOM_HEADERS"):
        raise ValueError("Remove OPENAI_CUSTOM_HEADERS from the server environment before running a workflow.")

    # The SDK's debug logger includes the request body. Agent history stays in the session.
    for name in ("openai", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # The shared SDK otherwise forwards direct OpenAI account IDs to other providers.
    headers = {"OpenAI-Organization": openai.omit, "OpenAI-Project": openai.omit} if provider != "openai" else None
    # A non-streaming model can spend time generating before it sends any response bytes.
    timeout = httpx.Timeout(30.0, connect=5.0, read=300.0) if provider == "local" else httpx.Timeout(30.0, read=120.0)
    with httpx.Client(transport=ProviderTransport(), trust_env=False, follow_redirects=False,
                      timeout=timeout) as transport:
        client = openai.OpenAI(
            api_key=key, base_url=base_url, timeout=timeout, max_retries=0,
            admin_api_key="", webhook_secret="", default_headers=headers, http_client=transport,
            organization="" if provider == "local" else None, project="" if provider == "local" else None,
        )
        yield client
