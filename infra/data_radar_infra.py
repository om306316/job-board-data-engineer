#!/usr/bin/env python3
"""Setup-only guards for the isolated Data Engineer Job Radar deployment.

Nothing here creates cloud resources or runs gcloud/firebase. ``plan`` only prints
commands for a human administrator. ``verify-workflow`` makes one read-only GitHub
repository API call. ``owner-status`` and ``bootstrap-owner`` call the Firestore REST
API with the administrator's own credentials; ``bootstrap-owner --apply`` is the
single command that writes, and it only creates ``privateConfig/owner`` when that
document is absent. The refresh workflow uses ``verify-workflow``,
``check-state-tree``, ``scrub-stream`` and ``publishable``; none need cloud
credentials.
"""
import argparse
import getpass
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
DEFAULT_TARGET = HERE / "target.json"
REGION = "asia-south1"
EVENTS = ("schedule", "workflow_dispatch")
CRON_LABELS = {"30 3 * * *": "primary 09:00 Asia/Kolkata",
               "17 4 * * *": "recovery 09:47 Asia/Kolkata"}
PROJECT_RE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
NUMBER_RE = re.compile(r"[1-9][0-9]{5,19}")
POOL_RE = re.compile(r"[a-z][a-z0-9-]{2,30}[a-z0-9]")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
URL_RE = re.compile(r"https?://[^\s\"'<>)\]\\]+")
STATE_ALLOWED = tuple(re.compile(p) for p in (
    r"README\.md", r"refresh-success\.json", r"snapshot/manifest\.json",
    r"snapshot/part-\d{3}\.bin"))
DROP_KEYS = frozenset((
    "outbox", "pending_digest", "payload", "receipt", "recipient", "recipients",
    "mail_connector_arguments", "email", "emails", "owner", "owner_email", "viewers",
    "body", "password", "token"))
SECRET_PATTERNS = tuple(re.compile(p) for p in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\"private_key\"", r"client_secret",
    r"refresh_token", r"ya29\.[0-9A-Za-z_-]{20,}", r"AIza[0-9A-Za-z_-]{35}",
    r"gh[pousr]_[0-9A-Za-z]{30,}", r"github_pat_[0-9A-Za-z_]{20,}"))
# Firebase Auth's compiled client names the refresh_token grant and passes runtime
# variables through that field. Reject embedded values, not the SDK's protocol name.
BUNDLE_SECRET_PATTERNS = tuple(p for p in SECRET_PATTERNS if "AIza" not in p.pattern and
                               p.pattern != "refresh_token") + (
    re.compile(r"""\brefresh_token\b["']?\s*[:=]\s*["'`][^"'`\s]+|[?&]refresh_token=[^&"'`\s]+""", re.I),
    re.compile(r"\b1//[0-9A-Za-z_-]{20,}"),)
WEB_CONFIG_KEYS = frozenset(("apiKey", "authDomain", "projectId", "appId",
                             "messagingSenderId", "measurementId"))
MAX_INPUT = 10 * 1024 * 1024
OWNER_CONFLICT = 3


class GuardError(Exception):
    pass


class OwnerConflict(GuardError):
    pass


def load_target(path=DEFAULT_TARGET):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        repo, firebase, publication = data["repository"], data["firebase"], data["publication"]
        valid = (data["schema"] == 1 and isinstance(data["state_branch"], str)
                 and all(isinstance(repo[k], str) and repo[k] for k in (
                     "full_name", "id", "owner_id", "default_branch", "workflow_path"))
                 and repo["id"].isdigit() and repo["owner_id"].isdigit()
                 and firebase["region"] == REGION
                 and isinstance(publication, dict))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise GuardError("Invalid infra target pins: {}".format(type(exc).__name__)) from exc
    if not valid:
        raise GuardError("Invalid infra target pins")
    return data


def firebase_pins(target):
    firebase = target["firebase"]
    names = ("project_id", "project_number", "wif_pool", "wif_provider", "sync_account")
    missing = [n for n in names if not firebase.get(n)]
    if missing:
        raise GuardError("Target is not approved: pin {} in infra/target.json".format(
            ", ".join("firebase." + n for n in missing)))
    patterns = {"project_id": PROJECT_RE, "project_number": NUMBER_RE, "wif_pool": POOL_RE,
                "wif_provider": POOL_RE, "sync_account": PROJECT_RE}
    for name, pattern in patterns.items():
        if not isinstance(firebase[name], str) or not pattern.fullmatch(firebase[name]):
            raise GuardError("Invalid pin firebase.{}".format(name))
    if firebase["project_id"].startswith("demo-") or firebase["wif_pool"].startswith("gcp-"):
        raise GuardError("Pinned project or pool uses a reserved name")
    pins = dict(firebase)
    pins["wif_provider_resource"] = (
        "projects/{project_number}/locations/global/workloadIdentityPools/{wif_pool}"
        "/providers/{wif_provider}".format(**firebase))
    pins["sync_email"] = "{}@{}.iam.gserviceaccount.com".format(
        firebase["sync_account"], firebase["project_id"])
    return pins


def github_fetch(url, token):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urlopen(Request(url, headers=headers), timeout=30) as response:
            return json.load(response)
    except (HTTPError, URLError, ValueError) as exc:
        raise GuardError("Cannot verify repository identity from the GitHub API") from exc


def verify_workflow(target, env, fetch=github_fetch):
    repo = target["repository"]
    workflow_ref = "{}/{}@refs/heads/{}".format(
        repo["full_name"], repo["workflow_path"], repo["default_branch"])
    expected = (
        ("repository", env.get("GITHUB_REPOSITORY"), repo["full_name"]),
        ("repository id", env.get("GITHUB_REPOSITORY_ID"), repo["id"]),
        ("repository owner id", env.get("GITHUB_REPOSITORY_OWNER_ID"), repo["owner_id"]),
        ("ref", env.get("GITHUB_REF"), "refs/heads/" + repo["default_branch"]),
        ("workflow ref", env.get("GITHUB_WORKFLOW_REF"), workflow_ref))
    errors = [name for name, actual, wanted in expected if actual != wanted]
    if env.get("GITHUB_EVENT_NAME") not in EVENTS:
        errors.append("event")
    if errors:
        raise GuardError("Workflow identity mismatch: " + ", ".join(errors))
    pins = firebase_pins(target)
    cloud = (("DATA_RADAR_FIREBASE_PROJECT", pins["project_id"]),
             ("DATA_RADAR_WIF_PROVIDER", pins["wif_provider_resource"]),
             ("DATA_RADAR_SYNC_ACCOUNT", pins["sync_email"]))
    errors = [name for name, wanted in cloud if env.get(name) != wanted]
    if errors:
        raise GuardError("Repository variables differ from pinned target: " + ", ".join(errors))
    api = (env.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
    live = fetch("{}/repos/{}".format(api, repo["full_name"]), env.get("GITHUB_TOKEN"))
    owner = live.get("owner") if isinstance(live.get("owner"), dict) else {}
    if (str(live.get("id")) != repo["id"] or str(owner.get("id")) != repo["owner_id"]
            or live.get("full_name") != repo["full_name"]
            or live.get("default_branch") != repo["default_branch"]
            or not isinstance(live.get("private"), bool)):
        raise GuardError("Live repository identity differs from pinned target")
    publication = target["publication"]
    if not live["private"] and not (publication.get("public_state_approval")
                                    and publication.get("audit_reference")):
        raise GuardError(
            "Repository is public, so tracker-state would be public. Make it private or "
            "record explicit approval and an audit reference in infra/target.json")
    return {"project": pins["project_id"], "visibility": "private" if live["private"] else "public"}


def check_state_tree(root):
    result = subprocess.run(["git", "-C", str(root), "ls-files", "-s", "-z"],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise GuardError("Cannot list tracker-state files")
    bad = []
    for entry in filter(None, result.stdout.split("\0")):
        meta, _, path = entry.partition("\t")
        mode, _, stage = meta.split(" ")
        if mode != "100644" or stage != "0" or not any(p.fullmatch(path) for p in STATE_ALLOWED):
            bad.append(path)
    if bad:
        raise GuardError("tracker-state contains {} non-allowlisted path(s), e.g. {}".format(
            len(bad), ", ".join(repr(p) for p in bad[:5])))
    return True


def scrub_text(text, stats=None):
    def url(match):
        parts = urlsplit(match.group(0))
        clean = urlunsplit((parts.scheme, parts.hostname or "", parts.path, "", ""))
        if clean != match.group(0) and stats is not None:
            stats["urls_trimmed"] += 1
        return clean

    text = URL_RE.sub(url, text)
    text, count = EMAIL_RE.subn("[redacted-email]", text)
    if stats is not None:
        stats["emails_redacted"] += count
    return text


def scrub(value, stats):
    if isinstance(value, dict):
        clean = {}
        for key, item in value.items():
            if str(key).lower() in DROP_KEYS:
                stats["fields_dropped"] += 1
            else:
                clean[scrub_text(str(key), stats)] = scrub(item, stats)
        return clean
    if isinstance(value, list):
        return [scrub(item, stats) for item in value]
    return scrub_text(value, stats) if isinstance(value, str) else value


def ensure_no_secrets(text, patterns=SECRET_PATTERNS):
    if any(pattern.search(text) for pattern in patterns):
        raise GuardError("Secret-like content detected; artifact withheld")


def read_limited(path):
    path = Path(path)
    if not path.is_file():
        return None
    if path.stat().st_size > MAX_INPUT:
        raise GuardError("Refusing oversized input {}".format(path.name))
    return path.read_text(encoding="utf-8")


def run_evidence(env, args):
    event, cron = env.get("GITHUB_EVENT_NAME"), env.get("JOB_TRACKER_CRON") or None
    scheduled = event == "schedule"
    label = ("manual dispatch (forces refresh)" if event == "workflow_dispatch"
             else CRON_LABELS.get(cron, "unrecognized schedule") if scheduled else "unsupported")
    return {"schema": 1, "event": event, "trigger_class": "scheduled" if scheduled else "manual",
            "scheduled_run_evidence": scheduled, "trigger_label": label, "cron": cron,
            "run_id": env.get("GITHUB_RUN_ID"), "run_attempt": env.get("GITHUB_RUN_ATTEMPT"),
            "commit": env.get("GITHUB_SHA"), "refresh_decision": args.decision,
            "restore_outcome": args.restore_outcome, "refresh_outcome": args.refresh_outcome,
            "initialize_state": args.initialize_state == "true",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def publishable(args, env):
    state, report, output = Path(args.state_dir), Path(args.report_dir), Path(args.output_dir)
    stats = {"emails_redacted": 0, "urls_trimmed": 0, "fields_dropped": 0}
    outputs, notes = {}, []
    for source, name, kind in ((state, "latest-coverage.json", "json"),
                               (state, "latest-profile.json", "json"),
                               (state, "cloud-result.json", "json"),
                               (report, "coverage.json", "json"),
                               (report, "coverage.md", "text")):
        raw = read_limited(source / name)
        if raw is None:
            notes.append("{} absent".format(name))
            continue
        try:
            outputs[name] = (json.dumps(scrub(json.loads(raw), stats), indent=2, ensure_ascii=False)
                             + "\n") if kind == "json" else scrub_text(raw, stats)
        except ValueError:
            notes.append("{} unreadable".format(name))
    if args.require_report and not {"coverage.json", "coverage.md"} <= set(outputs):
        raise GuardError("Coverage report is required after a successful refresh")
    evidence = run_evidence(env, args)
    evidence.update({"sanitization": stats, "notes": notes, "files": sorted(outputs)})
    outputs["run-evidence.json"] = json.dumps(evidence, indent=2) + "\n"
    for text in outputs.values():
        ensure_no_secrets(text)
    output.mkdir(parents=True, exist_ok=True)
    for name, text in outputs.items():
        (output / name).write_text(text, encoding="utf-8")
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(summary_markdown(evidence, outputs.get("coverage.md")))
    return evidence


def summary_markdown(evidence, coverage):
    rows = (("Trigger", "{} ({})".format(evidence["trigger_class"], evidence["trigger_label"])),
            ("Counts as scheduled-run evidence", "yes" if evidence["scheduled_run_evidence"] else "no"),
            ("Refresh decision", evidence["refresh_decision"] or "n/a"),
            ("Restore", evidence["restore_outcome"] or "n/a"),
            ("Refresh", evidence["refresh_outcome"] or "n/a"),
            ("Run", "{} attempt {}".format(evidence["run_id"], evidence["run_attempt"])))
    text = "## Cloud refresh evidence\n\n| Item | Value |\n|---|---|\n"
    text += "".join("| {} | {} |\n".format(k, v) for k, v in rows)
    return text + ("\n" + coverage + "\n" if coverage else "\n")


def scrub_stream(source, sink):
    for line in source:
        sink.write(scrub_text(line))
        sink.flush()


def posix_quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


WIF_ATTRIBUTE_MAPPING = (
    "google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,"
    "attribute.repository_owner_id=assertion.repository_owner_id,"
    "attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref,"
    "attribute.event_name=assertion.event_name")


def wif_attribute_condition(repo):
    # workflow_ref names this (non-reusable) workflow file; job_workflow_ref is documented
    # only for jobs that call a reusable workflow, so the policy must not depend on it.
    return ("assertion.repository_id == '{id}' && assertion.repository_owner_id == '{owner}' "
            "&& assertion.ref == 'refs/heads/{branch}' && assertion.workflow_ref == "
            "'{name}/{path}@refs/heads/{branch}' && assertion.event_name in "
            "['schedule','workflow_dispatch']").format(
                id=repo["id"], owner=repo["owner_id"], branch=repo["default_branch"],
                name=repo["full_name"], path=repo["workflow_path"])


def render_plan(target, shell, values=None):
    values = values or {}
    pins = firebase_pins({"firebase": dict(target["firebase"], **{
        k: v for k, v in values.items() if v}), "repository": target["repository"]})
    repo = target["repository"]
    project, number, pool = pins["project_id"], pins["project_number"], pins["wif_pool"]
    provider, sa, email = pins["wif_provider"], pins["sync_account"], pins["sync_email"]
    cond = wif_attribute_condition(repo)
    mapping = WIF_ATTRIBUTE_MAPPING
    principal = ("principalSet://iam.googleapis.com/projects/{}/locations/global/"
                 "workloadIdentityPools/{}/attribute.repository_id/{}").format(number, pool, repo["id"])
    q = (lambda text: posix_quote(text)) if shell == "posix" else (lambda text: "'" + text.replace("'", "''") + "'")
    dq = lambda text: '"' + text + '"'
    gh = "gh variable set {} --repo " + repo["full_name"] + " --body "
    return [
        ("Preconditions (administrator only; this tool never runs any of these)", [
            "# Owner-approved Google account and a NEW Firebase project on the Spark plan.",
            "# Create the project in the Firebase console (Add project). Never upgrade to Blaze.",
            "gcloud billing projects describe {} --format={}   # must print False".format(
                project, dq("value(billingEnabled)")),
        ]),
        ("Enable only the APIs this design needs", [
            "gcloud services enable firestore.googleapis.com firebase.googleapis.com "
            "firebasehosting.googleapis.com identitytoolkit.googleapis.com firebaserules.googleapis.com "
            "iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com "
            "cloudresourcemanager.googleapis.com serviceusage.googleapis.com --project " + project,
        ]),
        ("Default Firestore database in India (location is permanent)", [
            "gcloud firestore databases create --database={} --location={} --type=firestore-native "
            "--project {}".format(dq("(default)"), REGION, project),
            "gcloud firestore databases describe --database={} --project {} --format={}"
            "   # expect {} FIRESTORE_NATIVE".format(
                dq("(default)"), project, dq("value(locationId,type)"), REGION),
        ]),
        ("Dedicated sync service account (Firestore data access only)", [
            "gcloud iam service-accounts create {} --display-name={} --project {}".format(
                sa, dq("Data Radar sync (Firestore data only)"), project),
            "gcloud projects add-iam-policy-binding {} --member={} --role=roles/datastore.user "
            "--condition=None".format(project, dq("serviceAccount:" + email)),
        ]),
        ("Keyless Workload Identity Federation pinned to repository ID, owner ID, main and the workflow", [
            "gcloud iam workload-identity-pools create {} --project {} --location=global "
            "--display-name={}".format(pool, project, dq("Data Radar GitHub Actions")),
            "gcloud iam workload-identity-pools providers create-oidc {} --project {} --location=global "
            "--workload-identity-pool={} --issuer-uri=https://token.actions.githubusercontent.com "
            "--attribute-mapping={} --attribute-condition={}".format(
                provider, project, pool, q(mapping), dq(cond)),
            "gcloud iam service-accounts add-iam-policy-binding {} --project {} "
            "--role=roles/iam.workloadIdentityUser --member={}".format(email, project, dq(principal)),
            "gcloud iam workload-identity-pools providers describe {} --project {} --location=global "
            "--workload-identity-pool={} --format={}   # must equal the condition above".format(
                provider, project, pool, dq("value(attributeCondition)")),
            "gcloud projects get-iam-policy {} --format=json   # sync account must hold only "
            "roles/datastore.user".format(project),
        ]),
        ("Rules and Hosting deploy (the explicit --project is mandatory; there is no .firebaserc)", [
            "python infra/data_radar_infra.py verify-site-config --file site/public/config.json",
            "cd site",
            "npm ci",
            "npm run build",
            "python ../infra/data_radar_infra.py verify-bundle --dir dist",
            "npx firebase deploy --project {} --only firestore:rules,hosting".format(project),
            "cd ..",
        ]),
        ("Deliberate owner bootstrap (dry run first; create-only; never transfers)", [
            "python infra/data_radar_infra.py bootstrap-owner --project {0} --confirm-project {0}".format(project),
            "python infra/data_radar_infra.py bootstrap-owner --project {0} --confirm-project {0} --apply".format(project),
        ]),
        ("Repository variables (set last; enablement only after approvals and audit)", [
            gh.format("DATA_RADAR_FIREBASE_PROJECT") + project,
            gh.format("DATA_RADAR_WIF_PROVIDER") + pins["wif_provider_resource"],
            gh.format("DATA_RADAR_SYNC_ACCOUNT") + email,
            "# gh variable set DATA_RADAR_REFRESH_ENABLED --repo {} --body true".format(repo["full_name"]),
        ]),
    ]


def mask_email(email):
    local, _, domain = email.partition("@")
    return (local[:1] + "***@" + domain) if local else "***"


class Firestore:
    """Tiny REST client used only for the owner seed; injectable for tests."""

    def __init__(self, project, emulator=None, credentials=None):
        self.credentials = credentials
        self.project = project
        origin = "http://" + emulator if emulator else "https://firestore.googleapis.com"
        self.base = "{}/v1/projects/{}/databases/(default)/documents".format(
            origin, quote(project, safe=""))
        self.emulator = bool(emulator)

    def request(self, method, suffix, body=None):
        headers = {"Content-Type": "application/json"}
        if self.emulator:
            headers["Authorization"] = "Bearer owner"
        else:
            from google.auth.transport.requests import Request as AuthRequest
            if not self.credentials.valid:
                self.credentials.refresh(AuthRequest())
            headers["Authorization"] = "Bearer " + self.credentials.token
            headers["x-goog-user-project"] = self.project
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urlopen(Request(self.base + suffix, data=data, method=method, headers=headers),
                         timeout=30) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            return exc.code, {}
        except URLError as exc:
            raise GuardError("Firestore transport failed: {}".format(exc.reason)) from exc


def admin_credentials(project, env=None):
    if (os.environ if env is None else env).get("GITHUB_ACTIONS") == "true":
        raise GuardError("Owner bootstrap is for a human administrator and never runs in CI")
    try:
        import google.auth
        from google.oauth2.credentials import Credentials as UserCredentials
    except ImportError as exc:
        raise GuardError("Install requirements-site.txt for authenticated owner bootstrap") from exc
    credentials, adc_project = google.auth.default(scopes=["https://www.googleapis.com/auth/datastore"])
    if not isinstance(credentials, UserCredentials):
        raise GuardError("Use a human administrator's user ADC; service-account credentials are refused")
    for found in (adc_project, getattr(credentials, "quota_project_id", None)):
        if found and found != project:
            raise GuardError("Cross-project guard: ADC is bound to a different project")
    return credentials


def read_owner(remote):
    status, payload = remote.request("GET", "/privateConfig/owner")
    if status == 404:
        return None
    if status != 200:
        raise GuardError("Owner lookup failed with HTTP {}".format(status))
    fields = payload.get("fields", {})
    if "emails" in fields:
        values = fields["emails"].get("arrayValue", {}).get("values", [])
        emails = [value.get("stringValue") for value in values] if isinstance(values, list) else []
    else:
        emails = [fields.get("email", {}).get("stringValue")]
    if (not emails or any(not isinstance(email, str) or not EMAIL_RE.fullmatch(email)
                          or email != email.strip().lower() for email in emails)
            or len(emails) != len(set(emails))):
        raise OwnerConflict("Owner membership is malformed. Nothing was changed.")
    return tuple(sorted(emails))


def bootstrap_owner(remote, emails, apply):
    emails = normalize_owners([emails] if isinstance(emails, str) else emails)
    existing = read_owner(remote)
    if existing is None and apply:
        status, _ = remote.request("POST", "/privateConfig?documentId=owner",
                                   {"fields": {"emails": {"arrayValue": {
                                       "values": [{"stringValue": email} for email in emails]}}}})
        if status == 200:
            return "created"
        if status != 409:
            raise GuardError("Owner create failed with HTTP {}".format(status))
        existing = read_owner(remote)
    if existing is None:
        return "would-create"
    if existing == emails:
        return "unchanged"
    raise OwnerConflict("Different owner membership already exists. Nothing was changed; "
                        "membership changes are a separate administrator action")


def normalize_owners(emails):
    if not isinstance(emails, (list, tuple)) or not emails:
        raise GuardError("Owner membership must contain at least one valid address")
    normalized = []
    for email in emails:
        if not isinstance(email, str) or not EMAIL_RE.fullmatch(email.strip()):
            raise GuardError("Owner Google email is not a valid address")
        normalized.append(email.strip().lower())
    if len(set(normalized)) != len(normalized):
        raise GuardError("Duplicate owner accounts are not allowed")
    return tuple(sorted(normalized))


def read_emails(env_name, prompt=getpass.getpass, env=os.environ):
    value = env.get(env_name)
    if value is None and env_name == "DATA_RADAR_OWNER_EMAILS":
        value = env.get("DATA_RADAR_OWNER_EMAIL")
    if value is None:
        value = prompt("Owner Google emails, comma-separated (hidden): ")
        if prompt("Repeat owner emails: ") != value:
            raise GuardError("Owner email entries differ")
    return normalize_owners(value.split(","))


def resolve_owner_remote(args, target_path, env=None):
    if args.emulator:
        if not args.project.startswith("demo-") or not re.fullmatch(
                r"(127\.0\.0\.1|localhost):\d{2,5}", args.emulator):
            raise GuardError("Emulator mode needs a demo- project on localhost")
        return Firestore(args.project, emulator=args.emulator)
    pins = firebase_pins(load_target(target_path))
    if args.project != pins["project_id"]:
        raise GuardError("Project does not match the pinned target")
    return Firestore(args.project, credentials=admin_credentials(args.project, env))


def verify_site_config(path):
    raw = read_limited(path)
    if raw is None:
        raise GuardError("Web config not found")
    try:
        config = json.loads(raw)
    except ValueError as exc:
        raise GuardError("Web config is not valid JSON") from exc
    if not isinstance(config, dict) or set(config) - WEB_CONFIG_KEYS:
        raise GuardError("Web config may only contain public Firebase web fields")
    ensure_no_secrets(raw, BUNDLE_SECRET_PATTERNS)
    return config


def verify_web_config(path, target_path):
    pins = firebase_pins(load_target(target_path))
    config = verify_site_config(path)
    project = pins["project_id"]
    if config.get("projectId") != project:
        raise GuardError("Web config projectId differs from the pinned project")
    if config.get("authDomain") not in (project + ".firebaseapp.com", project + ".web.app"):
        raise GuardError("Web config authDomain is not an expected Firebase domain")
    for name in ("apiKey", "appId"):
        if not isinstance(config.get(name), str) or config[name].startswith("COPY_"):
            raise GuardError("Web config is missing {}".format(name))
    return project


def verify_bundle(directory, target_path):
    root = Path(directory)
    project = verify_web_config(root / "config.json", target_path)
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if path.suffix in (".png", ".jpg", ".ico", ".woff", ".woff2"):
            continue
        ensure_no_secrets(read_limited(path) or "", BUNDLE_SECRET_PATTERNS)
    return project


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default=str(DEFAULT_TARGET))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify-workflow", help="Fail closed unless the run matches the pinned target")
    tree = commands.add_parser("check-state-tree")
    tree.add_argument("--root", required=True)
    commands.add_parser("scrub-stream", help="Redact addresses and URL queries from stdin")
    pub = commands.add_parser("publishable")
    pub.add_argument("--state-dir", default=".tracker")
    pub.add_argument("--report-dir", default=".coverage-report")
    pub.add_argument("--output-dir", required=True)
    for name in ("decision", "restore-outcome", "refresh-outcome", "initialize-state"):
        pub.add_argument("--" + name, default="")
    pub.add_argument("--require-report", action="store_true")
    plan = commands.add_parser("plan", help="Print administrator commands; runs nothing")
    plan.add_argument("--shell", choices=("posix", "powershell"), default="posix")
    for name in ("project-id", "project-number", "wif-pool", "wif-provider", "sync-account"):
        plan.add_argument("--" + name)
    for name in ("bootstrap-owner", "owner-status"):
        owner = commands.add_parser(name, allow_abbrev=False)
        owner.add_argument("--project", required=True)
        owner.add_argument("--email-env", default="DATA_RADAR_OWNER_EMAILS")
        owner.add_argument("--emulator", help="host:port for a demo- project only")
        if name == "bootstrap-owner":
            owner.add_argument("--confirm-project", required=True)
            owner.add_argument("--apply", action="store_true")
    site = commands.add_parser("verify-site-config")
    site.add_argument("--file", required=True)
    bundle = commands.add_parser("verify-bundle")
    bundle.add_argument("--dir", required=True)
    return parser


def main(argv=None, env=None, fetch=github_fetch, prompt=getpass.getpass, stdin=None, stdout=None):
    env = os.environ if env is None else env
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    args = build_parser().parse_args(argv)
    try:
        if args.command == "scrub-stream":
            scrub_stream(stdin, stdout)
        elif args.command == "verify-workflow":
            result = verify_workflow(load_target(args.target), env, fetch)
            print("Verified pinned target ({} repository).".format(result["visibility"]), file=stdout)
        elif args.command == "check-state-tree":
            check_state_tree(args.root)
        elif args.command == "publishable":
            evidence = publishable(args, env)
            print(json.dumps({k: evidence[k] for k in ("trigger_class", "files")}), file=stdout)
        elif args.command == "plan":
            values = {"project_id": args.project_id, "project_number": args.project_number,
                      "wif_pool": args.wif_pool, "wif_provider": args.wif_provider,
                      "sync_account": args.sync_account}
            for title, lines in render_plan(load_target(args.target), args.shell, values):
                print("\n# == {} ==".format(title), file=stdout)
                print("\n".join(lines), file=stdout)
        elif args.command == "verify-site-config":
            print("Web config project: " + verify_web_config(args.file, args.target), file=stdout)
        elif args.command == "verify-bundle":
            print("Bundle verified for project: " + verify_bundle(args.dir, args.target), file=stdout)
        else:
            if args.command == "bootstrap-owner" and args.confirm_project != args.project:
                raise GuardError("--confirm-project must repeat --project exactly")
            remote = resolve_owner_remote(args, args.target, env)
            if args.command == "owner-status":
                present = read_owner(remote)
                line = "owners: " + ("absent" if present is None else "present ({})".format(len(present)))
                if present is not None and (args.email_env in env or (
                        args.email_env == "DATA_RADAR_OWNER_EMAILS" and "DATA_RADAR_OWNER_EMAIL" in env)):
                    line += "; matches supplied membership: " + (
                        "yes" if present == read_emails(args.email_env, prompt, env) else "no")
                print(line, file=stdout)
            else:
                emails = read_emails(args.email_env, prompt, env)
                outcome = bootstrap_owner(remote, emails, args.apply)
                print("owners {} ({} accounts)".format(outcome, len(emails)), file=stdout)
                if outcome == "would-create":
                    print("Dry run: repeat with --apply to create it.", file=stdout)
    except GuardError as exc:
        print("::error::{}".format(exc) if env.get("GITHUB_ACTIONS") else "error: {}".format(exc),
              file=sys.stderr)
        return OWNER_CONFLICT if isinstance(exc, OwnerConflict) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
