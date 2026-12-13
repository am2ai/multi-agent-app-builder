from contextlib import nullcontext
from threading import BoundedSemaphore, Event
from unittest.mock import Mock

import pytest

from capstone import web_work
from capstone.web_work import WebWork
from capstone.workflow import READY, WorkflowStopped, approve, revise_workflow, run_workflow
from test_workflow import CODE, HTML, SOURCE_CODE


@pytest.mark.parametrize("output_kind,code", [("html", CODE), ("source", SOURCE_CODE)])
@pytest.mark.parametrize("stop_at", ["BusinessAnalyst", "SoftwareEngineer", "ProductOwner"])
def test_stop_after_each_response_prevents_further_calls_and_approval(tmp_path, output_kind, code, stop_at):
    stop = Event()
    calls = []
    replies = {"BusinessAnalyst": "Plan", "SoftwareEngineer": code, "ProductOwner": READY}

    def complete(role, instructions, messages):
        calls.append(role)
        if role == stop_at:
            stop.set()
        return replies[role]

    run = run_workflow("Calculator", complete, output_kind=output_kind, should_stop=stop.is_set)
    assert run.status == "stopped"
    assert calls == list(replies)[:list(replies).index(stop_at) + 1]
    with pytest.raises(ValueError):
        approve(run, tmp_path)
    assert not list(tmp_path.iterdir())


def test_stop_before_first_call_uses_no_provider_requests():
    complete = Mock()
    run = run_workflow("Calculator", complete, should_stop=lambda: True)
    assert run.status == "stopped"
    complete.assert_not_called()


def test_requested_stop_is_honored_when_the_active_provider_call_fails():
    stop = Event()

    def complete(*_):
        stop.set()
        raise ValueError("The active request timed out")

    run = run_workflow("Calculator", complete, should_stop=stop.is_set)
    assert run.status == "stopped" and not run.error


@pytest.mark.parametrize("output_kind,code", [("html", CODE), ("source", SOURCE_CODE)])
@pytest.mark.parametrize("stop_at", ["SoftwareEngineer", "ProductOwner"])
def test_stopped_revision_keeps_the_previous_reviewed_project(output_kind, code, stop_at):
    run = run_workflow("Calculator", Mock(side_effect=["Plan", code, READY]),
                       output_kind=output_kind, name="Decimal Calculator")
    previous = (run.html, run.source_files.copy(), run.messages.copy(), run.id, run.name)
    stop = Event()
    calls = []

    def complete(role, instructions, messages):
        calls.append(role)
        if role == stop_at:
            stop.set()
        return code.replace("let total = 0", "let total = 1") if role == "SoftwareEngineer" else READY

    with pytest.raises(WorkflowStopped):
        revise_workflow(run, "Change it", complete, should_stop=stop.is_set)
    assert (run.html, run.source_files, run.messages, run.id, run.name) == previous
    assert run.status == "awaiting_approval"
    assert calls == (["SoftwareEngineer"] if stop_at == "SoftwareEngineer" else ["SoftwareEngineer", "ProductOwner"])


@pytest.mark.parametrize("revision", [False, True])
def test_worker_stop_is_idempotent_waits_for_current_response_and_keeps_controls_locked(revision, tmp_path):
    previous = run_workflow("Calculator", Mock(side_effect=["Plan", CODE, READY]), name="Calculator") if revision else None
    entered, release = Event(), Event()
    calls = []

    def complete(role, instructions, messages):
        calls.append(role)
        if role == "BusinessAnalyst":
            return "Plan"
        assert role == "SoftwareEngineer", "Stop must prevent the owner call"
        entered.set()
        assert release.wait(5), "Test did not release the held response"
        return CODE

    work = WebWork()
    assert not work.request_stop()
    work.start(lambda *_: nullcontext(complete), "openai", "test", "Change it" if revision else "Calculator", previous)
    try:
        assert entered.wait(5)
        assert work.request_stop()
        assert work.request_stop()
        assert work.stop_requested and not work.finished
        if previous:
            with pytest.raises(ValueError, match="in progress"):
                work.decide(approve, previous, tmp_path)
        # A second start cannot launch a concurrent request while stopping.
        work.start(lambda *_: nullcontext(complete), "openai", "test", "Duplicate")
    finally:
        release.set()
        work._thread.join(5)
    assert work.finished and work.stopped and work.error is None
    assert not work.request_stop()
    assert work.calls == len(calls) == (1 if revision else 2)
    if revision:
        assert work.result.html == previous.html == HTML
        assert work.result.status == previous.status == "awaiting_approval"
        assert work.result.messages == previous.messages
    else:
        assert work.result.status == "stopped"
    assert not list(tmp_path.iterdir())


def test_process_worker_limit_held_through_stop_and_reusable_after_exit(monkeypatch):
    monkeypatch.setattr(web_work, "_WORKER_SLOTS", BoundedSemaphore(1))
    entered, release = Event(), Event()

    def held(*_):
        entered.set()
        assert release.wait(5)
        return "Plan"

    active, waiting = WebWork(), WebWork()
    next_run = Mock(side_effect=["Plan", CODE, READY])
    active.start(lambda *_: nullcontext(held), "local", "fixture", "Calculator")
    try:
        assert entered.wait(5)
        for stopping in (False, True):
            if stopping:
                assert active.request_stop()
            with pytest.raises(ValueError, match="busy"):
                waiting.start(lambda *_: nullcontext(next_run), "local", "fixture", "Calculator")
            assert not waiting.started
            next_run.assert_not_called()
    finally:
        release.set()
        active._thread.join(5)
    assert active.finished and active.stopped
    waiting.start(lambda *_: nullcontext(next_run), "local", "fixture", "Calculator")
    waiting._thread.join(5)
    assert waiting.finished and waiting.result.status == "awaiting_approval"
    assert web_work._WORKER_SLOTS.acquire(blocking=False)
    web_work._WORKER_SLOTS.release()


def test_worker_limit_released_after_startup_and_provider_failures(monkeypatch):
    monkeypatch.setattr(web_work, "_WORKER_SLOTS", BoundedSemaphore(1))
    work = WebWork()
    fail = Mock(side_effect=ValueError("Provider unavailable"))
    with monkeypatch.context() as patch:
        patch.setattr(web_work.Thread, "start", Mock(side_effect=RuntimeError("Unavailable")))
        with pytest.raises(RuntimeError, match="Unavailable"):
            work.start(fail, "local", "fixture", "Calculator")
    assert not work.started
    fail.assert_not_called()
    work.start(fail, "local", "fixture", "Calculator")
    work._thread.join(5)
    assert work.finished and work.error == "Provider unavailable"
    assert web_work._WORKER_SLOTS.acquire(blocking=False)
    web_work._WORKER_SLOTS.release()


@pytest.mark.parametrize("use_lease", [False, True])
def test_worker_heartbeat_is_optional_and_renews_browser_lease(monkeypatch, use_lease):
    now = 0.0
    monkeypatch.setattr(web_work, "monotonic", lambda: now)
    work = WebWork()
    if use_lease:
        work.heartbeat()

    def complete(role, *_):
        nonlocal now
        now += web_work._SESSION_TIMEOUT * 0.75
        if use_lease:
            work.heartbeat()
        return {"BusinessAnalyst": "Plan", "SoftwareEngineer": CODE, "ProductOwner": READY}[role]

    work.start(lambda *_: nullcontext(complete), "local", "fixture", "Calculator")
    work._thread.join(5)
    assert work.finished and not work.stop_requested and work.result.status == "awaiting_approval"


def test_named_projects_with_the_same_name_save_separately(tmp_path):
    runs = [run_workflow("Calculator", Mock(side_effect=["Plan", CODE, READY]), name="../../My Calculator")
            for _ in range(2)]
    saved = [approve(run, tmp_path) for run in runs]
    assert saved[0] != saved[1]
    for path in saved:
        assert path.parent.parent == tmp_path
        assert path.parent.name.startswith("my-calculator-")
        assert path.name == "index.html"
