"""Show a bounded, non-interactive layout of an untrusted HTML draft."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from html.parser import HTMLParser

import streamlit as st


_MAX_SOURCE = 64_000
_MAX_ELEMENTS = 1_000
_MAX_DEPTH = 32

# Only these constant fragments can become markup. Never copy source attributes,
# CSS, URLs, scripts or embedded documents into the preview.
_LAYOUT = {
    tag: (f"<{tag}>", f"</{tag}>")
    for tag in (
        "article section header footer div p span h1 h2 h3 h4 h5 h6 ul ol li "
        "strong b em i small pre code blockquote table thead tbody tr th td"
    ).split()
}
_LAYOUT.update({
    "main": ("<div>", "</div>"),
    "form": ("<div>", "</div>"),
    "label": ("<span>", "</span>"),
    "button": ('<span class="button">', "</span>"),
    "output": ('<span class="output">', "</span>"),
})
_MARKERS = {"br": "<br>", "hr": "<hr>", "input": '<span class="field">Input</span>'}
_OMIT_CONTENT = {
    "head", "title", "script", "style", "template", "noscript", "iframe", "object",
    "svg", "math", "canvas", "audio", "video", "textarea", "xmp", "noembed",
}


class _Layout(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.open_tags = []
        self.omitted = []
        self.elements = 0

    def handle_starttag(self, tag, attrs):
        self.elements += 1
        if self.elements > _MAX_ELEMENTS:
            raise ValueError("Too many elements")
        if tag in _OMIT_CONTENT:
            self.omitted.append(tag)
        elif not self.omitted:
            if tag in _LAYOUT:
                start, end = _LAYOUT[tag]
                self.parts.append(start)
                self.open_tags.append((tag, end))
            elif tag in _MARKERS:
                self.parts.append(_MARKERS[tag])
        if len(self.open_tags) + len(self.omitted) > _MAX_DEPTH:
            raise ValueError("Layout too deep")

    def handle_endtag(self, tag):
        if self.omitted:
            if tag == self.omitted[-1]:
                self.omitted.pop()
        elif self.open_tags and self.open_tags[-1][0] == tag:
            self.parts.append(self.open_tags.pop()[1])

    def handle_data(self, data):
        if not self.omitted:
            self.parts.append(escape(data, quote=False))


def _static_layout(source: str) -> str:
    unavailable = "<p>Static preview unavailable. Review the draft source instead.</p>"
    if len(source) > _MAX_SOURCE:
        return unavailable
    parser = _Layout()
    try:
        parser.feed(source)
        parser.close()
    except (ValueError, AssertionError):
        # Malformed declarations or a limit violation must never fall back to raw HTML.
        return unavailable
    parser.parts.extend(end for _, end in reversed(parser.open_tags))
    return "".join(parser.parts).strip() or "<p>No static layout to show.</p>"


_STYLE = """
body{margin:0;font:16px/1.5 system-ui,sans-serif;color:#192635;background:#fff}
iframe{width:100%;height:100vh;border:0;display:block}
main{padding:1rem;overflow-wrap:anywhere}
pre{white-space:pre-wrap}
table{border-collapse:collapse;table-layout:fixed;width:100%}
th,td{padding:.35rem;border:1px solid #b2c1cc}
.field,.button,.output{display:inline-block;margin:.2rem;padding:.25rem .7rem;border-radius:.25rem}
.field,.output{border:1px solid #8395a6;color:#445465}
.button{background:#dce8f2;font-weight:600}
"""
_STYLE_HASH = b64encode(sha256(_STYLE.encode()).digest()).decode("ascii")
_POLICY = (
    "default-src 'none'; script-src 'none'; frame-src 'none'; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'; "
    f"style-src 'sha256-{_STYLE_HASH}'"
)
_HEAD = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">'
    '<meta name="referrer" content="no-referrer">'
    f'<title>Static draft preview</title><style>{_STYLE}</style></head><body>'
)


def preview_url(source: str) -> str:
    layout = _static_layout(source)
    document = f'{_HEAD}<main aria-label="Static draft layout">{layout}</main></body></html>'
    wrapper = (
        f'{_HEAD}<iframe title="Draft app" sandbox="" referrerpolicy="no-referrer" '
        f'srcdoc="{escape(document, quote=True)}"></iframe></body></html>'
    )
    return "data:text/html;charset=utf-8;base64," + b64encode(wrapper.encode("utf-8", errors="replace")).decode("ascii")


def render_preview(source: str) -> None:
    st.iframe(preview_url(source), height=440, alt="Static draft preview")
