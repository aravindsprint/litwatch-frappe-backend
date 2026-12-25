# Run: bench --site <site> run-tests --module litwatch.tests.test_lists
"""Server-side sorting, filtering and paging (litwatch.api.lists)."""

import frappe
from frappe.tests.utils import FrappeTestCase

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
