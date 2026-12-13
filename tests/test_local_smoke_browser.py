"""Exercise the smoke harness with handwritten HTML, never live model responses."""

import os

import pytest

from capstone.local_smoke import check_preview


CALCULATOR = """<!doctype html><html><body>
<input type="number" step="any" id="first"><input type="number" step="any" id="second">
<button id="add">Add</button><output id="result"></output>
<script>document.body.textContent = "Unexpected execution";</script>
</body></html>"""
REVISION = CALCULATOR.replace("</body>", '<button id="clear">Clear</button></body>')


@pytest.mark.parametrize(("source", "clear", "expected"), [
    ("", False, ""),  # Browser dependency preflight, no model connection.
    (CALCULATOR, False, ""),
    (REVISION, True, ""),
    (CALCULATOR.replace('id="add"', 'id="wrong"'), False, "Required calculator controls"),
    (CALCULATOR, True, "Required calculator controls"),
    (REVISION.replace(">Clear<", ">Reset<"), True, "static preview"),
])
def test_preview_checks_structure_and_sanitized_layout_without_echoing_source(source, clear, expected):
    browser = os.getenv("CAPSTONE_BROWSER_CHANNEL") or "chromium"
    error = check_preview(source, clear=clear, browser=browser)
    if expected:
        assert expected in error
    else:
        assert error == ""
    assert "<html>" not in error
