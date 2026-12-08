import frappe


def execute():
	"""Active GSTINs with no Valid Until (set active by hand) get last checked + consent_valid_days,
	so the daily job can expire them like every other connection."""
	from frappe.utils import add_days, getdate, nowdate

	from litwatch import settings

	days = int(settings.get("consent_valid_days") or 30)
	for g in frappe.get_all("GSTIN", filters={"consent_status": "active", "valid_until": ["is", "not set"]},
	                        fields=["name", "last_checked", "modified"]):
		start = getdate(g.last_checked or g.modified or nowdate())
		frappe.db.set_value("GSTIN", g.name, "valid_until", add_days(start, days), update_modified=False)
