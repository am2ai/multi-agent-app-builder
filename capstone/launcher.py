"""Start the installed Streamlit app on loopback from any working directory."""

import argparse
import getpass
import os
import secrets
import socket
import subprocess
import sys
import time
import warnings
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from capstone.executables import trusted_tool
from capstone.providers import default_provider, local_base_url, require_anonymous_local
from capstone.settings import workspace_lock


def _hidden_input(label: str) -> str:
    # Refuse getpass's plain-text fallback when the terminal cannot hide input.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(f"{label} (hidden): ")


def _show_access_code(code: str) -> None:
    # Send the temporary code directly to the controlling terminal. Redirects,
    # application logs and the browser command line must never receive it.
    terminal = "CONOUT$" if os.name == "nt" else "/dev/tty"
    with open(terminal, "w", encoding="utf-8") as console:
        if not console.isatty():
            raise ValueError("Workspace access requires a private interactive terminal.")
        console.write("\nWorkspace access for this launch only. Keep this code private.\n")
        console.write(code + "\n")


def _workspace_access() -> str:
    if not sys.stdin.isatty():
        raise ValueError("Workspace access requires an interactive terminal.")
    code = secrets.token_urlsafe(18)
    lock = workspace_lock(code)
    _show_access_code(code)
    return lock


def _guided_environment() -> dict[str, str]:
    if not sys.stdin.isatty():
        raise ValueError("Guided setup needs an interactive terminal. Open Start App Builder.cmd or run capstone-web without --guided.")
    env = os.environ.copy()
    preferred = env.get("CAPSTONE_PROVIDER", "").strip().lower()
    if preferred not in {"openai", "azure", "local"}:
        preferred = "azure" if env.get("AZURE_OPENAI_ENDPOINT") and not env.get("OPENAI_API_KEY") else "openai"
    print("Multi-Agent App Builder\n-----------------------\n")
    while True:
        provider = input(f"Provider (openai, azure or local) [{preferred}]: ").strip().lower() or preferred
        if provider in {"openai", "azure", "local"}:
            break
        print("Type openai, azure or local, or press Enter for the default.")
    env["CAPSTONE_PROVIDER"] = provider
    if provider == "local":
        require_anonymous_local()
        print("\nLocal API addresses\n  LM Studio  http://127.0.0.1:1234/v1\n  Ollama     http://127.0.0.1:11434/v1\n")
        try:
            preferred_url = local_base_url(env.get("CAPSTONE_LOCAL_BASE_URL", "http://127.0.0.1:1234/v1"))
        except ValueError:
            # Never echo a malformed configured URL, which could contain credentials.
            preferred_url = "http://127.0.0.1:1234/v1/"
        while True:
            entered = input(f"Local API base URL [{preferred_url}]: ").strip() or preferred_url
            try:
                env["CAPSTONE_LOCAL_BASE_URL"] = local_base_url(entered)
                break
            except ValueError as error:
                print(str(error))
        if not env.get("CAPSTONE_LOCAL_MODEL", "").strip():
            env["CAPSTONE_LOCAL_MODEL"] = input("Local model ID (Enter to choose in the app): ").strip()
        # The local HTTP server cannot prove its identity. Never ask for a token.
        env.pop("CAPSTONE_LOCAL_API_KEY", None)
        cloud_settings = {
            "OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_ADMIN_KEY", "OPENAI_WEBHOOK_SECRET",
            "OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENAI_CUSTOM_HEADERS",
        }
        for name in list(env):
            if name.upper() in cloud_settings:
                env.pop(name)
        return env
    if provider == "azure":
        if not env.get("AZURE_OPENAI_ENDPOINT", "").strip():
            env["AZURE_OPENAI_ENDPOINT"] = input("Azure resource endpoint (Enter to skip): ").strip()
        deployment = env.get("AZURE_OPENAI_DEPLOYMENT_NAME") or env.get("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME")
        if not (deployment or "").strip():
            env["AZURE_OPENAI_DEPLOYMENT_NAME"] = input("Azure deployment name (Enter to skip): ").strip()
    key_name = "OPENAI_API_KEY" if provider == "openai" else "AZURE_OPENAI_API_KEY"
    if not env.get(key_name, "").strip():
        label = "OpenAI API key" if provider == "openai" else "Azure OpenAI API key"
        print("\nPaste a key to build, or press Enter to explore.")
        env[key_name] = _hidden_input(label).strip()
    return env


def _open_browser_when_ready(server: subprocess.Popen, port: int) -> None:
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 45
    while server.poll() is None and time.monotonic() < deadline:
        try:
            with closing(HTTPConnection("127.0.0.1", port, timeout=1)) as connection:
                connection.request("GET", "/_stcore/health")
                response = connection.getresponse()
                if response.status == 200 and response.read(3) == b"ok":
                    break
        except (OSError, HTTPException):
            pass
        time.sleep(0.2)
    else:
        if server.poll() is None:
            print("The server is still starting. Open the workspace address above when it is ready.", flush=True)
        return
    # A newly started browser must not inherit provider keys from the server or shell.
    desktop_vars = {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "HOME", "DISPLAY", "WAYLAND_DISPLAY",
        "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY", "LANG",
    }
    browser_env = {name: value for name, value in os.environ.items() if name.upper() in desktop_vars}
    try:
        if os.name == "nt":
            # Use the registered URL handler directly, without webbrowser's PATH fallback.
            command = [sys.executable, "-I", "-S", "-c", "import os,sys; os.startfile(sys.argv[1])", url]
        else:
            helper = "open" if sys.platform == "darwin" else "xdg-open"
            command = [str(trusted_tool(Path("/usr/bin") / helper)), url]
            browser_env["PATH"] = "/usr/bin"
        subprocess.Popen(command, env=browser_env, cwd=Path(command[0]).parent)
    except OSError:
        print("Open the workspace address above in your browser.", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8501, type=int)
    parser.add_argument("--guided", action="store_true", help="Choose a provider in this terminal and open the local workspace.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be in the range 1–65535")
    app = Path(__file__).resolve().with_name("web.py")
    # Load Python modules and Streamlit project configuration independently of the launch folder.
    command = [
        sys.executable, "-I", "-m", "streamlit", "run", str(app),
        "--server.address=127.0.0.1", f"--server.port={args.port}",
        "--server.headless=true", "--server.fileWatcherType=none",
        "--browser.gatherUsageStats=false", "--client.toolbarMode=viewer",
    ]
    try:
        if not args.guided:
            if default_provider() == "local":
                require_anonymous_local()
            env = os.environ.copy()
            env["CAPSTONE_WORKSPACE_ACCESS"] = _workspace_access()
            return subprocess.call(command, cwd=app.parent, env=env)
        # Avoid opening or sending a health probe to a different app on this port.
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", args.port))
            except OSError:
                print(f"Port {args.port} is unavailable. Return to your existing app tab or choose another --port.", file=sys.stderr)
                return 1
        env = _guided_environment()
        env["CAPSTONE_WORKSPACE_ACCESS"] = _workspace_access()
        print(f"\nWorkspace    http://127.0.0.1:{args.port}\nStop server  Ctrl+C\n", flush=True)
        # The launcher already shows the workspace address. Keep startup warnings and errors visible.
        command.extend(["--logger.hideWelcomeMessage=true", "--logger.level=warning"])
        with subprocess.Popen(command, cwd=app.parent, env=env) as server:
            try:
                _open_browser_when_ready(server, args.port)
                return server.wait()
            finally:
                if server.poll() is None:
                    server.terminate()
    except (KeyboardInterrupt, EOFError):
        print("\nLauncher stopped.")
        return 130
    except getpass.GetPassWarning:
        print("Hidden input is unavailable. Use an interactive terminal.", file=sys.stderr)
        return 1
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
