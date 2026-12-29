import frappe


def execute():
	"""Notifications that point at a record deleted before forget_deleted_reference existed lose the
	link, so "Mark all read" no longer fails with "Could not find Reference Name"."""
	rows = frappe.db.sql(
		"""SELECT name, reference_doctype, reference_name FROM `tabApp Notification`
		WHERE IFNULL(reference_doctype, '') != '' AND IFNULL(reference_name, '') != ''""",
		as_dict=True,
	)
	gone = [
		r.name
		for r in rows
		if not frappe.db.table_exists(r.reference_doctype)
		or not frappe.db.exists(r.reference_doctype, r.reference_name)
	]
	if gone:
		frappe.db.sql(
			"""UPDATE `tabApp Notification` SET reference_doctype = NULL, reference_name = NULL
			WHERE name IN %(names)s""",
			{"names": tuple(gone)},
		)
