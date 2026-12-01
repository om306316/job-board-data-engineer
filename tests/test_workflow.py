import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "refresh.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")


def steps(text=TEXT):
    body = text.split("\n    steps:\n", 1)[1]
    blocks = re.split(r"(?m)^      - ", body)[1:]
    result = []
    for block in blocks:
        lines = ("- " + block).splitlines()
        step = {"raw": block}
        for index, line in enumerate(lines):
            match = re.match(r"^(?:- | {8})(name|id|if|uses|shell|timeout-minutes|continue-on-error|run): ?(.*)$", line)
            if not match:
                continue
            key, value = match.groups()
            if key == "run" and value == "|":
                collected = []
                for following in lines[index + 1:]:
                    if following.strip() and not following.startswith(" " * 10):
                        break
                    collected.append(following[10:])
                value = "\n".join(collected)
            step[key] = value
        result.append(step)
    return result


def step(name):
    return next(s for s in steps() if s.get("name") == name)


def position(name):
    return [s.get("name") for s in steps()].index(name)


class WorkflowContractTests(unittest.TestCase):
    def test_schedules_dispatch_and_serialization_match_the_requirements(self):
        self.assertEqual(re.findall(r'(?m)^    - cron: "([^"]+)"', TEXT), ["30 3 * * *", "17 4 * * *"])
        self.assertIn("  workflow_dispatch:\n    inputs:\n      initialize_state:", TEXT)
        self.assertIn("concurrency:\n  group: data-engineer-job-radar\n  cancel-in-progress: false", TEXT)
        self.assertEqual(re.findall(r"(?m)^    timeout-minutes: (\d+)$", TEXT), ["180"])
        self.assertEqual(step("Refresh all companies and sync site only")["timeout-minutes"], "170")
        self.assertNotIn("cancel-in-progress: true", TEXT)
        self.assertNotRegex(TEXT, r"(?m)^\s+(pull_request|push|issue_comment|workflow_run)")

    def test_job_is_disabled_until_variable_and_pinned_identity_all_match(self):
        gate = re.search(r"(?m)^    if: (.+)$", TEXT).group(1)
        for part in ("vars.DATA_RADAR_REFRESH_ENABLED == 'true'", "github.repository_id == '1479396801'",
                     "github.repository_owner_id == '69048196'", "github.ref == 'refs/heads/main'"):
            self.assertIn(part, gate)
        target = json.loads((ROOT / "infra" / "target.json").read_text(encoding="utf-8"))["repository"]
        self.assertEqual((target["id"], target["owner_id"]), ("1479396801", "69048196"))
        self.assertLess(position("Verify pinned deployment target"), position("Check durable daily success receipt"))
        first_auth = next(i for i, s in enumerate(steps()) if "google-github-actions/auth" in s.get("uses", ""))
        self.assertLess(position("Verify pinned deployment target"), first_auth)

    def test_permissions_are_minimal_and_no_secret_or_mail_transport_is_loaded(self):
        self.assertIn("\npermissions: {}\n", TEXT)
        self.assertRegex(TEXT, r"    permissions:\n      contents: write\n      id-token: write\n    env:")
        self.assertNotRegex(TEXT, r"secrets\.")
        for forbidden in ("OWNER_EMAIL", "RECIPIENT", "SMTP", "SENDER", "credentials_json", "service_account_key",
                          "actions/cache", "--force", "push -f", "--delete", "git push origin :"):
            self.assertNotIn(forbidden, TEXT)
        self.assertNotRegex(TEXT, r"(?i)daily\s+--|job_tracker\s+(daily|worker|run|claim)\b")
        for variable in ("DATA_RADAR_FIREBASE_PROJECT", "DATA_RADAR_WIF_PROVIDER", "DATA_RADAR_SYNC_ACCOUNT"):
            self.assertIn("vars." + variable, TEXT)

    def test_every_action_is_pinned_to_a_full_commit_sha(self):
        used = re.findall(r"(?m)^\s*(?:- )?uses: (\S+)", TEXT)
        self.assertGreaterEqual(len(used), 5)
        for reference in used:
            self.assertRegex(reference, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")

    def test_refresh_preserves_workers_pacing_and_restore_guards(self):
        refresh = step("Refresh all companies and sync site only")
        self.assertIn("python -m job_tracker refresh-sync --workers 8 --timeout 15 --max-pages 8", refresh["run"])
        self.assertIn("2>&1 >.tracker/cloud-result.json | python infra/data_radar_infra.py scrub-stream", refresh["run"])
        restore = step("Restore durable history")["run"]
        self.assertIn("refusing to start from empty history", restore)
        self.assertEqual(restore.count("mkdir -p .tracker"), 1)
        self.assertIn('[ "$INITIALIZE_STATE" = "true" ]', restore)
        self.assertNotIn("tracker.sqlite3.gz", TEXT)

    def test_receipt_state_and_report_ordering(self):
        record = step("Record successful site refresh")
        persist = step("Persist private history even after sync failure")
        self.assertEqual(record["if"], "steps.refresh.outcome == 'success'")
        self.assertEqual(persist["if"], "always() && steps.restore.outcome == 'success'")
        self.assertLess(position("Refresh all companies and sync site only"), position(record["name"]))
        self.assertLess(position(record["name"]), position(persist["name"]))
        self.assertLess(position(persist["name"]), position("Build per-employer coverage report"))
        self.assertIn("git push origin HEAD:tracker-state", persist["run"])
        self.assertIn("git add -- snapshot", persist["run"])
        self.assertIn("check-state-tree", persist["run"])
        report = step("Build per-employer coverage report")
        self.assertEqual(report["if"], "steps.refresh.outcome == 'success'")
        self.assertIn("python -m job_tracker --state-dir .tracker coverage-report --output-dir .coverage-report",
                      report["run"])

    def test_artifacts_are_sanitized_separated_by_trigger_and_short_lived(self):
        upload = next(s for s in steps() if "upload-artifact" in s.get("uses", ""))
        raw = upload["raw"]
        self.assertIn("path: coverage-artifact/", raw)
        self.assertIn("coverage-${{ github.event_name == 'schedule' && 'scheduled' || 'manual' }}"
                      "-${{ github.run_id }}-${{ github.run_attempt }}", raw)
        self.assertIn("retention-days: 14", raw)
        self.assertIn("if-no-files-found: error", raw)
        self.assertNotIn(".tracker", raw)
        self.assertLess(position("Sanitize coverage artifacts and record run evidence"),
                        position(upload["name"]))

    @unittest.skipUnless(shutil.which("node"), "node is unavailable")
    def test_yaml_is_structurally_valid_when_a_parser_is_available(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is unavailable")
        document = yaml.safe_load(TEXT)
        self.assertEqual(set(document[True]), {"schedule", "workflow_dispatch"})
        job = document["jobs"]["refresh"]
        self.assertEqual(job["timeout-minutes"], 180)
        self.assertEqual(job["permissions"], {"contents": "write", "id-token": "write"})
        self.assertEqual(len(job["steps"]), len(steps()))


@unittest.skipUnless(shutil.which("bash"), "bash is unavailable")
class ShellStepBehaviorTests(unittest.TestCase):
    """Runs the workflow's real bash steps against a stub python and a local bare git remote."""

    @classmethod
    def setUpClass(cls):
        probe = subprocess.run(["bash", "-c", "echo ok"], capture_output=True, text=True)
        if probe.returncode != 0 or probe.stdout.strip() != "ok":
            raise unittest.SkipTest("bash is not usable")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name) / "work"
        (self.work / "infra").mkdir(parents=True)
        shutil.copy(ROOT / "infra" / "data_radar_infra.py", self.work / "infra")
        shutil.copy(ROOT / "infra" / "target.json", self.work / "infra")
        self.shims = Path(self.temp.name) / "shims"
        self.shims.mkdir()
        shim = self.shims / "python"
        with open(str(shim), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(
                '#!/usr/bin/env bash\n'
                'case "$*" in\n'
                '  "-m job_tracker refresh-sync "*)\n'
                '    echo "Example: complete (1 listings) a.b@example.test https://x.test/a?token=SECRET" >&2\n'
                '    echo \'{"failed": 0, "contact": "z@example.test"}\'\n'
                '    exit "${FAKE_EXIT:-0}" ;;\n'
                '  "-m job_tracker.cloud export "*)\n'
                '    mkdir -p .cloud-state/snapshot\n'
                '    printf "%s" "${FAKE_STATE:-one}" > .cloud-state/snapshot/part-000.bin\n'
                '    printf "{}" > .cloud-state/snapshot/manifest.json\n'
                '    [ -z "$FAKE_EXTRA" ] || printf x > ".cloud-state/snapshot/$FAKE_EXTRA" ;;\n'
                '  *) exec "$REAL_PYTHON" "$@" ;;\n'
                'esac\n')
        shim.chmod(0o755)
        self.env = dict(os.environ, REAL_PYTHON=sys.executable, GITHUB_RUN_ID="42",
                        PATH=str(self.shims) + os.pathsep + os.environ["PATH"],
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.test",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.test")

    def bash(self, script, cwd=None, **env):
        return subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
                              cwd=str(cwd or self.work), env=dict(self.env, **env), capture_output=True, text=True)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=str(cwd or self.work), env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_refresh_exit_codes_and_scrubbed_logs(self):
        script = step("Refresh all companies and sync site only")["run"]
        (self.work / ".tracker").mkdir()
        for code, expected, warning in ((0, 0, False), (2, 0, True), (1, 1, False), (3, 3, False)):
            with self.subTest(code=code):
                result = self.bash(script, FAKE_EXIT=str(code))
                self.assertEqual(result.returncode, expected)
                self.assertEqual("::warning::" in result.stdout, warning)
                combined = result.stdout + result.stderr
                self.assertNotIn("example.test", combined)
                self.assertNotIn("SECRET", combined)
                self.assertIn("[redacted-email]", combined)
                saved = (self.work / ".tracker" / "cloud-result.json").read_text()
                self.assertIn("z@example.test", saved)

    def remote(self):
        origin = Path(self.temp.name) / "origin.git"
        seed = Path(self.temp.name) / "seed"
        self.git("init", "-q", "--bare", "-b", "tracker-state", str(origin), cwd=self.temp.name)
        self.git("init", "-q", "-b", "tracker-state", str(seed), cwd=self.temp.name)
        (seed / "README.md").write_text("state\n")
        self.git("add", "README.md", cwd=seed)
        self.git("commit", "-q", "-m", "init", cwd=seed)
        self.git("push", "-q", str(origin), "tracker-state", cwd=seed)
        self.git("clone", "-q", "-b", "tracker-state", str(origin), str(self.work / ".cloud-state"))
        return origin

    def test_persist_commits_forward_only_includes_receipt_and_never_rewrites_history(self):
        script = step("Persist private history even after sync failure")["run"]
        origin = self.remote()
        first = self.bash(script, FAKE_STATE="one")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (self.work / ".cloud-state" / "refresh-success.json").write_text("{}")
        second = self.bash(script, FAKE_STATE="two")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        unchanged = self.bash(script, FAKE_STATE="two")
        self.assertEqual(unchanged.returncode, 0)
        history = self.git("--git-dir", str(origin), "log", "--format=%s", "tracker-state").splitlines()
        self.assertEqual(history, ["Persist tracker history for run 42"] * 2 + ["init"])
        tree = self.git("--git-dir", str(origin), "ls-tree", "-r", "--name-only", "tracker-state").splitlines()
        self.assertEqual(sorted(tree), ["README.md", "refresh-success.json", "snapshot/manifest.json",
                                        "snapshot/part-000.bin"])
        message = self.git("--git-dir", str(origin), "log", "-1", "--format=%B", "tracker-state")
        self.assertIn("Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>", message)
        self.assertEqual(self.git("--git-dir", str(origin), "show", "tracker-state:snapshot/part-000.bin"), "two")

    def test_persist_refuses_unexpected_files_and_push_is_not_forced(self):
        script = step("Persist private history even after sync failure")["run"]
        origin = self.remote()
        before = self.git("--git-dir", str(origin), "rev-parse", "tracker-state")
        result = self.bash(script, FAKE_EXTRA="notes.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("non-allowlisted", result.stderr)
        self.assertEqual(self.git("--git-dir", str(origin), "rev-parse", "tracker-state"), before)
        diverged = Path(self.temp.name) / "other"
        self.git("clone", "-q", "-b", "tracker-state", str(origin), str(diverged))
        (diverged / "README.md").write_text("changed elsewhere\n")
        self.git("commit", "-q", "-am", "other writer", cwd=diverged)
        self.git("push", "-q", "origin", "tracker-state", cwd=diverged)
        rejected = self.bash(script, FAKE_STATE="three")
        self.assertNotEqual(rejected.returncode, 0)
        history = self.git("--git-dir", str(origin), "log", "--format=%s", "tracker-state").splitlines()
        self.assertEqual(history, ["other writer", "init"])

    def test_restore_requires_explicit_first_run_for_an_empty_history(self):
        script = step("Restore durable history")["run"]
        state = self.work / ".cloud-state"
        state.mkdir()
        refused = self.bash(script, INITIALIZE_STATE="false")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("initialize_state=true", refused.stdout)
        started = self.bash(script, INITIALIZE_STATE="true")
        self.assertEqual(started.returncode, 0)
        self.assertTrue((self.work / ".tracker").is_dir())
        (state / "refresh-success.json").write_text("{}")
        incomplete = self.bash(script, INITIALIZE_STATE="true")
        self.assertEqual(incomplete.returncode, 1)
        self.assertIn("incomplete", incomplete.stdout)


if __name__ == "__main__":
    unittest.main()
