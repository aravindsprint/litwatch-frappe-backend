import frappe

from litwatch.notice_ownership import compute


def execute():
	"""Fill taxpayer_gstin, notice_issue_date and business_mismatch on every Notice, and gstin where
	it is empty and the taxpayer GSTIN is the Business's own (litwatch/notice_ownership.py); store
	the empty reference-lookup fields as "" / {} (Notice._keep_lookup_fields_visible)."""
	frappe.reload_doc("litwatch", "doctype", "notice")
	for name in frappe.get_all("Notice", pluck="name"):
		doc = frappe.get_doc("Notice", name)
		values = {k: v for k, v in compute(doc).items() if doc.get(k) != v}
		# the reference-lookup fields as "" / {} instead of null, so GET /api/resource/Notice shows them
		for field in ("drc01a_reference", "drc01_reference"):
			if doc.get(field) is None:
				values[field] = ""
		if not doc.get("reference_lookup"):
			values["reference_lookup"] = "{}"
		if values:
			frappe.db.set_value("Notice", name, values, update_modified=False)
