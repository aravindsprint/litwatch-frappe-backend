import frappe

SERIES = ("DRC-.YYYY.-", "TMP-.YYYY.-")


def execute():
	"""Notice intake follow-up (25 Dec 2026).

	1. Uploads use TMP-.YYYY.-: add it where a Property Setter (Document Naming Settings) narrows the
	   naming_series options, keeping every series already there.
	2. notice_type / notice_form are stored as "" so GET /api/resource/Notice/<name> always shows them
	   (Frappe leaves null fields out; the Litwatch API looks for the field names)."""
	setter = frappe.db.get_value(
		"Property Setter",
		{"doc_type": "Notice", "field_name": "naming_series", "property": "options"},
		["name", "value"],
		as_dict=True,
	)
	if setter:
		current = [s for s in (setter.value or "").split("\n") if s.strip()]
		wanted = current + [s for s in SERIES if s not in current]
		if wanted != current:
			frappe.db.set_value("Property Setter", setter.name, "value", "\n".join(wanted))
			frappe.clear_cache(doctype="Notice")
	for field in ("notice_type", "notice_form"):
		if frappe.db.has_column("Notice", field):
			frappe.db.sql(f"UPDATE `tabNotice` SET `{field}` = '' WHERE `{field}` IS NULL")
