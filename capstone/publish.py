"""Publish one approved artifact to an explicitly configured private repository."""

import base64
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from capstone.workflow import Run, approved_html


BRANCH = "capstone-artifacts"
_GH_ENV = (
    "GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR", "HOME", "XDG_CONFIG_HOME",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "APPDATA", "LOCALAPPDATA",
    "USERPROFILE", "SYSTEMROOT", "WINDIR",
)


def configured_target() -> str | None:
    target = os.environ.get("CAPSTONE_PUBLISH_REPOSITORY", "").strip()
    if not target:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}", target):
        raise ValueError("CAPSTONE_PUBLISH_REPOSITORY must be a GitHub owner/repository name.")
    return target


def _gh_executable() -> Path:
    cwd = Path.cwd().resolve()
    folders = [Path(entry) for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
    if os.name == "nt" and os.environ.get("ProgramFiles"):
        folders.insert(0, Path(os.environ["ProgramFiles"]) / "GitHub CLI")
    name = "gh.exe" if os.name == "nt" else "gh"

    def in_working_directory(folder: Path) -> bool:
        return folder == cwd or (cwd.parent != cwd and cwd in folder.parents)

    for folder in folders:
        if not folder.is_absolute() or in_working_directory(folder):
            continue
        try:
            directory = folder.resolve(strict=True)
            if in_working_directory(directory):
                continue
            executable = (directory / name).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not in_working_directory(executable.parent) and executable.is_file() and os.access(executable, os.X_OK):
            return executable
    raise FileNotFoundError


def _api(path: str, body: dict | None = None, *, many: bool = False) -> dict | list:
    try:
        gh = _gh_executable()
        args = [str(gh), "api", "--hostname", "github.com", path]
        if body is not None:
            args.extend(["--method", "PUT", "--input", "-"])
        env = {key: os.environ[key] for key in _GH_ENV if key in os.environ}
        if env.get("GH_TOKEN"):
            env.pop("GITHUB_TOKEN", None)
        env["GH_PROMPT_DISABLED"] = "1"
        if os.name != "nt":
            env["PATH"] = os.defpath  # System helpers used by the OS keyring.
        result = subprocess.run(
            args, input=json.dumps(body) if body is not None else "",
            capture_output=True, encoding="utf-8", timeout=25, check=True,
            cwd=gh.parent, env=env,
        )
        response = json.loads(result.stdout)
        if not isinstance(response, list if many else dict):
            raise ValueError
        return response
    except FileNotFoundError:
        raise ValueError("Publishing requires the GitHub CLI (gh) on the server.") from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError(
            "GitHub could not confirm the operation. Check the server's gh login, "
            "repository permissions, network and capstone-artifacts branch."
        ) from None


def _deployment_identity() -> tuple[str, dict[str, str]]:
    """Only the operator can choose the destination and the identity for both roles."""
    repository_id = os.environ.get("CAPSTONE_PUBLISH_REPOSITORY_ID", "")
    login = os.environ.get("CAPSTONE_PUBLISH_LOGIN", "")
    email = os.environ.get("CAPSTONE_PUBLISH_EMAIL", "")
    if (not re.fullmatch(r"[1-9][0-9]{0,19}", repository_id)
            or not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9]|-(?=[a-zA-Z0-9])){0,38}", login)
            or not re.fullmatch(r"(?:[1-9][0-9]{0,19}\+)?" + re.escape(login) + r"@users\.noreply\.github\.com", email)):
        raise ValueError("Configure the approved GitHub repository ID, login and matching noreply email before publishing.")
    return repository_id, {"name": login, "email": email}


def _check_account(identity: dict[str, str]) -> None:
    account = _api("user")
    login = identity["name"]
    uid = account.get("id")
    if (account.get("login") != login or type(uid) is not int or uid <= 0
            or identity["email"] not in (f"{login}@users.noreply.github.com", f"{uid}+{login}@users.noreply.github.com")):
        raise ValueError("The signed-in GitHub account does not match the approved publishing identity.")


def _creating_commit(target: str, path: str) -> str | None:
    # The app creates a unique path exactly once. Any other history needs review.
    entries = _api(f"repos/{target}/commits?sha={BRANCH}&path={path}&per_page=2", many=True)
    if not entries:
        return None
    sha = entries[0].get("sha") if len(entries) == 1 and isinstance(entries[0], dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Cannot establish one creating commit. Existing content is preserved.")
    return sha


def _verify_commit(target: str, path: str, sha: str, data: bytes, message: str, identity: dict[str, str]) -> None:
    """Verify original Git metadata and the file addition at that immutable commit."""
    raw = _api(f"repos/{target}/git/commits/{sha}")
    if raw.get("sha") != sha or raw.get("message") not in (message, message + "\n"):
        raise ValueError("Unexpected commit metadata.")
    for role in ("author", "committer"):
        person = raw.get(role)
        if not isinstance(person, dict) or any(person.get(k) != v for k, v in identity.items()):
            raise ValueError("Unexpected commit identity.")
    change = _api(f"repos/{target}/commits/{sha}")
    files = change.get("files")
    item = files[0] if isinstance(files, list) and len(files) == 1 else None
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data, usedforsecurity=False).hexdigest()
    if (change.get("sha") != sha or not isinstance(item, dict) or item.get("filename") != path
            or item.get("status") != "added" or item.get("sha") != blob):
        raise ValueError("Unexpected file change.")


def publish(run: Run, expected_target: str) -> str:
    html = approved_html(run)
    target = configured_target()
    if not target:
        raise ValueError("Set CAPSTONE_PUBLISH_REPOSITORY to enable publication.")
    if target != expected_target:
        raise ValueError("The publication destination changed. Review the current destination before publishing.")
    if not re.fullmatch(r"[a-fA-F0-9-]{32,36}", run.id):
        raise ValueError("Invalid artifact identifier.")
    repository_id, identity = _deployment_identity()
    info = _api(f"repos/{target}")
    if (
        info.get("private") is not True or info.get("visibility") != "private"
        or info.get("archived") is not False
        or type(info.get("id")) is not int or str(info["id"]) != repository_id
        or info.get("full_name") != target
        or not isinstance(info.get("default_branch"), str) or info["default_branch"] in ("", BRANCH)
    ):
        raise ValueError("Use the approved private repository with a separate artifact branch.")
    _check_account(identity)

    path = f"generated/{run.id}/index.html"
    data = html.encode("utf-8")
    message = f"Add approved artifact {run.id}"
    sha = _creating_commit(target, path)
    try:
        if sha is None:
            body = {
                "message": message,
                "content": base64.b64encode(data).decode("ascii"),
                "branch": BRANCH,
                "author": identity.copy(),
                "committer": identity.copy(),
            }
            # Omit the blob SHA for a create-only PUT. Never repeat an uncertain write.
            try:
                result = _api(f"repos/{target}/contents/{path}", body)
            except ValueError:
                # A lost response can still mean the commit was created.
                sha = _creating_commit(target, path)
            else:
                commit = result.get("commit")
                sha = commit.get("sha") if isinstance(commit, dict) else None
                if not sha or sha != _creating_commit(target, path):
                    raise ValueError("Could not confirm the branch commit.")
        if sha is None:
            raise ValueError("Missing commit.")
        _verify_commit(target, path, sha, data, message, identity)
    except ValueError:
        raise ValueError("Publication unconfirmed. Existing content is preserved. "
                         "Check the artifact and commit identity on GitHub before retrying.") from None
    return f"https://github.com/{target}/blob/{BRANCH}/{path}"
