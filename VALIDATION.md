# Validation record

## Release review, 13 December 2026

This educational application uses human approval and automated checks. Neither establishes that generated software is correct or safe to run.

Use [Run the checks](README.md#run-the-checks) to reproduce the offline tests with the declared dependencies. The review environment uses Python 3.13 on Windows, an installed Edge browser and temporary test folders.

- Workflow tests cover call limits, revisions, failure recovery, saving and downloads. Browser tests use controlled fixtures.
- Workspace tests cover the per-launch random code, salted SHA-256 verification, concurrent access, independent retry delays and recovery. Local HTTP refuses reusable provider credentials. Provider checks cover time limits, Stop, lost progress updates, capacity recovery and response size. Disconnecting cannot guarantee that a provider stops work or billing.
- The static preview allows a limited layout and escaped text. Generated JavaScript is never needed for the preview. Review downloaded files before using them.
- [Private artifact publishing](README.md#optional-private-artifact-publication) uses a simulated GitHub API in tests. Checks cover the repository and account, both commit identities, the approved content and recovery after an interrupted response. A failed confirmation requires manual inspection.

The offline suite uses no live inference or GitHub writes. Live provider compatibility, generated app behavior, private publishing and hosted CI require separate verification. See the [opt-in local smoke test](README.md#opt-in-local-model-smoke-test) for structural checks with an existing model.

## Earlier live model checks

On 15 November 2026, a user reported a working two-number calculator in LM Studio. Earlier automated checks with LM Studio and Ollama produced working calculator examples after feedback. Source bundles were less reliable, with truncation and missing review decisions. These results predate the static preview. They do not establish current model quality or repeatability.
