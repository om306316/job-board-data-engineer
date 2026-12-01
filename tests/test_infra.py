import importlib.util
import io
import json
import re
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("data_radar_infra", ROOT / "infra" / "data_radar_infra.py")
infra = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(infra)

PROJECT = "example-radar-9"
OWNER = "owner.person@example.test"
PINS = {"project_id": PROJECT, "project_number": "123456789012", "wif_pool": "gh-pool",
        "wif_provider": "gh-provider", "sync_account": "radar-sync"}
WORKFLOW_ENV = {
    "GITHUB_REPOSITORY": "om306316/job-board-data-engineer", "GITHUB_REPOSITORY_ID": "1479396801",
    "GITHUB_REPOSITORY_OWNER_ID": "69048196", "GITHUB_REF": "refs/heads/main",
    "GITHUB_WORKFLOW_REF": "om306316/job-board-data-engineer/.github/workflows/refresh.yml@refs/heads/main",
    "GITHUB_EVENT_NAME": "schedule", "DATA_RADAR_FIREBASE_PROJECT": PROJECT,
    "DATA_RADAR_WIF_PROVIDER": "projects/123456789012/locations/global/workloadIdentityPools/gh-pool/providers/gh-provider",
    "DATA_RADAR_SYNC_ACCOUNT": "radar-sync@example-radar-9.iam.gserviceaccount.com",
}


def live(private=True, **changes):
    value = {"id": 1479396801, "full_name": "om306316/job-board-data-engineer", "default_branch": "main",
             "private": private, "owner": {"id": 69048196}}
    value.update(changes)
    return value


def write_target(directory, approved=True, publication=None):
    target = json.loads((ROOT / "infra" / "target.json").read_text(encoding="utf-8"))
    target["firebase"].update({key: None for key in PINS})
    if approved:
        target["firebase"].update(PINS)
    target["publication"] = {"public_state_approval": None, "audit_reference": None}
    target["publication"].update(publication or {})
    path = Path(directory) / "target.json"
    path.write_text(json.dumps(target), encoding="utf-8")
    return path


def run(argv, env=None, fetch=None, stdin=""):
    out = io.StringIO()
    kwargs = {"fetch": fetch} if fetch else {}
    with patch("sys.stderr", new=io.StringIO()) as err:
        code = infra.main(argv, env=env or {}, stdin=io.StringIO(stdin), stdout=out, **kwargs)
    return code, out.getvalue(), err.getvalue()


class TargetPinTests(unittest.TestCase):
    def test_committed_target_is_dedicated_and_pinned(self):
        target = json.loads((ROOT / "infra" / "target.json").read_text(encoding="utf-8"))
        self.assertEqual(target["repository"], {
            "full_name": "om306316/job-board-data-engineer", "id": "1479396801", "owner_id": "69048196",
            "default_branch": "main", "workflow_path": ".github/workflows/refresh.yml"})
        self.assertEqual(target["firebase"]["region"], "asia-south1")
        pins = infra.firebase_pins(infra.load_target())
        self.assertEqual(pins["project_id"], "data-engineer-job-radar")
        self.assertTrue(target["publication"]["public_state_approval"])
        self.assertTrue((ROOT / target["publication"]["audit_reference"]).is_file())

    def test_reserved_and_malformed_pins_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            for change in ({"project_id": "demo-radar"}, {"project_id": "Bad_Project"},
                           {"project_number": "12"}, {"sync_account": "x@y"}):
                target = json.loads(write_target(temp).read_text())
                target["firebase"].update(change)
                with self.assertRaises(infra.GuardError):
                    infra.firebase_pins(target)


class VerifyWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.target = infra.load_target(write_target(self.temp.name))

    def verify(self, env=None, repo=None, target=None):
        return infra.verify_workflow(target or self.target, dict(WORKFLOW_ENV, **(env or {})),
                                     lambda url, token: repo or live())

    def test_matching_private_repository_passes(self):
        self.assertEqual(self.verify()["visibility"], "private")

    def test_unapproved_target_fails_closed_even_when_identity_matches(self):
        target = infra.load_target(write_target(self.temp.name, approved=False))
        with self.assertRaisesRegex(infra.GuardError, "not approved"):
            self.verify(target=target)

    def test_identity_ref_event_and_variable_mismatches_fail(self):
        for env in ({"GITHUB_REPOSITORY_ID": "1"}, {"GITHUB_REPOSITORY_OWNER_ID": "2"},
                    {"GITHUB_REF": "refs/heads/other"}, {"GITHUB_EVENT_NAME": "push"},
                    {"GITHUB_WORKFLOW_REF": "om306316/job-board-data-engineer/.github/workflows/x.yml@refs/heads/main"},
                    {"DATA_RADAR_FIREBASE_PROJECT": "another-project-1"},
                    {"DATA_RADAR_SYNC_ACCOUNT": "other@example-radar-9.iam.gserviceaccount.com"},
                    {"DATA_RADAR_WIF_PROVIDER": ""}):
            with self.subTest(env=env), self.assertRaises(infra.GuardError):
                self.verify(env)

    def test_live_repository_must_match_numeric_ids_and_branch(self):
        for repo in (live(id=1), live(owner={"id": 2}), live(default_branch="develop"),
                     live(full_name="someone/else"), live(private="yes")):
            with self.subTest(repo=repo), self.assertRaises(infra.GuardError):
                self.verify(repo=repo)

    def test_public_repository_needs_recorded_approval_and_audit(self):
        with self.assertRaisesRegex(infra.GuardError, "public"):
            self.verify(repo=live(private=False))
        partial = infra.load_target(write_target(self.temp.name, publication={"public_state_approval": "x"}))
        with self.assertRaisesRegex(infra.GuardError, "public"):
            self.verify(repo=live(private=False), target=partial)
        full = infra.load_target(write_target(self.temp.name, publication={
            "public_state_approval": "approved-by-owner", "audit_reference": "audit-1"}))
        self.assertEqual(self.verify(repo=live(private=False), target=full)["visibility"], "public")

    def test_cli_reports_failure_without_printing_tokens(self):
        path = write_target(self.temp.name)
        code, out, err = run(["--target", str(path), "verify-workflow"],
                             dict(WORKFLOW_ENV, GITHUB_TOKEN="ghs_" + "a" * 36, GITHUB_REF="refs/heads/x"))
        self.assertEqual(code, 1)
        self.assertNotIn("ghs_", out + err)


class StateTreeTests(unittest.TestCase):
    def repository(self, temp, files):
        subprocess.run(["git", "init", "-q", temp], check=True)
        for name, text in files.items():
            path = Path(temp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", temp, "add", "-A"], check=True)

    def test_allowlist_accepts_only_snapshot_receipt_and_readme(self):
        with tempfile.TemporaryDirectory() as temp:
            self.repository(temp, {"README.md": "x", "refresh-success.json": "{}",
                                   "snapshot/manifest.json": "{}", "snapshot/part-000.bin": "x"})
            self.assertTrue(infra.check_state_tree(temp))
        for extra in ("notes.txt", "snapshot/part-1.bin", "snapshot/nested/part-000.bin", ".env", "tracker.sqlite3.gz"):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as temp:
                self.repository(temp, {"README.md": "x", extra: "x"})
                with self.assertRaisesRegex(infra.GuardError, "non-allowlisted"):
                    infra.check_state_tree(temp)


class SanitizationTests(unittest.TestCase):
    def test_scrub_redacts_addresses_and_trims_url_secrets(self):
        stats = {"emails_redacted": 0, "urls_trimmed": 0, "fields_dropped": 0}
        text = infra.scrub_text("a.b+c@example.test https://u:p@h.test/p?token=1&x=2#f", stats)
        self.assertEqual(text, "[redacted-email] https://h.test/p")
        self.assertEqual((stats["emails_redacted"], stats["urls_trimmed"]), (1, 1))

    def test_scrub_drops_private_fields_recursively(self):
        stats = {"emails_redacted": 0, "urls_trimmed": 0, "fields_dropped": 0}
        value = {"jobs": [{"title": "Data Engineer", "recipient": "x", "payload": "p"}],
                 "outbox": [1], "Owner_Email": "o@example.test", "viewers": ["v"]}
        self.assertEqual(infra.scrub(value, stats), {"jobs": [{"title": "Data Engineer"}]})
        self.assertEqual(stats["fields_dropped"], 5)

    def publish(self, temp, env, files, **flags):
        state, report = Path(temp) / "state", Path(temp) / "report"
        for directory, name, text in files:
            target = (state if directory == "state" else report) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        argv = ["publishable", "--state-dir", str(state), "--report-dir", str(report),
                "--output-dir", str(Path(temp) / "out")]
        for name, value in flags.items():
            argv += ["--" + name.replace("_", "-")] + ([] if value is True else [value])
        return run(argv, env)

    def test_publishable_scrubs_allowlisted_files_and_marks_scheduled_evidence(self):
        coverage = {"employers": [{"name": "Example", "blockers": ["fail a@example.test https://x.test/a?k=v"]}],
                    "outbox": [{"payload": "private"}]}
        with tempfile.TemporaryDirectory() as temp:
            summary = Path(temp) / "summary.md"
            env = {"GITHUB_EVENT_NAME": "schedule", "JOB_TRACKER_CRON": "17 4 * * *", "GITHUB_RUN_ID": "7",
                   "GITHUB_RUN_ATTEMPT": "1", "GITHUB_STEP_SUMMARY": str(summary)}
            code, out, _ = self.publish(temp, env, [
                ("state", "cloud-result.json", json.dumps({"failed": 0})),
                ("state", "needs-review.json", "{\"private\": true}"),
                ("state", "tracker.sqlite3", "binary"),
                ("report", "coverage.json", json.dumps(coverage)),
                ("report", "coverage.md", "# Report\nmail a@example.test\n")],
                decision="true", refresh_outcome="success", require_report=True)
            produced = sorted(p.name for p in (Path(temp) / "out").iterdir())
            self.assertEqual(code, 0)
            self.assertEqual(produced, ["cloud-result.json", "coverage.json", "coverage.md", "run-evidence.json"])
            blob = "".join(p.read_text() for p in (Path(temp) / "out").iterdir()) + summary.read_text()
            self.assertNotIn("example.test", blob)
            self.assertNotIn("private", blob)
            evidence = json.loads((Path(temp) / "out" / "run-evidence.json").read_text())
            self.assertTrue(evidence["scheduled_run_evidence"])
            self.assertIn("recovery 09:47", evidence["trigger_label"])
            self.assertIn("Counts as scheduled-run evidence | yes", summary.read_text())

    def test_manual_dispatch_never_counts_as_scheduled_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            code, _, _ = self.publish(temp, {"GITHUB_EVENT_NAME": "workflow_dispatch"}, [],
                                      decision="true", initialize_state="true")
            evidence = json.loads((Path(temp) / "out" / "run-evidence.json").read_text())
            self.assertEqual(code, 0)
            self.assertFalse(evidence["scheduled_run_evidence"])
            self.assertEqual(evidence["trigger_class"], "manual")
            self.assertTrue(evidence["initialize_state"])

    def test_missing_report_after_success_and_secret_like_content_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            code, _, err = self.publish(temp, {"GITHUB_EVENT_NAME": "schedule"}, [],
                                        refresh_outcome="success", require_report=True)
            self.assertEqual(code, 1)
            self.assertIn("required", err)
        for secret in ("-----BEGIN PRIVATE KEY-----", "ghp_" + "a" * 36, "AIza" + "B" * 35):
            with self.subTest(secret=secret[:6]), tempfile.TemporaryDirectory() as temp:
                code, _, err = self.publish(temp, {"GITHUB_EVENT_NAME": "schedule"},
                                            [("report", "coverage.md", "leak " + secret)])
                self.assertEqual(code, 1)
                self.assertFalse((Path(temp) / "out").exists())
                self.assertNotIn(secret, err)


class PlanTests(unittest.TestCase):
    def plan(self, shell):
        with tempfile.TemporaryDirectory() as temp:
            code, out, err = run(["--target", str(write_target(temp)), "plan", "--shell", shell])
        self.assertEqual((code, err), (0, ""))
        return out

    def test_plan_creates_only_the_isolated_spark_design(self):
        for shell in ("posix", "powershell"):
            with self.subTest(shell=shell):
                out = self.plan(shell)
                for expected in ("asia-south1", "roles/datastore.user", "roles/iam.workloadIdentityUser",
                                 "assertion.repository_id == '1479396801'",
                                 "assertion.repository_owner_id == '69048196'",
                                 "refs/heads/main", "refresh.yml@refs/heads/main",
                                 "attribute.repository_id/1479396801", "--only firestore:rules,hosting",
                                 "--confirm-project " + PROJECT, "billingEnabled"):
                    self.assertIn(expected, out)
                lowered = out.lower()
                for forbidden in ("--billing-account", "cloudfunctions", "cloudscheduler", "roles/owner",
                                  "roles/editor", "iam.serviceaccountkeys", "keys create", "--key-file"):
                    self.assertNotIn(forbidden, lowered)
                last = [l for l in out.splitlines() if "DATA_RADAR_REFRESH_ENABLED" in l]
                self.assertEqual(len(last), 1)
                self.assertTrue(last[0].startswith("#"))
                self.assertEqual(out.splitlines()[-1], last[0])

    def test_plan_requires_every_pin_and_never_runs_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            code, out, err = run(["--target", str(write_target(temp, approved=False)), "plan"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("not approved", err)
        with patch("subprocess.run", side_effect=AssertionError("no process may start")):
            self.plan("posix")


class WorkloadIdentityPolicyTests(unittest.TestCase):
    """Evaluates the *rendered* provider policy against claim fixtures.

    The evaluator understands only ``==``, ``in [...]`` and ``&&`` and rejects anything else, so
    these tests prove the rendered text accepts the intended claims and rejects others under the
    documented claim names. They do not stand in for Google's own evaluation.
    """

    WORKFLOW = "om306316/job-board-data-engineer/.github/workflows/refresh.yml@refs/heads/main"

    @staticmethod
    def claims(**changes):
        # A normal (non-reusable-workflow) run: no job_workflow_ref / job_workflow_sha claims.
        value = {
            "iss": "https://token.actions.githubusercontent.com",
            "aud": "https://github.com/om306316",
            "sub": "repo:om306316/job-board-data-engineer:ref:refs/heads/main",
            "actor": "github-actions[bot]", "actor_id": "41898282",
            "repository": "om306316/job-board-data-engineer", "repository_id": "1479396801",
            "repository_owner": "om306316", "repository_owner_id": "69048196",
            "repository_visibility": "private", "ref": "refs/heads/main", "ref_type": "branch",
            "sha": "0" * 40, "head_ref": "", "base_ref": "", "event_name": "schedule",
            "workflow": "Refresh", "workflow_ref": WorkloadIdentityPolicyTests.WORKFLOW,
            "workflow_sha": "0" * 40, "run_id": "1", "run_number": "1", "run_attempt": "1",
            "runner_environment": "github-hosted"}
        value.update(changes)
        return {k: v for k, v in value.items() if v is not None}

    def rendered(self, shell):
        out = PlanTests.plan(self, shell)
        line = next(l for l in out.splitlines() if "providers create-oidc" in l)
        condition = re.search(r'--attribute-condition="([^"]+)"', line).group(1)
        mapping = re.search(r"--attribute-mapping='([^']+)'", line).group(1)
        return condition, mapping

    @staticmethod
    def evaluate(condition, claims):
        for term in condition.split(" && "):
            match = re.fullmatch(r"assertion\.(\w+) == '([^']*)'", term)
            member = re.fullmatch(r"assertion\.(\w+) in \[((?:'[^']*'(?:,'[^']*')*))\]", term)
            if match:
                name, wanted = match.group(1), {match.group(2)}
            elif member:
                name, wanted = member.group(1), set(re.findall(r"'([^']*)'", member.group(2)))
            else:
                raise AssertionError("unsupported condition term: " + term)
            if name not in claims or claims[name] not in wanted:
                return False
        return True

    @staticmethod
    def attributes(mapping, claims):
        result = {}
        for pair in mapping.split(","):
            target, source = pair.split("=")
            name = source.split("assertion.", 1)[1]
            if name not in claims:
                raise AssertionError("mapping needs a claim a normal run does not carry: " + name)
            result[target] = claims[name]
        return result

    def test_rendered_policy_uses_workflow_ref_not_job_workflow_ref(self):
        for shell in ("posix", "powershell"):
            with self.subTest(shell=shell):
                condition, mapping = self.rendered(shell)
                self.assertIn("assertion.workflow_ref == '" + self.WORKFLOW + "'", condition)
                self.assertIn("attribute.workflow_ref=assertion.workflow_ref", mapping)
                self.assertNotIn("job_workflow", condition + mapping)
                repository = json.loads((ROOT / "infra" / "target.json").read_text(encoding="utf-8"))["repository"]
                self.assertEqual(condition, infra.wif_attribute_condition(repository))

    def test_policy_accepts_normal_scheduled_and_manual_runs_without_job_workflow_ref(self):
        for shell in ("posix", "powershell"):
            condition, mapping = self.rendered(shell)
            for event in ("schedule", "workflow_dispatch"):
                with self.subTest(shell=shell, event=event):
                    claims = self.claims(event_name=event)
                    self.assertNotIn("job_workflow_ref", claims)
                    self.assertTrue(self.evaluate(condition, claims))
                    attributes = self.attributes(mapping, claims)
                    self.assertEqual(attributes["attribute.repository_id"], "1479396801")
                    self.assertEqual(attributes["attribute.workflow_ref"], self.WORKFLOW)

    def test_policy_rejects_other_workflow_repository_owner_branch_and_event(self):
        condition, _ = self.rendered("posix")
        other_branch = "om306316/job-board-data-engineer/.github/workflows/refresh.yml@refs/heads/feature"
        rejected = {
            "different workflow file": self.claims(
                workflow_ref=self.WORKFLOW.replace("refresh.yml", "other.yml")),
            "different repository id": self.claims(repository_id="1479396802"),
            "different owner id": self.claims(repository_owner_id="69048197"),
            "same names, other repository": self.claims(
                repository_id="1", workflow_ref=self.WORKFLOW.replace("job-board-data-engineer", "copy")),
            "feature branch": self.claims(ref="refs/heads/feature", workflow_ref=other_branch),
            "main ref, feature workflow ref": self.claims(workflow_ref=other_branch),
            "tag ref": self.claims(ref="refs/tags/v1", ref_type="tag"),
            "pull request event": self.claims(event_name="pull_request"),
            "push event": self.claims(event_name="push"),
            "dynamic dependabot event": self.claims(event_name="dynamic"),
            "missing workflow_ref claim": self.claims(workflow_ref=None),
            "missing repository id claim": self.claims(repository_id=None),
        }
        for name, claims in rejected.items():
            with self.subTest(name):
                self.assertFalse(self.evaluate(condition, claims))
        self.assertTrue(self.evaluate(condition, self.claims()))

    def test_principal_binds_only_the_pinned_numeric_repository(self):
        out = PlanTests.plan(self, "posix")
        self.assertIn("/attribute.repository_id/1479396801", out)
        self.assertNotIn("attribute.workflow_ref/", out)


class FakeRemote:
    def __init__(self, owner=None):
        self.documents = {"owner": owner} if owner else {}
        self.requests = []

    def request(self, method, suffix, body=None):
        self.requests.append((method, suffix))
        if method == "GET" and suffix == "/privateConfig/owner":
            if "owner" not in self.documents:
                return 404, {}
            owner = self.documents["owner"]
            fields = ({"emails": {"arrayValue": {"values": [{"stringValue": email} for email in owner]}}}
                      if isinstance(owner, (list, tuple)) else
                      owner if isinstance(owner, dict) else {"email": {"stringValue": owner}})
            return 200, {"fields": fields}
        if method == "POST" and suffix == "/privateConfig?documentId=owner":
            if "owner" in self.documents:
                return 409, {}
            self.documents["owner"] = tuple(
                value["stringValue"] for value in body["fields"]["emails"]["arrayValue"]["values"])
            return 200, {}
        raise AssertionError("unexpected Firestore request " + method + " " + suffix)


class OwnerBootstrapTests(unittest.TestCase):
    def test_coowners_are_create_only_order_independent_and_report_only_counts(self):
        owners = (OWNER, "second.owner@example.test")
        remote = FakeRemote()
        self.assertEqual(infra.bootstrap_owner(remote, owners, apply=False), "would-create")
        self.assertEqual(infra.bootstrap_owner(remote, owners, apply=True), "created")
        self.assertEqual(infra.bootstrap_owner(remote, owners[::-1], apply=True), "unchanged")
        self.assertEqual(remote.documents["owner"], owners)
        for different in ((OWNER,), owners + ("third.owner@example.test",)):
            with self.assertRaises(infra.OwnerConflict):
                infra.bootstrap_owner(remote, different, apply=True)
        code, out, err = self.cli(remote, ["--apply"],
                                  {"DATA_RADAR_OWNER_EMAILS": ", ".join(owners[::-1]).upper()})
        self.assertEqual(code, 0)
        self.assertIn("owners unchanged (2 accounts)", out)
        for email in owners:
            self.assertNotIn(email, out + err)
        self.assertEqual(sum(method == "POST" for method, _ in remote.requests), 1)

    def test_malformed_membership_is_not_replaced_or_reported_as_configured(self):
        for membership in ({"emails": {"stringValue": OWNER}},
                           {"emails": {"arrayValue": {}}},
                           {"emails": {"arrayValue": {"values": [{"integerValue": "1"}]}}},
                           {"email": {"stringValue": OWNER},
                            "emails": {"arrayValue": {"values": []}}}):
            remote = FakeRemote(membership)
            with self.assertRaises(infra.OwnerConflict):
                infra.bootstrap_owner(remote, (OWNER,), apply=True)
            self.assertTrue(all(method == "GET" for method, _ in remote.requests))
        with self.assertRaisesRegex(infra.GuardError, "Duplicate"):
            infra.normalize_owners([OWNER, OWNER.upper()])

    def test_dry_run_creates_nothing_and_apply_is_create_only_and_idempotent(self):
        remote = FakeRemote()
        self.assertEqual(infra.bootstrap_owner(remote, OWNER, apply=False), "would-create")
        self.assertEqual(remote.documents, {})
        self.assertEqual(infra.bootstrap_owner(remote, OWNER, apply=True), "created")
        self.assertEqual(infra.bootstrap_owner(remote, OWNER, apply=True), "unchanged")
        self.assertEqual(sum(m == "POST" for m, _ in remote.requests), 1)
        self.assertEqual({s for _, s in remote.requests}, {"/privateConfig/owner", "/privateConfig?documentId=owner"})

    def test_different_existing_owner_is_never_transferred(self):
        for apply in (False, True):
            remote = FakeRemote("someone.else@example.test")
            with self.assertRaises(infra.OwnerConflict):
                infra.bootstrap_owner(remote, OWNER, apply=apply)
            self.assertEqual(remote.documents["owner"], "someone.else@example.test")
            self.assertFalse(any(m != "GET" for m, _ in remote.requests))

    def test_lost_create_race_rechecks_and_reports_conflict(self):
        class Racing(FakeRemote):
            def request(self, method, suffix, body=None):
                if method == "POST":
                    self.documents["owner"] = "winner@example.test"
                return super().request(method, suffix, body)

        with self.assertRaises(infra.OwnerConflict):
            infra.bootstrap_owner(Racing(), OWNER, apply=True)

    def cli(self, remote, argv, env):
        with patch.object(infra, "resolve_owner_remote", return_value=remote):
            return run(["bootstrap-owner", "--project", PROJECT, "--confirm-project", PROJECT] + argv, env)

    def test_cli_masks_address_uses_exit_code_3_and_never_accepts_it_as_argument(self):
        code, out, _ = self.cli(FakeRemote(), ["--apply"], {"DATA_RADAR_OWNER_EMAIL": OWNER.upper()})
        self.assertEqual(code, 0)
        self.assertIn("owners created (1 accounts)", out)
        self.assertNotIn(OWNER, out)
        code, _, err = self.cli(FakeRemote("someone.else@example.test"), ["--apply"],
                                {"DATA_RADAR_OWNER_EMAIL": OWNER})
        self.assertEqual(code, 3)
        self.assertNotIn(OWNER, err)
        with self.assertRaises(SystemExit), patch("sys.stderr", new=io.StringIO()):
            infra.main(["bootstrap-owner", "--project", PROJECT, "--confirm-project", PROJECT, "--email", OWNER],
                       env={})

    def test_cli_requires_matching_confirmation_pinned_project_and_human_context(self):
        code, _, err = run(["bootstrap-owner", "--project", PROJECT, "--confirm-project", "other-project-1"],
                           {"DATA_RADAR_OWNER_EMAIL": OWNER})
        self.assertEqual(code, 1)
        self.assertIn("--confirm-project", err)
        with tempfile.TemporaryDirectory() as temp:
            target = ["--target", str(write_target(temp)), "bootstrap-owner"]
            code, _, err = run(target + ["--project", "other-project-1", "--confirm-project", "other-project-1"],
                               {"DATA_RADAR_OWNER_EMAIL": OWNER})
            self.assertEqual(code, 1)
            self.assertIn("pinned", err)
            code, _, err = run(target + ["--project", PROJECT, "--confirm-project", PROJECT],
                               {"DATA_RADAR_OWNER_EMAIL": OWNER, "GITHUB_ACTIONS": "true"})
            self.assertEqual(code, 1)
            self.assertIn("never runs in CI", err)
        code, _, err = self.cli(FakeRemote(), ["--apply"], {"DATA_RADAR_OWNER_EMAIL": "not-an-address"})
        self.assertEqual(code, 1)
        self.assertIn("not a valid address", err)

    def test_rest_client_creates_exactly_one_owner_document_against_a_local_emulator_stub(self):
        documents, seen = {}, []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                seen.append(("GET", self.path))
                if self.path.endswith("/privateConfig/owner") and "owner" in documents:
                    return self.reply(200, {"fields": documents["owner"]})
                self.reply(404, {})

            def do_POST(self):
                seen.append(("POST", self.path))
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if "documentId=owner" not in self.path or "owner" in documents:
                    return self.reply(409, {})
                documents["owner"] = body["fields"]
                self.reply(200, {})

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        argv = ["bootstrap-owner", "--project", "demo-radar", "--confirm-project", "demo-radar",
                "--emulator", "127.0.0.1:{}".format(server.server_port), "--apply"]
        env = {"DATA_RADAR_OWNER_EMAIL": OWNER}
        self.assertEqual(run(argv, env)[0], 0)
        self.assertEqual(run(argv, env)[0], 0)
        self.assertEqual(run(argv, {"DATA_RADAR_OWNER_EMAIL": "other@example.test"})[0], 3)
        self.assertEqual(documents, {"owner": {"emails": {"arrayValue": {
            "values": [{"stringValue": OWNER}]}}}})
        self.assertEqual(sum(method == "POST" for method, _ in seen), 1)
        self.assertTrue(all("/projects/demo-radar/databases/(default)/documents/privateConfig" in path
                            for _, path in seen))
        self.assertEqual(run(argv[:-1] + ["--emulator", "example.test:8080"], env)[0], 1)


class WebConfigTests(unittest.TestCase):
    def config(self, temp, **changes):
        value = {"apiKey": "web-key", "authDomain": PROJECT + ".firebaseapp.com", "projectId": PROJECT,
                 "appId": "1:123:web:abc"}
        value.update(changes)
        path = Path(temp) / "config.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_only_pinned_project_public_web_fields_are_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            target = write_target(temp)
            self.assertEqual(infra.verify_web_config(self.config(temp), target), PROJECT)
            for change in ({"projectId": "another-project-1"}, {"authDomain": "evil.example.com"},
                           {"serviceAccount": "x"}, {"apiKey": "COPY_FROM_CONSOLE"}):
                with self.subTest(change=change), self.assertRaises(infra.GuardError):
                    infra.verify_web_config(self.config(temp, **change), target)

    def test_bundle_scan_rejects_credentials_but_allows_the_public_web_key_in_config(self):
        with tempfile.TemporaryDirectory() as temp:
            target = write_target(temp)
            bundle = Path(temp) / "dist"
            bundle.mkdir()
            (bundle / "config.json").write_text(self.config(temp, apiKey="AIza" + "C" * 35).read_text())
            (bundle / "app.js").write_text('post({grant_type:"refresh_token",refresh_token:token})')
            self.assertEqual(infra.verify_bundle(bundle, target), PROJECT)
            for value in ("-----BEGIN PRIVATE KEY-----", 'const data={"refresh_token":"fixture-value"}',
                          'const data={refresh_token:`fixture-value`}', '"?refresh_token=fixture-value"',
                          '"1//' + "X" * 24 + '"'):
                (bundle / "app.js").write_text(value)
                with self.subTest(value=value), self.assertRaises(infra.GuardError):
                    infra.verify_bundle(bundle, target)


if __name__ == "__main__":
    unittest.main()
