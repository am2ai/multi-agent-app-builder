import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from capstone.workflow import (
    MAX_REQUEST_CHARS,
    MAX_RESPONSE_CHARS,
    READY,
    approve,
    approved_bundle,
    approved_html,
    reject,
    revise_workflow,
    run_workflow,
)


HTML = "<!doctype html><html><body><output>0</output><script>let total = 0;</script></body></html>"
FENCE = "\x60\x60\x60"
CODE = f"{FENCE}html\n{HTML}\n{FENCE}"
REVIEW = f"Checked the implementation against the criteria.\n{READY}"
SOURCE_FILES = {
    "README.md": "Run separately with Python 3.13. Run python main.py after inspecting the source.",
    "main.py": "raise RuntimeError('Generated code must not execute inside the builder')\n",
}
SOURCE_CODE = f"{FENCE}json\n" + json.dumps({
    "files": [{"path": path, "content": content} for path, content in SOURCE_FILES.items()],
}) + f"\n{FENCE}"


class WorkflowTests(unittest.TestCase):
    def test_source_bundle_is_reviewed_then_saved_without_extracting_or_executing(self):
        provider = Mock(side_effect=["Plan a Python project", SOURCE_CODE, REVIEW])
        run = run_workflow("Build a Python command-line app.", provider, output_kind="source", name="Python Calculator")
        self.assertEqual((run.status, run.output_kind, run.html), ("awaiting_approval", "source", ""))
        self.assertEqual(run.source_files, SOURCE_FILES)
        self.assertEqual(provider.call_count, 3)
        with self.assertRaises(ValueError):
            approved_bundle(run)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(list(Path(directory).iterdir()), [])
            artifact = approve(run, directory)
            self.assertEqual(artifact, Path(directory) / f"python-calculator-{run.id}" / "source.zip")
            self.assertEqual(artifact.read_bytes(), approved_bundle(run))
            with ZipFile(io.BytesIO(approved_bundle(run))) as bundle:
                self.assertEqual(set(bundle.namelist()), set(SOURCE_FILES))
                for path, content in SOURCE_FILES.items():
                    self.assertEqual(bundle.read(path).decode("utf-8"), content)
            self.assertEqual(list(artifact.parent.iterdir()), [artifact])
            with patch("capstone.workflow.os.replace") as replace:
                self.assertEqual(approve(run, directory), artifact)
                replace.assert_not_called()
        with self.assertRaises(ValueError):
            approved_html(run)

    def test_source_revision_replaces_the_bundle_and_failed_revision_preserves_it(self):
        run = run_workflow("Python app", Mock(side_effect=["Plan", SOURCE_CODE, REVIEW]), output_kind="source")
        original_id = run.id
        original_messages = run.messages.copy()
        for reply in (CODE, SOURCE_CODE.replace("main.py", "../main.py")):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                revise_workflow(run, "Add a greeting", Mock(side_effect=[reply, REVIEW]))
            self.assertEqual(run.source_files, SOURCE_FILES)
            self.assertEqual(run.messages, original_messages)
            self.assertEqual(run.status, "awaiting_approval")
        replacement = SOURCE_CODE.replace("raise RuntimeError", "raise ValueError")
        revise_workflow(run, "Change the exception", Mock(side_effect=[replacement, REVIEW]))
        self.assertEqual(run.id, original_id)
        self.assertEqual(run.output_kind, "source")
        self.assertIn("raise ValueError", run.source_files["main.py"])
        self.assertEqual(run.source_files["README.md"], SOURCE_FILES["README.md"])
        self.assertEqual(run.messages[len(original_messages)].content, "Change the exception")

    def test_source_save_failure_removes_temporary_file_and_allows_retry(self):
        run = run_workflow("Python app", Mock(side_effect=["Plan", SOURCE_CODE, REVIEW]), output_kind="source")
        with tempfile.TemporaryDirectory() as directory:
            with patch("capstone.workflow.os.replace", side_effect=OSError("Save interrupted")):
                with self.assertRaises(OSError):
                    approve(run, directory)
            self.assertEqual(run.status, "awaiting_approval")
            self.assertEqual(list((Path(directory) / f"python-app-{run.id}").iterdir()), [])
            with self.assertRaises(ValueError):
                approved_bundle(run)
            self.assertTrue(approve(run, directory).is_file())

    def test_invalid_source_and_output_format_cannot_be_approved(self):
        for kind in ("python", "", None):
            with self.subTest(kind=kind):
                provider = Mock()
                run = run_workflow("App", provider, output_kind=kind)
                self.assertEqual(run.status, "failed")
                provider.assert_not_called()
        run = run_workflow("Python app", Mock(side_effect=["Plan", CODE, REVIEW]),
                           output_kind="source", max_calls=3)
        self.assertEqual(run.status, "failed")
        self.assertFalse(run.source_files)
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            approve(run, directory)

    def test_handoffs_use_role_specific_instructions_and_prior_messages(self):
        provider = Mock(side_effect=["Requirements and estimate", CODE, REVIEW])
        events = []
        run = run_workflow(" Build a calculator. ", provider, events.append)
        self.assertEqual(run.status, "awaiting_approval")
        self.assertEqual(run.html, HTML)
        self.assertEqual(events, run.messages)
        self.assertEqual([m.role for m in events],
                         ["User", "BusinessAnalyst", "SoftwareEngineer", "ProductOwner"])
        self.assertEqual(events[0].content, "Build a calculator.")
        for index, call in enumerate(provider.call_args_list, 1):
            role, instructions, history = call.args
            self.assertEqual(role, events[index].role)
            self.assertIn(role, instructions)
            self.assertEqual(list(history), events[:index])

    def test_reviewer_can_request_and_verify_a_complete_revision(self):
        revised = HTML.replace("let total = 0", "const total = 42")
        provider = Mock(side_effect=["Plan", CODE, "Missing reset.\nCHANGES REQUESTED",
                                     CODE.replace(HTML, revised), REVIEW])
        run = run_workflow("Calculator", provider)
        self.assertEqual(run.status, "awaiting_approval")
        self.assertEqual(run.html, revised)
        self.assertIn("Missing reset.", provider.call_args_list[3].args[2][-1].content)
        self.assertEqual(provider.call_count, 5)

    def test_selected_call_limits_end_with_a_review_without_extra_calls(self):
        for limit in (3, 5, 7, 15):
            with self.subTest(limit=limit):
                replies = ["Plan"] + [CODE, "CHANGES REQUESTED"] * 8
                provider = Mock(side_effect=replies)
                run = run_workflow("Calculator", provider, max_calls=limit)
                self.assertEqual(run.status, "failed")
                self.assertEqual(provider.call_count, limit)
                self.assertEqual(provider.call_args.args[0], "ProductOwner")
                self.assertIn(str(limit), run.error)
                self.assertFalse(run.html)

    def test_selected_call_limit_allows_early_success_and_later_recovery(self):
        for limit in (3, 5, 7, 15):
            with self.subTest(limit=limit):
                provider = Mock(side_effect=["Plan", CODE, REVIEW])
                self.assertEqual(run_workflow("Calculator", provider, max_calls=limit).status, "awaiting_approval")
                self.assertEqual(provider.call_count, 3)
        provider = Mock(side_effect=["Plan", CODE, "CHANGES REQUESTED", CODE,
                                     "CHANGES REQUESTED", CODE, REVIEW])
        self.assertEqual(run_workflow("Calculator", provider, max_calls=7).status, "awaiting_approval")
        self.assertEqual(provider.call_count, 7)

    def test_invalid_call_limits_fail_before_calling_provider(self):
        for limit in (None, True, False, 3.0, "5", 0, 1, 2, 4, 16, 17):
            with self.subTest(limit=limit):
                provider = Mock()
                self.assertEqual(run_workflow("Calculator", provider, max_calls=limit).status, "failed")
                provider.assert_not_called()

    def test_human_revisions_work_from_the_latest_reviewed_draft(self):
        run = run_workflow("Calculator", Mock(side_effect=["Plan", CODE, REVIEW]))
        original_id = run.id
        for index, feedback in enumerate(["Add a Clear button", "Rename it Reset"], 1):
            prior = run.messages.copy()
            replacement = CODE.replace("let total = 0", f"let total = {index}")
            provider = Mock(side_effect=[replacement, REVIEW])
            events = []
            self.assertIs(revise_workflow(run, feedback, provider, events.append), run)
            self.assertEqual([call.args[0] for call in provider.call_args_list], ["SoftwareEngineer", "ProductOwner"])
            engineer, owner = provider.call_args_list
            self.assertEqual(list(engineer.args[2]), prior[:2] + prior[-2:] + [events[0]])
            self.assertEqual(events[0].role, "User")
            self.assertEqual(events[0].content, feedback)
            self.assertEqual(owner.args[2][-1].content, replacement)
            self.assertEqual(run.messages, prior + events)
            self.assertEqual((run.status, run.id), ("awaiting_approval", original_id))
            self.assertIn(f"let total = {index}", run.html)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(approve(run, directory).read_text(encoding="utf-8"), run.html)

    def test_failed_revision_preserves_the_reviewed_draft_for_retry(self):
        run = run_workflow("App", Mock(side_effect=["Plan", CODE, REVIEW]))
        prior = run.messages.copy()
        for replies in ([ValueError("Timeout")], [CODE, RuntimeError("private provider data")],
                        ["No HTML fence", REVIEW], [CODE, "Missing reset.\nCHANGES REQUESTED"]):
            with self.subTest(replies=replies):
                with self.assertRaises(ValueError) as error:
                    revise_workflow(run, "Add a reset", Mock(side_effect=replies))
                self.assertNotIn("private", str(error.exception))
                self.assertEqual((run.html, run.messages, run.status), (HTML, prior, "awaiting_approval"))
        revise_workflow(run, "Add a reset", Mock(side_effect=[CODE, REVIEW]))
        self.assertEqual(run.messages[len(prior)].content, "Add a reset")

    def test_revision_limits_preserve_the_prior_draft_on_exhaustion(self):
        run = run_workflow("Calculator", Mock(side_effect=["Plan", CODE, REVIEW]))
        prior = run.messages.copy()
        for limit in (2, 4, 14):
            for document, review in ((CODE, "CHANGES REQUESTED"), ("invalid HTML", REVIEW)):
                with self.subTest(limit=limit, document=document):
                    provider = Mock(side_effect=[document, review] * (limit // 2))
                    events = []
                    with self.assertRaisesRegex(ValueError, f"{limit}-call limit"):
                        revise_workflow(run, "Add a Clear button", provider, events.append, max_calls=limit)
                    self.assertEqual(provider.call_count, limit)
                    self.assertEqual(provider.call_args.args[0], "ProductOwner")
                    self.assertEqual(sum(message.role == "User" for message in events), 1)
                    self.assertEqual((run.html, run.messages, run.status), (HTML, prior, "awaiting_approval"))

    def test_revision_retries_carry_review_feedback_and_stop_early(self):
        for first_document in (CODE, "invalid HTML"):
            with self.subTest(first_document=first_document):
                run = run_workflow("Calculator", Mock(side_effect=["Plan", CODE, REVIEW]))
                prior = run.messages.copy()
                replacement = CODE.replace("let total = 0", "let total = 1")
                provider = Mock(side_effect=[first_document, "Reset still missing.\nCHANGES REQUESTED",
                                             replacement, REVIEW])
                events = []
                self.assertIs(revise_workflow(run, "Add a reset", provider, events.append, max_calls=14), run)
                self.assertEqual(provider.call_count, 4)
                self.assertEqual(provider.call_args_list[2].args[2][-1].content,
                                 "Reset still missing.\nCHANGES REQUESTED")
                self.assertEqual("format check" in provider.call_args_list[2].args[1], first_document != CODE)
                self.assertEqual(run.messages, prior + events)
                self.assertEqual(sum(message.role == "User" for message in events), 1)
                self.assertEqual(run.html, HTML.replace("let total = 0", "let total = 1"))
                self.assertEqual(run.status, "awaiting_approval")

    def test_invalid_revision_limits_and_later_provider_failure_preserve_draft(self):
        run = run_workflow("Calculator", Mock(side_effect=["Plan", CODE, REVIEW]))
        prior = run.messages.copy()
        unused = Mock()
        for limit in (None, True, False, 2.0, "2", 0, 1, 3, 15, 16):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                revise_workflow(run, "Add a reset", unused, max_calls=limit)
        unused.assert_not_called()
        provider = Mock(side_effect=[CODE, "CHANGES REQUESTED", ValueError("Timed out")])
        with self.assertRaisesRegex(ValueError, "Timed out"):
            revise_workflow(run, "Add a reset", provider, max_calls=4)
        self.assertEqual(provider.call_count, 3)
        self.assertEqual((run.html, run.messages, run.status), (HTML, prior, "awaiting_approval"))

    def test_invalid_or_overlapping_revision_never_starts_another_call(self):
        run = run_workflow("App", Mock(side_effect=["Plan", CODE, REVIEW]))
        unused = Mock()
        for feedback in (" ", "x" * (MAX_REQUEST_CHARS + 1)):
            with self.assertRaises(ValueError):
                revise_workflow(run, feedback, unused)

        def inspect_in_flight(role, instructions, messages):
            with self.assertRaises(ValueError):
                revise_workflow(run, "another change", unused)
            with self.assertRaises(ValueError):
                approve(run, "unused")
            with self.assertRaises(ValueError):
                reject(run)
            return CODE if role == "SoftwareEngineer" else REVIEW

        revise_workflow(run, "Change once", inspect_in_flight)
        reject(run)
        with self.assertRaises(ValueError):
            revise_workflow(run, "Too late", unused)
        unused.assert_not_called()

    def test_only_exact_final_verdict_from_owner_unlocks_review(self):
        for verdict in ("NOT READY FOR USER APPROVAL", "Start here: " + READY,
                        READY + "\nCHANGES REQUESTED"):
            with self.subTest(verdict=verdict):
                provider = Mock(side_effect=[READY, CODE, verdict, CODE, verdict])
                run = run_workflow(READY, provider)
                self.assertEqual(run.status, "failed")
                self.assertFalse(run.html)
                self.assertEqual(provider.call_count, 5)
                with self.assertRaises(ValueError):
                    approved_html(run)

    def test_invalid_latest_artifact_never_falls_back_to_previous_revision(self):
        for invalid in (HTML, CODE + "\n" + CODE, CODE.replace("</body>", ""),
                        CODE.replace("let total = 0;", ""),
                        CODE.replace("<script>", '<script type="application/json">'),
                        CODE.replace("<script>", '<script src="external.js">')):
            with self.subTest(invalid=invalid):
                provider = Mock(side_effect=["Plan", CODE, "Change requested", invalid, REVIEW])
                run = run_workflow("App", provider)
                self.assertEqual(run.status, "failed")
                self.assertFalse(run.html)

    def test_format_feedback_allows_an_engineer_to_recover(self):
        provider = Mock(side_effect=["Plan", HTML, REVIEW, CODE, REVIEW])
        run = run_workflow("App", provider)
        self.assertEqual(run.status, "awaiting_approval")
        self.assertIn("format check", provider.call_args_list[3].args[1])

    def test_input_and_output_limits_stop_calls(self):
        for request in ("  ", "x" * (MAX_REQUEST_CHARS + 1)):
            provider = Mock()
            self.assertEqual(run_workflow(request, provider).status, "failed")
            provider.assert_not_called()
        for response in ("", " " * 12, None, "x" * (MAX_RESPONSE_CHARS + 1)):
            provider = Mock(return_value=response)
            self.assertEqual(run_workflow("App", provider).status, "failed")
            provider.assert_called_once()

    def test_only_safe_adapter_errors_are_reported(self):
        error = "Model deployment unavailable."
        safe = run_workflow("App", Mock(side_effect=ValueError(error)))
        self.assertEqual((safe.status, safe.error), ("failed", error))
        hidden = run_workflow("App", Mock(side_effect=RuntimeError("private response content")))
        self.assertEqual(hidden.status, "failed")
        self.assertNotIn("private", hidden.error)
        callback = Mock(side_effect=ValueError("private callback detail"))
        self.assertNotIn("private", run_workflow("App", Mock(), callback).error)

    def test_explicit_approval_controls_writes_and_publication(self):
        run = run_workflow("App", Mock(side_effect=["Plan", CODE, REVIEW]))
        with tempfile.TemporaryDirectory() as output_dir:
            self.assertEqual(list(Path(output_dir).iterdir()), [])
            with self.assertRaises(ValueError):
                approved_html(run)
            artifact = approve(run, output_dir)
            self.assertEqual(artifact, Path(output_dir) / f"app-{run.id}" / "index.html")
            self.assertEqual(artifact.read_text(encoding="utf-8"), HTML)
            self.assertEqual(approved_html(run), HTML)
            with patch("capstone.workflow.os.replace") as replace:
                self.assertEqual(approve(run, output_dir), artifact)
                replace.assert_not_called()
            with self.assertRaises(ValueError):
                reject(run)

    def test_rejection_is_final_and_does_not_write(self):
        run = run_workflow("App", Mock(side_effect=["Plan", CODE, REVIEW]))
        reject(run)
        reject(run)
        with tempfile.TemporaryDirectory() as output_dir:
            with self.assertRaises(ValueError):
                approve(run, output_dir)
            self.assertEqual(list(Path(output_dir).iterdir()), [])
        with self.assertRaises(ValueError):
            approved_html(run)

    def test_failed_save_cleans_temporary_file_and_can_retry(self):
        run = run_workflow("App", Mock(side_effect=["Plan", CODE, REVIEW]))
        with tempfile.TemporaryDirectory() as output_dir:
            with patch("capstone.workflow.os.replace", side_effect=OSError("Cannot save")):
                with self.assertRaises(OSError):
                    approve(run, output_dir)
            self.assertEqual(run.status, "awaiting_approval")
            self.assertEqual(list((Path(output_dir) / f"app-{run.id}").iterdir()), [])
            with self.assertRaises(ValueError):
                approved_html(run)
            self.assertTrue(approve(run, output_dir).is_file())


if __name__ == "__main__":
    unittest.main()
