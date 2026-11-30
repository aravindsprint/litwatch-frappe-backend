import frappe


def execute():
	"""Fill Notice.notice_source: GST Portal when the sync imported it (portal_ref_id set), else Manual Upload."""
	frappe.db.sql(
		"""UPDATE `tabNotice` SET notice_source =
		IF(IFNULL(portal_ref_id, '') != '', 'GST Portal', 'Manual Upload')"""
	)
