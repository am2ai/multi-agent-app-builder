import getpass
import os
import subprocess
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from capstone import launcher


@pytest.fixture
def guided_shell(monkeypatch):
    # Never use a developer's settings in these tests.
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)


def test_guided_openai_prompts_privately_without_changing_parent(guided_shell, monkeypatch, capsys):
    replies = iter(["typo", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "fixture-credential")
    env = launcher._guided_environment()
    assert env == {**os.environ, "CAPSTONE_PROVIDER": "openai", "OPENAI_API_KEY": "fixture-credential"}
    assert "OPENAI_API_KEY" not in os.environ and "CAPSTONE_PROVIDER" not in os.environ
    assert "fixture-credential" not in capsys.readouterr().out


def test_guided_uses_existing_azure_settings(guided_shell, monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://sample.openai.azure.com")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", "calculator")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "fixture")
    replies = iter([""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("Prompted for an existing key"))
    env = launcher._guided_environment()
    assert env == {**os.environ, "CAPSTONE_PROVIDER": "azure"}


def test_guided_azure_and_blank_key_allow_exploration(guided_shell, monkeypatch):
    replies = iter(["azure", "https://sample.openai.azure.com", "calculator"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    env = launcher._guided_environment()
    assert env == {**os.environ, "CAPSTONE_PROVIDER": "azure", "AZURE_OPENAI_ENDPOINT": "https://sample.openai.azure.com",
                   "AZURE_OPENAI_DEPLOYMENT_NAME": "calculator", "AZURE_OPENAI_API_KEY": ""}


@pytest.mark.parametrize("address", ["http://localhost:1234/v1", "http://127.0.0.1:11434/v1"])
def test_guided_local_isolates_cloud_credentials(guided_shell, monkeypatch, capsys, address):
    cloud_settings = {"OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_ADMIN_KEY", "OPENAI_WEBHOOK_SECRET",
                      "OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENAI_CUSTOM_HEADERS"}
    for name in cloud_settings:
        monkeypatch.setenv(name, "cloud-fixture")
    original = dict(os.environ)
    replies = iter(["local", address, "namespace/model:tag"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("Asked for a local key"))
    env = launcher._guided_environment()
    assert env["CAPSTONE_PROVIDER"] == "local"
    assert env["CAPSTONE_LOCAL_BASE_URL"] == address.replace("localhost", "127.0.0.1") + "/"
    assert env["CAPSTONE_LOCAL_MODEL"] == "namespace/model:tag"
    assert "CAPSTONE_LOCAL_API_KEY" not in env
    assert not (cloud_settings & set(env))
    assert dict(os.environ) == original
    output = capsys.readouterr().out
    assert "cloud-fixture" not in output and "local-fixture" not in output


def test_guided_local_rejects_unsafe_address_without_echoing_it(guided_shell, monkeypatch, capsys):
    invalid = "http://user:fixture-password@remote.example/v1"
    monkeypatch.setenv("CAPSTONE_LOCAL_BASE_URL", invalid)
    replies = iter(["local", invalid, "", ""])
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "")
    env = launcher._guided_environment()
    assert env["CAPSTONE_LOCAL_BASE_URL"] == "http://127.0.0.1:1234/v1/"
    assert env["CAPSTONE_LOCAL_MODEL"] == "" and "CAPSTONE_LOCAL_API_KEY" not in env
    assert "fixture-password" not in " ".join(prompts) + capsys.readouterr().out


def test_guided_reuses_local_settings(guided_shell, monkeypatch):
    settings = {"CAPSTONE_PROVIDER": "local", "CAPSTONE_LOCAL_BASE_URL": "http://127.0.0.1:11434/v1/",
                "CAPSTONE_LOCAL_MODEL": "namespace/model:tag"}
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    replies = iter(["", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("Prompted for an existing local token"))
    assert launcher._guided_environment() == dict(os.environ)


@pytest.mark.parametrize("guided", [True, False])
def test_local_token_blocks_launch_before_prompt_or_network(guided_shell, monkeypatch, capsys, guided):
    monkeypatch.setenv("CAPSTONE_PROVIDER", "local")
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "test-only-value")
    monkeypatch.setattr("builtins.input", lambda prompt: "local")
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("Unexpected prompt"))
    monkeypatch.setattr(launcher, "_workspace_access", lambda: pytest.fail("Unexpected server startup"))
    if guided:
        with pytest.raises(ValueError, match="local HTTP"):
            launcher._guided_environment()
    else:
        monkeypatch.setattr(sys, "argv", ["capstone-web"])
        assert launcher.main() == 1
    captured = capsys.readouterr()
    assert "test-only-value" not in captured.out + captured.err


@pytest.mark.parametrize("provider", ["openai", "azure"])
def test_redirected_or_unmasked_key_entry_is_refused(guided_shell, monkeypatch, provider):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(ValueError, match="interactive terminal"):
        launcher._guided_environment()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    replies = iter([provider, "", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: warnings.warn("Input is echoed", getpass.GetPassWarning))
    with pytest.raises(getpass.GetPassWarning):
        launcher._guided_environment()


def test_launch_code_has_fresh_entropy_and_stays_out_of_logs(guided_shell, monkeypatch, capsys):
    from capstone.settings import matches_lock

    values = iter(["x" * 24, "y" * 24])
    generated = []
    terminal = []

    def sample(size):
        generated.append(size)
        return next(values)

    monkeypatch.setattr(launcher.secrets, "token_urlsafe", sample)
    monkeypatch.setattr(launcher, "_show_access_code", terminal.append)
    monkeypatch.setattr(getpass, "getpass", lambda _: pytest.fail("Unexpected password prompt"))
    first = launcher._workspace_access()
    second = launcher._workspace_access()
    assert generated == [18, 18]
    assert len(terminal) == 2 and first != second
    assert matches_lock(terminal[0], first) and matches_lock(terminal[1], second)
    assert not matches_lock(terminal[0], second) and not matches_lock(terminal[0], "invalid")
    captured = capsys.readouterr()
    assert not any(v in captured.out + captured.err for v in [*terminal, first, second])
    assert "CAPSTONE_WORKSPACE_ACCESS" not in os.environ


def test_workspace_code_uses_only_the_controlling_terminal(monkeypatch, capsys):
    terminal = MagicMock()
    opener = MagicMock(return_value=terminal)
    monkeypatch.setattr("builtins.open", opener)
    launcher._show_access_code("synthetic-code")
    opener.assert_called_once_with("CONOUT$" if os.name == "nt" else "/dev/tty", "w", encoding="utf-8")
    terminal.__enter__.return_value.write.assert_called_with("synthetic-code\n")
    captured = capsys.readouterr()
    assert "synthetic-code" not in captured.out + captured.err


def test_workspace_code_cannot_go_to_redirected_output(monkeypatch, capsys):
    target = MagicMock()
    target.__enter__.return_value.isatty.return_value = False
    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: target)
    with pytest.raises(ValueError, match="interactive terminal"):
        launcher._show_access_code("synthetic-code")
    target.__enter__.return_value.write.assert_not_called()
    captured = capsys.readouterr()
    assert "synthetic-code" not in captured.out + captured.err


def test_redirected_input_does_not_silently_unlock(guided_shell, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(ValueError, match="interactive terminal"):
        launcher._workspace_access()


def test_healthy_server_opens_browser_without_server_environment(guided_shell, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("CAPSTONE_LOCAL_API_KEY", "local-fixture")
    monkeypatch.setenv("SYSTEMROOT", "fixture-root")
    requests, launches = [], []
    connection = SimpleNamespace(
        request=lambda method, path: requests.append((method, path)),
        getresponse=lambda: SimpleNamespace(status=200, read=lambda size: b"ok"),
        close=lambda: None,
    )
    monkeypatch.setattr(launcher, "HTTPConnection", lambda addr, port, timeout: connection)
    monkeypatch.setenv("PATH", "untrusted-tools")
    monkeypatch.setenv("BROWSER", "untrusted-browser")
    monkeypatch.setattr(launcher, "trusted_tool", lambda path: path)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda command, **kw: launches.append((command, kw)))
    launcher._open_browser_when_ready(SimpleNamespace(poll=lambda: None), 8502)
    assert requests == [("GET", "/_stcore/health")]
    (command, options), = launches
    assert command[-1] == "http://127.0.0.1:8502"
    assert options["cwd"] == Path(command[0]).parent
    if os.name == "nt":
        assert command[:-1] == [sys.executable, "-I", "-S", "-c", "import os,sys; os.startfile(sys.argv[1])"]
        assert options["env"] == {"SYSTEMROOT": "fixture-root"}
    else:
        assert command[0] == ("/usr/bin/open" if sys.platform == "darwin" else "/usr/bin/xdg-open")
        assert options["env"] == {"SYSTEMROOT": "fixture-root", "PATH": "/usr/bin"}
    launcher._open_browser_when_ready(SimpleNamespace(poll=lambda: 1), 8502)
    assert len(launches) == 1


@pytest.mark.parametrize("guided", [False, True], ids=["headless", "guided"])
def test_server_loads_installed_streamlit_from_untrusted_folder(monkeypatch, tmp_path, guided):
    (tmp_path / "streamlit.py").write_text("print('shadow module loaded')", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    argv = ["capstone-web", "--port", "8502"]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(launcher.secrets, "token_urlsafe", lambda size: "fixture phrase")
    monkeypatch.setattr(launcher, "_show_access_code", lambda value: None)
    monkeypatch.setattr(os, "environ", {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ})
    if guided:
        argv.append("--guided")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(launcher.socket, "socket", MagicMock())
    monkeypatch.setattr(launcher, "_guided_environment", lambda: {"CAPSTONE_PROVIDER": "openai"})
    monkeypatch.setattr(launcher, "_open_browser_when_ready", lambda server, port: None)

    spawn = MagicMock()
    spawn.return_value.__enter__.return_value.wait.return_value = 0
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", spawn)
        assert launcher.main() == 0
    (command,), options = spawn.call_args
    from capstone.settings import matches_lock
    assert matches_lock("fixture phrase", options["env"]["CAPSTONE_WORKSPACE_ACCESS"])
    assert options["cwd"] == Path(launcher.__file__).resolve().parent
    assert "--server.headless=true" in command
    assert "--server.address=127.0.0.1" in command
    assert "--server.port=8502" in command

    # Exercise the real module lookup, including an explicitly hostile PYTHONPATH.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    env.update(PYTHONPATH=str(tmp_path), HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    version = subprocess.run([*command[:command.index("run")], "--version"], cwd=options["cwd"],
                             env=env, capture_output=True, text=True, check=True, timeout=30)
    assert version.stdout.startswith("Streamlit, version ")


def test_unlocked_workspace_option_is_rejected(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["capstone-web", "--trusted-local"])
    with pytest.raises(SystemExit) as exc:
        launcher.main()
    assert exc.value.code == 2
