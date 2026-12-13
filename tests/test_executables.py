"""Executable trust checks use dummy files and never launch a browser or GitHub CLI."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from capstone import executables, launcher, publish


@pytest.fixture
def tool(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "tools"
    folder.mkdir()
    path = folder / ("gh.exe" if os.name == "nt" else "gh")
    path.touch(mode=0o755)
    path.chmod(0o755)
    monkeypatch.setattr(os, "environ", {"PATH": str(folder), "GH_TOKEN": "fixture"})
    return path


def test_system_location_is_independent_of_search_path(tool, monkeypatch):
    expected = executables.github_cli()
    monkeypatch.setenv("ProgramFiles", str(tool.parent))
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(tool.parent), ""]))
    assert executables.github_cli() == expected
    assert expected.is_absolute() and tool.parent not in expected.parents
    if os.name == "nt":
        assert expected.parts[-2:] == ("GitHub CLI", "gh.exe")
    else:
        assert expected == Path("/usr/bin/gh")


def test_writable_search_directory_cannot_receive_authentication(tool, monkeypatch):
    tool.parent.chmod(0o777)
    monkeypatch.setattr(publish, "github_cli", lambda: tool)
    spawn = Mock()
    monkeypatch.setattr(publish.subprocess, "run", spawn)
    with pytest.raises(ValueError, match="protected system installation"):
        publish._api("user")
    spawn.assert_not_called()


@pytest.mark.parametrize("component", ["executable", "parent", "ancestor"])
def test_untrusted_component_prevents_every_launch(tool, monkeypatch, component):
    bad = {"executable": tool, "parent": tool.parent, "ancestor": tool.parent.parent}[component]
    monkeypatch.setattr(executables, "_protected", lambda path, info: path != bad)
    monkeypatch.setattr(publish, "github_cli", lambda: tool)
    spawn = Mock()
    monkeypatch.setattr(publish.subprocess, "run", spawn)
    with pytest.raises(ValueError, match="protected system installation"):
        publish._api("user")
    spawn.assert_not_called()


def test_replaced_file_fails_final_identity_check(tool, monkeypatch):
    def permission_check(path, info):
        if path == tool:
            original = tool.with_suffix(".old")
            tool.rename(original)
            tool.touch(mode=0o755)
        return True

    monkeypatch.setattr(executables, "_protected", permission_check)
    with pytest.raises(PermissionError):
        executables.trusted_tool(tool)


def test_no_ambiguous_or_linked_tool(tool, monkeypatch):
    monkeypatch.setattr(executables, "_protected", lambda path, info: True)
    assert executables.trusted_tool(tool) == tool
    for bad in (Path(tool.name), tool.parent / ".." / "tools" / tool.name, tool.parent):
        with pytest.raises(PermissionError):
            executables.trusted_tool(bad)
    duplicate = tool.with_suffix(".other")
    duplicate.hardlink_to(tool)
    with pytest.raises(PermissionError):
        executables.trusted_tool(tool)


@pytest.mark.skipif(os.name == "nt", reason="Creating symlinks can require elevated Windows privileges")
def test_symlink_in_installation_is_rejected(tool, monkeypatch):
    monkeypatch.setattr(executables, "_protected", lambda path, info: True)
    alias = tool.with_suffix(".link")
    alias.symlink_to(tool)
    parent = tool.parent.with_name("alias")
    parent.symlink_to(tool.parent, target_is_directory=True)
    for path in (alias, parent / tool.name):
        with pytest.raises(PermissionError):
            executables.trusted_tool(path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and write bits")
def test_root_owned_and_no_group_or_other_writes(tool, monkeypatch):
    monkeypatch.setattr(executables.sys, "platform", "linux")
    monkeypatch.setattr(executables, "_linux_filesystem", lambda path: 0xEF53)
    monkeypatch.setattr(os, "listxattr", lambda path, **kw: [], raising=False)
    for uid, mode, expected in [(0, 0o755, True), (1, 0o755, False), (0, 0o775, False), (0, 0o757, False)]:
        assert executables._protected(Path("/usr/bin"), SimpleNamespace(st_uid=uid, st_mode=mode)) == expected
    # Check the real system ancestors. Model a root-owned regular CLI without
    # assuming that any particular binary on the runner is installed unlinked.
    system_cli = Path("/usr/bin/gh")
    fields = list(tool.lstat())
    fields[4] = 0  # st_uid
    installed = os.stat_result(fields)
    original = Path.lstat
    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", lambda path: installed if path == system_cli else original(path))
        patch.setattr(os, "access", lambda path, mode: path == system_cli and mode == os.X_OK)
        assert executables.trusted_tool(system_cli) == system_cli


@pytest.mark.parametrize("filesystem", [0xEF53, 0x58465342, 0x9123683E, 0x6969, 0x794C7630, 0])
def test_explicit_local_filesystem_allowlist(tool, monkeypatch, filesystem):
    monkeypatch.setattr(executables.sys, "platform", "linux")
    monkeypatch.setattr(executables, "_linux_filesystem", lambda path: filesystem)
    monkeypatch.setattr(os, "listxattr", lambda path, *, follow_symlinks: ["security.selinux"], raising=False)
    assert executables._plain_unix_permissions(tool) == (filesystem in {0xEF53, 0x58465342, 0x9123683E})


@pytest.mark.parametrize("attribute", ["system.posix_acl_access", "system.nfs4_acl", "security.NTACL"])
@pytest.mark.parametrize("on_parent", [True, False])
def test_acl_on_tool_or_ancestor_stops_before_authentication(tool, monkeypatch, attribute, on_parent):
    restricted = tool.parent if on_parent else tool
    monkeypatch.setattr(executables.sys, "platform", "linux")
    monkeypatch.setattr(executables, "_linux_filesystem", lambda path: 0xEF53)
    monkeypatch.setattr(os, "listxattr", lambda path, **kw: [attribute] if path == restricted else [], raising=False)
    # Isolate the ACL decision from the test account's native ownership.
    monkeypatch.setattr(executables, "_protected", lambda path, info: executables._plain_unix_permissions(path))
    monkeypatch.setattr(publish, "github_cli", lambda: tool)
    spawn = Mock()
    monkeypatch.setattr(publish.subprocess, "run", spawn)
    with pytest.raises(ValueError, match="protected system installation"):
        publish._api("user")
    spawn.assert_not_called()


def test_unknown_platform_and_failed_inspection_are_not_trusted(tool, monkeypatch):
    monkeypatch.setattr(executables.sys, "platform", "unknown")
    assert not executables._plain_unix_permissions(tool)
    monkeypatch.setattr(executables.sys, "platform", "linux")
    monkeypatch.setattr(executables, "_linux_filesystem", Mock(side_effect=OSError))
    assert not executables._plain_unix_permissions(tool)
    monkeypatch.setattr(executables, "_linux_filesystem", lambda path: 0xEF53)
    monkeypatch.setattr(os, "listxattr", Mock(side_effect=PermissionError), raising=False)
    assert not executables._plain_unix_permissions(tool)


@pytest.mark.skipif(executables.sys.platform != "linux", reason="Linux statfs")
def test_native_linux_filesystem_probe():
    assert executables._linux_filesystem(Path("/usr/bin")) > 0


@pytest.mark.skipif(os.name != "nt", reason="Windows installation ACLs")
def test_windows_system_directory_and_reparse_points():
    programs = executables.github_cli().parents[1]
    assert all(executables._windows_protected(p) for p in (*programs.parents, programs))
    assert not executables._protected(programs, SimpleNamespace(st_file_attributes=0x400))


@pytest.mark.skipif(os.name == "nt", reason="Windows opens the registered URL handler directly")
def test_no_search_fallback_when_browser_helper_is_untrusted(tool, monkeypatch, capsys):
    (tool.parent / "xdg-open").touch(mode=0o755)
    tool.parent.chmod(0o777)
    connection = Mock()
    connection.getresponse.return_value = SimpleNamespace(status=200, read=lambda size: b"ok")
    monkeypatch.setattr(launcher, "HTTPConnection", lambda *args, **kwargs: connection)
    monkeypatch.setattr(launcher, "trusted_tool", Mock(side_effect=PermissionError))
    spawn = Mock()
    monkeypatch.setattr(launcher.subprocess, "Popen", spawn)
    launcher._open_browser_when_ready(SimpleNamespace(poll=lambda: None), 8501)
    spawn.assert_not_called()
    assert "Open the workspace address" in capsys.readouterr().out
