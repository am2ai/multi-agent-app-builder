"""Opt-in local model smoke checks, without saving generated project files."""

import argparse
from html import escape
from html.parser import HTMLParser
import io
import json
import os
import re
import subprocess
import sys
import time
import warnings
import zipfile

import httpx

from capstone.artifacts import source_zip
from capstone.provider_http import ProviderTransport, ResponseRejected
from capstone.providers import create_provider, local_base_url, require_anonymous_local
from capstone.workflow import revise_workflow, run_workflow


CALCULATOR_REQUEST = (
    "Build a standalone calculator adding two numbers, including negatives and decimals. "
    "For automated testing use number inputs with ids first and second, step=any, an Add "
    "button with id add, and an output element with id result containing only the numeric "
    "answer after Add. Initially leave inputs and output empty. No Clear button yet. "
    "Use inline JavaScript and no external resources."
)
REVISION_REQUEST = (
    "Add a Clear button with id clear that empties both number inputs and the result "
    "(empty text, not zero). Preserve the first, second, add and result IDs and addition "
    "of negative numbers and decimals."
)
SOURCE_REQUEST = (
    "Create a tiny Python command-line calculator adding two numbers, including negatives "
    "and decimals. Use only the standard library. Deliver exactly main.py and README.md. "
    "README.md must explain running it separately with Python and give example checks."
)
MAX_CALLS = 12  # Initial HTML: 5; revision: 2; independent source project: 5.


class _CalculatorControls(HTMLParser):
    """Check the requested markup without evaluating any generated code."""

    tags = {"first": "input", "second": "input", "add": "button", "result": "output", "clear": "button"}
    inert = {"template", "textarea", "title"}

    def __init__(self):
        super().__init__()
        self.seen = set()
        self.inert_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.inert:
            self.inert_depth += 1
        if self.inert_depth:
            return
        fields = dict(attrs)
        identifier = fields.get("id")
        if identifier not in self.tags:
            return
        if identifier in self.seen or len(fields) != len(attrs) or tag != self.tags[identifier]:
            raise ValueError
        if tag == "input" and ((fields.get("type") or "").lower() != "number"
                               or (fields.get("step") or "").lower() != "any"):
            raise ValueError
        self.seen.add(identifier)

    def handle_endtag(self, tag):
        if tag in self.inert and self.inert_depth:
            self.inert_depth -= 1


def _calculator_structure(source: str, clear: bool) -> bool:
    controls = _CalculatorControls()
    try:
        controls.feed(source)
        controls.close()
    except (ValueError, AssertionError):
        return False
    required = {"first", "second", "add", "result"}
    if clear:
        required.add("clear")
    return controls.seen == required


def child_environment() -> dict[str, str]:
    """Only OS/browser essentials; no inherited provider keys, proxies or debug flags."""
    names = (
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR",
        "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "DISPLAY", "WAYLAND_DISPLAY",
        "XDG_RUNTIME_DIR", "LANG", "LC_ALL", "PLAYWRIGHT_BROWSERS_PATH",
    )
    return {name: os.environ[name] for name in names if name in os.environ}


def verify_local_model(server: str, model: str, base_url: str) -> None:
    """Fail closed unless the native server reports local chat weights, not a cloud alias."""
    require_anonymous_local()
    origin = local_base_url(base_url).removesuffix("v1/")
    try:
        with httpx.Client(transport=ProviderTransport(), timeout=15, trust_env=False,
                          follow_redirects=False) as client:
            if server == "lmstudio":
                response = client.get(origin + "api/v1/models")
            else:
                response = client.post(origin + "api/show", json={"model": model})
            response.raise_for_status()
            data = response.json()
        if server == "lmstudio":
            for item in data["models"]:
                instances = item.get("loaded_instances", [])
                identifiers = [item.get("key"), *(instance.get("id") for instance in instances)]
                if (model in identifiers and item.get("type") == "llm" and instances
                        and item.get("format") in ("gguf", "mlx") and item.get("size_bytes", 0) > 0
                        and not item.get("remote_host") and not item.get("remote_model")):
                    return
        elif (not data.get("remote_host") and not data.get("remote_model")
              and data.get("details", {}).get("format") == "gguf"
              and "completion" in data.get("capabilities", [])):
            return
    except (ResponseRejected, httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        pass
    raise ValueError(
        "Cannot confirm a local chat model. Check the server, exact model ID and native API; "
        "load the model first in LM Studio. Cloud aliases and unknown metadata are rejected."
    )


def _preview_worker(source: str, clear: bool, browser: str) -> int:
    # This process and Playwright's driver receive no provider credentials.
    # Never emit Playwright exception text: it can contain the generated DOM.
    from playwright.sync_api import expect, sync_playwright
    from capstone.preview import preview_url

    if source and not _calculator_structure(source, clear):
        return 3
    result = 2
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch(
            channel=browser if browser in ("msedge", "chrome") else None,
            headless=True, chromium_sandbox=True, timeout=20000, env=child_environment(),
        )
        try:
            if not source:  # Browser preflight, before spending any model calls.
                return 0
            result = 4
            context = instance.new_context(
                java_script_enabled=False, accept_downloads=False, service_workers="block",
            )
            context.route("**/*", lambda route: route.abort())
            context.route_web_socket("**/*", lambda socket: socket.close())
            page = context.new_page()
            page.set_default_timeout(5000)
            # Only the sanitized layout reaches the browser. The original IDs and
            # input types are checked separately above, before rendering.
            url = escape(preview_url(source), quote=True)
            page.set_content(f'<iframe sandbox="" src="{url}"></iframe>')
            wrapper = page.frame_locator("iframe")
            draft = 'iframe[title="Draft app"]'
            expect(wrapper.locator(draft)).to_have_attribute("sandbox", "")
            app = wrapper.frame_locator(draft)
            layout = app.locator("main")
            expect(layout).to_be_visible()
            expect(layout).to_contain_text("Add", ignore_case=True)
            if clear:
                expect(layout).to_contain_text("Clear", ignore_case=True)
            expect(app.locator("script, input, iframe, object, embed, [onclick]")).to_have_count(0)
            return 0
        except Exception:
            return result
        finally:
            instance.close()


def check_preview(source: str, *, clear: bool, browser: str) -> str:
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "capstone.local_smoke", "--_preview", browser],
            input=json.dumps({"source": source, "clear": clear}), encoding="utf-8",
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=child_environment(), timeout=60, check=False,
        )
        return {
            0: "",
            3: "Required calculator controls or IDs do not match the requested structure.",
            4: "The sandboxed static preview did not show the expected layout.",
        }.get(result.returncode, "Browser unavailable; install test dependencies and check the browser choice.")
    except subprocess.TimeoutExpired:
        return "Browser check exceeded 60 seconds."
    except OSError:
        return "Could not start the browser check."


def check_bundle(files: dict[str, str]) -> bool:
    """Check ZIP structure and Python syntax without extraction, imports or execution."""
    try:
        if set(files) != {"README.md", "main.py"}:
            return False
        with zipfile.ZipFile(io.BytesIO(source_zip(files))) as bundle:
            if bundle.testzip() or set(bundle.namelist()) != set(files):
                return False
            if any(bundle.read(name).decode("utf-8") != content for name, content in files.items()):
                return False
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # Compiler warnings can quote generated text.
            compile(files["main.py"], "<smoke-test>", "exec")  # Compile only; never execute.
        return True
    except (ValueError, SyntaxError, zipfile.BadZipFile, RecursionError):
        return False


def run_checks(complete, browser: str) -> int:
    calls = 0
    started = time.monotonic()

    def counted(role, instructions, messages):
        nonlocal calls
        if calls >= MAX_CALLS:
            raise ValueError("Smoke-test call limit reached.")
        calls += 1
        print(f"  Call {calls}/{MAX_CALLS}: {role}", flush=True)
        return complete(role, instructions, messages)

    print("Local smoke test: at most 12 generation calls (5 HTML + 2 revision + 5 source).", flush=True)
    print("HTML checks cover structure and static layout only. Addition and Clear behavior are untested.", flush=True)
    passed = True
    run = run_workflow(CALCULATOR_REQUEST, counted, max_calls=5)
    if run.status == "awaiting_approval":
        error = check_preview(run.html, clear=False, browser=browser)
        print("Calculator: " + ("FAIL - " + error if error else "PASS"), flush=True)
        passed &= not error
        try:
            revise_workflow(run, REVISION_REQUEST, counted, max_calls=2)
            error = check_preview(run.html, clear=True, browser=browser)
        except ValueError as exc:
            error = str(exc)  # Workflow/provider errors use fixed, sanitized descriptions.
        print("Clear revision: " + ("FAIL - " + error if error else "PASS"), flush=True)
        passed &= not error
    else:
        print("Calculator: FAIL - " + run.error, flush=True)
        print("Clear revision: SKIP - no reviewed HTML draft.", flush=True)
        passed = False

    source = run_workflow(SOURCE_REQUEST, counted, max_calls=5, output_kind="source")
    if source.status != "awaiting_approval":
        error = source.error
    else:
        error = "Expected a valid ZIP with README.md and syntactically valid main.py." if not check_bundle(source.source_files) else ""
    print("Source bundle (structure/syntax only): " + ("FAIL - " + error if error else "PASS"), flush=True)
    passed &= not error
    print(f"{'PASS' if passed else 'FAIL'}: {calls}/{MAX_CALLS} generation calls, "
          f"{time.monotonic() - started:.1f}s. No generated project files saved.", flush=True)
    return 0 if passed else 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--_preview"]:
        try:
            payload = json.load(sys.stdin)
            return _preview_worker(payload["source"], payload["clear"], argv[1])
        except Exception:
            return 2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", choices=("lmstudio", "ollama"), required=True)
    parser.add_argument("--model", required=True, help="Exact ID of an existing local chat model")
    parser.add_argument("--base-url", help="Optional loopback /v1 address override")
    parser.add_argument("--local-response-tokens", type=int, choices=(3000, 6000), default=3000)
    parser.add_argument("--browser", choices=("msedge", "chrome", "chromium"), default="msedge" if os.name == "nt" else "chromium")
    parser.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}", args.model):
            raise ValueError("Use the exact local model ID from the server; unsupported characters were found.")
        require_anonymous_local()
        port = 1234 if args.server == "lmstudio" else 11434
        base_url = local_base_url(args.base_url or f"http://127.0.0.1:{port}/v1")
        if not args._worker:
            # Isolate provider configuration in a child; leave the caller's environment alone.
            environment = child_environment()
            environment["CAPSTONE_LOCAL_BASE_URL"] = base_url
            return subprocess.run(
                [sys.executable, "-I", "-B", "-m", "capstone.local_smoke", *argv, "--_worker"],
                env=environment, check=False,
            ).returncode
        # Bind inference to the same address checked below, including internal invocations.
        os.environ["CAPSTONE_LOCAL_BASE_URL"] = base_url
        error = check_preview("", clear=False, browser=args.browser)
        if error:
            raise ValueError(error)
        verify_local_model(args.server, args.model, base_url)
        with create_provider("local", args.model, local_response_tokens=args.local_response_tokens) as complete:
            return run_checks(complete, args.browser)
    except ValueError as exc:
        print("Setup failed: " + str(exc), flush=True)
        return 2
    except KeyboardInterrupt:
        print("Stopped. Check the local server; an in-flight response may still be running.", flush=True)
        return 130
    except Exception:
        print("Smoke test interrupted by an unexpected local error; no source details logged.", flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
