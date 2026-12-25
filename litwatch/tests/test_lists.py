# Run: bench --site <site> run-tests --module litwatch.tests.test_lists
"""Server-side sorting, filtering and paging (litwatch.api.lists)."""

import json

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, now_datetime, nowdate

from litwatch import scope
from litwatch.api import lists

PREFIX = "Lists Test"
USER = "lists-test-consultant@example.com"
TAG = "lists-test-"


def _cleanup():
	businesses = [
		str(b)
		for b in frappe.get_all("Business", filters={"business_name": ["like", f"{PREFIX}%"]}, pluck="name")
	]
	if businesses:
		frappe.db.delete("Filing", {"client": ["in", businesses]})
		frappe.db.delete("Client Document", {"client": ["in", businesses]})
		frappe.db.delete("GST User Business", {"business": ["in", businesses]})
		frappe.db.delete("Business", {"name": ["in", businesses]})
	frappe.db.delete("AI Usage Log", {"request_id": ["like", f"{TAG}%"]})
	frappe.db.delete("GST User Business", {"parent": USER})
	frappe.db.delete("GST User", {"name": USER})
	frappe.db.commit()


def as_gst_user(email=None):
	frappe.set_user("Administrator")
	frappe.local.form_dict = frappe._dict({"gstUser": email} if email else {})
	scope.reset_cache()


class TestLists(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		as_gst_user(None)
		_cleanup()

		def new(n):
			doc = frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} {n}"})
			return str(doc.insert(ignore_permissions=True).name)

		cls.mine, cls.other = new("Mine"), new("Other")
		if not frappe.db.exists("User", USER):
			frappe.get_doc(
				{"doctype": "User", "email": USER, "first_name": "Lists", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "GST User",
				"user_email_id": USER,
				"user_name": USER,
				"user_type": "Consultant",
				"businesses": [{"business": cls.mine}],
			}
		).insert(ignore_permissions=True)
		# 5 filings for my business, 1 for the other tenant
		for i, (status, day) in enumerate(
			[("pending", 5), ("filed", 1), ("filed", 3), ("pending", 2), ("filed", 4)]
		):
			frappe.get_doc(
				{
					"doctype": "Filing",
					"filing_id": f"{TAG}F{i}",
					"notice": f"{TAG}N{i}",
					"client": cls.mine,
					"filing_type": "DRC-06" if i % 2 else "GSTR-3B",
					"status": status,
					"filed_date": f"2026-12-0{day}",
				}
			).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Filing",
				"filing_id": f"{TAG}X",
				"notice": f"{TAG}NX",
				"client": cls.other,
				"status": "filed",
			}
		).insert(ignore_permissions=True)
		for i, (credits, inp, out) in enumerate([(10, 100, 50), (5, 10, 10), (2, 500, 500)]):
			frappe.get_doc(
				{
					"doctype": "AI Usage Log",
					"log_date": "2026-12-20",
					"action": "draft" if credits == 10 else "analysis",
					"credits": credits,
					"status": "Success",
					"source": "Frappe proxy",
					"business_id": cls.mine,
					"input_tokens": inp,
					"output_tokens": out,
					"request_id": f"{TAG}{i}",
				}
			).insert(ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		as_gst_user(None)
		_cleanup()
		super().tearDownClass()

	def tearDown(self):
		as_gst_user(None)

	def ids(self, out, field="filing_id"):
		return [r[field] for r in out["data"]]

	def test_sort_page_and_total(self):
		as_gst_user(USER)
		first = lists.get_list("returns", sort_by="filing_date", sort_order="asc", page=1, page_size=2)
		self.assertEqual([f"{TAG}F1", f"{TAG}F3"], self.ids(first))
		self.assertEqual((5, 1, 2), (first["total_count"], first["page"], first["page_size"]))
		third = lists.get_list("returns", sort_by="filing_date", sort_order="asc", page=3, page_size=2)
		self.assertEqual([f"{TAG}F0"], self.ids(third))
		self.assertEqual([], lists.get_list("returns", page=9, page_size=2)["data"])

	def test_filters_count_only_matching_rows(self):
		as_gst_user(USER)
		pending = lists.get_list("returns", status="pending")
		self.assertEqual(2, pending["total_count"])
		self.assertEqual(5, lists.get_list("returns", status="pending,filed")["total_count"])
		ranged = lists.get_list("returns", date_from="2026-12-02", date_to="2026-12-04")
		self.assertEqual(3, ranged["total_count"])
		self.assertEqual(2, lists.get_list("returns", type="DRC-06")["total_count"])
		self.assertEqual([f"{TAG}F3"], self.ids(lists.get_list("returns", search=f"{TAG}F3")))

	def test_other_tenant_never_listed(self):
		as_gst_user(USER)
		self.assertNotIn(f"{TAG}X", self.ids(lists.get_list("returns", page_size=500)))
		self.assertEqual(0, lists.get_list("returns", client=self.other)["total_count"])
		options = lists.get_filter_options("returns")
		self.assertEqual([self.mine], [c["id"] for c in options["client"]])
		self.assertEqual(["filed", "pending"], options["status"])
		self.assertEqual(["DRC-06", "GSTR-3B"], options["type"])
		as_gst_user(None)  # firm staff see both
		self.assertIn(f"{TAG}X", self.ids(lists.get_list("returns", search=TAG, page_size=500)))

	def test_ai_usage_tokens_cost_and_amount(self):
		as_gst_user(USER)
		by_tokens = lists.get_list("ai-usage", sort_by="tokens", sort_order="desc")
		self.assertEqual([1000, 150, 20], [r["tokens"] for r in by_tokens["data"]])
		by_cost = lists.get_list("ai-usage", sort_by="cost", sort_order="desc")
		self.assertEqual([10, 5, 2], [r["credits"] for r in by_cost["data"]])
		self.assertEqual(2, lists.get_list("ai-usage", amount_min=5)["total_count"])
		self.assertEqual(["analysis", "draft"], lists.get_filter_options("ai-usage")["type"])

	def test_clients_and_users(self):
		as_gst_user(USER)
		clients = lists.get_list("clients")
		self.assertEqual([self.mine], [r["name"] for r in clients["data"]])
		users = lists.get_list("users", sort_by="last_login")
		self.assertEqual([USER], [r["name"] for r in users["data"]])
		self.assertIn("last_login", users["data"][0])

	def test_validation(self):
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("returns", sort_by="creation; drop table x")
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("returns", sort_order="sideways")
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("nonsense")
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("returns", amount_min=1)  # returns have no amount
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("users", status="x")  # users have no status filter
		self.assertEqual(lists.MAX_PAGE_SIZE, lists.get_list("returns", page_size=10**6)["page_size"])


GSTIN_MINE = "33LSTMI0001A1Z1"
GSTIN_OTHER = "33LSTOT0002B1Z2"


def _notice(business, gstin, form, issue, due, fys, amount):
	doc = {
		"doctype": "Notice",
		"client_id": "Administrator",
		"business_id": business,
		"gstin": gstin,
		"document_identity": json.dumps({"notice_form": form}),
		"notice": json.dumps(
			{
				"issue_date": str(issue) if issue else None,
				"explicit_reply_due_date": str(due) if due else None,
				"financial_years": fys,
			}
		),
		"demand": json.dumps({"total_demand": {"amount": amount}}),
	}
	return frappe.get_doc(doc).insert(ignore_permissions=True).name


class TestListSQL(FrappeTestCase):
	"""notices, payments and sync-runs (litwatch/api/list_sql.py)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		as_gst_user(None)
		_cleanup_sql()

		def new(n):
			doc = frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} SQL {n}"})
			return str(doc.insert(ignore_permissions=True).name)

		cls.mine, cls.other = new("Mine"), new("Other")
		for g, b in ((GSTIN_MINE, cls.mine), (GSTIN_OTHER, cls.other)):
			frappe.get_doc(
				{"doctype": "GSTIN", "gstin": g, "business_id": b, "consent_status": "active"}
			).insert(ignore_permissions=True)
		if not frappe.db.exists("User", USER):
			frappe.get_doc(
				{"doctype": "User", "email": USER, "first_name": "Lists", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.db.delete("GST User Business", {"parent": USER})
		frappe.db.delete("GST User", {"name": USER})
		frappe.get_doc(
			{
				"doctype": "GST User",
				"user_email_id": USER,
				"user_name": USER,
				"user_type": "Consultant",
				"businesses": [{"business": cls.mine}],
			}
		).insert(ignore_permissions=True)
		today = getdate(nowdate())
		d = lambda n: add_days(today, n)  # noqa: E731
		cls.overdue = _notice(cls.mine, GSTIN_MINE, "DRC-01", d(-60), d(-5), ["2023-24"], 1000)
		cls.due3 = _notice(cls.mine, GSTIN_MINE, "DRC-01A", d(-30), d(3), ["2024-25", "2025-26"], 500)
		cls.due20 = _notice(cls.mine, GSTIN_MINE, "ASMT-10", d(-10), d(20), ["2025-26"], 200)
		cls.nodate = _notice(cls.mine, GSTIN_MINE, "MOV-07", d(-1), None, ["2025-26"], 0)
		cls.theirs = _notice(cls.other, GSTIN_OTHER, "DRC-01", d(-2), d(-1), ["2025-26"], 9)
		cls.pay_open = (
			frappe.get_doc(
				{
					"doctype": "Payment",
					"client": cls.mine,
					"notice": cls.due3,
					"payment_type": "Pre-deposit",
					"payment_date": d(-3),
					"amount_paid": 100,
					"balance": 50,
					"tax_breakdown": [
						{"tax_type": "CGST", "amount": 50, "rate": 9},
						{"tax_type": "SGST", "amount": 50, "rate": 9},
					],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		cls.pay_done = (
			frappe.get_doc(
				{
					"doctype": "Payment",
					"client": cls.mine,
					"gstin": GSTIN_MINE,
					"fy": "2023-24",
					"payment_type": "DRC-03",
					"payment_date": d(-1),
					"amount_paid": 300,
					"balance": 0,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		frappe.get_doc(
			{"doctype": "Payment", "client": cls.other, "gstin": GSTIN_OTHER, "amount_paid": 7, "balance": 7}
		).insert(ignore_permissions=True)
		for g, status in ((GSTIN_MINE, "ok"), (GSTIN_MINE, "failed"), (GSTIN_OTHER, "ok")):
			frappe.get_doc(
				{"doctype": "GST Sync Log", "gstin": g, "sync_time": now_datetime(), "status": status}
			).insert(ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		as_gst_user(None)
		_cleanup_sql()
		super().tearDownClass()

	def tearDown(self):
		as_gst_user(None)

	def ids(self, out):
		return [r["id"] for r in out["data"]]

	def test_list_columns_are_stored(self):
		row = frappe.db.get_value(
			"Notice",
			self.due3,
			["list_form", "list_family", "list_fy", "list_fys", "list_amount", "list_due_date", "list_gstin"],
			as_dict=True,
		)
		self.assertEqual(("DRC-01A", "DRC", "2024-25"), (row.list_form, row.list_family, row.list_fy))
		self.assertEqual(",2024-25,2025-26,", row.list_fys)
		self.assertEqual((500, GSTIN_MINE), (row.list_amount, row.list_gstin))
		self.assertEqual("EWAY", frappe.db.get_value("Notice", self.nodate, "list_family"))

	def test_family_of(self):
		from litwatch.notice_listing import family_of

		for form, family in (
			("DRC-01A", "DRC"),
			("SHOW CAUSE NOTICE / DRC-01", "DRC"),
			("ASMT-10", "ASMT"),
			("MOV-07", "EWAY"),
			("REMINDER", "REMINDER"),
			(None, None),
		):
			self.assertEqual(family, family_of(form), form)

	def test_notices_due_buckets_summary_and_nulls_last(self):
		as_gst_user(USER)
		out = lists.get_list("notices", client=self.mine, sort_by="due_date", sort_order="asc")
		self.assertEqual([self.overdue, self.due3, self.due20, self.nodate], self.ids(out))
		desc = lists.get_list("notices", client=self.mine, sort_by="due_date", sort_order="desc")
		self.assertEqual(self.nodate, self.ids(desc)[-1])  # no due date: last both ways
		self.assertEqual(
			{"overdue": 1, "due_7": 1, "due_14": 0, "due_30": 1, "later": 0, "no_date": 1}, out["summary"]
		)
		overdue = lists.get_list("notices", client=self.mine, due="overdue,no_date")
		self.assertEqual({self.overdue, self.nodate}, set(self.ids(overdue)))
		self.assertEqual(out["summary"], overdue["summary"])  # the cards ignore due
		row = next(r for r in out["data"] if r["id"] == self.overdue)
		self.assertEqual((-5, "DRC-01", 1000.0), (row["due_in_days"], row["type"], row["amount"]))
		self.assertEqual(("issue_date", "desc"), (overdue["sort_by"], overdue["sort_order"]))

	def test_notices_filters(self):
		as_gst_user(USER)
		get = lambda **kw: set(self.ids(lists.get_list("notices", client=self.mine, **kw)))  # noqa: E731
		self.assertEqual({self.due3, self.due20, self.nodate}, get(fy="2025-26"))
		self.assertEqual({self.overdue, self.due3}, get(fy="2023-24,2024-25"))
		self.assertEqual({self.overdue, self.due3}, get(type="DRC"))
		self.assertEqual({self.nodate}, get(type="EWAY"))
		self.assertEqual({self.due3}, get(search="DRC-01A"))
		self.assertEqual({self.overdue, self.due3, self.due20, self.nodate}, get(status="", gstin=""))
		ranged = get(
			sort_by="due_date", date_from=str(add_days(nowdate(), 0)), date_to=str(add_days(nowdate(), 3))
		)
		self.assertEqual({self.due3}, ranged)

	def test_notices_scope(self):
		as_gst_user(USER)
		with self.assertRaises(frappe.PermissionError):
			lists.get_list("notices", client=self.other)
		self.assertEqual(0, lists.get_list("notices", client="no-such-client")["total_count"])
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("notices")  # client is required
		options = lists.get_filter_options("notices", client=self.mine)
		self.assertEqual(["ASMT", "DRC", "EWAY"], options["type"])
		self.assertEqual([GSTIN_MINE], options["gstin"])
		self.assertEqual(["2025-26", "2024-25", "2023-24"], options["fy"])

	def test_payments(self):
		as_gst_user(USER)
		out = lists.get_list("payments")  # no client: every business the user can see
		self.assertEqual([self.pay_done, self.pay_open], [r["name"] for r in out["data"]])
		self.assertEqual(
			{"total_paid": 400.0, "total_balance": 50.0, "outstanding_count": 1, "cleared_count": 1},
			out["summary"],
		)
		row = next(r for r in out["data"] if r["name"] == self.pay_open)
		self.assertEqual(GSTIN_MINE, row["gstin"])  # from its notice
		self.assertEqual("2024-25", row["fy"])
		self.assertEqual(["CGST", "SGST"], [t["tax_type"] for t in row["tax_breakdown"]])
		self.assertEqual(2, out["total_count"])  # payments, not joined tax rows
		outstanding = lists.get_list("payments", client=self.mine, status="outstanding")
		self.assertEqual([self.pay_open], [r["name"] for r in outstanding["data"]])
		self.assertEqual(out["summary"], outstanding["summary"])  # the cards ignore status
		self.assertEqual(
			[self.pay_done], [r["name"] for r in lists.get_list("payments", fy="2023-24")["data"]]
		)
		by_amount = lists.get_list("payments", sort_by="amount_paid", sort_order="desc")
		self.assertEqual(self.pay_done, by_amount["data"][0]["name"])
		options = lists.get_filter_options("payments")
		self.assertEqual([self.mine], [c["id"] for c in options["client"]])
		self.assertEqual([GSTIN_MINE], options["gstin"])

	def test_sync_runs(self):
		as_gst_user(USER)
		out = lists.get_list("sync-runs", gstin=f"{GSTIN_MINE},{GSTIN_OTHER}")
		self.assertEqual({GSTIN_MINE}, {r["gstin"] for r in out["data"]})
		self.assertEqual({"success", "failed"}, {r["outcome"] for r in out["data"]})
		self.assertEqual({"manual"}, {r["trigger"] for r in out["data"]})
		self.assertEqual({None}, {r["duration_seconds"] for r in out["data"]})  # not recorded: null, not 0
		failed = lists.get_list("sync-runs", outcome="failed", trigger="manual", date_from=nowdate())
		self.assertEqual(1, failed["total_count"])
		self.assertEqual(0, lists.get_list("sync-runs", trigger="scheduled")["total_count"])
		options = lists.get_filter_options("sync-runs")
		self.assertEqual(
			([GSTIN_MINE], ["success", "skipped", "failed"]), (options["gstin"], options["outcome"])
		)

	def test_sync_log_records_the_person(self):
		from litwatch.api import gstin as gstin_api

		as_gst_user(USER)  # shared Administrator key + X-LitWatch-GST-User
		gstin_api._start_sync("manual")
		gstin_api._write_sync_log(GSTIN_MINE, 1, 0, "ok")
		as_gst_user(None)  # a background job of "Run all": the person is passed in
		gstin_api._start_sync("manual", triggered_by=USER)
		gstin_api._write_sync_log(GSTIN_MINE, 2, 0, "ok")
		rows = frappe.get_all(
			"GST Sync Log",
			filters={"gstin": GSTIN_MINE, "seen": ["in", [1, 2]]},
			fields=["triggered_by", "duration_seconds"],
		)
		self.assertEqual([USER, USER], [r.triggered_by for r in rows])
		frappe.db.delete("GST Sync Log", {"gstin": GSTIN_MINE, "seen": ["in", [1, 2]]})

	def test_rules(self):
		as_gst_user(USER)
		for bad in ({"page": "0"}, {"page": "x"}, {"page_size": "-1"}, {"date_from": "25-12-2026"}):
			with self.assertRaises(frappe.ValidationError):
				lists.get_list("notices", client=self.mine, **bad)
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("notices", client=self.mine, due="soon")
		with self.assertRaises(frappe.ValidationError):
			lists.get_list("payments", outcome="failed")  # not a payments filter
		self.assertEqual(500, lists.get_list("payments", page_size="9999")["page_size"])
		past = lists.get_list("notices", client=self.mine, page=99)
		self.assertEqual(([], 4), (past["data"], past["total_count"]))
		frappe.set_user("Guest")
		with self.assertRaises(frappe.AuthenticationError):
			lists.get_list("notices", client=self.mine)


def _cleanup_sql():
	businesses = [
		str(b)
		for b in frappe.get_all(
			"Business", filters={"business_name": ["like", f"{PREFIX} SQL%"]}, pluck="name"
		)
	]
	if businesses:
		names = frappe.get_all("Notice", filters={"business_id": ["in", businesses]}, pluck="name")
		frappe.db.delete("Notice", {"name": ["in", names or ["__none__"]]})
		pays = frappe.get_all("Payment", filters={"client": ["in", businesses]}, pluck="name")
		frappe.db.delete("Tax Breakdown", {"parent": ["in", pays or ["__none__"]]})
		frappe.db.delete("Payment", {"name": ["in", pays or ["__none__"]]})
		frappe.db.delete("GST User Business", {"business": ["in", businesses]})
		frappe.db.delete("Business", {"name": ["in", businesses]})
	frappe.db.delete("GST Sync Log", {"gstin": ["in", [GSTIN_MINE, GSTIN_OTHER]]})
	frappe.db.delete("GSTIN", {"name": ["in", [GSTIN_MINE, GSTIN_OTHER]]})
	frappe.db.delete("GST User Business", {"parent": USER})
	frappe.db.delete("GST User", {"name": USER})
	frappe.db.commit()
