# Run: bench --site <site> run-tests --module litwatch.tests.test_notification_links
"""A notification whose record was deleted can still be marked read ("Could not find Reference Name")."""

import frappe
from frappe.tests.utils import FrappeTestCase

from litwatch.patches import notification_dangling_references


def _notification(reference_doctype, reference_name):
	return frappe.get_doc(
		{
			"doctype": "App Notification",
			"title": "Link test",
			"user": "Administrator",
			"unread": 1,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
		}
	).insert(ignore_permissions=True)


class TestNotificationLinks(FrappeTestCase):
	def tearDown(self):
		frappe.db.delete("App Notification", {"title": "Link test"})

	def test_deleting_the_record_clears_the_link(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": "link test"}).insert(ignore_permissions=True)
		note = _notification("ToDo", todo.name)
		frappe.delete_doc("ToDo", todo.name, ignore_permissions=True)  # not refused because of the link
		note.reload()
		self.assertEqual((None, None), (note.reference_doctype, note.reference_name))
		note.unread = 0
		note.save(ignore_permissions=True)  # mark read
		self.assertEqual(0, frappe.db.get_value("App Notification", note.name, "unread"))

	def test_an_old_dangling_link_no_longer_blocks_mark_read(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": "link test"}).insert(ignore_permissions=True)
		note = _notification("ToDo", todo.name)
		frappe.db.delete("ToDo", {"name": todo.name})  # deleted without hooks, as before this fix
		note.reload()
		note.unread = 0
		note.save(ignore_permissions=True)  # used to fail: Could not find Reference Name
		self.assertIsNone(frappe.db.get_value("App Notification", note.name, "reference_name"))

	def test_patch_clears_existing_dangling_links(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": "link test"}).insert(ignore_permissions=True)
		kept = _notification("ToDo", todo.name)
		gone = _notification("ToDo", todo.name)
		frappe.db.set_value("App Notification", gone.name, "reference_name", "no-such-todo")
		notification_dangling_references.execute()
		self.assertEqual(todo.name, frappe.db.get_value("App Notification", kept.name, "reference_name"))
		self.assertIsNone(frappe.db.get_value("App Notification", gone.name, "reference_name"))
		frappe.db.delete("ToDo", {"name": todo.name})
