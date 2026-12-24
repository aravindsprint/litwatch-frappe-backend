# apps/litwatch/litwatch/api/usage_log.py
"""
Litwatch Usage Log: one row per paid outside call the Litwatch API makes (Azure OpenAI, Azure
Document Intelligence, the GST provider). The Litwatch API is the only writer; nobody edits or
deletes rows.

    POST /api/method/litwatch.api.usage_log.insert_many   {"rows": [{...}, ...]}
         -> {"inserted": n, "duplicates": n, "errors": [{"index", "call_id", "error"}]}

- Only the Litwatch API user (role "Litwatch API", or Administrator: the key it uses today).
- Each row is checked against the doctype; unknown keys are ignored; name / naming_series /
  owner / creation are never taken from the row.
- A row whose call_id is already stored is a duplicate (a batch re-sent after a network error):
  counted, not an error, so Litwatch can treat the batch as delivered.
- One bad row does not stop the others (each row is inserted on its own savepoint).
- POST /api/resource/Litwatch Usage Log (one row per request) works too.
"""

import frappe
from frappe import _

DOCTYPE = "Litwatch Usage Log"
WRITER_ROLE = "Litwatch API"
MAX_ROWS = 500
NEVER_FROM_ROW = {
	"name",
	"naming_series",
	"owner",
	"creation",
	"modified",
	"modified_by",
	"docstatus",
	"idx",
	"doctype",
	"parent",
	"parentfield",
	"parenttype",
}


def _writer_only():
	if frappe.session.user != "Administrator" and WRITER_ROLE not in frappe.get_roles():
		frappe.throw(_("Only the Litwatch API user can write usage rows"), frappe.PermissionError)


def _fields():
	meta = frappe.get_meta(DOCTYPE)
	return {
		f.fieldname for f in meta.fields if f.fieldtype not in ("Section Break", "Column Break", "Tab Break")
	}


@frappe.whitelist(methods=["POST"])
def insert_many(rows=None):
	_writer_only()
	if isinstance(rows, str):
		rows = frappe.parse_json(rows)
	if not isinstance(rows, list):
		frappe.throw(_("rows must be a list"))
	if len(rows) > MAX_ROWS:
		frappe.throw(_("At most {0} rows per call").format(MAX_ROWS))

	allowed = _fields() - NEVER_FROM_ROW
	inserted, duplicates, errors = 0, 0, []
	for index, row in enumerate(rows):
		if not isinstance(row, dict):
			errors.append({"index": index, "call_id": None, "error": "row is not an object"})
			continue
		values = {k: v for k, v in row.items() if k in allowed}
		call_id = values.get("call_id")
		if call_id and frappe.db.exists(DOCTYPE, {"call_id": call_id}):
			duplicates += 1
			continue
		savepoint = f"usage_row_{index}"
		frappe.db.savepoint(savepoint)
		try:
			doc = frappe.get_doc({"doctype": DOCTYPE, **values})
			doc.insert(ignore_permissions=True)
			inserted += 1
		except frappe.UniqueValidationError:
			frappe.db.rollback(save_point=savepoint)
			duplicates += 1
		except frappe.DuplicateEntryError:
			frappe.db.rollback(save_point=savepoint)
			duplicates += 1
		except Exception as e:
			frappe.db.rollback(save_point=savepoint)
			frappe.clear_messages()
			errors.append({"index": index, "call_id": call_id, "error": str(e)[:300]})
	return {"inserted": inserted, "duplicates": duplicates, "errors": errors}
