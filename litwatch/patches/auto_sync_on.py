import frappe


def execute():
	"""Automatic GST portal sync every hour (agreed 28 Dec 2026). New fields of a Single don't get their
	defaults on existing sites, so set them here unless someone already did."""
	frappe.reload_doc("litwatch", "doctype", "sync_settings")
	if frappe.db.get_single_value("Sync Settings", "auto_sync_every_hours") in (None, 0, ""):
		frappe.db.set_single_value("Sync Settings", "auto_sync_every_hours", 1)
		frappe.db.set_single_value("Sync Settings", "auto_sync_enabled", 1)
