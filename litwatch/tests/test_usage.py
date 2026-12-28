# Run: bench --site <site> run-tests --module litwatch.tests.test_usage
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from litwatch import usage
from litwatch.api import usage as usage_api

RATES = (
	[
		("drafts/", "draft", 10.0),
		("analysis/decisions/", "analysis_decision", 2.0),
		("analysis/", "analysis", 5.0),
	],
	1.0,
)
TAG = "test-usage-"


def _cleanup():
	for doctype in (usage.AI_LOG, usage.API_LOG, usage.PORTAL_LOG):
		frappe.db.delete(doctype, {"error": ["like", f"{TAG}%"]})
	frappe.db.delete(usage.AI_LOG, {"request_id": ["like", f"{TAG}%"]})
	frappe.db.commit()


class TestUsage(FrappeTestCase):
	def setUp(self):
		frappe.flags.usage_restore_in_tests = True
		_cleanup()

	def tearDown(self):
		frappe.db.rollback()
		_cleanup()
		if getattr(self, "rid", None):
			frappe.db.delete(usage.AI_LOG, {"request_id": self.rid})
			frappe.db.commit()
		frappe.flags.usage_restore_in_tests = False

	def test_ai_action_and_credits(self):
		with patch.object(usage, "credit_rates", return_value=RATES):
			self.assertEqual(("draft", 10.0), usage.ai_action("drafts/"))
			self.assertEqual(("analysis_decision", 2.0), usage.ai_action("/analysis/decisions/x"))
			self.assertEqual(("analysis", 5.0), usage.ai_action("analysis/gst-fetch/"))
			self.assertEqual(("chat", 1.0), usage.ai_action("chat/ask"))

	def test_failed_ai_call_costs_nothing(self):
		with patch.object(usage, "credit_rates", return_value=RATES):
			ok = usage.record_ai("drafts/", "POST", "Success", 200, request_id=f"{TAG}1")
			bad = usage.record_ai("drafts/", "POST", "Failed", 500, request_id=f"{TAG}2")
		self.assertEqual(10, frappe.db.get_value(usage.AI_LOG, ok, "credits"))
		self.assertEqual(0, frappe.db.get_value(usage.AI_LOG, bad, "credits"))

	def test_row_survives_rollback(self):
		name = usage.record(
			usage.PORTAL_LOG, {"endpoint": "otp/request", "status": "OTP Required", "error": f"{TAG}x"}
		)
		frappe.db.rollback()  # the failed request is rolled back ...
		self.assertTrue(frappe.db.exists(usage.PORTAL_LOG, name))  # ... the usage row is not

	def test_committed_row_is_not_inserted_twice(self):
		name = usage.record(
			usage.PORTAL_LOG, {"endpoint": "notices/list", "status": "Success", "error": f"{TAG}y"}
		)
		frappe.db.commit()
		frappe.db.rollback()
		self.assertEqual(1, frappe.db.count(usage.PORTAL_LOG, {"name": name}))

	def test_two_rows_both_survive_rollback(self):
		a = usage.record(usage.PORTAL_LOG, {"endpoint": "a", "status": "Failed", "error": f"{TAG}a"})
		b = usage.record(usage.PORTAL_LOG, {"endpoint": "b", "status": "Failed", "error": f"{TAG}b"})
		frappe.db.rollback()
		self.assertTrue(frappe.db.exists(usage.PORTAL_LOG, a))
		self.assertTrue(frappe.db.exists(usage.PORTAL_LOG, b))

	def test_endpoint_names(self):
		self.assertEqual(
			"litwatch.api.notices.get_client_notices",
			usage._endpoint("/api/method/litwatch.api.notices.get_client_notices"),
		)
		self.assertEqual("resource/Notice", usage._endpoint("/api/resource/Notice/DRC-2026-00001"))
		self.assertEqual(
			"resource/Notice Document File", usage._endpoint("/api/resource/Notice%20Document%20File")
		)

	def test_ai_layer_report_adds_tokens_to_the_proxied_row(self):
		with patch.object(usage, "credit_rates", return_value=RATES):
			name = usage.record_ai("drafts/", "POST", "Success", 200, request_id=f"{TAG}r1")
			out = usage_api.record_ai_usage(
				path="drafts/", request_id=f"{TAG}r1", model="gpt-x", input_tokens=1200, output_tokens=300
			)
		self.assertEqual(name, out["name"])
		self.assertEqual(1, frappe.db.count(usage.AI_LOG, {"request_id": f"{TAG}r1"}))
		row = frappe.db.get_value(
			usage.AI_LOG, name, ["model", "input_tokens", "output_tokens", "credits"], as_dict=True
		)
		self.assertEqual(
			("gpt-x", 1200, 300, 10), (row.model, row.input_tokens, row.output_tokens, row.credits)
		)
		self.assertEqual(1500, frappe.db.get_value(usage.AI_LOG, name, "total_tokens"))

	def test_ai_layer_report_of_a_direct_call(self):
		with patch.object(usage, "credit_rates", return_value=RATES):
			out = usage_api.record_ai_usage(path="analysis/gst-fetch/", request_id=f"{TAG}r2")
		row = frappe.db.get_value(usage.AI_LOG, out["name"], ["action", "credits", "source"], as_dict=True)
		self.assertEqual(("analysis", 5, "AI Layer report"), (row.action, row.credits, row.source))

	def test_summary_counts_the_period(self):
		with patch.object(usage, "credit_rates", return_value=RATES):
			usage.record_ai("drafts/", "POST", "Success", 200, request_id=f"{TAG}s1")
			usage.record_ai(
				"analysis/x",
				"POST",
				"Success",
				200,
				request_id=f"{TAG}s2",
				log_date=add_days(nowdate(), -400),
			)  # outside the period
		before = usage_api.get_usage_summary(from_date=add_days(nowdate(), -1), to_date=nowdate())
		self.assertGreaterEqual(before["ai"]["credits"], 10)
		by_action = usage_api.get_ai_usage(from_date=nowdate(), to_date=nowdate(), group_by="action")
		self.assertIn("draft", [r["key"] for r in by_action["rows"]])
		with self.assertRaises(frappe.ValidationError):
			usage_api.get_ai_usage(group_by="nonsense")

	def test_tokens_and_cost_from_litwatch_rows(self):
		rq, notice = f"rq-{frappe.generate_hash(length=10)}", f"JOIN-{frappe.generate_hash(length=6)}"
		usage.record(
			usage.AI_LOG,
			{
				"action": "draft",
				"credits": 10,
				"status": "Success",
				"request_id": rq,
				"notice": notice,
			},
		)
		for tokens in (100, 50):
			frappe.get_doc(
				{
					"doctype": "Litwatch Usage Log",
					"call_id": f"{rq}-{tokens}",
					"request_id": rq,
					"feature": "draft",
					"model": "gpt-5.5",
					"input_tokens": tokens,
					"output_tokens": 10,
					"cost_inr": 1.5,
				}
			).insert(ignore_permissions=True)
		try:
			row = usage_api.get_ai_usage_log(notice=notice)["rows"][0]
			self.assertEqual(
				(150, 20, 3.0, 2, "gpt-5.5"),
				(row["input_tokens"], row["output_tokens"], row["cost_inr"], row["ai_calls"], row["model"]),
			)
			grouped = usage_api.get_ai_usage(group_by="notice")
			mine = next(r for r in grouped["rows"] if r["key"] == notice)
			self.assertEqual((150, 3.0), (mine["input_tokens"], mine["cost_inr"]))
		finally:
			frappe.db.delete("Litwatch Usage Log", {"request_id": rq})
			frappe.db.delete(usage.AI_LOG, {"request_id": rq})

	def test_business_label_matches_integer_names(self):
		# Business names are integers; grouped row keys are strings
		with patch.object(usage_api.frappe, "get_all", return_value=[(34, "VCOLLAB ETIQUETTE")]):
			self.assertEqual({"34": "VCOLLAB ETIQUETTE"}, usage_api._labels("business", ["34"]))
		self.assertEqual({}, usage_api._labels("action", ["draft"]))

	@patch("litwatch.api.ai.requests.request")
	def test_proxy_records_a_row(self, req):
		from litwatch.api import ai

		r = MagicMock()
		r.status_code = 200
		r.headers = {"Content-Type": "application/json"}
		r.json.return_value = {"ok": True}
		req.return_value = r
		with (
			patch.object(usage, "credit_rates", return_value=RATES),
			patch.dict(frappe.conf, {"ai_layer_allowed_paths": []}),
		):
			ai.proxy(path="drafts/", method="POST", payload={"x": 1})
		rid = self.rid = req.call_args.kwargs["headers"]["X-Request-Id"]
		row = frappe.db.get_value(
			usage.AI_LOG, {"request_id": rid}, ["action", "credits", "status"], as_dict=True
		)
		self.assertEqual(("draft", 10, "Success"), (row.action, row.credits, row.status))
