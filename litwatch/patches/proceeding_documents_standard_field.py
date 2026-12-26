import frappe


def execute():
	"""Notice.proceeding_documents was a Custom Field on production; it is now a standard field of the
	doctype. Remove the Custom Field record (not the column, which keeps its data) before the model
	sync adds the standard field, so the field isn't defined twice."""
	frappe.db.delete("Custom Field", {"dt": "Notice", "fieldname": "proceeding_documents"})
	frappe.db.delete("Property Setter", {"doc_type": "Notice", "field_name": "proceeding_documents"})
	frappe.clear_cache(doctype="Notice")
