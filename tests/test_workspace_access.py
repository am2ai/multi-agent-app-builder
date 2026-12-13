"""Offline checks for shared workspace admission and per-session authorization."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from capstone import settings, web


def test_verifier_salts_the_generated_code_and_compares_fixed_size_digests(monkeypatch):
    code = "test-only-launch-fixture"
    first, second = settings.workspace_lock(code), settings.workspace_lock(code)
    assert first != second
    data = bytes.fromhex(first)
    assert len(data) == 48
    assert data[16:] == sha256(data[:16] + code.encode()).digest()
    digest = Mock(wraps=settings.sha256)
    monkeypatch.setattr(settings, "sha256", digest)
    compare = Mock(wraps=settings.compare_digest)
    monkeypatch.setattr(settings, "compare_digest", compare)
    assert settings.matches_lock(code, first)
    assert not settings.matches_lock(code[:-1] + "x", first)
    assert digest.call_count == compare.call_count == 2
    assert all(len(a) == len(b) == 32 for (a, b), _ in compare.call_args_list)
    for bad in ("", "z" * 96, first[:-2], first + "00", " " * 96):
        assert not settings.matches_lock(code, bad)
    assert digest.call_count == compare.call_count == 2


def test_real_verifier_rejects_incorrect_codes_and_recovers_across_sessions(monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(settings, "monotonic", clock)
    code = "test-only-launch-fixture"
    verifier = settings.workspace_lock(code)
    first = settings.WorkspaceAccess()
    assert first.verify("wrong", verifier) is False
    for _ in range(8):
        assert settings.WorkspaceAccess().verify("wrong", verifier) is False
    assert first.verify(code, verifier) is None
    assert settings.WorkspaceAccess().verify(code, verifier) is True
    clock.return_value += 1
    assert first.verify(code, verifier) is True


@pytest.fixture
def gate(monkeypatch):
    clock = Mock(return_value=100.0)
    match = Mock(side_effect=lambda code, verifier: code == "fixture" and verifier == "salted")
    monkeypatch.setattr(settings, "monotonic", clock)
    monkeypatch.setattr(settings, "matches_lock", match)
    return settings.WorkspaceAccess(), clock, match


def test_failed_session_cannot_delay_another_or_keep_codes(gate, monkeypatch):
    _, clock, match = gate
    first, second = {}, {}

    def submit(state, code):
        monkeypatch.setattr(web, "st", SimpleNamespace(session_state=state))
        state["workspace_code"] = code
        web._unlock_workspace("salted")
        assert "workspace_code" not in state

    submit(first, "wrong")
    assert set(first) == {"unlock_error", "workspace_attempts"}
    assert "Incorrect" in first["unlock_error"]
    assert set(vars(first["workspace_attempts"])) == {"_retry_at", "_delay"}
    submit(first, "fixture")
    assert "cooling down" in first["unlock_error"]
    assert match.call_count == 1

    # No time passes between sessions. A successful unlock must not reset the first delay.
    submit(second, " fixture ")
    assert second == {"workspace_unlocked": "salted"}
    submit(first, "fixture")
    assert "cooling down" in first["unlock_error"]
    assert "workspace_unlocked" not in first
    assert match.call_count == 2
    clock.return_value += 1
    submit(first, "fixture")
    assert first == {"workspace_unlocked": "salted"}


def test_even_maximum_delay_does_not_lock_out_a_fresh_session(gate):
    access, clock, match = gate
    for seconds in (1, 2, 4, 8, 8):
        assert access.verify("wrong", "salted") is False
        assert settings.WorkspaceAccess().verify("fixture", "salted") is True
        assert access.verify("fixture", "salted") is None
        clock.return_value += seconds
    assert match.call_count == 10


def test_progressive_wait_is_bounded_and_refusals_do_not_prolong_it(gate):
    access, clock, match = gate
    for seconds in (1, 2, 4, 8, 8):
        assert access.verify("wrong", "salted") is False
        clock.return_value += seconds - 0.25
        assert access.verify("fixture", "salted") is None
        clock.return_value += 0.25
    assert match.call_count == 5
    assert access.verify("fixture", "salted") is True
    assert access.verify("wrong", "salted") is False
    clock.return_value += 1
    assert access.verify("fixture", "salted") is True


def test_idle_recovery_and_oversized_input_skips_hashing(gate):
    access, clock, match = gate
    assert access.verify("wrong", "salted") is False
    clock.return_value += 1
    assert access.verify("wrong", "salted") is False
    clock.return_value += 62
    assert access.verify("x" * 129, "salted") is False
    assert match.call_count == 2
    clock.return_value += 1
    assert access.verify("fixture", "salted") is True


def test_overlapping_verification_is_rejected_without_queueing(gate):
    access, _, match = gate
    other = settings.WorkspaceAccess()
    started, release = Event(), Event()

    def blocking_check(code, verifier):
        started.set()
        assert release.wait(timeout=5)
        return True

    match.side_effect = blocking_check
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(access.verify, "fixture", "salted")
        try:
            assert started.wait(timeout=5)
            assert access.verify("fixture", "salted") is None
            assert other.verify("fixture", "salted") is None
            # Opening fresh sessions cannot increase concurrent work or queue guesses.
            for _ in range(8):
                assert settings.WorkspaceAccess().verify("wrong", "salted") is None
            assert match.call_count == 1
        finally:
            release.set()
        assert pending.result() is True
    assert other.verify("fixture", "salted") is True


def test_gate_is_released_if_the_verifier_raises(gate):
    access, _, match = gate
    match.side_effect = [RuntimeError, True]
    with pytest.raises(RuntimeError):
        access.verify("fixture", "salted")
    assert access.verify("fixture", "salted") is True
