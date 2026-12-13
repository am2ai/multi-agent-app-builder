import os
from base64 import b64decode
from html import unescape
from unittest.mock import patch

import pytest
from playwright.sync_api import expect, sync_playwright

from capstone import preview


def _documents(url):
    prefix, encoded = url.split(",", 1)
    assert prefix == "data:text/html;charset=utf-8;base64"
    wrapper = b64decode(encoded, validate=True).decode()
    document = unescape(wrapper.split('srcdoc="', 1)[1].split('"', 1)[0])
    return wrapper, document


def test_render_preview_uses_only_static_layout_and_trusted_styles():
    draft = """<!doctype html><html><head><title>Hidden</title>
        <style>body { display:none }</style></head><body class="from-source">
        <h1 style="color:red" onclick="ignored()">Total &amp; tax</h1>
        <form action="/submit"><label>Amount<input value="private"></label>
        <button formaction="/send">Calculate</button><output>0</output></form>
        <p>&lt;em&gt;plain text&lt;/em&gt;</p></body></html>"""
    with patch.object(preview.st, "iframe") as iframe:
        preview.render_preview(draft)
    iframe.assert_called_once_with(preview.preview_url(draft), height=440, alt="Static draft preview")
    wrapper, document = _documents(iframe.call_args.args[0])
    assert '<iframe title="Draft app" sandbox="" referrerpolicy="no-referrer"' in wrapper
    for markup in (wrapper, document):
        assert "default-src 'none'" in markup
        assert "script-src 'none'" in markup
        assert "style-src 'sha256-" in markup
        assert "unsafe-inline" not in markup
        assert "allow-scripts" not in markup
        assert "<script" not in markup
        assert markup.count("<style>") == 1
    assert "<h1>Total &amp; tax</h1>" in document
    assert '<span class="field">Input</span>' in document
    assert '<span class="button">Calculate</span>' in document
    assert '<span class="output">0</span>' in document
    assert "<p>&lt;em&gt;plain text&lt;/em&gt;</p>" in document
    for text in ("Hidden", "display:none", "from-source", "color:red", "ignored", "/submit",
                 "private", "/send", "<form", "<iframe", "<input", "<button"):
        assert text not in document


@pytest.mark.parametrize("source", [
    "x" * (preview._MAX_SOURCE + 1),
    "<br>" * (preview._MAX_ELEMENTS + 1),
    "<div>" * (preview._MAX_DEPTH + 1),
    "<svg>" * (preview._MAX_DEPTH + 1),
])
def test_excessive_drafts_fail_closed(source):
    _, document = _documents(preview.preview_url("<p>Partial draft</p>" + source))
    assert "Static preview unavailable" in document
    assert "Partial draft" not in document


def test_non_layout_content_and_malformed_drafts_are_inert():
    assert preview._static_layout("<script>ignored()</script>") == "<p>No static layout to show.</p>"
    assert preview._static_layout("<div><h2>Draft") == "<div><h2>Draft</h2></div>"
    assert preview._static_layout('<custom onload="ignored()">A & B</custom>') == "A &amp; B"
    assert preview._static_layout('<a href="/go"><strong>Read</strong></a>') == "<strong>Read</strong>"


def test_static_preview_renders_without_active_content_or_network():
    attempted_requests = []
    draft = """<html><head>
        <base href="https://request.invalid/">
        <meta http-equiv="refresh" content="0; url=https://request.invalid/redirect">
        <link rel="stylesheet" href="https://request.invalid/style">
        <style>p { display:none }</style></head>
        <body onload="document.body.textContent='Executed'">
        <h1>Calculator</h1><form><input><button>Add</button></form>
        <p id="original" style="display:none">Ready</p>
        <a href="https://request.invalid/page">Details</a>
        <iframe src="https://request.invalid/frame"></iframe>
        <img src="https://request.invalid/image">
        <svg><text>Foreign content</text></svg>
        <script>document.body.textContent = "Executed";</script>
        <p>&lt;img src=&quot;example&quot;&gt;</p></body></html>"""

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("CAPSTONE_BROWSER_CHANNEL"))
        context = browser.new_context()

        def block_request(route):
            attempted_requests.append(route.request.resource_type)
            route.abort()

        context.route("**/*", block_request)
        page = context.new_page()
        page.set_content("<title>Workspace</title><iframe></iframe>")
        page.locator("iframe").evaluate("(element, url) => element.src = url", preview.preview_url(draft))
        wrapper = page.frame_locator("iframe")
        inner = wrapper.locator('iframe[title="Draft app"]')
        expect(inner).to_have_attribute("sandbox", "")
        app = wrapper.frame_locator('iframe[title="Draft app"]')
        layout = app.get_by_role("main", name="Static draft layout")
        expect(layout.get_by_role("heading", name="Calculator")).to_be_visible()
        expect(layout.get_by_text("Ready", exact=True)).to_be_visible()
        expect(layout.get_by_text("Add", exact=True)).to_have_css("display", "inline-block")
        expect(layout.get_by_text('<img src="example">', exact=True)).to_be_visible()
        expect(layout).to_contain_text("Details")
        expect(layout).not_to_contain_text("Foreign content")
        expect(app.locator(
            "script, form, input, button, a, iframe, img, svg, link, base, [src], [href], "
            "[style], [onload], [onclick], [id], meta[http-equiv=refresh]"
        )).to_have_count(0)
        assert "request.invalid" not in app.locator("html").inner_html()
        assert page.title() == "Workspace"
        assert not attempted_requests
        browser.close()
