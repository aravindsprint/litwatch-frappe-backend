import frappe


def execute():
	"""Who started each earlier sync. The trigger column was added with a default, so the first patch
	(gst_sync_log_trigger) found no empty trigger and left triggered_by empty."""
	frappe.db.sql(
		"""UPDATE `tabGST Sync Log`
		SET triggered_by = owner
		WHERE IFNULL(triggered_by, '') = '' AND IFNULL(owner, '') NOT IN ('', 'Guest')
			AND owner IN (SELECT name FROM `tabUser`)"""
	)
