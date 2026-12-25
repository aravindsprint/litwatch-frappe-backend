import frappe


def execute():
	"""Fill the Notice list columns (litwatch/notice_listing.py) for existing Notices."""
	from litwatch.notice_listing import refresh

	frappe.reload_doc("litwatch", "doctype", "notice")
	refresh()
