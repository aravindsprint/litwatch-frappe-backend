# Run: bench --site <site> run-tests --module litwatch.tests.test_consent_validity
import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from litwatch import settings
from litwatch.api.gstin import consent_valid_until


class TestConsentValidity(FrappeTestCase):
	def setUp(self):
		self.saved = settings.raw("consent_valid_days")

	def tearDown(self):
		frappe.db.set_single_value("Sync Settings", "consent_valid_days", self.saved or 30)

	def test_default_is_30_days(self):
		frappe.db.set_single_value("Sync Settings", "consent_valid_days", 30)
		self.assertEqual(getdate(add_days(nowdate(), 30)), getdate(consent_valid_until()))

	def test_setting_changes_it(self):
		frappe.db.set_single_value("Sync Settings", "consent_valid_days", 15)
		self.assertEqual(getdate(add_days("2026-11-25", 15)), getdate(consent_valid_until("2026-11-25")))


class TestConsentLapse(FrappeTestCase):
	"""get_gstin_otp_status and get_gstin_connections must report the same status, and an open portal
	session must not keep a lapsed consent active (Arsu 33AATCA0189J1ZD, Dec 2026)."""

	def test_effective_consent(self):
		from litwatch.gstin_status import effective_consent

		self.assertEqual("expired", effective_consent("active", "2026-11-09", today="2026-12-08"))
		self.assertEqual("active", effective_consent("active", "2026-12-20", today="2026-12-08"))
		self.assertEqual("verifying", effective_consent("verifying", "2026-11-09", today="2026-12-08"))
		self.assertEqual("inactive", effective_consent(None, None))

	def _reg(self, status, valid_until):
		return frappe._dict(name="33AATCA0189J1ZD", consent_status=status, valid_until=valid_until,
		                    rejection_reason=None, last_checked=None)

	def test_session_active_on_lapsed_consent_goes_to_approval(self):
		from unittest.mock import patch

		from litwatch.api import gstin as api

		with patch.object(api, "_save_portal_otp"), patch.object(settings, "flag", return_value=True):
			reg = self._reg("active", add_days(nowdate(), -29))  # lapsed
			api._mark_verifying(reg)
			self.assertEqual("verifying", reg.consent_status)

			reg = self._reg("active", None)  # never had a Valid Until
			api._mark_verifying(reg)
			self.assertEqual("verifying", reg.consent_status)

			reg = self._reg("active", add_days(nowdate(), 10))  # still valid: untouched
			api._mark_verifying(reg)
			self.assertEqual("active", reg.consent_status)

		with patch.object(api, "_save_portal_otp"), patch.object(settings, "flag", return_value=False):
			reg = self._reg("active", add_days(nowdate(), -29))  # no approval step: renewed
			api._mark_verifying(reg)
			self.assertEqual("active", reg.consent_status)
			self.assertEqual(getdate(consent_valid_until()), getdate(reg.valid_until))
