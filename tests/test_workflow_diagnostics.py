"""Failure feedback stays in memory and never releases or saves a draft."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from capstone.web_work import WebWork
from capstone.workflow import READY, revise_workflow, run_workflow
from test_workflow import CODE, HTML, SOURCE_CODE


MISSING_README = SOURCE_CODE.replace("README.md", "NOTES.md")
README_ERROR = "A source bundle needs a nonempty README.md with setup and run instructions."


def reviewed(kind):
    code = SOURCE_CODE if kind == "source" else CODE
    return run_workflow("Small app", Mock(side_effect=["Plan", code, READY]), output_kind=kind)


def failed_attempt(replies, *, kind="html", revision=False):
    provider = Mock(side_effect=replies if revision else ["Plan", *replies])
    if revision:
        previous = reviewed(kind)
        snapshot = (previous.html, previous.source_files.copy(), previous.messages.copy(), previous.id)
        with pytest.raises(ValueError) as failure:
            revise_workflow(previous, "Improve it", provider, max_calls=len(replies))
        assert (previous.html, previous.source_files, previous.messages, previous.id) == snapshot
        assert previous.status == "awaiting_approval"
        error = str(failure.value)
    else:
        run = run_workflow("Small app", provider, output_kind=kind, max_calls=len(replies) + 1)
        assert run.status == "failed" and not run.html and not run.source_files
        error = run.error
    assert provider.call_count == len(replies) + (not revision)
    assert "call limit" in error
    return error, provider


@pytest.mark.parametrize("revision", [False, True])
@pytest.mark.parametrize(("kind", "response", "reason"), [
    ("source", MISSING_README, README_ERROR),
    ("source", "```json\n{broken-json\n```", "valid JSON"),
    ("source", SOURCE_CODE.replace("main.py", "../private-generated-detail.py"), "safe relative paths"),
    ("html", HTML, "exactly one fenced html code block"),
    ("html", CODE + "\n" + CODE, "exactly one fenced html code block"),
    ("html", CODE.replace("</body>", ""), "opening and closing html, body and script tags"),
    ("html", CODE.replace("let total = 0;", ""), "nonempty inline JavaScript"),
])
def test_validation_reason_reaches_error_and_current_reviewer(kind, response, reason, revision):
    error, provider = failed_attempt([response, READY], kind=kind, revision=revision)
    assert "Output failed validation" in error and reason in error
    assert reason in provider.call_args_list[-1].args[1]
    assert "valid final verdict" not in error
    assert "private-generated-detail" not in error
    assert all("private-generated-detail" not in call.args[1] for call in provider.call_args_list)


@pytest.mark.parametrize("revision", [False, True])
def test_retry_feedback_targets_agents_and_clears_after_correction(revision):
    replies = [MISSING_README, "Review without a verdict", SOURCE_CODE,
               "Add a greeting.\nCHANGES REQUESTED", SOURCE_CODE, READY]
    provider = Mock(side_effect=replies if revision else ["Plan", *replies])
    events = []
    if revision:
        run = reviewed("source")
        revise_workflow(run, "Improve it", provider, events.append, max_calls=6)
        calls = provider.call_args_list
    else:
        run = run_workflow("Small app", provider, events.append, output_kind="source", max_calls=7)
        calls = provider.call_args_list[1:]
    assert run.status == "awaiting_approval" and run.source_files
    assert README_ERROR in calls[1].args[1]  # Current reviewer sees invalid output.
    assert README_ERROR in calls[2].args[1]  # Next engineer gets the precise reason.
    assert "format check" in calls[2].args[1]
    assert "Your previous review did not return a valid final verdict" in calls[3].args[1]
    assert "builder's format check failed" not in calls[3].args[1]
    assert README_ERROR not in calls[4].args[1]
    assert "previous response failed" not in calls[4].args[1]
    assert "Add a greeting." in calls[4].args[2][-1].content
    assert "Your previous review" not in calls[5].args[1]
    assert provider.call_count == (6 if revision else 7)
    assert all(message.role in {"User", "BusinessAnalyst", "SoftwareEngineer", "ProductOwner"} for message in events)


@pytest.mark.parametrize("revision", [False, True])
@pytest.mark.parametrize(("verdict", "reason"), [
    ("Fix the controls.\nCHANGES REQUESTED", "requested changes"),
    (READY + ".", "valid final verdict"),
    ("NOT READY FOR USER APPROVAL", "valid final verdict"),
    ('```json\n{"private-generated-detail": true}\n```', "valid final verdict"),
])
def test_review_rejection_and_invalid_verdict_are_distinct(verdict, reason, revision):
    error, _ = failed_attempt([CODE, verdict], revision=revision)
    assert reason in error
    assert "Output failed validation" not in error
    assert "private-generated-detail" not in error


def test_combined_failure_reports_both_reasons_without_echoing_generated_text():
    response = SOURCE_CODE.replace("main.py", "../private-generated-detail.py")
    error, _ = failed_attempt([response, "private-review-detail"], kind="source")
    assert "safe relative paths" in error and "valid final verdict" in error
    assert "private-generated-detail" not in error and "private-review-detail" not in error


def test_exhaustion_reports_only_the_latest_attempt():
    error, _ = failed_attempt([MISSING_README, "No verdict", SOURCE_CODE, "CHANGES REQUESTED"], kind="source")
    assert "requested changes" in error
    assert "README.md" not in error and "valid final verdict" not in error
    assert "Output failed validation" not in error


@pytest.mark.parametrize("revision", [False, True])
def test_web_worker_exposes_the_specific_failure_and_preserves_prior_draft(revision):
    previous = reviewed("source") if revision else None
    replies = [MISSING_README, READY] if revision else ["Plan", MISSING_README, READY]
    provider = Mock(side_effect=replies)
    work = WebWork()
    work.start(lambda *_: nullcontext(provider), "local", "fixture", "Improve it", previous,
               output_kind="source", max_calls=2 if revision else 3)
    work._thread.join(5)
    assert work.finished
    assert README_ERROR in (work.error if revision else work.result.error)
    assert work.calls == (2 if revision else 3)
    if previous:
        assert previous.status == "awaiting_approval" and previous.source_files
        assert work.result is None
