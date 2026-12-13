# Multi-Agent App Builder

Describe a small app or source project in Streamlit or the terminal. The Business Analyst turns the brief into requirements and a rough estimate. The Software Engineer delivers an HTML/JavaScript app or a source bundle to run separately. The Product Owner reviews the latest version and can send it back for a revision. You decide whether to save the result.

## Origins and development

I originally developed this project as a training capstone in 2025, following the course's multi-agent software-development brief.

I later restored and extended it with substantial implementation, testing and documentation assistance from ChatGPT/Codex, while directing the project's scope and evaluating its behavior.

The current version adds local-model support, interactive revisions, static HTML previews, downloadable source bundles and automated checks. It remains an educational project and a usable proof of concept.

The core training exercise matches Microsoft's public AI Developer Challenge 08. I believe the capstone was associated with the **Agentic AI Proficient Developer** program in 2025; that event connection remains tentative. The implementation is licensed under the [MIT License](LICENSE). See [Attribution and third-party notices](ATTRIBUTION.md) for the verified upstream source and its original MIT notice.

See the [improvement backlog](BACKLOG.md) for proposed and deferred ideas and [validation record](VALIDATION.md) for dated results and limitations. This README describes the current code.

## Open the app on Windows

If you have already installed the project, double-click **Start App Builder.cmd** in the project folder. You can also run `& '.\Start App Builder.cmd'` from PowerShell in that folder.

1. Choose `openai`, `azure` or `local` in the terminal, or press **Enter** for the suggested provider. For LM Studio or Ollama, follow [Local model servers](#local-model-servers). If the launcher asks for a key, paste it at the hidden prompt and press **Enter**. No characters appear as you type or paste. You can also press **Enter** with the prompt empty to explore. A key entered here lasts for this session.
2. At **Workspace access**, read the temporary code in your private terminal. Enter it in the [local workspace](http://127.0.0.1:8501) to unlock that tab. Never use a provider key in the browser. Keep this code private and out of screenshots and recordings.
3. Enter what you want to build in **Project brief**. For a first test, try “Build a calculator that adds two numbers.” Optionally enter a **Project name**, such as “Decimal Calculator”; leave it blank to use a short name from the brief. For OpenAI, choose from the models returned for the server key. The app selects `gpt-5.4-mini` when available, otherwise the selection starts blank. **Maximum calls for initial build** defaults to **5**. You can type an odd number from **3** to **15**, or use the step buttons. **Start workflow** sends your brief to the provider and authorizes calls up to that limit; cloud usage may be charged.
4. Leave **Output format** on **HTML app** for the static layout preview, or choose **Source bundle (ZIP)** for a project to run separately. The information tip beside the selector explains both formats. Keep the tab and terminal open. In **Review draft**, use **Preview layout** for HTML, or **Source file** to read the bundle's README and code. Use **Request changes** to adjust it, or **Approve and save** to keep this version. Download the approved HTML or ZIP if you want a second copy. **Stop workflow** stops an active workflow; **Ctrl+C** in the terminal stops the builder itself.

### First installation

The package declares Python 3.11 or newer; local verification and CI use Python 3.13. Open PowerShell in the project folder. These commands create its Python 3.13 environment and install the application and test tools.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
```

Once installed, use the launcher above. If port 8501 is in use, run `.\.venv\Scripts\capstone-web.exe --guided --port 8502`. To install just the application into another virtual environment, use `python -m pip install .`. The installed commands work outside the checkout.

### Who can use the workspace

The server listens on this computer only. Other local users and processes can reach it. Each launch generates a fresh 144-bit random code. The launcher shows it directly in the controlling terminal and passes only a salted SHA-256 verifier to the server. This check relies on a randomly generated code. Do not substitute a chosen password. Each new browser session needs the code before listing models, making calls, saving or publishing. A failed attempt delays retries in that session for up to eight seconds. The server checks one code at a time. If it is busy, try again shortly.

Use a private, interactive terminal in both launch modes. Close it after stopping the app, since the code can remain in terminal scrollback. Decline browser offers to save it. To revoke a code, stop the server with **Ctrl+C** and restart it. This desktop tool cannot protect against someone controlling your account or an unlocked tab.

## Configure the server

Choose **Azure OpenAI**, **OpenAI** or **Local server** at startup. The browser shows that provider. OpenAI and local model lists are fetched by the server using a cloud credential only for OpenAI, and kept in the browser session's server-side memory. **Refresh models** reloads the list without generating text. The dropdown selects the configured default only if the provider returns it. The model list includes several model types, so select a text chat model. The first agent request checks compatibility with this app. If model lookup fails, a manual model-ID field appears. This supports keys that permit generation but cannot list models. Local servers also allow manual entry when the list is empty.

For Azure, enter your resource's deployment name. The model catalog cannot supply deployment names. Listing deployments uses separate Azure management access, which this application does not configure. To change providers, restart the launcher. The backend calls text Chat Completions with a system message, conversation history and a completion-token limit. An incompatible or truncated response stops the run with a diagnostic. [OpenAI model list](https://developers.openai.com/api/reference/python/resources/models/methods/list) · [Azure deployment names](https://learn.microsoft.com/en-us/azure/developer/ai/how-to/switching-endpoints)

| Server variable | Purpose |
| --- | --- |
| `CAPSTONE_PROVIDER` | Provider for the web session: `azure`, `openai` or `local`. With no provider settings, guided launch suggests OpenAI and manual launch defaults to Azure. |
| `AZURE_OPENAI_ENDPOINT` | HTTPS Azure public-cloud resource endpoint under `openai.azure.com` or `services.ai.azure.com`. The app uses `/openai/v1/`. |
| `AZURE_OPENAI_DEPLOYMENT_NAME` | Default Azure deployment name from your resource. `AZURE_OPENAI_CHAT_DEPLOYMENT_NAME` also works. You can enter the name in the form. |
| `AZURE_OPENAI_API_KEY` | Server-side inference key for that Azure resource. |
| `OPENAI_MODEL` | Preferred direct OpenAI model, default `gpt-5.4-mini`. The web form selects it only when present in the returned list. |
| `OPENAI_API_KEY` | Server-side OpenAI project key for direct OpenAI. |
| `CAPSTONE_LOCAL_BASE_URL` | Local OpenAI-compatible API, default `http://127.0.0.1:1234/v1` for LM Studio. Use `http://127.0.0.1:11434/v1` for Ollama. |
| `CAPSTONE_LOCAL_MODEL` | Optional default local model ID. The dropdown selects it only if listed; otherwise choose a model. Manual fallback uses it as a starting value. |
| `CAPSTONE_LOCAL_API_KEY` | Unsupported on local HTTP. A configured key blocks local requests. Never supply a provider credential here. |
| `CAPSTONE_OUTPUT_DIR` | Optional absolute directory for approved files. Windows default is `%LOCALAPPDATA%\multi-agent-app-builder\artifacts`. |

For a manually configured launch, set the variables **before** starting the server in that PowerShell session. Have your credential manager inject the chosen key, or enter it at a hidden prompt in that session. Keep real keys outside OneDrive. The app reads process environment variables. The tracked `.env.example` documents nonsecret preferences.

A key pasted at the launcher's hidden prompt stays in the launcher and server processes. The launcher does not write it to a file, Windows settings, or browser storage. Closing the webpage leaves the server running. Press **Ctrl+C** in the terminal to stop it. Any original copy of the key, such as the file you copied it from, remains in its original location.

For an Azure session, run these commands in PowerShell.

```powershell
$env:CAPSTONE_PROVIDER = 'azure'
$env:AZURE_OPENAI_ENDPOINT = Read-Host 'Azure resource endpoint'
$env:AZURE_OPENAI_DEPLOYMENT_NAME = Read-Host 'Deployment name'
$env:AZURE_OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Azure inference key' -AsSecureString)).Password
```

For a direct OpenAI session, run these two commands.

```powershell
$env:CAPSTONE_PROVIDER = 'openai'
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'OpenAI project key' -AsSecureString)).Password
```

Then run `.\.venv\Scripts\capstone-web.exe` in the same terminal and open [the local workspace](http://127.0.0.1:8501).

Only submit when you intend to use the selected provider. One brief of up to 4,000 characters uses at most the selected call limit. Cloud calls allow up to 3,000 completion tokens per call. Local calls use **Local response limit**, with **3,000 tokens** as the default and **6,000 tokens** as the other option. Three calls cover the analyst's plan, the engineer's first build and the owner's review. Each automatic revision adds two calls. At the maximum of 15 calls, this allows one planning call and seven build/review cycles. The workflow stops early when the draft passes review, or reports failure when the limit is exhausted.

Each **Request changes** has its own call limit, defaulting to **2**, with even values from **2** to **14**. Each pair lets the engineer revise and the owner review. Further attempts within that limit can address review findings. Model-list lookups are excluded from these generation limits. Cost depends on the selected model and token usage.

Each HTTP request has an overall time limit, including the wait for headers and the response body. Cloud generation allows 120 seconds, local generation 300 seconds, and model lists and smoke-test metadata 15 seconds. Local generation also limits connection setup to 5 seconds. The builder requests uncompressed replies and rejects compressed responses and bodies over 2 MiB before JSON parsing. These limits are separate from the generation token budget. The SDK does not retry. If a cloud request times out, check provider usage before starting another run. Provider credentials and endpoint configuration stay on the server. Provider calls send the brief and preceding agent responses. [Azure v1 API](https://learn.microsoft.com/en-us/azure/ai-foundry/openai/api-version-lifecycle) · [OpenAI model and pricing](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

### Local model servers

The builder connects to a server you run separately. It does not start servers, download models or issue explicit load/unload commands. The server may load an already downloaded model when inference is requested and retain it according to its own settings.

| Runner | Setup | API base URL |
| --- | --- | --- |
| LM Studio | Load a chat model, then start the server in the **Developer** tab. Copy the model identifier shown there. | `http://127.0.0.1:1234/v1` |
| Ollama | Start Ollama and make a chat model available. Copy its exact name, including any tag, from `ollama list`. | `http://127.0.0.1:11434/v1` |

Choose `local` in the launcher and enter the matching address. You can leave the default model ID blank and choose **Local model** in the app. Use a trusted server that accepts requests without a reusable credential. If your server requires authentication, this local connector is unsuitable. Keep existing server security settings in place. The app uses text Chat Completions with `max_tokens`. [LM Studio server](https://lmstudio.ai/docs/developer/core/server) · [LM Studio authentication](https://lmstudio.ai/docs/developer/core/authentication) · [Ollama compatibility](https://docs.ollama.com/api/openai-compatibility)

The dropdown lists models reported by the configured server through `/v1/models`, omitting IDs with characters this app cannot submit. **Refresh models** updates it in both the initial build and revision forms, without an agent call. A failed lookup or empty usable list switches to **Local model ID** for manual entry; refresh again after fixing the connection or making a model available. A listed model may still need loading by the server. The app does not download or load models as part of lookup. [LM Studio model list](https://lmstudio.ai/docs/developer/openai-compat/models)

All three roles use the selected model sequentially. This does not require three copies of the model in memory. RAM/VRAM use depends on the model, context length and server settings. Use a chat/instruction model that can follow the output format and review instructions. Smaller models may need more revisions or fail validation. You can choose a different model when requesting changes; make it available in the server first. Switching can add loading time or memory use if the server retains the previous model. Separate models for individual roles are not currently supported.

**Local response limit** caps each agent response, separately from the maximum number of calls. Tokens are pieces of text. Choose **6,000 tokens** if a response is cut off at the default **3,000**; longer responses can take more time and must fit the server's context limit. This setting does not enlarge that context limit. It applies to both HTML and source bundles, and appears in the initial build and **Request changes** forms. The first change request inherits the draft's limit; you can choose another value for the revision. The control locks while a run is active and retains the submitted choice after a failure or stop. The value stays in session memory, with no settings file written; **Start another request** resets it to 3,000. This option can help with truncation but does not resolve other model-quality or review-format problems.

A user reported a successful calculator build in LM Studio with `gemma4-26b-a4b-prism-pro-dq` on 15 November 2026, from a request to sum two numbers. See the [validation record](VALIDATION.md) for the scope of this manual test.

Automated local checks on the same date used LM Studio with `google/gemma-4-12b-qat` and Ollama with `hermes3:8b`, without downloading models or saving generated projects. Model selection and refresh worked in both web sessions. Both models produced calculators that passed arithmetic and Clear-button checks after feedback. Source-bundle results were mixed: Gemma produced one verified Python bundle but also reached the response limit; Hermes repeatedly failed to return the required review verdict. These checks found and fixed a local agent-handoff issue; they do not establish reliable generation for every model or request. These earlier tests predate the static preview. See [earlier live model checks](VALIDATION.md#earlier-live-model-checks) for limitations.

The address must use HTTP, a loopback host (`127.0.0.1`, `localhost` or `[::1]`), and the `/v1` path. Remote/LAN addresses, embedded credentials, queries and redirects are rejected. Cloud credentials and account headers are excluded from local requests. HTTP on loopback cannot verify which process owns the port. Confirm the intended server is running before submitting any prompt. Use only nonsensitive briefs on a trusted computer. Another local process on that port could receive your prompt or return misleading data. The model server controls its own logs and inference routing. For local-only processing, select a downloaded, locally hosted model and check the server's settings; a local API address alone does not prove that inference stays on your computer. Ollama can route some models to its cloud service. [Ollama local and cloud APIs](https://docs.ollama.com/api/openai-compatibility)

If a connection fails, check that the server is running at the displayed address. For a missing model, copy its exact server ID. For context or memory errors, shorten the request or adjust the model/server configuration. **Stop workflow** cancels the local wait. Check the provider before retrying.

## Review a run

1. Choose the model and submit a brief such as “Build a calculator that adds two numbers, including negative numbers.”
2. Watch the current role and its task. The name, brief, output format, model, call limit and submit button lock while the run is active. If the build fails or is stopped, these values remain available to edit and submit again. The analyst's plan and the owner's review appear as each finishes. The full messages are available in **Agent transcript**.
3. In **Review draft**, inspect the numbered code under **View index.html source**. **Preview layout** shows a simplified, inactive view of the page. For a source bundle, use **Source file** to read the README and each file.
4. To keep working, describe one change (for example, “Add a Clear button”), choose the model and **Maximum calls for this change**, and select **Request changes**. The model defaults to the current draft's model; you can choose another OpenAI model, Azure deployment or local model within the same provider. The selected model handles both engineering and review for that change. **Refresh models** updates the OpenAI or local list; manual entry is available if lookup fails or the local list is empty. The review controls lock while the agents work. If the revision fails or is stopped, the previous draft stays intact and your feedback, selected model and limit remain available to retry. Review the new version before saving.
5. **Approve and save** writes the reviewed version to `<output directory>/<project-name>-<run ID>/index.html` or `source.zip`, and enables artifact and transcript downloads. The unique ID keeps projects with the same name separate. Downloads use recognizable names such as `decimal-calculator.html`, `decimal-calculator.zip`, and `decimal-calculator-transcript.txt`. To reuse an existing folder, set the absolute output directory before launch. The builder does not move older files. **Discard draft** ends the run. Keep the same tab open during generation. Closing or refreshing it can lose access to the draft while the submitted work continues on the server. Approved files survive in the output directory.

**Stop workflow** cancels the active local HTTP request and prevents further calls. The provider may keep working or charge for a submitted request. Stopping an initial build returns you to the form. Stopping a change request preserves the reviewed draft and feedback. Neither action saves automatically.

The web server accepts two active workflows at a time. A workflow stops if its tab misses progress updates for 60 seconds, including when a browser suspends a background tab. Provider operations have overall deadlines of 300 seconds for local generation, 120 for cloud generation and 15 for model lists. The client requires uncompressed responses and limits each to 2 MiB before parsing.

**Run history** shows one row per completed initial build or change request, including **Failed** and **Stopped** outcomes. Each row records the model, attempted generation calls, elapsed time and outcome. The total beneath the table adds those attempts. Failed or stopped provider requests count as attempts, so this is not a billing statement. The history stays in the current browser session and clears when you choose **Start another request**.

## Supported output

**HTML app (.html)** contains a page with inline CSS and JavaScript. Approval saves the full document as `index.html`. Its download uses the project name.

**Preview layout** is off by default and closes when a revision starts. The sandboxed frame displays text and simplified controls. It omits generated styles, scripts, links, images and embedded documents. Very large or complex layouts may be unavailable. Use the source view for a complete review.

**Downloaded HTML can run code.** Open only files you trust, in a separate environment with sample data. The static preview cannot validate calculations, interaction or safety.

**Source bundle (.zip)** is a compressed archive containing a project's source files and README. ZIP is a packaging format, not a programming language. It supports small projects in other languages or with multiple files, such as a Python command-line calculator or a simple Node.js service. Extract it, read the README, and set up and run the project separately; it has no static layout preview in this builder. The agents return a JSON file manifest, which the builder checks and packages in memory. A bundle must contain a nonempty `README.md` and at least one other nonempty file, with at most 20 UTF-8 text files totaling 256 KiB. Paths must be safe relative paths; duplicate paths, traversal, Windows device names and version-control metadata are rejected. Binaries and installed dependencies are not bundled. The response limit is 3,000 tokens by default, optionally 6,000 for local models, so keep requests small.

Source projects must be extracted into a new folder and run separately using the README. The builder does not extract, execute, install or test their code. Agent review and file validation do not prove functionality or safety. Review the instructions and source before running them, and use sample data for the first test.

An invalid output triggers another build/review attempt if calls remain. The engineer receives the specific validation reason, such as invalid JSON, a missing README or an unsafe filename; the reviewer is told about the same validation failure. If a review lacks the required final decision, the next reviewer turn gets a format reminder. These corrections use the existing call allowance.

When the call limit is reached, the error explains the last attempt: invalid output, changes requested by the Product Owner, a missing valid review verdict, or a combination. A failed change request preserves the previous reviewed draft. HTML must be a complete document with inline JavaScript; it can still have bugs or use a blocked dependency, so review the source and test only drafts you trust.

### Saved files and temporary files

Drafts, transcripts, ZIP assembly and the HTML preview stay in memory during the session. The preview creates no generated files on the server. **Approve and save** writes only the final `index.html` or `source.zip` into the configured output directory; generated source files are never unpacked there. Browser downloads create an additional copy in the location you choose. These saved files remain until you delete them.

Saving uses a temporary `.saving-*` file in the run's output folder, then atomically replaces the final file. The temporary file is removed on normal success or failure. A failed save can leave an empty folder; a forced process shutdown during saving can leave the unfinished temporary file. Normal Python/browser caches are separate from generated project output. When you run an exported project yourself, its runtime may create caches, dependencies or other files; the builder does not manage those.

## Terminal workflow

The CLI runs an initial build/review workflow, prints the role responses and requests a decision. Automatic build/review retries use its call allowance. Use the web interface for **Request changes**, static layout preview and run history. Its `--max-calls` option accepts the same odd limits from 3 to 15 and defaults to 5. Add `--output-format source` to generate a source ZIP; the default is HTML. Use `--name 'Decimal Calculator'` to name its saved folder, or omit it to derive a name from the brief. Names are shortened and converted to safe filenames locally, without another model call. Type `APPROVED` to save, or press Enter to reject.

For the local provider, `--local-response-tokens` accepts `3000` (default) or `6000`. The larger limit applies to every agent response in that run. A 6,000-token override is rejected for cloud providers.

```powershell
.\.venv\Scripts\capstone.exe --provider azure --model 'your-deployment' --max-calls 5 'Build a calculator that adds two numbers.'
.\.venv\Scripts\capstone.exe --provider openai --output-format source 'Build a Python command-line calculator with a README.'
.\.venv\Scripts\capstone.exe --provider local --model 'your-local-model-id' --local-response-tokens 6000 'Build a calculator that adds two numbers.'
```

## Optional private artifact publication

Leave publishing disabled for local use. After approving HTML, you can separately choose to send that file to a dedicated private GitHub repository. Inspect the source for personal data, sensitive content and executable code first. Only the HTML goes to `generated/<run ID>/index.html`. Transcripts and source ZIPs stay local.

An operator must provide all four values in the trusted server environment. The application does not load dotenv files. Keep deployment values outside the source tree.

| Server variable | Required value |
| --- | --- |
| `CAPSTONE_PUBLISH_REPOSITORY` | Exact, case-sensitive `owner/repository` of an active private repository. |
| `CAPSTONE_PUBLISH_REPOSITORY_ID` | Its numeric GitHub repository ID. Reusing a name for another repository must not redirect writes. |
| `CAPSTONE_PUBLISH_LOGIN` | Approved GitHub login to use as both author and committer name. It must match the account used by the server's GitHub CLI. |
| `CAPSTONE_PUBLISH_EMAIL` | Approved GitHub noreply address for both roles, either `LOGIN@users.noreply.github.com` or `ID+LOGIN@users.noreply.github.com` with that account's numeric user ID. |

Install the official GitHub CLI in the system Program Files folder under `GitHub CLI\gh.exe` on Windows or at `/usr/bin/gh` on Linux. On Unix the launcher and publisher only start external helpers if every path component is on local Linux ext2/3/4, XFS or Btrfs and passes the permission checks with no extended ACL. If verification is unavailable, open the workspace manually and leave publishing off. Use a system-managed installation with no links or untrusted write access to the executable or its parent directories. The publisher ignores `PATH` and refuses an unverified installation before starting the CLI. Grant Contents write access only where needed. The branch `capstone-artifacts` must exist separately from the default branch. The UI shows the destination before sending. The CLI asks for `PUBLISH`. Keep the destination, visibility, branch settings and account stable during the operation. GitHub account activity may still identify the account.

The publisher checks the repository and account before a create-only [Contents API request](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents). It supplies both identities explicitly. It then checks the creating commit, raw identities, message, file path and Git blob. A retry must establish the same provenance. If the result is unconfirmed, stop and inspect the branch and [raw commit](https://docs.github.com/en/rest/git/commits#get-a-commit-object) before acting. The write may already have succeeded. Verification cannot retract it.

## Run the checks

The test suite runs the real workflow, CLI, UI and filesystem operations. Tests supply model responses and intercept provider and GitHub calls at their external boundaries; `pytest` does not run live model inference. Some tests intentionally save fixture HTML/ZIP files to temporary directories. The separate opt-in smoke script below makes live local model calls while keeping source ZIPs and drafts in memory, without saving generated project files.

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m pytest -q
```

With Microsoft Edge already installed, you can skip the Chromium download and select Edge for the test process.

```powershell
$env:CAPSTONE_BROWSER_CHANNEL = 'msedge'
.\.venv\Scripts\python.exe -m pytest -q
```

On Ubuntu systems that restrict unprivileged user namespaces, use an installed Google Chrome with its supported sandbox profile: set `CAPSTONE_BROWSER_CHANNEL=chrome` for pytest, or pass `--browser chrome` to the smoke script. CI uses Chrome for these sandboxed smoke-preview checks; the other browser tests use Chromium. Keep the browser sandbox enabled; the smoke script fails before model calls if the selected browser cannot start securely. See [Chromium's Linux sandbox guidance](https://chromium.googlesource.com/chromium/src/+/main/docs/security/apparmor-userns-restrictions.md).

### Opt-in local model smoke test

The reusable script checks a calculator, a Clear-button revision and a Python source bundle against **one local server per invocation**. It is separate from the offline test suite. Start LM Studio or Ollama yourself and choose an already downloaded chat model. For LM Studio, load it before running the test. The script requires the project's test dependencies (`pip install -e ".[test]"` in the virtual environment) and an installed browser. Windows defaults to Microsoft Edge. Use `--browser chrome` for installed Google Chrome or `--browser chromium` for Playwright's Chromium on systems that support its sandbox.

Run from the project folder, replacing the model ID with one available locally:

```powershell
# LM Studio, default port 1234
.\.venv\Scripts\python.exe -B -m capstone.local_smoke --server lmstudio --model google/gemma-4-12b-qat

# Ollama, default port 11434
.\.venv\Scripts\python.exe -B -m capstone.local_smoke --server ollama --model hermes3:8b
```

On Linux, use `.venv/bin/python` instead. Add `--local-response-tokens 6000` to raise the default 3,000-token cap per response, or `--base-url http://127.0.0.1:PORT/v1` for a different local port. The selected server determines the default address; the script ignores inherited cloud provider/model settings and `CAPSTONE_LOCAL_BASE_URL`. The smoke check refuses a configured `CAPSTONE_LOCAL_API_KEY` before contacting a server. The browser subprocess receives no provider credentials.

The script first checks browser availability and the server's native model metadata. LM Studio must report loaded local GGUF/MLX chat weights; Ollama must report a local GGUF completion model without remote routing fields. Unknown metadata and cloud aliases fail before generation. This relies on a trusted local server reporting its configuration accurately; do not point it at a proxy. No model downloads, server configuration changes or explicit load/unload commands are made. Ollama may load an already downloaded model for inference and retain it under its own settings. [LM Studio model metadata](https://lmstudio.ai/docs/developer/rest/list) · [Ollama response fields](https://github.com/ollama/ollama/blob/main/api/types.go)

Each invocation allows **at most 12 generation calls**: five for HTML, two for the revision and five for the independent source bundle. These are ceilings; passing reviews finish early. There are no extra repair attempts or SDK retries. The current local request timeouts apply, so a slow run can take several minutes. Ctrl+C stops the script; check the server because an in-flight response may continue there.

The smoke script checks the requested calculator controls, their IDs, the Clear revision and the static layout. It never runs model-generated JavaScript or verifies its arithmetic. The ZIP stays in memory: checks cover its contents, README and Python syntax, **not execution or correctness of the generated Python**. A failed initial build skips its revision; the independent source check still runs. Any required failure makes the overall result fail. Exit codes are `0` for pass, `1` for check/generation failure, `2` for setup failure and `130` for interruption.

Only progress and results are printed. There is no approval, save, download, extraction, transcript file or GitHub action. Drafts and ZIP bytes are discarded when the process exits. The browser uses a temporary profile and closes it after each check; ordinary browser/runtime caches and model-server logging remain governed by those applications.

See [the validation record](VALIDATION.md) for dated acceptance results and remaining live checks.
