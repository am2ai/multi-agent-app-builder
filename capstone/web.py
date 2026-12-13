"""The Streamlit workspace for requesting, reviewing and saving generated projects."""

import os

import streamlit as st

from capstone.naming import project_slug
from capstone.providers import (
    DEFAULT_LOCAL_RESPONSE_TOKENS, LOCAL_RESPONSE_TOKEN_OPTIONS,
    create_provider, default_model, default_provider, discover_models, local_base_url,
)
from capstone.preview import render_preview
from capstone.publish import BRANCH, configured_target, publish
from capstone.settings import WorkspaceAccess, output_dir
from capstone.web_work import WebWork
from capstone.workflow import (
    DEFAULT_MAX_CALLS, DEFAULT_REVISION_CALLS, MAX_CALLS, MAX_REQUEST_CHARS,
    MAX_REVISION_CALLS, MIN_CALLS, approve, approved_bundle, approved_html, reject,
)


PROVIDERS = {"azure": "Azure OpenAI", "openai": "OpenAI", "local": "Local server"}
OUTPUT_FORMATS = {"html": "HTML app", "source": "Source bundle (ZIP)"}
BRIEF_PLACEHOLDER = "For example, build a calculator that adds positive and negative numbers."
ROLE_NAMES = {
    "User": "Project brief",
    "BusinessAnalyst": "Business Analyst",
    "SoftwareEngineer": "Software Engineer",
    "ProductOwner": "Product Owner",
}
ROLE_ICONS = {"User": "💬", "BusinessAnalyst": "📊", "SoftwareEngineer": "👨‍💻", "ProductOwner": "🎯"}
ROLE_TASKS = {
    "BusinessAnalyst": "Turns your brief into a plan and sets the acceptance criteria.",
    "SoftwareEngineer": "Builds an HTML app to preview or source files to run separately.",
    "ProductOwner": "Checks the draft against the plan and flags fixes.",
}


def _show_team():
    # Only the fixed role descriptions belong here. Generated content is displayed as plain text.
    rows = "".join(
        f'<div><dt><span aria-hidden="true">{ROLE_ICONS[role]}</span>{ROLE_NAMES[role]}</dt>'
        f'<dd>{task}</dd></div>' for role, task in ROLE_TASKS.items()
    )
    st.html("""
        <style>
        .builder-team { margin: 0; }
        .builder-team div { display: grid; grid-template-columns: 11rem 1fr;
            gap: .2rem 1rem; align-items: baseline; padding: .5rem 0; }
        .builder-team div + div { border-top: 1px solid color-mix(in srgb, currentColor 15%, transparent); }
        .builder-team dt { display: flex; align-items: baseline; gap: .65rem; font-weight: 600; }
        .builder-team dt span { width: 1.5rem; text-align: center; }
        .builder-team dd { margin: 0; }
        @media (max-width: 640px) {
            .builder-team div { grid-template-columns: 1fr; }
            .builder-team dd { padding-left: 2.15rem; }
        }
        </style>
    """ + f'<dl class="builder-team" aria-label="Build team">{rows}</dl>')


def _available_models(provider, model_loader):
    if provider not in {"openai", "local"}:
        return []
    if "model_catalog" not in st.session_state:
        try:
            with st.spinner("Loading available models…"):
                st.session_state["model_catalog"] = model_loader(provider)
            st.session_state.pop("model_catalog_error", None)
        except ValueError as error:
            st.session_state["model_catalog"] = []
            st.session_state["model_catalog_error"] = str(error)
    models = st.session_state["model_catalog"]
    if st.session_state.get("model_catalog_error"):
        st.warning(st.session_state["model_catalog_error"])
    elif not models:
        st.info("The local server returned no usable model IDs. Make a chat model available there and refresh, or enter its ID below."
                if provider == "local" else "The provider returned no available models.")
    return models


def _model_input(provider, models, work, *, key, preferred, retain_current=False):
    busy = work.started
    manual = (provider == "azure" or bool(st.session_state.get("model_catalog_error"))
              or (provider == "local" and not models))
    if not manual:
        if retain_current and preferred not in models:
            models = [preferred, *models]
            st.caption("The current draft's model is not in the latest list. You can keep it or choose another; "
                       "the provider may reject an unavailable model.")
        if not busy:
            selected = st.session_state.get(key, preferred)
            # Carry the value across Streamlit's dropdown/manual widget replacement.
            st.session_state[key] = selected if selected in models else None
        model = st.selectbox(
            "Local model" if provider == "local" else "OpenAI model",
            options=[work.model] if busy else models, index=0 if busy else None,
            key="submitted_model" if busy else key, disabled=busy or not models,
            placeholder="Select a model",
            help=("Choose a chat model reported by LM Studio or Ollama. Listed models may need loading by the server. "
                  "The three roles use one model in sequence. Refresh models updates this list without generating text."
                  if provider == "local" else
                  "Choose a text chat model. This list shows models available to the server key. "
                  "Compatibility with this app is checked on the first agent call."),
        )
    else:
        if not busy:
            selected = st.session_state.get(key)
            st.session_state[key] = preferred if selected is None else selected
        if provider == "local":
            label = "Local model ID"
            help_text = (
                "Copy the chat model ID from LM Studio or Ollama, including any namespace or tag. "
                "Start that server and make the model available there first. The three roles use one model "
                "in sequence; memory depends on the model, context length and server settings."
            )
        elif provider == "azure":
            label = "Azure deployment name"
            help_text = "Use the deployment name from your Azure resource. Listing deployments requires separate Azure management access."
        else:
            label = "OpenAI model ID"
            help_text = "Model lookup failed. You can enter a known text chat model ID or use Refresh models to try the list again."
        model = st.text_input(
            label, value=work.model if busy else "", key="submitted_model" if busy else key,
            disabled=busy, help=help_text,
        )
    return model, manual


def _local_response_limit(provider, work, *, key, preferred=DEFAULT_LOCAL_RESPONSE_TOKENS):
    if provider != "local":
        return DEFAULT_LOCAL_RESPONSE_TOKENS
    busy = work.started
    if not busy:
        st.session_state[key] = st.session_state.get(key, preferred)
    return st.selectbox(
        "Local response limit", options=LOCAL_RESPONSE_TOKEN_OPTIONS,
        format_func=lambda tokens: f"{tokens:,} tokens",
        index=LOCAL_RESPONSE_TOKEN_OPTIONS.index(work.local_response_tokens) if busy else None,
        key="submitted_local_response_tokens" if busy else key, disabled=busy,
        help="Caps the length of each agent response. Tokens are pieces of text. "
             "3,000 is the default; 6,000 gives more room but can take longer. "
             "This is separate from the number of calls and does not increase the model's context size.",
    )


def _submit(work, *args, **options):
    work.heartbeat()
    try:
        work.start(*args, **options)
    except ValueError as error:
        st.error(str(error))
        return
    st.rerun()


def _start_run(provider_factory, work, model_loader):
    busy = work.started
    try:
        provider = default_provider()
    except ValueError as error:
        st.error(f"{error} Restart with `capstone-web --guided` to choose a provider.")
        return
    st.write(f"Using {PROVIDERS[provider]}")
    if provider == "local":
        try:
            st.caption(f"API address: {local_base_url()}")
        except ValueError as error:
            st.error(str(error))
            return
    missing = []
    if provider_factory is create_provider:
        required = {
            "azure": ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY"),
            "openai": ("OPENAI_API_KEY",), "local": (),
        }[provider]
        missing = [name for name in required if not os.getenv(name, "").strip()]
        if missing:
            settings = ", ".join(f"`{name}`" for name in missing)
            st.warning(
                f"The server needs {settings}. Restart with `Start App Builder.cmd` on Windows "
                "or `capstone-web --guided` in a terminal to enter the missing settings."
            )
    models = _available_models(provider, model_loader) if not missing else []
    with st.form("project", enter_to_submit=False):
        name = st.text_input(
            "Project name", value=work.name if busy else "", max_chars=60,
            placeholder="Optional—for example, Decimal Calculator",
            key="submitted_project_name" if busy else "project_name", disabled=busy,
            help="Leave blank to use a short name from your brief. This names your project and downloads.",
        )
        brief = st.text_area(
            "Project brief", value=work.request if busy else "", placeholder=BRIEF_PLACEHOLDER, height=110,
            max_chars=MAX_REQUEST_CHARS, key="submitted_brief" if busy else "project_brief", disabled=busy,
        )
        output_kind = st.selectbox(
            "Output format", options=list(OUTPUT_FORMATS), format_func=OUTPUT_FORMATS.get,
            index=list(OUTPUT_FORMATS).index(work.output_kind) if busy else 0,
            key="submitted_output_kind" if busy else "project_output_kind", disabled=busy,
            help="**HTML app (.html)** is one web page containing its design (CSS) and behavior (JavaScript). "
                 "Preview its layout here. Review the code before opening the downloaded file.\n\n"
                 "**Source bundle (.zip)** is a compressed collection of source files and a README. "
                 "Extract it into a new folder, then follow the README to install any requirements and run it separately. "
                 "ZIP projects have no in-app preview and their code is not executed by this builder.",
        )
        model, manual_model = _model_input(
            provider, models, work, key=f"model_{provider}",
            preferred=st.session_state.get(f"last_{provider}_model", default_model(provider)),
        )
        local_response_tokens = _local_response_limit(provider, work, key="initial_local_response_tokens")
        if not busy and "initial_call_limit" not in st.session_state:
            st.session_state["initial_call_limit"] = DEFAULT_MAX_CALLS
        max_calls = st.number_input(
            "Maximum calls for initial build", min_value=MIN_CALLS, max_value=MAX_CALLS, step=2,
            value=work.max_calls if busy else None,
            key="submitted_call_limit" if busy else "initial_call_limit", disabled=busy,
            help="Three calls cover planning, building and review. Each extra attempt needs two calls. "
                 "The workflow stops early when a draft is ready.",
        )
        calls_label = "agent calls" if provider == "local" else "paid calls"
        st.caption(f"Start workflow sends your brief to {PROVIDERS[provider]} and allows {calls_label} up to the limit above. "
                   "Keep this tab open until you approve and save the draft.")
        submitted = st.form_submit_button("Start workflow", type="primary", key=f"start_{work.id}",
                                          disabled=busy or bool(missing) or (not manual_model and not models))
        refresh = provider in {"openai", "local"} and st.form_submit_button("Refresh models", disabled=busy or bool(missing))
    if refresh and not busy and not missing:
        st.session_state.pop("model_catalog", None)
        st.rerun()
    if not submitted or busy or missing:
        return
    if not brief.strip():
        st.error("Describe what you want the app to do.")
        return
    if not model or not model.strip():
        st.error("Choose a model." if not manual_model else
                 "Enter a local model ID." if provider == "local" else "Enter a model or deployment name.")
        return
    if max_calls not in range(MIN_CALLS, MAX_CALLS + 1, 2):
        st.error(f"Choose an odd call limit from {MIN_CALLS} to {MAX_CALLS}.")
        return

    _submit(work, provider_factory, provider, model.strip(), brief.strip(), max_calls=max_calls,
            output_kind=output_kind, name=name, local_response_tokens=local_response_tokens)


@st.fragment(run_every=0.5)
def _show_progress(work):
    if st.session_state.get("work") is not work:
        return
    work.heartbeat()
    if work.finished:
        stopped = work.stopped
        failed = bool(work.error) or (not stopped and work.result.status == "failed")
        history = st.session_state.setdefault("run_history", {})
        history[work.id] = {
            "kind": "Change request" if work.is_revision else "Initial build",
            "model": f"{PROVIDERS[work.provider]} · {work.model}", "calls": work.calls,
            "duration": work.duration, "result": "Stopped" if stopped else "Failed" if failed else "Ready",
        }
        if stopped:
            st.session_state["work_stopped"] = (
                "Stopped. Your previous reviewed draft is unchanged."
                if work.is_revision else "Stopped. You can edit the request and start again."
            )
        else:
            st.session_state.pop("work_stopped", None)
        if work.error:
            st.session_state["work_error"] = work.error
        else:
            st.session_state.pop("work_error", None)
            st.session_state["run"] = work.result
            if not stopped:
                st.session_state["run_model"] = (work.provider, work.model)
                st.session_state["run_local_response_tokens"] = work.local_response_tokens
                st.session_state[f"last_{work.provider}_model"] = work.model
            st.session_state["elapsed"] = work.elapsed
        if work.is_revision:
            st.session_state["revision_call_limit"] = work.max_calls
            st.session_state[f"revision_model_{work.provider}"] = work.model
            st.session_state["revision_local_response_tokens"] = work.local_response_tokens
        if failed or stopped:
            if work.is_revision:
                st.session_state["revision_feedback"] = work.request
            else:
                st.session_state["project_brief"] = work.request
                st.session_state["project_name"] = work.name
                st.session_state["project_output_kind"] = work.output_kind
                st.session_state[f"model_{work.provider}"] = work.model
                st.session_state["initial_call_limit"] = work.max_calls
                st.session_state["initial_local_response_tokens"] = work.local_response_tokens
        elif work.is_revision:
            st.session_state.pop("revision_feedback", None)
        # A new form gets a new submit button identity, including after an error.
        st.session_state["work"] = WebWork()
        st.rerun()

    if st.button("Stop workflow", key=f"stop_{work.id}", disabled=work.stop_requested):
        work.request_stop()
        st.rerun(scope="fragment")
    if work.stop_requested:
        charge_note = " That request may still be charged." if work.provider != "local" else ""
        st.info("Stopping the active request. The provider may keep working."
                f"{charge_note} No further agent calls will start.")
    else:
        charge_note = " and may still be charged" if work.provider != "local" else ""
        st.caption(f"Stop cancels the local request. The provider may keep working{charge_note}.")

    role, messages = work.progress()
    label = "Starting the agent workflow…"
    if role == "BusinessAnalyst":
        label = "📊 Business Analyst is writing the plan and acceptance criteria"
    elif role == "SoftwareEngineer":
        revising = work.is_revision or any(m.role == "SoftwareEngineer" for m in messages)
        artifact = "source files" if work.output_kind == "source" else "index.html"
        action = "revising" if revising else "building"
        label = f"👨‍💻 Software Engineer is {action} {artifact}"
    elif role == "ProductOwner":
        label = "🎯 Product Owner is checking the implementation against the requirements"
    status = st.status(label, expanded=True)
    for message in messages:
        if message.role in {"BusinessAnalyst", "ProductOwner"}:
            # Show the actual handoff as plain text; generated Markdown could load remote content.
            excerpt = message.content if len(message.content) <= 650 else message.content[:647] + "…"
            status.text(f"{ROLE_ICONS[message.role]} {ROLE_NAMES[message.role]}\n{excerpt}")
        elif message.role == "SoftwareEngineer":
            status.text("👨‍💻 Software Engineer handed the implementation to the Product Owner.")


@st.fragment
def _try_draft(source, key, busy):
    # Opening the frame should not redraw the review form or its decision buttons.
    if busy:
        st.session_state[key] = False
    if st.toggle("Preview layout", key=key, disabled=busy) and not busy:
        render_preview(source)


def _review(run, provider_factory, work, model_loader):
    busy = work.started
    st.subheader("Review draft")
    st.text(run.name)
    version = sum(m.role == "User" for m in run.messages)
    if run.output_kind == "source":
        st.caption(f"Draft {version} · source bundle")
        st.info("Run this project separately. Read README.md for setup and run instructions. "
                "The agents review the source; this builder does not execute it or install its dependencies.")
        files = sorted(run.source_files, key=lambda path: (path != "README.md", path))
        selected = st.selectbox("Source file", files, key=f"source_file_{run.id}_{version}")
        st.code(run.source_files[selected], language="text", line_numbers=True, wrap_lines=True, height=320)
    else:
        st.caption(f"Draft {version} · index.html")
        with st.expander("View index.html source"):
            st.code(run.html, language="html", line_numbers=True, wrap_lines=True, height=320)
        st.caption("The preview shows a simplified layout without running scripts. "
                   "Downloaded HTML can run code. Review the source before opening it.")
        _try_draft(run.html, f"preview_{run.id}_{version}", busy)
    provider, current_model = st.session_state["run_model"]
    models = _available_models(provider, model_loader)
    with st.form(f"revision_{run.id}_{version}", enter_to_submit=False):
        feedback = st.text_area("What should change?", value=work.request if busy else "",
                                placeholder="For example, add a Clear button.", max_chars=MAX_REQUEST_CHARS,
                                key="submitted_feedback" if busy else "revision_feedback", disabled=busy)
        model, manual_model = _model_input(
            provider, models, work, key=f"revision_model_{provider}",
            preferred=current_model, retain_current=True,
        )
        local_response_tokens = _local_response_limit(
            provider, work, key="revision_local_response_tokens",
            preferred=st.session_state.get("run_local_response_tokens", DEFAULT_LOCAL_RESPONSE_TOKENS),
        )
        if not busy and "revision_call_limit" not in st.session_state:
            st.session_state["revision_call_limit"] = DEFAULT_REVISION_CALLS
        max_calls = st.number_input(
            "Maximum calls for this change", min_value=2, max_value=MAX_REVISION_CALLS, step=2,
            value=work.max_calls if busy else None,
            key="submitted_revision_limit" if busy else "revision_call_limit", disabled=busy,
            help="Each attempt uses one engineer call and one review call. Stops early when the change passes review.",
        )
        calls_label = "agent calls" if provider == "local" else "paid calls"
        st.caption(f"Request changes sends your feedback to the team and authorizes additional {calls_label} up to this limit.")
        request_changes = st.form_submit_button("Request changes", disabled=busy, key=f"revise_{work.id}")
        refresh = provider in {"openai", "local"} and st.form_submit_button("Refresh models", disabled=busy)
    if refresh and not busy:
        st.session_state.pop("model_catalog", None)
        st.rerun()
    if request_changes and not busy:
        if not feedback.strip():
            st.warning("Describe the change you want.")
        elif not model or not model.strip():
            st.warning("Choose a model." if not manual_model else
                       "Enter a local model ID." if provider == "local" else "Enter a model or deployment name.")
        elif max_calls not in range(2, MAX_REVISION_CALLS + 1, 2):
            st.warning(f"Choose an even call limit from 2 to {MAX_REVISION_CALLS}.")
        else:
            _submit(work, provider_factory, provider, model.strip(), feedback.strip(), run,
                    max_calls=max_calls, local_response_tokens=local_response_tokens)

    st.caption("Approval saves this version locally. Discard ends this run.")
    save, decline = st.columns(2)
    if save.button("Approve and save", type="primary", key=f"approve_{work.id}", disabled=busy) and not busy:
        try:
            st.session_state["saved_path"] = str(work.decide(approve, run, output_dir()))
        except ValueError as error:
            st.error(str(error))
            return
        except OSError:
            st.error("Could not save this draft. Check the server output directory and try again.")
            return
        st.session_state.pop("work_stopped", None)
        st.rerun()
    if decline.button("Discard draft", key=f"discard_{work.id}", disabled=busy) and not busy:
        try:
            work.decide(reject, run)
        except ValueError as error:
            st.error(str(error))
            return
        st.session_state.pop("work_stopped", None)
        st.rerun()


def _result(run):
    st.success("Approved and saved")
    st.text(run.name)
    st.text(st.session_state["saved_path"])
    filename = project_slug(run.name)
    if run.output_kind == "source":
        st.download_button(
            "Download source bundle", data=approved_bundle(run), file_name=f"{filename}.zip",
            mime="application/zip", on_click="ignore",
        )
        st.info("Run this project separately. Extract the ZIP into a new folder and review README.md "
                "for setup and run instructions. The source has not been executed by this builder.")
    else:
        st.download_button(
            "Download HTML app", data=approved_html(run), file_name=f"{filename}.html",
            mime="application/octet-stream", on_click="ignore",
        )
        st.caption(
            "Open the downloaded HTML file offline for the first test and use sample data. "
            "The generated JavaScript runs when you open the file."
        )
    transcript = "\n\n".join(f"{message.role}\n{message.content}" for message in run.messages)
    st.download_button(
        "Download transcript", data=transcript, file_name=f"{filename}-transcript.txt",
        mime="text/plain", on_click="ignore",
    )
    if run.output_kind == "source":
        return
    if st.session_state.get("published"):
        st.text(st.session_state["published"])
        return
    try:
        target = configured_target()
        if target:
            st.subheader("Publish approved artifact")
            st.text(f"{target} · {BRANCH}\ngenerated/{run.id}/index.html")
            if st.button("Publish to this destination", key=f"publish_{run.id}_{target}"):
                st.session_state["published"] = publish(run, target)
                st.rerun()
    except ValueError as error:
        st.error(str(error))


def _show_history():
    history = list(st.session_state.get("run_history", {}).values())
    if not history:
        return
    st.subheader("Run history")
    st.table([
        {"Attempt": f"{index} · {item['kind']}", "Provider / model": item["model"],
         "Calls": item["calls"], "Time": f"{item['duration']:.1f}s", "Result": item["result"]}
        for index, item in enumerate(history, 1)
    ])
    calls = sum(item["calls"] for item in history)
    duration = sum(item["duration"] for item in history)
    st.caption(f"Total · {calls} calls · {duration:.1f}s")


def _unlock_workspace(access):
    # A submit callback runs before the page is rebuilt, so even failed and
    # throttled submissions can discard the password widget's value at once.
    code = st.session_state.pop("workspace_code", "")
    attempts = st.session_state.setdefault("workspace_attempts", WorkspaceAccess())
    verified = attempts.verify(code, access)
    if verified:
        st.session_state.pop("workspace_attempts")
        st.session_state.pop("unlock_error", None)
        st.session_state["workspace_unlocked"] = access
    elif verified is None:
        st.session_state["unlock_error"] = "Verification is busy or cooling down. Wait a few seconds and try again."
    else:
        st.session_state["unlock_error"] = "Incorrect workspace code. Wait a moment before retrying."


def _workspace_open():
    access = os.getenv("CAPSTONE_WORKSPACE_ACCESS")
    if not access or len(access) != 96 or any(c not in "0123456789abcdef" for c in access):
        st.error("Start the workspace with Start App Builder.cmd or capstone-web.")
        return False
    if st.session_state.get("workspace_unlocked") == access:
        return True

    st.write("Enter the temporary workspace code shown in your terminal. Never enter a provider key here.")
    with st.form("unlock", clear_on_submit=True):
        st.text_input("Workspace code", type="password", key="workspace_code", autocomplete="off", max_chars=128)
        st.form_submit_button("Unlock workspace", on_click=_unlock_workspace, args=(access,))
    error = st.session_state.pop("unlock_error", None)
    if error:
        st.error(error)
    return False


def render(provider_factory=create_provider, model_loader=discover_models):
    st.set_page_config(page_title="Multi-Agent App Builder")
    st.title("Multi-Agent App Builder")
    if not _workspace_open():
        return
    if "work" not in st.session_state:
        st.session_state["work"] = WebWork()
    work = st.session_state["work"]
    run = st.session_state.get("run")
    _show_history()
    error = st.session_state.get("work_error")
    if not error and run is not None and run.status == "failed":
        error = run.error or "The workflow ended before a draft was ready."
    if error and not work.started:
        st.error(error)
    if st.session_state.get("work_stopped") and not work.started:
        st.info(st.session_state["work_stopped"])
    if run is None or run.status in {"failed", "stopped"}:
        _show_team()
        _start_run(provider_factory, work, model_loader)
        if work.started:
            _show_progress(work)
        if run is None or work.started:
            return

    if run.status == "awaiting_approval":
        _review(run, provider_factory, work, model_loader)
        if work.started:
            _show_progress(work)
    elif run.status == "approved":
        _result(run)
    elif run.status == "rejected":
        st.info("Draft discarded")

    st.subheader("Agent transcript")
    for index, message in enumerate(run.messages):
        label = "Your change request" if index and message.role == "User" else ROLE_NAMES[message.role]
        with st.expander(label, icon=ROLE_ICONS[message.role]):
            # Messages can contain active HTML, Markdown images, or other untrusted output.
            st.text(message.content)

    if run.status in {"approved", "rejected"} and st.button("Start another request"):
        for key in ("run", "run_model", "saved_path", "published", "elapsed", "work_error", "work",
                    "run_history", "revision_call_limit", "revision_model_openai", "revision_model_azure",
                    "revision_model_local", "work_stopped", "run_local_response_tokens",
                    "initial_local_response_tokens", "revision_local_response_tokens"):
            st.session_state.pop(key, None)
        st.rerun()


if __name__ == "__main__":
    render()
