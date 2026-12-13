# Improvement backlog

Feature ideas were last reviewed on 17 November 2026.

These ideas are not promised features or deadlines. Keep the proof of concept small and favor reliability and useful review over more configuration. See the [README](README.md) for current behavior and [validation record](VALIDATION.md) for verification scope.

## Candidates to evaluate next

| Idea | Benefit | Smallest useful scope | Evidence of completion |
| --- | --- | --- | --- |
| Repeatable local-model baseline | Find out which configurations are dependable before adding model combinations. | Use the existing [smoke script](README.md#opt-in-local-model-smoke-test) with one known configuration per server. Record server/model versions, response limit, pass/fail, calls and elapsed time across repeated runs. Keep generated projects and transcripts unsaved. | A short dated results table records successes and failures. HTML behavior and source-bundle structure/syntax remain separate results; no claim that generated Python was executed. |
| Show changes between drafts | Make human approval easier after a revision. | An expandable comparison of the previous and latest reviewed draft: HTML line changes, or added/removed/changed source files. Keep both drafts in session memory; no extra model call or automatic save. | The user can inspect changes before approving. Failed/stopped revisions preserve the last reviewed draft. Starting another request clears the comparison. |

The earlier live checks found mixed source-generation results. The reusable script exists, but repeated runs of that script have not yet established a reliable model baseline. Adding a results table does not require saving generated code.

## Deferred ideas

| Idea | Why defer it | When to reconsider |
| --- | --- | --- |
| Optional separate Product Owner/reviewer model | A stronger reviewer might help, but adds model selection, compatibility and loading behavior to verify. Different models can still miss the same bugs. | Repeated checks show review quality is the main weakness. Start with one optional override on the same provider/server, defaulting to the shared model, and compare results with the shared-model baseline. |
| Independent model for every role | Three choices add configuration and test combinations. On local servers, keeping models loaded uses more memory; swapping them can add delays. | The reviewer-only experiment shows a benefit and there is a concrete reason for the analyst and engineer to use different models too. |

The roles run sequentially; using different models would not inherently require three models loaded at once. Server loading/retention and each model's context limit would still need testing. Do not add automatic model loading management as part of these ideas without a separate need.

## Already available

- Change the model before **Request changes**, within the same provider/server. The next attempt receives the brief, plan, latest draft/review and feedback. The choice is locked while work runs; a failed revision keeps the previous reviewed draft.
- LM Studio and Ollama model dropdowns, refresh and manual fallback.
- Adjustable call budgets, local response limits, specific failure feedback and **Stop workflow**.
- Static HTML layout preview, downloadable source bundles and the opt-in local smoke script.

Keep one shared model per attempt as the default. Automatic model switching during an active attempt is not planned. Human approval and behavioral checks remain necessary even when an agent approves its review.

## How to maintain this list

Keep a brief purpose, scope and completion check for each candidate. When an idea is implemented, remove it from the open list and update the README; record significant verification in VALIDATION.md. Keep deferred ideas only while there is a useful reason to revisit them.

[GitHub Issues](https://docs.github.com/en/issues/tracking-your-work-with-issues/learning-about-issues/about-issues) is the usual place for individual bugs, enhancements and actionable tasks. If work moves there later, create one issue per chosen item with its scope and acceptance checks, then reference it here instead of maintaining duplicate task lists. [GitHub Projects](https://docs.github.com/en/issues/planning-and-tracking-with-projects/learning-about-projects/about-projects) adds a board or table across issues and pull requests; this small backlog does not need one yet.
