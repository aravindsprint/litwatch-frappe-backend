import frappe
from frappe.core.doctype.doctype.doctype import change_name_column_type


def execute():
	"""Security review 24 Dec 2026, finding 4: new Businesses get random names (k3x9f2a7qm) instead
	of the next number (73, 74, ...), so one tenant's ID can't be guessed from another's.

	Existing Businesses keep their names ("4", "34"): they are stored in Notice.business_id,
	GSTIN.business_id, Payment.client, Adaequare Settings, GST User Business and the frontend.

	Frappe refuses to move a DocType off autoincrement once it has records, so this runs before the
	model sync: the name column becomes text (values kept), and the DocType record already says "hash"
	when business.json is synced."""
	if frappe.db.get_value("DocType", "Business", "autoname") != "autoincrement":
		return
	change_name_column_type("Business", f"varchar({frappe.db.VARCHAR_LEN})")
	frappe.db.set_value(
		"DocType", "Business", {"autoname": "hash", "naming_rule": "Random"}, update_modified=False
	)
	frappe.clear_cache(doctype="Business")
