# Run: bench --site <site> run-tests --module litwatch.tests.test_jobs
"""Litwatch background job updates (litwatch.api.jobs) and job status through the AI proxy."""

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from litwatch import scope
from litwatch.api import ai, jobs

NOBODY = "jobs-test-nobody@example.com"


def event(job_id, status, stage, step, reference_id="DRC-JOBS-TEST", **extra):
	return dict(
		job_id=job_id,
		reference_id=reference_id,
		action="extract",
		status=status,
		stage=stage,
		stage_label=stage.title(),
		step=step,
		total_steps=7,
		**extra,
	)


def fake_response(status=200, body=None):
	resp = MagicMock()
	resp.status_code = status
	resp.headers = {"Content-Type": "application/json"}
	resp.json.return_value = body or {"job_id": "job-x", "status": "running"}
	resp.text = "{}"
	resp.content = b"{}"
	return resp


class TestJobUpdates(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.local.form_dict = frappe._dict()
		scope.reset_cache()
		for key in ("litwatch_job:job-1", "litwatch_job:job-2", "litwatch_notice_jobs:DRC-JOBS-TEST"):
			frappe.cache().delete_value(key)

	def tearDown(self):
		frappe.set_user("Administrator")

	@patch("litwatch.api.jobs.frappe.publish_realtime")
	def test_publishes_to_the_notice_and_keeps_the_latest(self, publish):
		out = jobs.update(**event("job-1", "running", "read", 2, progress='{"done": 2, "total": 5}'))
		self.assertEqual({"ok": True, "published": True}, out)
		name, payload = publish.call_args.args
		self.assertEqual("litwatch_job", name)
		self.assertEqual(
			("Notice", "DRC-JOBS-TEST"),
			(publish.call_args.kwargs["doctype"], publish.call_args.kwargs["docname"]),
		)
		self.assertEqual({"done": 2, "total": 5}, payload["progress"])
		jobs.update(**event("job-2", "queued", "queued", 0))
		progress = jobs.get_progress(reference_id="DRC-JOBS-TEST")["jobs"]
		self.assertEqual(["job-2", "job-1"], [j["job_id"] for j in progress])
		self.assertEqual("read", jobs.get_progress(job_id="job-1")["jobs"][0]["stage"])

	@patch("litwatch.api.jobs.frappe.publish_realtime")
	def test_final_event_is_idempotent_and_never_goes_back(self, publish):
		failed = event("job-1", "failed", "failed", 2, error={"http_status": 422, "code": "UNREADABLE_FILE"})
		self.assertTrue(jobs.update(**failed)["published"])
		self.assertFalse(jobs.update(**failed)["published"])  # delivered twice
		self.assertFalse(jobs.update(**event("job-1", "running", "read", 2))["published"])  # late stage event
		self.assertEqual(1, publish.call_count)
		self.assertEqual("UNREADABLE_FILE", jobs.get_progress(job_id="job-1")["jobs"][0]["error"]["code"])

	def test_only_the_litwatch_user(self):
		if not frappe.db.exists("User", NOBODY):
			frappe.get_doc(
				{"doctype": "User", "email": NOBODY, "first_name": "Nobody", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.set_user(NOBODY)
		with self.assertRaises(frappe.PermissionError):
			jobs.update(**event("job-1", "running", "read", 2))
		frappe.set_user("Guest")
		with self.assertRaises(frappe.AuthenticationError):
			jobs.update(**event("job-1", "running", "read", 2))
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.ValidationError):
			jobs.update(**event("job-1", "paused", "read", 2))

	@patch("litwatch.api.ai.requests.request")
	def test_proxy_job_status_is_allowed_free_and_scoped(self, request):
		request.return_value = fake_response()
		before = frappe.db.count("AI Usage Log")
		with patch.dict(frappe.conf, {"ai_layer_allowed_paths": ["drafts/"]}):
			out = ai.proxy(path="jobs/job-x", method="GET")
			ai.proxy(path="jobs/", method="GET", payload={"reference_id": "DRC-JOBS-TEST"})
		self.assertEqual("job-x", out["job_id"])
		self.assertEqual(before, frappe.db.count("AI Usage Log"))  # not charged, not logged
		with self.assertRaises(frappe.ValidationError):
			ai.proxy(path="jobs/job-x", method="POST")
		# a Notice outside the caller's scope
		with (
			patch("litwatch.api.jobs.frappe.db.exists", return_value=True),
			patch("litwatch.api.jobs.frappe.get_doc", return_value=frappe._dict(doctype="Notice")),
			patch("litwatch.scope.doc_in_scope", return_value=False),
		):
			with self.assertRaises(frappe.PermissionError):
				ai.proxy(path="jobs/", method="GET", payload={"reference_id": "DRC-OTHER"})

	@patch("litwatch.api.ai.requests.request")
	def test_background_call_returns_202_and_job_id(self, request):
		request.return_value = fake_response(202, {"job_id": "job-bg", "status": "queued"})
		with patch.dict(frappe.conf, {"ai_layer_allowed_paths": ["manual-sync/"]}):
			out = ai.proxy(
				path="manual-sync/", method="POST", payload={"reference_id": "X", "background": True}
			)
		self.assertEqual("job-bg", out["job_id"])
		self.assertEqual(202, frappe.local.response.http_status_code)
		self.assertTrue(request.call_args.kwargs["json"]["background"])  # passed through unchanged
