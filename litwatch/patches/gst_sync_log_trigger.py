import frappe


def execute():
	"""Every sync so far was started by someone (there is no scheduled sync yet)."""
	frappe.reload_doc("litwatch", "doctype", "gst_sync_log")
	frappe.db.sql(
		"""UPDATE `tabGST Sync Log`
		SET `trigger` = 'manual', triggered_by = IF(owner IN ('Guest', ''), NULL, owner)
		WHERE IFNULL(`trigger`, '') = ''"""
	)
