"""Streamlit test entry point with model completions and GitHub I/O kept offline."""

import base64
import hashlib
import os
import time
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import streamlit as st

from capstone.web import render


CALCULATOR = """<!doctype html>
<html lang="en"><head><title>Adding calculator</title></head><body>
<label>First number <input id="a" type="number"></label>
<label>Second number <input id="b" type="number"></label>
<button id="add">Add</button><output id="sum"></output>
<script>
document.querySelector('#add').onclick = () => {
  document.querySelector('#sum').textContent = Number(document.querySelector('#a').value)
    + Number(document.querySelector('#b').value);
};
</script></body></html>"""

REVISED_CALCULATOR = CALCULATOR.replace("<script>", """<button id="clear">Clear</button>
<script>
document.querySelector('#clear').onclick = () => {
  for (const input of document.querySelectorAll('input')) input.value = '';
  document.querySelector('#sum').textContent = '';
};""")

SOURCE_FILES = {
    "README.md": "# Greeting app\n\nRequires Python 3.11 or later. Run `python main.py` from this folder.\n",
    "main.py": "print('Hello')\n",
}
REVISED_SOURCE_FILES = {**SOURCE_FILES, "main.py": "print('Hello, world!')\n"}


def fixture_models(provider):
    directory = Path(os.environ["CAPSTONE_TEST_STATE"])
    with (directory / "model-lookups.txt").open("a", encoding="utf-8") as stream:
        stream.write(provider + "\n")
    if (directory / "model-list-failure").exists():
        raise ValueError("The model list is temporarily unavailable.")
    if (directory / "empty-model-list").exists():
        return []
    if provider == "local":
        return ["namespace/model:tag", "other/model@q4"]
    models = ["calculator-test", "unavailable", "needs-revisions", "source-test"]
    if not (directory / "models-without-default").exists():
        models.append("gpt-5.4-mini")
    return models


@contextmanager
def fixture_provider(provider, model, *, local_response_tokens=3000):
    directory = Path(os.environ["CAPSTONE_TEST_STATE"])

    def complete(role, instructions, messages):
        if provider == "local":
            with (directory / "response-limits.txt").open("a", encoding="utf-8") as stream:
                stream.write(f"{local_response_tokens}\n")
        with (directory / "calls.txt").open("a", encoding="utf-8") as stream:
            stream.write(f"{provider},{model},{role}\n")
        if model == "unavailable":
            raise ValueError("The requested deployment is unavailable.")
        if role == "BusinessAnalyst":
            if model == "source-test":
                return "Plan a Python greeting script with README setup and run instructions."
            return "Plan: add two numbers, allow negatives, show the sum. Estimate: one day."
        if role == "SoftwareEngineer":
            # The browser releases this turn after checking the in-progress UI.
            deadline = time.monotonic() + 30
            while not (directory / "continue").exists():
                if time.monotonic() > deadline:
                    raise ValueError("Timed out waiting for the browser.")
                time.sleep(0.05)
            if (directory / "fail-engineer").exists():
                raise ValueError("The test provider interrupted this revision.")
            if model == "source-test":
                changed = any("Change the greeting" in message.content for message in messages if message.role == "User")
                files = REVISED_SOURCE_FILES if changed else SOURCE_FILES
                bundle = {"files": [{"path": path, "content": content} for path, content in files.items()]}
                return f"```json\n{json.dumps(bundle)}\n```"
            feedback = any("Add a Clear button" in message.content for message in messages if message.role == "User")
            if feedback:
                assert any(CALCULATOR in message.content for message in messages if message.role == "SoftwareEngineer")
            document = REVISED_CALCULATOR if feedback else CALCULATOR
            return f"```html\n{document}\n```"
        assert role == "ProductOwner"
        if model == "needs-revisions" or (directory / "reject-review").exists():
            return "The requested controls still need work.\nCHANGES REQUESTED"
        if model == "source-test":
            return "Reviewed the source files and run instructions.\nREADY FOR USER APPROVAL"
        return "Reviewed the two inputs and their addition handler.\nREADY FOR USER APPROVAL"

    yield complete


def github_reply(path, body=None, *, many=False):
    directory = Path(os.environ["CAPSTONE_TEST_STATE"])
    log = directory / "github.jsonl"
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"path": path, "body": body}) + "\n")
    if path == "user":
        return {"login": "release-fixture", "id": 123}
    if path == "repos/example/capstone-test":
        return {"private": True, "visibility": "private", "archived": False, "id": 7001,
                "full_name": "example/capstone-test", "default_branch": "main"}
    sha = "a" * 40
    if body is not None:
        return {"commit": {"sha": sha}}
    writes = [r for r in map(json.loads, log.read_text().splitlines()) if r["body"]]
    if many:
        return [{"sha": sha}] if writes else []
    write, = writes
    payload = write["body"]
    if "/git/commits/" in path:
        return {"sha": sha, **{k: payload[k] for k in ("author", "committer", "message")}}
    data = base64.b64decode(payload["content"])
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
    return {"sha": sha, "files": [{"filename": write["path"].split("/contents/")[1],
                                   "status": "added", "sha": blob}]}


if __name__ == "__main__":
    with patch("capstone.publish._api", side_effect=github_reply):
        render(provider_factory=fixture_provider, model_loader=fixture_models)
    if st.button("Rerun test session"):
        st.text("Test session reran.")
