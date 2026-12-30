# Run: bench --site <site> run-tests --module litwatch.tests.test_auto_sync
"""Automatic GST portal sync (litwatch.api.gstin.run_scheduled_sync)."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, now_datetime, nowdate

from litwatch.api import gstin as gstin_api

ACTIVE = "33AUTOS1234A1ZA"
EXPIRED = "33AUTOS1234A2ZB"
SYNCED = "33AUTOS1234A3ZC"
OFF = "33AUTOS1234A4ZD"
ALL = (ACTIVE, EXPIRED, SYNCED, OFF)


def _cleanup():
	frappe.db.delete("GST Sync Log", {"gstin": ["in", ALL]})
	frappe.db.delete("GSTIN", {"name": ["in", ALL]})
	frappe.db.delete("Sync Run", {"trigger": "scheduled"})
	frappe.db.commit()


class TestAutoSync(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_cleanup()
		frappe.db.set_single_value("Sync Settings", {"auto_sync_enabled": 1, "auto_sync_every_hours": 1})
		# no other GSTIN in the test site may be due
		cls.others = frappe.get_all("GSTIN", filters={"consent_status": "active"}, pluck="name")
		for g in cls.others:
			frappe.db.set_value("GSTIN", g, "consent_status", "pending")
		for g, status, until in (
			(ACTIVE, "active", add_days(nowdate(), 30)),
			(EXPIRED, "active", add_days(nowdate(), -1)),  # consent end date passed
			(SYNCED, "active", None),
			(OFF, "expired", None),
		):
			frappe.get_doc({"doctype": "GSTIN", "gstin": g, "consent_status": status}).insert(
				ignore_permissions=True
			)
			# set directly: saving an active GSTIN works its own consent end date out
			frappe.db.set_value("GSTIN", g, {"consent_status": status, "valid_until": until})
		frappe.get_doc(
			{
				"doctype": "GST Sync Log",
				"gstin": SYNCED,
				"sync_time": add_to_date(now_datetime(), minutes=-30),
				"status": "ok",
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		for g in cls.others:
			frappe.db.set_value("GSTIN", g, "consent_status", "active")
		_cleanup()
		super().tearDownClass()

	def setUp(self):
		frappe.db.set_single_value("Sync Settings", {"auto_sync_last_run": None, "auto_sync_enabled": 1})
		frappe.db.delete("Sync Run", {"trigger": "scheduled"})

	def test_queues_only_due_gstins(self):
		self.assertEqual([ACTIVE], gstin_api.due_for_auto_sync())
		with patch.object(gstin_api.frappe, "enqueue") as enqueue:
			run_id = gstin_api.run_scheduled_sync()
		self.assertTrue(run_id)
		self.assertEqual([ACTIVE], [c.kwargs["gstin"] for c in enqueue.call_args_list])
		self.assertEqual({"scheduled"}, {c.kwargs["trigger"] for c in enqueue.call_args_list})
		run = frappe.db.get_value("Sync Run", {"run_id": run_id}, ["trigger", "gstins_queued"], as_dict=True)
		self.assertEqual(("scheduled", 1), (run.trigger, run.gstins_queued))

	def test_waits_for_the_interval_and_the_previous_run(self):
		with patch.object(gstin_api.frappe, "enqueue"):
			self.assertTrue(gstin_api.run_scheduled_sync())
			self.assertIsNone(gstin_api.run_scheduled_sync())  # last run just now
			frappe.db.set_single_value(
				"Sync Settings", "auto_sync_last_run", add_to_date(now_datetime(), hours=-2)
			)
			self.assertIsNone(gstin_api.run_scheduled_sync())  # the first run is still queued

	def test_off_and_cap(self):
		frappe.db.set_single_value("Sync Settings", "auto_sync_enabled", 0)
		with patch.object(gstin_api.frappe, "enqueue") as enqueue:
			self.assertIsNone(gstin_api.run_scheduled_sync())
			frappe.db.set_single_value("Sync Settings", "auto_sync_enabled", 1)
			with patch.object(gstin_api.gst_portal, "calls_used_today", return_value=10**6):
				self.assertIsNone(gstin_api.run_scheduled_sync())
		enqueue.assert_not_called()

	def test_scheduled_rows_have_no_person(self):
		gstin_api._start_sync("scheduled")
		gstin_api._write_sync_log(OFF, 0, 0, "skipped", error="test")
		row = frappe.get_all(
			"GST Sync Log",
			filters={"gstin": OFF},
			fields=["trigger", "triggered_by"],
			order_by="creation desc",
			limit=1,
		)[0]
		self.assertEqual(("scheduled", None), (row.trigger, row.triggered_by))

	def test_runs_once_a_day_at_8_10(self):
		from litwatch import hooks

		events = hooks.scheduler_events
		self.assertIn("litwatch.api.gstin.run_scheduled_sync", events["cron"]["10 8 * * *"])
		for key, methods in events.items():
			if key != "cron":
				self.assertNotIn("litwatch.api.gstin.run_scheduled_sync", methods, key)
