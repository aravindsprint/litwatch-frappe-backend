# Run: bench --site <site> run-tests --module litwatch.tests.test_filters
import json

import frappe
from frappe.tests.utils import FrappeTestCase

from litwatch import notice_facts as nf


class TestNoticeFacts(FrappeTestCase):
	def test_fy(self):
		self.assertEqual("2021-22", nf.normalize_fy("FY 2021-22"))
		self.assertEqual("2021-22", nf.normalize_fy("2021-2022"))
		self.assertEqual("2021-22", nf.normalize_fy({"value": "FY2021–22"}))
		self.assertIsNone(nf.normalize_fy("2021-23"))
		self.assertEqual("2023-24", nf.fy_of_date("2023-04-01"))
		self.assertEqual("2022-23", nf.fy_of_date("2023-03-31"))

	def test_fys_order_and_fallbacks(self):
		self.assertEqual(["2023-24", "2019-20"], nf.notice_fys('["FY 2023-24", "FY 2019-20", "2023-24"]', None, None))
		self.assertEqual(["2021-22", "2022-23"], nf.notice_fys("[]", '["2021-04-01", "2022-04-01"]', None))
		self.assertEqual(["2023-24"], nf.notice_fys(None, None, {"taxPeriod": {"fromYear": "2023", "fromMonth": "APR"}}))
		self.assertEqual([], nf.notice_fys(None, None, {"taxPeriod": {}}))

	def test_notice_type_order(self):
		self.assertEqual("DRC-01A", nf.notice_type('[null, "DRC-01A"]', None, {"noticeType": "REMINDER"}))
		self.assertEqual("DRC-01", nf.notice_type(None, json.dumps({"value": "DRC-01"}), None))
		self.assertEqual("REMINDER", nf.notice_type(None, None, {"noticeType": "REMINDER"}))
		self.assertEqual("ASMT-10", nf.notice_type(None, None, {}, '[null, "ASMT-10", null, null]'))
		self.assertIsNone(nf.notice_type(None, None, None, None))

	def test_notice_counts_under_gstin_owner(self):
		owners = {"33AAAAA0000A1Z5": "B1", "33BBBBB0000B1Z5": "B2"}
		# listed under B2 but its GSTIN belongs to B1 -> counts under B1
		f = nf.notice_fact(frappe._dict(name="N1", business_id="B2", gstin="33AAAAA0000A1Z5"), owners)
		self.assertEqual(("B1", "33AAAAA0000A1Z5"), (f.client_key, f.gstin))
		# manual upload: taxpayer GSTIN used only when it is one of its own business's GSTINs
		f = nf.notice_fact(frappe._dict(name="N2", business_id="B2", tp_gstin='"33BBBBB0000B1Z5"'), owners)
		self.assertEqual(("B2", "33BBBBB0000B1Z5"), (f.client_key, f.gstin))
		f = nf.notice_fact(frappe._dict(name="N3", business_id="B2", tp_gstin='"33AAAAA0000A1Z5"'), owners)
		self.assertEqual(("B2", None), (f.client_key, f.gstin))


class TestFilterApis(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")

	def test_shapes(self):
		from litwatch.api import filters

		for source in ("notices", "payments"):
			for row in filters.get_filter_businesses(source=source):
				self.assertEqual({"value", "label", "count"}, set(row))
				self.assertGreater(row["count"], 0)
			fys = filters.get_filter_fys(scope="portfolio", source=source)
			self.assertEqual([r["value"] for r in fys], sorted([r["value"] for r in fys], reverse=True))
			for row in filters.get_filter_notice_types(scope="portfolio", source=source):
				self.assertEqual({"value", "count"}, set(row))

	def test_bad_params(self):
		from litwatch.api import filters

		self.assertRaises(frappe.ValidationError, filters.get_filter_fys, scope="portfolio", source="orders")
		self.assertRaises(frappe.ValidationError, filters.get_filter_gstins, scope="portfolio", source="notices")
		self.assertRaises(frappe.ValidationError, filters.get_filter_fys, scope=None, source="notices")


class TestSplitApis(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")

	def test_split_calls_match_generic(self):
		from litwatch.api import filters as f

		self.assertEqual(f.get_filter_businesses(source="notices"), f.get_notice_businesses())
		self.assertEqual(f.get_filter_businesses(source="payments"), f.get_payment_businesses())
		self.assertEqual(f.get_filter_fys(scope="portfolio", source="notices"), f.get_portfolio_notice_fys())
		self.assertEqual(f.get_filter_fys(scope="portfolio", source="payments"), f.get_portfolio_payment_fys())
		self.assertEqual(f.get_filter_notice_types(scope="portfolio", source="notices"), f.get_portfolio_notice_types())
		self.assertEqual(f.get_filter_notice_types(scope="portfolio", source="payments"),
		                 f.get_portfolio_payment_notice_types())

	def test_client_calls_refuse_portfolio(self):
		from litwatch.api import filters as f

		for fn in (f.get_notice_gstins, f.get_notice_fys, f.get_notice_types,
		           f.get_payment_gstins, f.get_payment_fys, f.get_payment_notice_types):
			self.assertRaises(frappe.ValidationError, fn, client_key="portfolio")
			self.assertRaises(frappe.ValidationError, fn, client_key=None)

	def test_page_filters(self):
		from litwatch.api import filters as f

		out = f.get_page_filters(page="documents", scope="portfolio")
		self.assertEqual("notices", out["source"])
		self.assertEqual(f.get_portfolio_notice_fys(), out["fys"])
		self.assertEqual(f.get_portfolio_notice_types(), out["notice_types"])
		self.assertEqual(f.get_notice_businesses(), out["businesses"])
		self.assertNotIn("gstins", out)
		self.assertEqual("payments", f.get_page_filters(page="payment_register", scope="portfolio")["source"])
		self.assertRaises(frappe.ValidationError, f.get_page_filters, page="orders", scope="portfolio")
