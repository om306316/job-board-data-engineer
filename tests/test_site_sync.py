import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch
from job_tracker.models import Job, Coverage
from job_tracker.store import Store, StateError
from job_tracker.site_sync import Firestore, sync, document_id, encode
from job_tracker.__main__ import daily_sinks, main


class Remote:
    def __init__(self):
        self.data = {"applications": {"keep": {"applied": True}},
                     "privateConfig": {"owner": {"email": "owner@example.com"}}}
    def all(self, collection):
        return dict(self.data.get(collection, {}))
    def open_jobs(self):
        return {key: value for key, value in self.all("trackerJobs").items() if value.get("closed") is False}
    def get(self, collection, identifier):
        return self.data.get(collection, {}).get(identifier)
    def put(self, collection, identifier, data):
        self.data.setdefault(collection, {})[identifier] = data


class AuthRefreshTests(unittest.TestCase):
    def setUp(self):
        try:
            from google.auth.exceptions import RefreshError
            from google.auth.transport.requests import Request
        except ImportError:
            self.skipTest("Optional site authentication dependencies are not installed")
        self.responses, self.calls = [], 0
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                owner.calls += 1
                self.send_response(owner.responses.pop(0))
                self.send_header("Content-Length", "0")
                self.end_headers()
            def log_message(self, *args):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = "http://127.0.0.1:{}/identity".format(self.server.server_port)
        class Credentials:
            def refresh(self, request):
                if request(url=url).status != 200:
                    raise RefreshError("Identity token request denied")
        self.remote = Firestore.__new__(Firestore)
        self.remote.credentials = Credentials()
    def test_transient_identity_endpoint_failure_retries_without_rescraping(self):
        self.responses = [503, 200]
        self.remote._refresh_credentials()
        self.assertEqual(self.calls, 2)
    def test_identity_permission_denial_is_not_retried(self):
        self.responses = [403]
        with self.assertRaises(StateError):
            self.remote._refresh_credentials()
        self.assertEqual(self.calls, 1)
    def test_repeated_identity_endpoint_failure_is_bounded_and_visible(self):
        self.responses = [503, 503, 503]
        with patch("urllib3.util.retry.time.sleep"), self.assertRaises(StateError):
            self.remote._refresh_credentials()
        self.assertEqual(self.calls, 3)


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.remote = Firestore.__new__(Firestore)
        self.remote.read_count = 0
    def test_open_query_reads_every_returned_document_and_uses_boolean_predicate(self):
        rows = [{"document": {"name": "projects/demo/documents/trackerJobs/" + identifier,
                              "fields": {"closed": encode(False), "title": encode(identifier)}}}
                for identifier in ("one", "two")]
        with patch.object(self.remote, "request", return_value=rows) as request:
            self.assertEqual(set(self.remote.open_jobs()), {"one", "two"})
        self.assertEqual(self.remote.read_count, 2)
        self.assertEqual(request.call_args.args[:2], ("POST", ":runQuery"))
        predicate = request.call_args.args[2]["structuredQuery"]["where"]["fieldFilter"]
        self.assertEqual(predicate, {"field": {"fieldPath": "closed"},
                                     "op": "EQUAL", "value": {"booleanValue": False}})
    def test_empty_query_counts_minimum_read_and_invalid_results_fail_visibly(self):
        with patch.object(self.remote, "request", return_value=[{"readTime": "2026-12-01T00:00:00Z"}]):
            self.assertEqual(self.remote.open_jobs(), {})
        self.assertEqual(self.remote.read_count, 1)
        record = {"document": {"name": "trackerJobs/one", "fields": {"closed": encode(False)}}}
        for rows in ({}, [{}], [record, record],
                     [{"document": {"name": "trackerJobs/closed", "fields": {"closed": encode(True)}}}]):
            with self.subTest(rows=rows), patch.object(self.remote, "request", return_value=rows):
                with self.assertRaises(StateError):
                    self.remote.open_jobs()


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.remote = Remote()
    def tearDown(self):
        self.store.close()
        self.temp.cleanup()
    def save(self, ids, status="complete", prepare_digest=True):
        jobs = [Job("Example", i, "Data Engineer II", "https://example.com/"+i, "India",
                    "3 years of data engineering experience", employment="Full-time",
                    tier="confirmed", verified=True, minimum_experience=3) for i in ids]
        run = self.store.start_run()
        return self.store.save_run(run, [Coverage("Example", status, "official", len(jobs),
                                                  len(jobs), jobs=jobs)], prepare_digest=prepare_digest)
    def test_sync_idempotent_and_user_fields_never_touched(self):
        dismissals = {"keep": {"dismissedAt": "2026-12-01T00:00:00Z"}}
        self.remote.data["openingDismissals"] = dismissals
        self.save(["one"])
        self.assertGreater(sync(self.store, self.remote)["writes"], 0)
        self.assertEqual(sync(self.store, self.remote)["writes"], 0)
        self.assertEqual(self.remote.data["applications"], {"keep": {"applied": True}})
        self.assertEqual(self.remote.data["openingDismissals"],
                         {"keep": {"dismissedAt": "2026-12-01T00:00:00Z"}})
    def test_refresh_requires_preseeded_owner_and_never_transfers_membership(self):
        viewers = {"emails": ["viewer@example.com"]}
        self.remote.data["privateConfig"] = {"viewers": viewers}
        self.save(["one"])
        settings = {"owner_email": "owner@example.com"}
        with self.assertRaisesRegex(StateError, "administrator"):
            sync(self.store, self.remote, settings=settings)
        self.assertNotIn("trackerJobs", self.remote.data)
        self.assertNotIn("trackerMeta", self.remote.data)
        self.assertEqual(self.remote.data["privateConfig"], {"viewers": viewers})
        actual = {"email": "another-owner@example.com"}
        self.remote.put("privateConfig", "owner", actual)
        sync(self.store, self.remote, settings=settings)
        self.assertEqual(sync(self.store, self.remote, settings=settings)["writes"], 0)
        self.assertEqual(self.remote.data["privateConfig"], {"owner": actual, "viewers": viewers})
    def test_coowner_membership_and_shared_tracking_survive_idempotent_refresh(self):
        membership = {"owner": {"emails": ["owner@example.com", "second-owner@example.com"]},
                      "viewers": {"emails": ["viewer@example.com"]}}
        self.remote.data["privateConfig"] = membership
        self.remote.data["openingDismissals"] = {"keep": {"dismissedAt": "2026-12-01T00:00:00Z"}}
        self.save(["one"])
        sync(self.store, self.remote)
        self.assertEqual(sync(self.store, self.remote)["writes"], 0)
        self.assertEqual(self.remote.data["privateConfig"], membership)
        self.assertEqual(self.remote.data["applications"], {"keep": {"applied": True}})
        self.assertIn("keep", self.remote.data["openingDismissals"])
    def test_invalid_coowner_lists_fail_before_any_tracker_writes(self):
        for emails in ([], "owner@example.com", [None], ["invalid"], ["owner@example.com"] * 2):
            with self.subTest(emails=emails):
                self.remote.data["privateConfig"]["owner"] = {"email": "owner@example.com", "emails": emails}
                with self.assertRaisesRegex(StateError, "administrator"):
                    sync(self.store, self.remote)
                self.assertNotIn("trackerJobs", self.remote.data)
    def test_baseline_not_new_but_later_ids_are_new(self):
        digest = self.save(["baseline"])
        self.store.claim(digest); self.store.resolve(digest, "accepted", "verified receipt")
        self.save(["baseline", "new"])
        sync(self.store, self.remote)
        docs = self.remote.data["trackerJobs"]
        self.assertTrue(docs[document_id("Example", "baseline")]["baseline"])
        self.assertFalse(docs[document_id("Example", "new")]["baseline"])
    def test_site_only_first_scan_is_durable_without_notification_membership(self):
        self.assertIsNone(self.save(["one"], prepare_digest=False))
        sync(self.store, self.remote)
        first = self.remote.get("trackerJobs", document_id("Example", "one"))
        self.assertTrue(first["baseline"])
        self.store.close()
        self.store = Store(self.temp.name)
        self.save(["one", "two"], prepare_digest=False)
        self.assertEqual(sync(self.store, self.remote)["job_writes"], 1)
        self.assertEqual(sync(self.store, self.remote)["writes"], 0)
        self.assertEqual(self.remote.get("trackerJobs", document_id("Example", "one")), first)
        self.assertFalse(self.remote.get("trackerJobs", document_id("Example", "two"))["baseline"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM outbox_jobs").fetchone()[0], 0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)
    def test_rechecking_unchanged_jobs_only_updates_run_metadata(self):
        self.save(["one"]); sync(self.store, self.remote)
        self.save(["one"])
        result = sync(self.store, self.remote)
        self.assertEqual(result["job_writes"], 0)
        self.assertEqual(result["writes"], 1)
    def test_cloud_refresh_entry_never_calls_email(self):
        with patch("job_tracker.__main__.execute_run", return_value={"failed":0,"incomplete":0}), \
             patch("job_tracker.site_sync.sync", side_effect=[{"writes":1},{"writes":0}]), \
             patch("job_tracker.delivery.deliver") as mail:
            self.assertEqual(main(["--state-dir",self.temp.name,"refresh-sync"]),0)
            mail.assert_not_called()
    def test_only_complete_absence_closes_and_keeps_document(self):
        self.save(["one"]); sync(self.store, self.remote)
        for status in ("incomplete", "failed"):
            self.save([], status); sync(self.store, self.remote)
            self.assertFalse(self.remote.data["trackerJobs"][document_id("Example", "one")]["closed"])
        self.save([]); sync(self.store, self.remote)
        self.assertTrue(self.remote.data["trackerJobs"][document_id("Example", "one")]["closed"])
        self.assertEqual(self.remote.data["applications"]["keep"], {"applied":True})

    def test_partial_unverified_row_retains_last_verified_job_without_changing_discovery(self):
        self.save(["one"])
        sync(self.store, self.remote)
        before = self.store.db.execute("SELECT first_discovered,last_verified FROM jobs").fetchone()
        bad = Job("Example","one","Data Engineer II","https://example.com/one","India","detail timed out")
        self.store.save_run(self.store.start_run(), [Coverage(
            "Example","incomplete","official",1,0,["detail timed out"],[bad])], prepare_digest=False)
        self.assertEqual(tuple(before), tuple(self.store.db.execute(
            "SELECT first_discovered,last_verified FROM jobs").fetchone()))
        self.assertEqual(sync(self.store, self.remote)["job_writes"], 0)
        self.assertFalse(self.remote.get("trackerJobs", document_id("Example","one"))["closed"])
    def test_open_only_reconciliation_keeps_closed_history_and_reopens_same_id(self):
        self.save(["one"])
        sync(self.store, self.remote)
        self.save([])
        sync(self.store, self.remote)
        closed = dict(self.remote.data["trackerJobs"])
        result = sync(self.store, self.remote)
        self.assertEqual(result["job_reads"], 1)
        self.assertEqual(result["writes"], 0)
        self.assertEqual(self.remote.data["trackerJobs"], closed)
        with patch.object(self.remote, "all", side_effect=AssertionError("No full collection scan")):
            with patch.object(self.remote, "open_jobs", return_value={}):
                self.save(["one"])
                self.assertEqual(sync(self.store, self.remote)["job_writes"], 1)
        self.assertFalse(self.remote.data["trackerJobs"][document_id("Example", "one")]["closed"])
    def test_legacy_missing_closed_field_keeps_full_scan_until_repaired(self):
        self.save(["one"])
        self.remote.put("trackerJobs", document_id("Example", "one"), {"title": "Legacy"})
        with patch.object(self.remote, "open_jobs", side_effect=AssertionError("Legacy must reconcile first")):
            sync(self.store, self.remote)
        self.assertEqual(self.remote.get("trackerMeta", "status")["syncSchema"], 1)
        self.assertEqual(sync(self.store, self.remote)["writes"], 0)
    def test_sinks_are_independent(self):
        with patch("job_tracker.site_sync.sync", side_effect=StateError("site offline")), \
             patch("job_tracker.delivery.deliver", return_value={"delivery":"verified_sent"}) as mail, \
             patch("job_tracker.delivery.reconcile"):
            result = daily_sinks(self.store, {}, False)
            mail.assert_called_once()
            self.assertEqual(result["site"]["status"], "failed")
            self.assertEqual(result["email"]["delivery"], "verified_sent")
        with patch("job_tracker.site_sync.sync", return_value={"status":"synced"}), \
             patch("job_tracker.delivery.deliver", side_effect=StateError("mail offline")), \
             patch("job_tracker.delivery.reconcile"):
            result = daily_sinks(self.store, {}, False)
            self.assertEqual(result["site"]["status"], "synced")
            self.assertEqual(result["email"]["status"], "failed")
    def test_worker_failure_is_visible_and_acknowledges_request_for_retry(self):
        token = "2026-11-30T12:00:00Z"
        self.remote.put("refreshRequests", "current", {"requestedAt": token})
        with patch("job_tracker.site_sync.Firestore", return_value=self.remote), \
             patch("job_tracker.site_sync.config", return_value={}), \
             patch("job_tracker.__main__.execute_run", side_effect=StateError("refresh failed")):
            self.assertEqual(main(["--state-dir", self.temp.name, "worker", "--once"]), 1)
        status = self.remote.get("trackerMeta", "status")
        self.assertEqual(status["refreshState"], "failed")
        self.assertEqual(status["lastRequest"], token)
