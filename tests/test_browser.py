"""Chromium drives the real Streamlit app and workflow with an offline model fixture."""

import base64
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect, sync_playwright

from browser_app import CALCULATOR, REVISED_CALCULATOR, REVISED_SOURCE_FILES, SOURCE_FILES
from capstone import web
from capstone.settings import workspace_lock


def click_visible(control):
    # After interacting with the nested preview, let the page scroll before
    # sending a pointer event. A click during the scroll can land in the frame.
    control.scroll_into_view_if_needed()
    expect(control).to_be_in_viewport(ratio=0.9)  # Allow fractional clipping of the input border.
    control.click()


def select_choice(page, label, value):
    selector = page.get_by_role("combobox", name=label, exact=True, disabled=False)
    expect(selector).to_have_count(1)
    click_visible(selector)
    page.get_by_role("option", name=value, exact=True).click()
    expect(selector).to_have_value(value)


def select_model(page, model):
    select_choice(page, "OpenAI model", model)


@pytest.fixture
def local_server(tmp_path, request):
    # Do not pass inherited service credentials, publisher settings, or model defaults.
    system_vars = {"PATH", "SYSTEMROOT", "USERPROFILE", "HOME", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "WINDIR"}
    env = {k: v for k, v in os.environ.items() if k.upper() in system_vars}
    outputs = tmp_path / "outputs"
    env.update(
        CAPSTONE_WORKSPACE_ACCESS=workspace_lock("fixture phrase"),
        CAPSTONE_OUTPUT_DIR=str(outputs), CAPSTONE_TEST_STATE=str(tmp_path),
        CAPSTONE_PUBLISH_REPOSITORY="example/capstone-test", CAPSTONE_PUBLISH_REPOSITORY_ID="7001",
        CAPSTONE_PUBLISH_LOGIN="release-fixture", CAPSTONE_PUBLISH_EMAIL="release-fixture@users.noreply.github.com",
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    script = Path(__file__).with_name("browser_app.py").resolve()
    if isinstance(getattr(request, "param", None), dict):
        env["CAPSTONE_PROVIDER"] = request.param["provider"]
    elif hasattr(request, "param"):
        script = Path(web.__file__)
        env["CAPSTONE_PROVIDER"] = request.param
    else:
        env["CAPSTONE_PROVIDER"] = "openai"
    command = [
        sys.executable, "-m", "streamlit", "run", str(script),
        "--server.address=127.0.0.1", f"--server.port={port}", "--server.headless=true",
        "--server.fileWatcherType=none", "--browser.gatherUsageStats=false", "--client.toolbarMode=viewer",
    ]
    with subprocess.Popen(command, cwd=tmp_path, env=env, stdout=subprocess.DEVNULL) as server:
        try:
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline:
                assert server.poll() is None, "Streamlit exited during startup"
                try:
                    with closing(HTTPConnection("127.0.0.1", port, timeout=1)) as connection:
                        connection.request("GET", "/_stcore/health")
                        response = connection.getresponse()
                        if response.status == 200 and response.read(3) == b"ok":
                            break
                except (OSError, HTTPException):
                    pass
                time.sleep(0.1)
            else:
                pytest.fail("Streamlit did not start within 75 seconds")
            yield f"http://127.0.0.1:{port}", outputs
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()


@pytest.mark.parametrize("local_server", [{"provider": "local"}], indirect=True)
def test_workspace_lock_precedes_model_lookup_and_is_per_session(local_server, tmp_path):
    url, _ = local_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        page.goto(url)
        field = page.locator('input[type="password"]')
        unlock = page.get_by_role("button", name="Unlock workspace")
        start = page.get_by_role("button", name="Start workflow")
        expect(field).to_be_visible(timeout=30000)
        other = browser.new_page()
        other.goto(url)
        other_field = other.locator('input[type="password"]')
        expect(other_field).to_be_visible(timeout=30000)
        other_field.fill("fixture phrase")
        field.fill("wrong")
        unlock.click()
        expect(page.get_by_text("Incorrect workspace code. Wait a moment before retrying.")).to_be_visible()
        expect(field).to_have_value("")
        expect(start).to_have_count(0)
        assert not (tmp_path / "model-lookups.txt").exists()
        # Submit immediately in a different browser context, without waiting for a retry.
        other.get_by_role("button", name="Unlock workspace").click()
        expect(other.get_by_role("button", name="Start workflow")).to_be_visible(timeout=15000)
        expect(other_field).to_have_count(0)
        expect(unlock).to_be_visible()
        expect(start).to_have_count(0)
        assert (tmp_path / "model-lookups.txt").read_text().splitlines() == ["local"]
        assert not (tmp_path / "calls.txt").exists()
        browser.close()


def open_workspace(page, url):
    page.goto(url)
    field = page.locator('input[type="password"]')
    expect(field).to_be_visible(timeout=30000)
    field.fill("fixture phrase")
    page.get_by_role("button", name="Unlock workspace").click()
    expect(field).to_have_count(0, timeout=15000)


@pytest.mark.parametrize(("local_server", "label", "missing"), [
    ("azure", "Azure OpenAI", ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY")),
    ("openai", "OpenAI", ("OPENAI_API_KEY",)),
], indirect=["local_server"])
def test_missing_server_settings_before_submission(local_server, label, missing):
    url, _ = local_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        start = page.get_by_role("button", name="Start workflow")
        expect(start).to_be_disabled(timeout=30000)
        expect(page.get_by_text(f"Using {label}", exact=True)).to_be_visible()
        expect(page.get_by_role("combobox", name="Provider")).to_have_count(0)
        expect(page.get_by_role("combobox", name="Local response limit", exact=True)).to_have_count(0)
        expect(page.locator('input[type="password"]')).to_have_count(0)
        for setting in missing:
            expect(page.get_by_text(setting, exact=True)).to_be_visible()
        expect(page.get_by_text("Start App Builder.cmd", exact=True)).to_be_visible()
        brief = page.get_by_role("textbox", name="Project brief")
        expect(brief).to_have_value("")
        expect(brief).to_have_attribute("placeholder", web.BRIEF_PLACEHOLDER)
        brief.fill("Build my own timer.")
        expect(brief).to_have_value("Build my own timer.")
        expect(start).to_be_disabled()
        browser.close()


@pytest.mark.parametrize("local_server", [{"provider": "local"}], indirect=True)
def test_local_model_catalog_refresh_fallback_build_and_revise(local_server, tmp_path):
    url, outputs = local_server
    gate = tmp_path / "continue"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        model = page.get_by_role("combobox", name="Local model", exact=True)
        expect(model).to_have_value("", timeout=30000)
        expect(page.get_by_text("Using Local server", exact=True)).to_be_visible()
        expect(page.get_by_text("API address: http://127.0.0.1:1234/v1/", exact=True)).to_be_visible()
        refresh = page.get_by_role("button", name="Refresh models")
        expect(refresh).to_be_enabled()
        lookups = tmp_path / "model-lookups.txt"
        assert lookups.read_text().splitlines() == ["local"]
        page.get_by_role("button", name="Rerun test session").click()
        expect(page.get_by_text("Test session reran.", exact=True)).to_be_visible()
        assert lookups.read_text().splitlines() == ["local"]
        expect(page.locator('input[type="password"]')).to_have_count(0)
        page.get_by_role("textbox", name="Project name", exact=False).fill("Local Calculator")
        brief = page.get_by_role("textbox", name="Project brief")
        brief.fill("Build a calculator.")
        start = page.get_by_role("button", name="Start workflow")
        start.click()
        expect(page.get_by_text("Choose a model.", exact=True)).to_be_visible()
        assert not (tmp_path / "calls.txt").exists()

        select_choice(page, "Local model", "namespace/model:tag")
        failure = tmp_path / "model-list-failure"
        failure.touch()
        refresh.click()
        fallback = page.get_by_role("textbox", name="Local model ID", exact=True)
        expect(fallback).to_have_value("namespace/model:tag")
        expect(page.get_by_text("The model list is temporarily unavailable.", exact=True)).to_be_visible()
        assert not (tmp_path / "calls.txt").exists()
        failure.unlink()
        refresh.click()
        expect(model).to_have_value("namespace/model:tag")
        expect(fallback).to_have_count(0)
        expect(start).to_have_count(1)
        start.click()
        expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
        expect(model).to_be_disabled()
        expect(model).to_have_value("namespace/model:tag")
        expect(brief).to_be_disabled()
        expect(start).to_be_disabled()
        expect(refresh).to_be_disabled()
        gate.touch()
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible(timeout=30000)
        expect(model).to_have_value("namespace/model:tag")
        feedback = page.get_by_role("textbox", name="What should change?")
        feedback.fill("Add a Clear button.")
        empty = tmp_path / "empty-model-list"
        empty.touch()
        refresh.click()
        expect(fallback).to_have_value("namespace/model:tag")
        expect(page.get_by_text("The local server returned no usable model IDs.", exact=False)).to_be_visible()
        fallback.fill("")
        page.get_by_role("button", name="Request changes").click()
        expect(page.get_by_text("Enter a local model ID.", exact=True)).to_be_visible()
        assert len((tmp_path / "calls.txt").read_text().splitlines()) == 3

        gate.unlink()
        fallback.fill("other/model@q4")
        page.get_by_role("button", name="Request changes").click()
        expect(page.get_by_text("Software Engineer is revising index.html", exact=False)).to_be_visible()
        expect(fallback).to_be_disabled()
        expect(fallback).to_have_value("other/model@q4")
        expect(refresh).to_be_disabled()
        expect(feedback).to_be_disabled()
        expect(page.get_by_role("spinbutton", name="Maximum calls for this change")).to_be_disabled()
        gate.touch()
        expect(page.get_by_text("Draft 2 · index.html", exact=True)).to_be_visible(timeout=30000)
        expect(fallback).to_have_value("other/model@q4")
        empty.unlink()
        refresh.click()
        expect(model).to_have_value("other/model@q4")
        expect(fallback).to_have_count(0)
        expect(page.get_by_role("row").filter(has_text="1 · Initial build")).to_contain_text("namespace/model:tag")
        expect(page.get_by_role("row").filter(has_text="2 · Change request")).to_contain_text("other/model@q4")
        expect(page.get_by_text("Total · 5 calls ·", exact=False)).to_be_visible()
        assert not list(outputs.rglob("index.html"))
        # Streamlit can briefly retain the previous form during a refresh.
        approve = page.get_by_role("button", name="Approve and save", exact=True, disabled=False)
        expect(approve).to_have_count(1)
        approve.click()
        expect(page.get_by_text("Approved and saved", exact=True)).to_be_visible()
        with page.expect_download() as download:
            page.get_by_role("button", name="Download HTML app").click()
        assert download.value.suggested_filename == "local-calculator.html"
        destination = tmp_path / "downloaded-local.html"
        download.value.save_as(destination)
        saved, = outputs.rglob("index.html")
        assert destination.read_bytes() == saved.read_bytes() == REVISED_CALCULATOR.encode("utf-8")
        assert (tmp_path / "calls.txt").read_text().splitlines() == [
            "local,namespace/model:tag,BusinessAnalyst", "local,namespace/model:tag,SoftwareEngineer",
            "local,namespace/model:tag,ProductOwner", "local,other/model@q4,SoftwareEngineer",
            "local,other/model@q4,ProductOwner",
        ]
        assert lookups.read_text().splitlines() == ["local"] * 5
        assert not (tmp_path / "github.jsonl").exists()
        browser.close()


@pytest.mark.parametrize("local_server", [{"provider": "local"}], indirect=True)
def test_local_response_limit_survives_stop_revision_failure_and_refresh(local_server, tmp_path):
    url, outputs = local_server
    gate = tmp_path / "continue"
    failure = tmp_path / "fail-engineer"
    empty_catalog = tmp_path / "empty-model-list"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        try:
            page = browser.new_page()
            open_workspace(page, url)
            limit = page.get_by_role("combobox", name="Local response limit", exact=True, disabled=False)
            locked_limit = page.get_by_role("combobox", name="Local response limit", exact=True, disabled=True)

            def check_active_limit(value):
                # During a refresh, both the old and new dropdown can be enabled.
                expect(locked_limit).to_have_count(0)
                expect(limit).to_have_count(1)
                expect(limit).to_have_value(value)

            expect(limit).to_have_value("3,000 tokens", timeout=30000)
            select_choice(page, "Local response limit", "6,000 tokens")
            select_choice(page, "Local model", "namespace/model:tag")
            # Switching between the dropdown and manual input makes each refresh observable.
            empty_catalog.touch()
            page.get_by_role("button", name="Refresh models").click()
            expect(page.get_by_role("textbox", name="Local model ID", exact=True)).to_have_value("namespace/model:tag")
            check_active_limit("6,000 tokens")
            page.get_by_role("textbox", name="Project brief").fill("Build a calculator.")
            page.get_by_role("button", name="Start workflow").click()
            expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
            expect(limit).to_have_count(0)
            expect(locked_limit).to_have_value("6,000 tokens")
            page.get_by_role("button", name="Stop workflow").click()
            expect(page.get_by_text("Stopping the active request.", exact=False)).to_be_visible()
            gate.touch()
            expect(page.get_by_text("Stopped. You can edit the request and start again.", exact=True)).to_be_visible(timeout=30000)
            check_active_limit("6,000 tokens")

            page.get_by_role("button", name="Start workflow").click()
            expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible(timeout=30000)
            check_active_limit("6,000 tokens")
            empty_catalog.unlink()
            page.get_by_role("button", name="Refresh models").click()
            expect(page.get_by_role("combobox", name="Local model", exact=True)).to_have_value("namespace/model:tag")
            expect(page.get_by_role("textbox", name="Local model ID", exact=True)).to_have_count(0)
            check_active_limit("6,000 tokens")
            gate.unlink()
            failure.touch()
            # Refresh replaces the adjacent model input and can move the menu
            # during a pointer click. Open it from the focused combobox.
            limit.press("ArrowDown")
            page.get_by_role("option", name="3,000 tokens", exact=True).click()
            check_active_limit("3,000 tokens")
            feedback = page.get_by_role("textbox", name="What should change?")
            feedback.fill("Add a Clear button.")
            page.get_by_role("button", name="Request changes").click()
            expect(page.get_by_text("Software Engineer is revising index.html", exact=False)).to_be_visible()
            expect(limit).to_have_count(0)
            expect(locked_limit).to_have_value("3,000 tokens")
            gate.touch()
            expect(page.get_by_text("The test provider interrupted this revision.", exact=True)).to_be_visible(timeout=30000)
            expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible()
            check_active_limit("3,000 tokens")
            expect(feedback).to_have_value("Add a Clear button.")
            failure.unlink()
            page.get_by_role("button", name="Request changes").click()
            expect(page.get_by_text("Draft 2 · index.html", exact=True)).to_be_visible(timeout=30000)
            check_active_limit("3,000 tokens")
            assert (tmp_path / "response-limits.txt").read_text().splitlines() == ["6000"] * 5 + ["3000"] * 3
            discard = page.get_by_role("button", name="Discard draft", exact=True, disabled=False)
            expect(discard).to_have_count(1)
            discard.click()
            expect(page.get_by_text("Draft discarded", exact=True)).to_be_visible()
            page.get_by_role("button", name="Start another request").click()
            check_active_limit("3,000 tokens")
            assert not outputs.exists()
        finally:
            browser.close()


def test_provider_models_default_only_when_listed(local_server, tmp_path):
    url, _ = local_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        expect(page.get_by_role("combobox", name="OpenAI model", exact=True)).to_be_enabled(timeout=30000)
        expect(page.get_by_role("combobox", name="OpenAI model", exact=True)).to_have_value("gpt-5.4-mini")
        assert (tmp_path / "model-lookups.txt").read_text().splitlines() == ["openai"]
        page.get_by_role("button", name="Rerun test session").click()
        expect(page.get_by_text("Test session reran.", exact=True)).to_be_visible()
        assert (tmp_path / "model-lookups.txt").read_text().splitlines() == ["openai"]
        assert not (tmp_path / "calls.txt").exists()

        model_failure = tmp_path / "model-list-failure"
        model_failure.touch()
        page.get_by_role("button", name="Refresh models").click()
        expect(page.get_by_text("The model list is temporarily unavailable.", exact=True)).to_be_visible()
        fallback = page.get_by_role("textbox", name="OpenAI model ID", exact=True)
        expect(fallback).to_be_editable()
        fallback.fill("calculator-test")
        expect(page.get_by_role("button", name="Start workflow")).to_be_enabled()
        model_failure.unlink()
        page.get_by_role("button", name="Refresh models").click()
        expect(page.get_by_role("combobox", name="OpenAI model", exact=True)).to_be_enabled()
        select_model(page, "calculator-test")
        expect(page.get_by_role("combobox", name="OpenAI model", exact=True)).to_have_value("calculator-test")

        (tmp_path / "models-without-default").touch()
        fresh_page = browser.new_page()
        open_workspace(fresh_page, url)
        expect(fresh_page.get_by_role("combobox", name="OpenAI model", exact=True)).to_be_enabled(timeout=30000)
        expect(fresh_page.get_by_role("combobox", name="OpenAI model", exact=True)).to_have_value("")
        fresh_page.get_by_role("textbox", name="Project brief").fill("Build a calculator.")
        fresh_page.get_by_role("button", name="Start workflow").click()
        expect(fresh_page.get_by_text("Choose a model.", exact=True)).to_be_visible()
        select_model(fresh_page, "calculator-test")
        expect(fresh_page.get_by_role("combobox", name="OpenAI model", exact=True)).to_have_value("calculator-test")
        assert not (tmp_path / "calls.txt").exists()
        browser.close()


def test_selected_initial_call_limit_reaches_the_workflow(local_server, tmp_path):
    url, outputs = local_server
    gate = tmp_path / "continue"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        limit = page.get_by_role("spinbutton", name="Maximum calls for initial build")
        start = page.get_by_role("button", name="Start workflow")
        expect(limit).to_have_value("5", timeout=30000)
        page.get_by_role("textbox", name="Project brief").fill("Build a calculator.")
        select_model(page, "needs-revisions")
        limit.fill("3")
        start.click()
        expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
        expect(limit).to_be_disabled()
        expect(limit).to_have_value("3")
        gate.touch()
        expect(page.get_by_text("Review reached the 3-call limit. Last attempt: "
                                "The Product Owner requested changes to the latest draft.", exact=True)).to_be_visible(timeout=30000)
        expect(start).to_be_enabled()
        expect(limit).to_have_value("3")
        expected_roles = ["BusinessAnalyst", "SoftwareEngineer", "ProductOwner"]
        calls = tmp_path / "calls.txt"
        assert calls.read_text(encoding="utf-8").splitlines() == [
            f"openai,needs-revisions,{role}" for role in expected_roles
        ]

        gate.unlink()
        limit.fill("7")
        start.click()
        expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
        expect(limit).to_be_disabled()
        expect(limit).to_have_value("7")
        gate.touch()
        expect(page.get_by_text("Review reached the 7-call limit. Last attempt: "
                                "The Product Owner requested changes to the latest draft.", exact=True)).to_be_visible()
        expect(start).to_be_enabled()
        expect(limit).to_have_value("7")
        expected_roles += ["BusinessAnalyst"] + ["SoftwareEngineer", "ProductOwner"] * 3
        assert calls.read_text(encoding="utf-8").splitlines() == [
            f"openai,needs-revisions,{role}" for role in expected_roles
        ]
        expect(page.get_by_role("row").filter(has_text="1 · Initial build").get_by_role("cell").nth(2)).to_have_text("3")
        expect(page.get_by_role("row").filter(has_text="2 · Initial build").get_by_role("cell").nth(2)).to_have_text("7")
        expect(page.get_by_text("Total · 10 calls ·", exact=False)).to_be_visible()
        assert not list(outputs.rglob("index.html"))
        browser.close()


def test_double_click_starts_each_workflow_once(local_server, tmp_path):
    url, outputs = local_server
    gate = tmp_path / "continue"
    failure = tmp_path / "fail-engineer"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        brief = page.get_by_role("textbox", name="Project brief")
        model = page.get_by_role("combobox", name="OpenAI model", exact=True)
        start = page.get_by_role("button", name="Start workflow")
        request = "Build a calculator for adding two numbers."
        brief.fill(request)
        select_model(page, "calculator-test")
        start.dblclick()
        expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
        expect(brief).to_be_disabled()
        expect(brief).to_have_value(request)
        expect(model).to_be_disabled()
        expect(model).to_have_value("calculator-test")
        expect(page.get_by_role("combobox", name="Output format", exact=True)).to_be_disabled()
        expect(start).to_be_disabled()
        page.get_by_role("button", name="Rerun test session").click()
        expect(page.get_by_text("Test session reran.", exact=True)).to_be_visible()
        expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
        expect(start).to_be_disabled()
        gate.touch()
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible(timeout=30000)
        expect(model).to_have_value("calculator-test")

        gate.unlink()
        failure.touch()
        feedback = page.get_by_role("textbox", name="What should change?")
        revision_limit = page.get_by_role("spinbutton", name="Maximum calls for this change", exact=True, disabled=False)
        locked_revision_limit = page.get_by_role("spinbutton", name="Maximum calls for this change", exact=True, disabled=True)
        expect(revision_limit).to_have_value("2")
        revise = page.get_by_role("button", name="Request changes")
        approve = page.get_by_role("button", name="Approve and save")
        discard = page.get_by_role("button", name="Discard draft")
        feedback.fill("Add a Clear button.")
        select_model(page, "gpt-5.4-mini")
        revise.dblclick()
        expect(page.get_by_text("Software Engineer is revising index.html", exact=False)).to_be_visible()
        expect(feedback).to_be_disabled()
        expect(revision_limit).to_have_count(0)
        expect(locked_revision_limit).to_have_value("2")
        expect(model).to_be_disabled()
        expect(model).to_have_value("gpt-5.4-mini")
        expect(feedback).to_have_value("Add a Clear button.")
        for button in (revise, approve, discard):
            expect(button).to_be_disabled()
        gate.touch()
        expect(page.get_by_text("The test provider interrupted this revision.")).to_be_visible()
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible()
        expect(feedback).to_be_editable()
        expect(feedback).to_have_value("Add a Clear button.")
        expect(model).to_be_enabled()
        expect(model).to_have_value("gpt-5.4-mini")
        for button in (revise, approve, discard):
            expect(button).to_be_enabled()

        failure.unlink()
        review_failure = tmp_path / "reject-review"
        review_failure.touch()
        revision_limit.fill("4")
        revise.click()
        expect(page.get_by_text("Revision reached the 4-call limit", exact=False)).to_be_visible()
        expect(locked_revision_limit).to_have_count(0)
        expect(revision_limit).to_have_value("4")
        expect(feedback).to_have_value("Add a Clear button.")
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible()
        review_failure.unlink()
        revise.click()
        expect(page.get_by_text("Draft 2 · index.html", exact=True)).to_be_visible()
        expect(model).to_have_value("gpt-5.4-mini")
        calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
        roles = ["BusinessAnalyst", "SoftwareEngineer", "ProductOwner", "SoftwareEngineer",
                 "SoftwareEngineer", "ProductOwner", "SoftwareEngineer", "ProductOwner",
                 "SoftwareEngineer", "ProductOwner"]
        assert calls == [f"openai,calculator-test,{role}" for role in roles[:3]] + [
            f"openai,gpt-5.4-mini,{role}" for role in roles[3:]
        ]
        for label, count in (("1 · Initial build", "3"), ("2 · Change request", "1"),
                             ("3 · Change request", "4"), ("4 · Change request", "2")):
            row = page.get_by_role("row").filter(has_text=label)
            expected_model = "calculator-test" if label == "1 · Initial build" else "gpt-5.4-mini"
            expect(row.get_by_role("cell").nth(1)).to_have_text(f"OpenAI · {expected_model}")
            expect(row.get_by_role("cell").nth(2)).to_have_text(count)
        expect(page.get_by_text("Total · 10 calls ·", exact=False)).to_be_visible()
        assert not list(outputs.rglob("index.html"))
        browser.close()


def test_revision_model_lookup_fallback_and_refresh_preserve_current_model(local_server, tmp_path):
    url, _ = local_server
    (tmp_path / "continue").touch()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        page.get_by_role("textbox", name="Project brief").fill("Build a calculator.")
        select_model(page, "calculator-test")
        page.get_by_role("button", name="Start workflow").click()
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible(timeout=30000)
        expect(page.get_by_role("combobox", name="OpenAI model", exact=True)).to_have_value("calculator-test")

        failure = tmp_path / "model-list-failure"
        failure.touch()
        page.get_by_role("button", name="Refresh models").click()
        expect(page.get_by_text("The model list is temporarily unavailable.", exact=True)).to_be_visible()
        model = page.get_by_role("textbox", name="OpenAI model ID", exact=True)
        expect(model).to_have_value("calculator-test")
        page.get_by_role("textbox", name="What should change?").fill("Add a Clear button.")
        model.fill("")
        page.get_by_role("button", name="Request changes").click()
        expect(page.get_by_text("Enter a model or deployment name.", exact=True)).to_be_visible()
        calls = tmp_path / "calls.txt"
        assert len(calls.read_text(encoding="utf-8").splitlines()) == 3
        model.fill("gpt-5.4-mini")
        page.get_by_role("button", name="Request changes").click()
        expect(page.get_by_text("Draft 2 · index.html", exact=True)).to_be_visible()
        expect(model).to_have_value("gpt-5.4-mini")

        failure.unlink()
        (tmp_path / "models-without-default").touch()
        page.get_by_role("button", name="Refresh models").click()
        expect(page.get_by_role("combobox", name="OpenAI model", exact=True)).to_have_value("gpt-5.4-mini")
        expect(page.get_by_text("current draft's model is not in the latest list", exact=False)).to_be_visible()
        assert calls.read_text(encoding="utf-8").splitlines() == [
            "openai,calculator-test,BusinessAnalyst", "openai,calculator-test,SoftwareEngineer",
            "openai,calculator-test,ProductOwner", "openai,gpt-5.4-mini,SoftwareEngineer",
            "openai,gpt-5.4-mini,ProductOwner",
        ]
        browser.close()


@pytest.mark.parametrize("local_server", [{"provider": "azure"}], indirect=True, ids=["azure"])
def test_revision_can_change_azure_deployment(local_server, tmp_path):
    url, _ = local_server
    gate = tmp_path / "continue"
    gate.touch()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        model = page.get_by_role("textbox", name="Azure deployment name", exact=True)
        model.fill("calculator-test")
        page.get_by_role("textbox", name="Project brief").fill("Build a calculator.")
        page.get_by_role("button", name="Start workflow").click()
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible(timeout=30000)
        expect(model).to_have_value("calculator-test")
        gate.unlink()
        model.fill("revision-deployment")
        page.get_by_role("textbox", name="What should change?").fill("Add a Clear button.")
        page.get_by_role("button", name="Request changes").click()
        expect(page.get_by_text("Software Engineer is revising index.html", exact=False)).to_be_visible()
        expect(model).to_be_disabled()
        expect(model).to_have_value("revision-deployment")
        gate.touch()
        expect(page.get_by_text("Draft 2 · index.html", exact=True)).to_be_visible()
        expect(model).to_be_editable()
        expect(model).to_have_value("revision-deployment")
        row = page.get_by_role("row").filter(has_text="2 · Change request")
        expect(row.get_by_role("cell").nth(1)).to_have_text("Azure OpenAI · revision-deployment")
        assert (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines() == [
            "azure,calculator-test,BusinessAnalyst", "azure,calculator-test,SoftwareEngineer",
            "azure,calculator-test,ProductOwner", "azure,revision-deployment,SoftwareEngineer",
            "azure,revision-deployment,ProductOwner",
        ]
        assert not (tmp_path / "model-lookups.txt").exists()
        browser.close()


def test_stop_waits_for_active_response_and_preserves_reviewed_draft(local_server, tmp_path):
    url, outputs = local_server
    gate = tmp_path / "continue"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        brief = page.get_by_role("textbox", name="Project brief")
        name = page.get_by_role("textbox", name="Project name", exact=False)
        start = page.get_by_role("button", name="Start workflow")
        name.fill("Stopped Calculator")
        brief.fill("Build a calculator for adding two numbers.")
        select_model(page, "calculator-test")
        start.click()
        expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
        stop = page.get_by_role("button", name="Stop workflow", exact=True)
        stop.click()
        expect(stop).to_be_disabled()
        expect(start).to_be_disabled()
        expect(brief).to_be_disabled()
        expect(name).to_be_disabled()
        gate.touch()
        expect(start).to_be_enabled(timeout=30000)
        expect(brief).to_be_editable()
        expect(name).to_have_value("Stopped Calculator")
        first = page.get_by_role("row").filter(has_text="1 · Initial build")
        expect(first.get_by_role("cell").nth(2)).to_have_text("2")
        expect(first.get_by_role("cell").last).to_have_text("Stopped")
        calls = tmp_path / "calls.txt"
        assert calls.read_text(encoding="utf-8").splitlines() == [
            "openai,calculator-test,BusinessAnalyst", "openai,calculator-test,SoftwareEngineer",
        ]
        assert not list(outputs.rglob("*"))

        start.click()
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible()
        gate.unlink()
        feedback = page.get_by_role("textbox", name="What should change?")
        revise = page.get_by_role("button", name="Request changes")
        approve = page.get_by_role("button", name="Approve and save")
        feedback.fill("Add a Clear button.")
        preview = page.get_by_role("switch", name="Preview layout")
        frame = page.locator('iframe[title="Static draft preview"]')
        preview.press("Space")
        expect(frame).to_be_visible()
        expect(feedback).to_have_value("Add a Clear button.")
        select_model(page, "gpt-5.4-mini")
        revise.click()
        expect(page.get_by_text("Software Engineer is revising index.html", exact=False)).to_be_visible()
        expect(frame).to_have_count(0)
        stop.click()
        expect(stop).to_be_disabled()
        expect(feedback).to_be_disabled()
        model = page.get_by_role("combobox", name="OpenAI model", exact=True)
        expect(model).to_be_disabled()
        expect(revise).to_be_disabled()
        expect(approve).to_be_disabled()
        gate.touch()
        expect(approve).to_be_enabled(timeout=30000)
        expect(preview).not_to_be_checked()
        expect(frame).to_have_count(0)
        expect(feedback).to_have_value("Add a Clear button.")
        expect(model).to_be_enabled()
        expect(model).to_have_value("gpt-5.4-mini")
        expect(page.get_by_text("Draft 1 · index.html", exact=True)).to_be_visible()
        third = page.get_by_role("row").filter(has_text="3 · Change request")
        expect(third.get_by_role("cell").nth(1)).to_have_text("OpenAI · gpt-5.4-mini")
        expect(third.get_by_role("cell").nth(2)).to_have_text("1")
        expect(third.get_by_role("cell").last).to_have_text("Stopped")
        expected = ["BusinessAnalyst", "SoftwareEngineer", "BusinessAnalyst", "SoftwareEngineer", "ProductOwner"]
        assert calls.read_text(encoding="utf-8").splitlines() == [
            f"openai,calculator-test,{role}" for role in expected
        ] + ["openai,gpt-5.4-mini,SoftwareEngineer"]
        assert not list(outputs.rglob("*"))
        approve.click()
        expect(page.get_by_text("Approved and saved", exact=True)).to_be_visible()
        saved, = outputs.rglob("index.html")
        assert saved.read_text(encoding="utf-8") == CALCULATOR
        browser.close()


def test_source_bundle_review_revise_and_download(local_server, tmp_path):
    url, outputs = local_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        open_workspace(page, url)
        output = page.get_by_role("combobox", name="Output format", exact=True)
        expect(output).to_have_value("HTML app", timeout=30000)
        select_choice(page, "Output format", "Source bundle (ZIP)")
        page.get_by_role("textbox", name="Project name", exact=False).fill("Greeting App")
        page.get_by_role("textbox", name="Project brief").fill("Build a small Python greeting app.")
        select_model(page, "source-test")
        (tmp_path / "continue").touch()
        page.get_by_role("button", name="Start workflow").click()
        expect(page.get_by_text("Draft 1 · source bundle", exact=True)).to_be_visible(timeout=30000)
        expect(page.get_by_text("Run this project separately", exact=False)).to_be_visible()
        expect(page.get_by_role("switch", name="Preview layout")).to_have_count(0)
        expect(page.locator('iframe[title="Static draft preview"]')).to_have_count(0)
        expect(page.get_by_role("button", name="Download source bundle")).to_have_count(0)
        files = page.get_by_role("combobox", name="Source file", exact=True)
        expect(files).to_have_value("README.md")
        expect(page.locator("code").filter(has_text="Requires Python 3.11")).to_be_visible()
        select_choice(page, "Source file", "main.py")
        expect(page.locator("code").filter(has_text=SOURCE_FILES["main.py"].strip())).to_be_visible()
        assert not list(outputs.rglob("*"))

        page.get_by_role("textbox", name="What should change?").fill("Change the greeting to Hello, world!")
        page.get_by_role("button", name="Request changes").click()
        expect(page.get_by_text("Draft 2 · source bundle", exact=True)).to_be_visible()
        expect(page.get_by_role("switch", name="Preview layout")).to_have_count(0)
        assert not list(outputs.rglob("*"))
        # Streamlit can briefly retain the previous form during a refresh.
        approve = page.get_by_role("button", name="Approve and save", exact=True, disabled=False)
        expect(approve).to_have_count(1)
        approve.click()
        expect(page.get_by_text("Approved and saved", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Download HTML app")).to_have_count(0)
        with page.expect_download() as downloaded:
            page.get_by_text("Download source bundle", exact=True).click()
        assert downloaded.value.suggested_filename == "greeting-app.zip"
        destination = tmp_path / "downloaded-source.zip"
        downloaded.value.save_as(destination)
        saved, = outputs.rglob("source.zip")
        assert saved.parent.name.startswith("greeting-app-")
        assert saved.read_bytes() == destination.read_bytes()
        with ZipFile(destination) as bundle:
            assert set(bundle.namelist()) == set(REVISED_SOURCE_FILES)
            for path, content in REVISED_SOURCE_FILES.items():
                assert bundle.read(path).decode("utf-8") == content
        assert not list(outputs.rglob("main.py"))
        assert not list(outputs.rglob("index.html"))
        assert not (tmp_path / "github.jsonl").exists()
        roles = ["BusinessAnalyst", "SoftwareEngineer", "ProductOwner", "SoftwareEngineer", "ProductOwner"]
        assert (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines() == [
            f"openai,source-test,{role}" for role in roles
        ]
        browser.close()


def test_review_approve_and_download(local_server, tmp_path):
    url, outputs = local_server
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        page = browser.new_page()
        github_log = tmp_path / "github.jsonl"
        unexpected_origins = set()

        def local_only(route):
            parts = urlsplit(route.request.url)
            if parts.scheme in {"http", "https"} and not route.request.url.startswith(url + "/"):
                unexpected_origins.add(f"{parts.scheme}://{parts.hostname}")
                route.abort()
            else:
                route.continue_()

        page.route("**/*", local_only)
        open_workspace(page, url)
        expect(page.get_by_role("heading", name="Multi-Agent App Builder")).to_be_visible(timeout=30000)
        expect(page.get_by_text("Using OpenAI", exact=True)).to_be_visible()
        model = page.get_by_role("combobox", name="OpenAI model", exact=True)
        brief = page.get_by_role("textbox", name="Project brief")

        expect(brief).to_have_value("")
        page.get_by_role("button", name="Start workflow").click()
        expect(page.get_by_text("Describe what you want the app to do.")).to_be_visible()
        assert not (tmp_path / "calls.txt").exists()
        select_model(page, "unavailable")
        expect(page.get_by_role("button", name="Start workflow")).to_be_visible()
        assert not (tmp_path / "calls.txt").exists()
        brief.fill("Build a calculator for adding two numbers.")
        page.get_by_role("button", name="Start workflow").click()
        expect(page.get_by_text("The requested deployment is unavailable.")).to_be_visible(timeout=30000)
        expect(brief).to_have_value("Build a calculator for adding two numbers.")
        expect(model).to_have_value("unavailable")
        expect(brief).to_be_editable()
        expect(model).to_be_enabled()
        expect(page.get_by_role("button", name="Start workflow")).to_be_enabled()

        def submit():
            select_model(page, "calculator-test")
            page.get_by_role("textbox", name="Project name", exact=False).fill("Decimal Calculator")
            brief.fill("Build a calculator for adding two numbers.")
            page.get_by_role("button", name="Start workflow").click()

        submit()
        expect(page.get_by_text("Software Engineer is building index.html", exact=False)).to_be_visible()
        expect(page.get_by_text("Plan: add two numbers, allow negatives, show the sum. Estimate: one day.")).to_be_visible()
        (tmp_path / "continue").touch()
        expect(page.get_by_role("heading", name="Review draft")).to_be_visible()
        outer = 'iframe[title="Static draft preview"]'
        draft = page.frame_locator(outer).frame_locator('iframe[title="Draft app"]')
        expect(page.get_by_text("simplified layout without running scripts", exact=False)).to_be_visible()
        preview = page.get_by_role("switch", name="Preview layout", disabled=False)
        expect(page.locator(outer)).to_have_count(0)
        preview.press("Space")
        expect(draft.locator("main")).to_contain_text("First number")
        expect(draft.locator("main")).to_contain_text("Add")
        expect(draft.locator("main")).not_to_contain_text("Clear")
        expect(draft.locator("script, input, button, form, a, iframe")).to_have_count(0)
        expect(page.get_by_text("Download HTML app", exact=True)).to_have_count(0)
        expect(page.get_by_text("Publish to this destination", exact=True)).to_have_count(0)
        assert not list(outputs.rglob("index.html"))
        assert not github_log.exists()
        discard = page.get_by_role("button", name="Discard draft", exact=True, disabled=False)
        expect(discard).to_have_count(1)
        click_visible(discard)
        expect(page.get_by_text("Draft discarded", exact=True)).to_be_visible()
        assert not list(outputs.rglob("index.html"))
        assert not github_log.exists()
        page.get_by_role("button", name="Start another request").click()
        submit()
        page.get_by_role("textbox", name="What should change?").fill("Add a Clear button.")
        page.get_by_role("button", name="Request changes").click()
        expect(page.get_by_text("Draft 2 · index.html", exact=True)).to_be_visible()
        expect(page.locator(outer)).to_have_count(0)
        assert not list(outputs.rglob("index.html"))
        assert not github_log.exists()
        expect(preview).to_have_count(1)
        preview.press("Space")
        expect(draft.locator("main")).to_contain_text("Clear")
        expect(draft.locator("script, input, button, form, a, iframe")).to_have_count(0)
        approve = page.get_by_role("button", name="Approve and save", exact=True, disabled=False)
        expect(approve).to_have_count(1)
        click_visible(approve)
        expect(page.get_by_text("Approved and saved", exact=True)).to_be_visible()
        expect(page.get_by_text("Open the downloaded", exact=False)).to_be_visible()
        with page.expect_download() as download_info:
            page.get_by_text("Download HTML app", exact=True).click()
        download = download_info.value
        assert download.suggested_filename == "decimal-calculator.html"
        downloaded = tmp_path / "downloaded.html"
        download.save_as(downloaded)
        artifact, = outputs.rglob("index.html")
        assert artifact.parent.name.startswith("decimal-calculator-")
        assert downloaded.read_bytes() == artifact.read_bytes() == REVISED_CALCULATOR.encode("utf-8")
        with page.expect_download() as transcript_info:
            page.get_by_text("Download transcript", exact=True).click()
        assert transcript_info.value.suggested_filename == "decimal-calculator-transcript.txt"
        transcript = tmp_path / "transcript.txt"
        transcript_info.value.save_as(transcript)
        transcript_text = transcript.read_text(encoding="utf-8")
        assert "READY FOR USER APPROVAL" in transcript_text
        assert "Build a calculator for adding two numbers." in transcript_text
        assert "Add a Clear button." in transcript_text
        assert not github_log.exists()
        expect(page.get_by_text("example/capstone-test · capstone-artifacts", exact=False)).to_be_visible()
        page.get_by_role("button", name="Publish to this destination").click()
        artifact_path = f"generated/{artifact.parent.name.rsplit('-', 1)[-1]}/index.html"
        receipt = f"https://github.com/example/capstone-test/blob/capstone-artifacts/{artifact_path}"
        expect(page.get_by_text(receipt, exact=True)).to_be_visible()
        calls = [json.loads(line) for line in github_log.read_text().splitlines()]
        query = calls[0]
        write, = [call for call in calls if call["body"]]
        assert write["body"]["author"] == write["body"]["committer"] == {
            "name": "release-fixture", "email": "release-fixture@users.noreply.github.com",
        }
        assert any("/git/commits/" in call["path"] for call in calls)
        assert query == {"path": "repos/example/capstone-test", "body": None}
        assert write["path"] == f"repos/example/capstone-test/contents/{artifact_path}"
        assert write["body"]["branch"] == "capstone-artifacts"
        assert base64.b64decode(write["body"]["content"]) == downloaded.read_bytes()
        # Only execute our known test fixture, in a separate local document.
        page.goto(downloaded.as_uri())
        page.get_by_label("First number").fill("5")
        page.get_by_label("Second number").fill("-2")
        page.get_by_role("button", name="Add").click()
        expect(page.locator("output")).to_have_text("3")
        roles = ["BusinessAnalyst", "SoftwareEngineer", "ProductOwner"]
        calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
        assert calls == ["openai,unavailable,BusinessAnalyst"] + [
            f"openai,calculator-test,{role}" for role in [*roles, *roles, "SoftwareEngineer", "ProductOwner"]
        ]
        assert not unexpected_origins, f"Unexpected browser network destinations: {unexpected_origins}"
        browser.close()
