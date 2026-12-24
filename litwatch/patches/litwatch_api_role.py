import frappe


def execute():
	"""The role of the Litwatch API user: the only one that may create Litwatch Usage Log rows."""
	if not frappe.db.exists("Role", "Litwatch API"):
		frappe.get_doc({"doctype": "Role", "role_name": "Litwatch API", "desk_access": 1}).insert(
			ignore_permissions=True
		)
