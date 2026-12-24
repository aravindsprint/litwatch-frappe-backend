# apps/litwatch/litwatch/api/notice_admin.py
"""
Firm staff tools for notices filed under the wrong Business (litwatch/notice_ownership.py).

    GET  /api/method/litwatch.api.notice_admin.get_misfiled_notices
    POST /api/method/litwatch.api.notice_admin.move_notice              {notice, client_key}
    POST /api/method/litwatch.api.notice_admin.confirm_notice_business  {notice}

Only firm staff (System Manager, not scoped to a GST User). A misfiled notice is hidden from every
client login until it is moved to the Business that owns its GSTIN, or confirmed where it is.
"""

import frappe
from frappe import _

from litwatch import scope
from litwatch.notice_ownership import registered_business


def _staff_only():
	frappe.only_for("System Manager")
	if scope.get_scope() is not None:
		frappe.throw(_("Only firm staff can do this"), frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def get_misfiled_notices():
	"""[{notice, business_id, business_name, taxpayer_gstin, gstin, owner_business, owner_business_name,
	created, source}] newest first."""
	_staff_only()
	rows = frappe.get_all(
		"Notice",
		filters={"business_mismatch": 1},
		fields=["name", "business_id", "taxpayer_gstin", "gstin", "creation", "notice_source"],
		order_by="creation desc",
		limit_page_length=0,
	)
	names = dict(frappe.get_all("Business", fields=["name", "business_name"], as_list=True))
	names = {str(k): v for k, v in names.items()}
	out = []
	for r in rows:
		owner = registered_business(r.taxpayer_gstin) or registered_business(r.gstin)
		out.append(
			{
				"notice": r.name,
				"business_id": r.business_id,
				"business_name": names.get(str(r.business_id)),
				"taxpayer_gstin": r.taxpayer_gstin,
				"gstin": r.gstin,
				"owner_business": owner,
				"owner_business_name": names.get(str(owner)) if owner else None,
				"created": str(r.creation),
				"source": r.notice_source,
			}
		)
	return out


@frappe.whitelist(methods=["POST"])
def move_notice(notice, client_key):
	"""Move a notice, and the payments recorded against it, to another Business."""
	_staff_only()
	from litwatch.api.notices import _resolve_business

	business_id = _resolve_business(client_key)
	doc = frappe.get_doc("Notice", notice)
	old = doc.business_id
	if str(old) == str(business_id):
		return {"notice": doc.name, "business_id": business_id, "moved": False}
	doc.business_id = business_id
	if doc.gstin and registered_business(doc.gstin) not in (None, str(business_id)):
		doc.gstin = None  # the GSTIN of the old Business; validate fills the right one from the notice
	doc.ownership_confirmed = 0
	doc.save()
	payments = frappe.get_all("Payment", filters={"notice": doc.name}, pluck="name")
	for name in payments:
		frappe.db.set_value("Payment", name, "client", business_id)
	return {
		"notice": doc.name,
		"from": old,
		"business_id": business_id,
		"payments": len(payments),
		"still_misfiled": bool(doc.business_mismatch),
		"moved": True,
	}


@frappe.whitelist(methods=["POST"])
def confirm_notice_business(notice):
	"""This notice belongs to its Business although its GSTIN is registered elsewhere."""
	_staff_only()
	doc = frappe.get_doc("Notice", notice)
	doc.ownership_confirmed = 1
	doc.save()
	return {"notice": doc.name, "business_id": doc.business_id, "business_mismatch": doc.business_mismatch}
