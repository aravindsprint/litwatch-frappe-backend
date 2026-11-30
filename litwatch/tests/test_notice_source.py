# Run: bench --site <site> run-tests --module litwatch.tests.test_notice_source
import frappe
from frappe.tests.utils import FrappeTestCase

from litwatch.api import notices

BIZ = "source-test"


def _cleanup():
	for n in frappe.get_all("Notice", filters={"business_id": BIZ}, pluck="name"):
		frappe.delete_doc("Notice", n, force=True)
	frappe.db.commit()


class TestNoticeSource(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.flags.mute_litwatch_notifications = True
		_cleanup()

	def tearDown(self):
		_cleanup()
		frappe.flags.mute_litwatch_notifications = False

	def _notice(self, **kw):
		return frappe.get_doc({"doctype": "Notice", "client_id": "Administrator", "business_id": BIZ, **kw}).insert()

	def test_manual_and_portal(self):
		manual = self._notice()
		self.assertEqual("Manual Upload", manual.notice_source)

		portal = self._notice(portal_ref_id="ZDTEST" + frappe.generate_hash(length=8).upper())
		self.assertEqual("GST Portal", portal.notice_source)

	def test_client_cannot_claim_portal(self):
		n = self._notice(notice_source="GST Portal")  # no portal_ref_id: not from the sync
		self.assertEqual("Manual Upload", n.notice_source)

	def test_api_source_value(self):
		row = frappe._dict(name="X", notice_source="GST Portal", portal_ref_id="R")
		self.assertEqual("gst_portal", notices._shape(row, {})["source"])
		row = frappe._dict(name="Y", notice_source="Manual Upload")
		self.assertEqual("manual", notices._shape(row, {})["source"])
