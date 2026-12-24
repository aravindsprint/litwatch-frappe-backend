import frappe


def execute():
	"""Security review 24 Dec 2026, housekeeping: remove the XSS test Business 72
	("ZZZ-DELETE-ME security test record"). Only if it is still that test record."""
	name = "72"
	title = (
		frappe.db.get_value("Business", name, "business_name") if frappe.db.exists("Business", name) else None
	)
	if not title or not str(title).startswith("ZZZ-"):
		return
	for doctype, field in (("GSTIN", "business_id"), ("Notice", "business_id"), ("Payment", "client")):
		if frappe.db.count(doctype, {field: name}):
			return  # something real was added to it: leave it for a person to look at
	frappe.db.delete("GST User Business", {"business": name})
	frappe.delete_doc("Business", name, ignore_permissions=True, force=True)
