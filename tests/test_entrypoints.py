"""Exercise the real CLI and publisher with only the two network boundaries replaced."""

import base64
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir, nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from capstone.publish import BRANCH, publish
from capstone.workflow import READY, approve, reject, run_workflow


TARGET = "sample-owner/private-lab"
IDENTITY = {"name": "release-fixture", "email": "release-fixture@users.noreply.github.com"}
DEPLOYMENT = {
    "CAPSTONE_PUBLISH_REPOSITORY": TARGET,
    "CAPSTONE_PUBLISH_REPOSITORY_ID": "7001",
    "CAPSTONE_PUBLISH_LOGIN": IDENTITY["name"],
    "CAPSTONE_PUBLISH_EMAIL": IDENTITY["email"],
}
SHA = "a" * 40
HTML = "<html><body><output>42</output><script>let result = 42;</script></body></html>"
FENCE = "\x60\x60\x60"
SOURCE_FILES = {
    "README.md": "Run separately with Python 3.13. Run python main.py after reviewing the source.",
    "main.py": "raise RuntimeError('Generated code must not execute inside the builder')\n",
}
SOURCE_CODE = f"{FENCE}json\n" + json.dumps({
    "files": [{"path": path, "content": content} for path, content in SOURCE_FILES.items()],
}) + f"\n{FENCE}"


def fresh_provider():
    return Mock(side_effect=["Plan and estimate", f"{FENCE}html\n{HTML}\n{FENCE}", READY])


def fixture_gh(folder):
    folder.mkdir(parents=True, exist_ok=True)
    executable = folder / ("gh.exe" if os.name == "nt" else "gh")
    executable.touch()
    executable.chmod(0o755)
    return executable.resolve()


class PrivateRepository:
    """Minimal stateful GitHub Contents fixture. An update requires an existing SHA."""

    def __init__(self):
        self.info = {"full_name": TARGET, "id": 7001, "private": True, "visibility": "private",
                     "archived": False, "default_branch": "main"}
        self.account = {"login": IDENTITY["name"], "id": 123}
        self.raw = {}
        self.history = None
        self.reply_sha = SHA
        self.file_status = "added"
        self.files = {}
        self.writes = 0
        self.requests = []
        self.drop_reply = False

    def __call__(self, args, *, input, capture_output, encoding, timeout, check, env, cwd):
        if args[1:4] != ["api", "--hostname", "github.com"] or not capture_output or not check:
            raise AssertionError("Expected a checked, captured gh api call.")
        if not Path(args[0]).is_absolute() or cwd != Path(args[0]).parent:
            raise AssertionError("Expected an absolute executable and its own working directory.")
        if not 0 < timeout <= 60 or env["GH_PROMPT_DISABLED"] != "1":
            raise AssertionError("Expected a bounded noninteractive request.")
        path = args[4]
        body = json.loads(input) if input else None
        self.requests.append((path, body))
        if path == f"repos/{TARGET}" and body is None:
            response = self.info
        elif path == "user":
            response = self.account
        elif path.startswith(f"repos/{TARGET}/commits?sha={BRANCH}&path="):
            file = path.split("&path=")[1].split("&")[0]
            address = f"repos/{TARGET}/contents/{file}"
            response = ([{"sha": SHA}] if address in self.files else []) if self.history is None else self.history
        elif path == f"repos/{TARGET}/git/commits/{SHA}":
            response = self.raw
        elif path == f"repos/{TARGET}/commits/{SHA}":
            address, data = next(iter(self.files.items()))
            blob = b"blob %d\0" % len(data) + data
            response = {"sha": SHA, "files": [{
                "filename": address.split("/contents/")[1], "status": self.file_status,
                "sha": hashlib.sha1(blob, usedforsecurity=False).hexdigest(),
            }]}
        elif body is not None:
            if args[5:] != ["--method", "PUT", "--input", "-"]:
                raise AssertionError("Expected one Contents API PUT via stdin.")
            if body["branch"] != BRANCH or "sha" in body:
                raise AssertionError("Unexpected overwrite authorization or destination branch.")
            if path in self.files:
                raise subprocess.CalledProcessError(1, args)
            data = base64.b64decode(body["content"], validate=True)
            self.files[path] = data
            self.raw = {"sha": SHA, "message": body["message"], "author": body["author"],
                        "committer": body["committer"]}
            self.writes += 1
            if self.drop_reply:
                self.drop_reply = False
                raise subprocess.TimeoutExpired(args, timeout)
            response = {"commit": {"sha": self.reply_sha}}
        else:
            raise AssertionError("Unexpected GitHub request.")
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(response))


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run = run_workflow("Build a counter.", fresh_provider())
        self.repo = PrivateRepository()
        self.gh = fixture_gh(Path(self.temp.name) / "tools")
        self.enterContext(patch("capstone.publish.github_cli", return_value=self.gh))
        self.enterContext(patch("capstone.executables._protected", return_value=True))
        env = {**DEPLOYMENT, "PATH": str(self.gh.parent)}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.transport = self.enterContext(patch("capstone.publish.subprocess.run", side_effect=self.repo))

    def test_workspace_cli_cannot_shadow_installed_cli_or_receive_provider_secrets(self):
        approve(self.run, self.temp.name)
        project = Path(self.temp.name) / "workspace"
        fixture_gh(project)
        fixture_gh(project / "bin")
        entries = ["", ".", "bin", str(project), str(project / "bin"), str(self.gh.parent)]
        config = str(Path(self.temp.name) / "config")
        with chdir(project), patch.dict(os.environ, {
            "PATH": os.pathsep.join(entries), "GH_CONFIG_DIR": config, "GH_TOKEN": "fixture",
            "OPENAI_API_KEY": "fixture", "AZURE_OPENAI_API_KEY": "fixture",
            "CAPSTONE_LOCAL_API_KEY": "local-fixture",
            "GITHUB_TOKEN": "unused-fallback", "OTHER_SECRET": "fixture", "GH_DEBUG": "api",
        }):
            publish(self.run, TARGET)
        for request in self.transport.call_args_list:
            self.assertEqual(request.args[0][0], str(self.gh))
            self.assertEqual(request.kwargs["cwd"], self.gh.parent)
            expected = {"GH_PROMPT_DISABLED": "1", "GH_CONFIG_DIR": config, "GH_TOKEN": "fixture"}
            if os.name != "nt":
                expected["PATH"] = "/usr/bin"
            self.assertEqual(request.kwargs["env"], expected)

    def test_only_workspace_cli_present_stops_before_subprocess(self):
        approve(self.run, self.temp.name)
        with chdir(self.gh.parent), patch.dict(os.environ, {"PATH": "." + os.pathsep + str(self.gh.parent)}):
            with self.assertRaisesRegex(ValueError, "requires the GitHub CLI"):
                publish(self.run, TARGET)
        self.transport.assert_not_called()

    def test_unapproved_or_rejected_cannot_even_query_a_remote(self):
        with self.assertRaisesRegex(ValueError, "Human approval"):
            publish(self.run, TARGET)
        reject(self.run)
        with self.assertRaisesRegex(ValueError, "Human approval"):
            publish(self.run, TARGET)
        self.transport.assert_not_called()

    def test_source_bundle_cannot_enter_the_html_publisher(self):
        run = run_workflow("Python app", Mock(side_effect=["Plan", SOURCE_CODE, READY]), output_kind="source")
        approve(run, self.temp.name)
        with self.assertRaises(ValueError):
            publish(run, TARGET)
        self.transport.assert_not_called()

    def test_exact_artifact_and_branch_idempotent_after_interrupted_reply_and_retry(self):
        approve(self.run, self.temp.name)
        self.repo.drop_reply = True
        path = f"generated/{self.run.id}/index.html"
        endpoint = f"repos/{TARGET}/contents/{path}"
        for _ in range(2):
            self.assertEqual(publish(self.run, TARGET), f"https://github.com/{TARGET}/blob/{BRANCH}/{path}")
        self.assertEqual(self.repo.files, {endpoint: HTML.encode()})
        self.assertEqual(self.repo.writes, 1)
        addresses = [address for address, _ in self.repo.requests]
        self.assertEqual(addresses.count(endpoint), 1)
        self.assertEqual(addresses.count(f"repos/{TARGET}/git/commits/{SHA}"), 2)
        body, = [body for _, body in self.repo.requests if body is not None]
        self.assertEqual(body["author"], IDENTITY)
        self.assertEqual(body["committer"], IDENTITY)

    def test_configuration_is_required_before_any_request(self):
        approve(self.run, self.temp.name)
        for key, value in (
            ("LOGIN", ""), ("LOGIN", "Real Name"), ("LOGIN", "another-owner"),
            ("EMAIL", ""), ("EMAIL", "release-fixture@example.invalid"),
            ("EMAIL", IDENTITY["email"] + "\n"), ("REPOSITORY_ID", ""),
        ):
            with self.subTest(key=key), patch.dict(os.environ, {"CAPSTONE_PUBLISH_" + key: value}):
                with self.assertRaises(ValueError):
                    publish(self.run, TARGET)
                self.transport.assert_not_called()

    def test_login_or_numerical_alias_must_match_authenticated_account(self):
        approve(self.run, self.temp.name)
        for account, email in (({"login": "other"}, IDENTITY["email"]), ({}, "9+" + IDENTITY["email"])):
            with patch.dict(self.repo.account, account), patch.dict(os.environ, {"CAPSTONE_PUBLISH_EMAIL": email}):
                with self.assertRaisesRegex(ValueError, "signed-in"):
                    publish(self.run, TARGET)
        self.assertEqual(self.repo.writes, 0)
        with patch.dict(os.environ, {"CAPSTONE_PUBLISH_EMAIL": "123+" + IDENTITY["email"]}):
            publish(self.run, TARGET)
        self.assertEqual(self.repo.raw["author"]["email"], "123+" + IDENTITY["email"])

    def test_recovery_rejects_ambiguous_or_mismatched_proof_without_writing_again(self):
        approve(self.run, self.temp.name)
        publish(self.run, TARGET)
        for field, bad in (("author", {}), ("committer", {"name": "other"}),
                           ("message", "unreviewed"), ("sha", "b" * 40)):
            with self.subTest(field=field), patch.dict(self.repo.raw, {field: bad}):
                with self.assertRaisesRegex(ValueError, "unconfirmed"):
                    publish(self.run, TARGET)
        with patch.object(self.repo, "file_status", "modified"):
            with self.assertRaisesRegex(ValueError, "unconfirmed"):
                publish(self.run, TARGET)
        with patch.object(self.repo, "history", [{"sha": SHA}, {"sha": "b" * 40}]):
            with self.assertRaisesRegex(ValueError, "creating commit"):
                publish(self.run, TARGET)
        self.assertEqual(self.repo.writes, 1)
        self.assertEqual(sum(body is not None for _, body in self.repo.requests), 1)

    def test_mismatched_raw_identity_on_first_write_never_triggers_another_put(self):
        approve(self.run, self.temp.name)

        def altered_commit(*args, **kwargs):
            response = self.repo(*args, **kwargs)
            if self.repo.writes:
                self.repo.raw["committer"] = {"name": "other", "email": "other@example.invalid"}
            return response

        self.transport.side_effect = altered_commit
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "unconfirmed") as error:
                publish(self.run, TARGET)
            self.assertNotIn("other@example.invalid", str(error.exception))
        self.assertEqual(self.repo.writes, 1)
        self.assertEqual(sum(body is not None for _, body in self.repo.requests), 1)

    def test_unconfirmed_success_response_fails_closed(self):
        approve(self.run, self.temp.name)
        self.repo.reply_sha = "b" * 40
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            publish(self.run, TARGET)
        self.assertEqual(self.repo.writes, 1)

    def test_identical_bytes_without_provenance_are_insufficient(self):
        approve(self.run, self.temp.name)
        self.repo.files[f"repos/{TARGET}/contents/generated/{self.run.id}/index.html"] = HTML.encode()
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            publish(self.run, TARGET)
        self.assertEqual(self.repo.writes, 0)

    def test_collision_preserves_different_existing_bytes(self):
        approve(self.run, self.temp.name)
        path = f"repos/{TARGET}/contents/generated/{self.run.id}/index.html"
        self.repo.files[path] = b"an existing file"
        with self.assertRaisesRegex(ValueError, "preserved"):
            publish(self.run, TARGET)
        self.assertEqual(self.repo.files[path], b"an existing file")
        self.assertEqual(self.repo.writes, 0)

    def test_rechecks_visibility_and_identity_every_time(self):
        approve(self.run, self.temp.name)
        publish(self.run, TARGET)
        for change in ({"private": False}, {"visibility": "internal"}, {"visibility": None},
                       {"full_name": "other/renamed"}, {"default_branch": BRANCH},
                       {"archived": True}, {"id": 7002}, {"default_branch": None}):
            with self.subTest(change=change), patch.dict(self.repo.info, change):
                previous = len(self.repo.requests)
                with self.assertRaisesRegex(ValueError, "private repository"):
                    publish(self.run, TARGET)
                self.assertEqual(self.repo.requests[previous:], [(f"repos/{TARGET}", None)])
        self.assertEqual(self.repo.writes, 1)

    def test_bad_configuration_fails_before_transport(self):
        approve(self.run, self.temp.name)
        for target in ("", "https://github.com/owner/repo", "owner/repo?query=unsafe", "owner/../repo"):
            with self.subTest(target=target), patch.dict(os.environ, {"CAPSTONE_PUBLISH_REPOSITORY": target}):
                with self.assertRaises(ValueError):
                    publish(self.run, TARGET)
        self.transport.assert_not_called()

    def test_changed_target_requires_new_confirmation(self):
        approve(self.run, self.temp.name)
        with self.assertRaisesRegex(ValueError, "destination changed"):
            publish(self.run, "sample-owner/previous-target")
        self.transport.assert_not_called()

    def test_service_failure_is_sanitized_and_recoverable(self):
        approve(self.run, self.temp.name)
        self.transport.side_effect = subprocess.CalledProcessError(1, ["private remote response"])
        with self.assertRaises(ValueError) as failure:
            publish(self.run, TARGET)
        self.assertNotIn("private remote response", str(failure.exception))
        self.transport.side_effect = self.repo
        self.assertTrue(publish(self.run, TARGET).endswith("/index.html"))
        self.assertEqual(self.repo.writes, 1)


class CliTests(unittest.TestCase):
    def _invoke(self, argv, replies, directory, repo, provider=None):
        from capstone import cli

        stdout, stderr = io.StringIO(), io.StringIO()
        fake = provider if provider is not None else fresh_provider()
        with (
            tempfile.TemporaryDirectory() as tools,
            patch("capstone.cli.create_provider", return_value=nullcontext(fake)) as factory,
            patch.dict(os.environ, {**DEPLOYMENT, "PATH": tools}, clear=True),
            patch("capstone.publish.github_cli", return_value=fixture_gh(Path(tools))),
            patch("capstone.executables._protected", return_value=True),
            patch("capstone.cli.output_dir", return_value=Path(directory)),
            patch("capstone.publish.subprocess.run", side_effect=repo),
            patch("builtins.input", side_effect=replies),
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            code = cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue(), factory

    def test_approved_or_approve_can_save_with_no_publication(self):
        for word in ("APPROVED", "APPROVE"):
            with self.subTest(word=word), tempfile.TemporaryDirectory() as directory:
                repo = PrivateRepository()
                code, out, err, factory = self._invoke(
                    ["--provider", "openai", "--model", "test-model", "Counter"], [word, ""], directory, repo
                )
                self.assertEqual((code, err), (0, ""))
                factory.assert_called_once_with("openai", "test-model")
                for role in ("BusinessAnalyst", "SoftwareEngineer", "ProductOwner"):
                    self.assertIn(f"[{role}]", out)
                artifacts = list(Path(directory).glob("*/index.html"))
                self.assertEqual(len(artifacts), 1)
                self.assertEqual(artifacts[0].read_text(encoding="utf-8"), HTML)
                self.assertFalse(repo.requests)

    def test_selected_call_limit_reaches_the_real_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = PrivateRepository()
            document = f"{FENCE}html\n{HTML}\n{FENCE}"
            provider = Mock(side_effect=["Plan", document, "CHANGES REQUESTED", document, READY])
            code, out, err, _ = self._invoke(
                ["--provider", "openai", "--model", "test-model", "--max-calls", "3", "Counter"],
                [], directory, repo, provider,
            )
            self.assertEqual(code, 1)
            self.assertEqual(provider.call_count, 3)
            self.assertIn("Up to 3 model calls", out)
            self.assertIn("3", err)
            self.assertEqual(list(Path(directory).iterdir()), [])
            self.assertFalse(repo.requests)

    def test_local_cli_routes_model_and_saves_only_after_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = PrivateRepository()
            code, _, err, factory = self._invoke(
                ["--provider", "local", "--model", "namespace/model:tag", "Counter"],
                ["APPROVED", ""], directory, repo,
            )
            self.assertEqual((code, err), (0, ""))
            factory.assert_called_once_with("local", "namespace/model:tag")
            artifact, = Path(directory).glob("*/index.html")
            self.assertEqual(artifact.read_text(encoding="utf-8"), HTML)
            self.assertFalse(repo.requests)

    def test_source_cli_saves_zip_and_requires_separate_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = PrivateRepository()
            provider = Mock(side_effect=["Plan", SOURCE_CODE, READY])
            code, out, err, _ = self._invoke(
                ["--provider", "openai", "--model", "test-model", "--output-format", "source",
                 "--name", "Greeting App", "Python app"],
                ["APPROVED"], directory, repo, provider,
            )
            self.assertEqual((code, err), (0, ""))
            self.assertIn("separately", out)
            self.assertIn("README.md", out)
            artifact, = Path(directory).glob("*/source.zip")
            self.assertTrue(artifact.parent.name.startswith("greeting-app-"))
            with ZipFile(artifact) as bundle:
                self.assertEqual(set(bundle.namelist()), set(SOURCE_FILES))
                self.assertEqual(bundle.read("main.py").decode("utf-8"), SOURCE_FILES["main.py"])
            self.assertEqual(list(artifact.parent.iterdir()), [artifact])
            self.assertFalse(repo.requests)

    def test_reject_interrupt_and_provider_failure_have_no_side_effects(self):
        for replies, provider, expected in (
            ([""], fresh_provider(), 0),
            ([EOFError()], fresh_provider(), 130),
            ([], Mock(side_effect=ValueError("Deployment unavailable.")), 1),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                repo = PrivateRepository()
                code, _, _, _ = self._invoke(
                    ["--provider", "azure", "--model", "test-deployment", "Counter"],
                    replies, directory, repo, provider,
                )
                self.assertEqual(code, expected)
                self.assertEqual(list(Path(directory).iterdir()), [])
                self.assertFalse(repo.requests)

    def test_publish_requires_the_second_decision_after_saving(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = PrivateRepository()
            code, out, err, _ = self._invoke(
                ["--provider", "azure", "--model", "test-deployment"],
                ["Counter", "APPROVED", "PUBLISH"], directory, repo,
            )
            self.assertEqual((code, err), (0, ""))
            self.assertIn(f"https://github.com/{TARGET}/blob/{BRANCH}/", out)
            self.assertEqual(list(repo.files.values()), [HTML.encode()])
            self.assertEqual(len(list(Path(directory).glob("*/index.html"))), 1)

    def test_agent_text_cannot_send_terminal_control_sequences(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = Mock(side_effect=["Plan\x1b[2J\u202e", f"{FENCE}html\n{HTML}\n{FENCE}", READY])
            code, out, _, _ = self._invoke(
                ["--provider", "openai", "--model", "test-model", "Counter"],
                [""], directory, PrivateRepository(), provider,
            )
            self.assertEqual(code, 0)
            self.assertNotIn("\x1b", out)
            self.assertNotIn("\u202e", out)


if __name__ == "__main__":
    unittest.main()
