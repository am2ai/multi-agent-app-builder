"""Server-side workspace access and generated content paths."""

from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
from threading import Lock
from time import monotonic


def workspace_lock(code: str) -> str:
    """Salt the launcher's random 144-bit code. Never use this for user passwords."""
    salt = os.urandom(16)
    return (salt + sha256(salt + code.encode()).digest()).hex()


def matches_lock(code: str, lock: str) -> bool:
    if not code or len(code) > 128 or len(lock) != 96:
        return False
    try:
        data = bytes.fromhex(lock)
    except ValueError:
        return False
    if len(data) != 48:
        return False
    return compare_digest(sha256(data[:16] + code.encode()).digest(), data[16:])


class WorkspaceAccess:
    """Keep retry timing in one browser session, without retaining any codes."""

    # One short digest at a time per process. No waiting queue or shared cooldown.
    _gate = Lock()

    def __init__(self):
        self._retry_at = 0.0
        self._delay = 0

    def verify(self, code: str, verifier: str) -> bool | None:
        """Return None when busy or cooling down. Refused calls never extend the wait."""
        if not self._gate.acquire(blocking=False):
            return None
        try:
            now = monotonic()
            if now < self._retry_at:
                return None
            if 0 < len(code) <= 128 and matches_lock(code.strip(), verifier):
                self._delay = 0
                self._retry_at = 0.0
                return True
            if now - self._retry_at >= 60:
                self._delay = 0
            self._delay = min(8, max(1, self._delay * 2))
            self._retry_at = monotonic() + self._delay
            return False
        finally:
            self._gate.release()


def output_dir() -> Path:
    override = os.environ.get("CAPSTONE_OUTPUT_DIR", "").strip()
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise ValueError("CAPSTONE_OUTPUT_DIR must be an absolute path.")
        return path
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return root / "multi-agent-app-builder" / "artifacts"
