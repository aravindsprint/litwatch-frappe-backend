import frappe


def execute():
	"""Fill Payment.notice_type from each payment's linked notice."""
	from litwatch.notice_facts import facts_by_name

	rows = frappe.get_all("Payment", filters={"notice": ["is", "set"]}, fields=["name", "notice"])
	facts = facts_by_name(list({r.notice for r in rows}))
	for r in rows:
		f = facts.get(r.notice)
		frappe.db.set_value("Payment", r.name, "notice_type", f.notice_type if f else None, update_modified=False)
