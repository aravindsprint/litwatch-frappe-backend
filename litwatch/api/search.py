# apps/litwatch/litwatch/api/search.py
"""
Global search for the dashboard's search box.

    GET /api/method/litwatch.api.search.global_search?q=ZD33&limit=5

One call searches everything the caller may see (litwatch/scope.py: a GST User only their own
businesses; never temporary uploads or misfiled notices), at least 3 characters:

  notices  notice ID, reference numbers (DRC-01A, DRC-01, portal, proceeding, SCN), GSTIN
  clients  client (business) name, or the ID
  gstins   GSTIN, or its client's name

Every result carries `open`: where the click goes. All of them open the Notice Register:
  {"page": "notice-register", "clientKey": "34", "noticeId": "DRC-2026-00052"}   a notice
  {"page": "notice-register", "clientKey": "34"}                                  a client
  {"page": "notice-register", "clientKey": "34", "gstin": "33AAHCV1119K1ZE"}       a GSTIN

{"query", "total", "notices": {"total", "results"}, "clients": {...}, "gstins": {...}}
"""

import frappe
from frappe import _
from frappe.utils import cint

from litwatch import scope
from litwatch.api.notices import search_notices

PAGE = "notice-register"
MIN_LENGTH = 3


def _business_names(ids):
	ids = [str(i) for i in ids if i]
	if not ids:
		return {}
	return {
		str(k): v
		for k, v in frappe.get_all(
			"Business", filters={"name": ["in", ids]}, fields=["name", "business_name"], as_list=True
		)
	}


def _clients(q, limit):
	like = f"%{q}%"
	# get_list applies litwatch.scope.business_query: only the caller's businesses
	names = frappe.get_list(
		"Business",
		or_filters=[["business_name", "like", like], ["name", "like", like]],
		pluck="name",
		order_by="creation desc",
		limit_page_length=0,
	)
	allowed = scope.get_scope()
	if allowed is not None:
		names = [n for n in names if str(n) in allowed]
	rows = frappe.get_all(
		"Business",
		filters={"name": ["in", names[:limit] or ["__none__"]]},
		fields=["name", "business_name"],
		order_by="creation desc",
	)
	results = [
		{
			"clientKey": str(r.name),
			"clientName": r.business_name,
			"open": {"page": PAGE, "clientKey": str(r.name)},
		}
		for r in rows
	]
	return {"total": len(names), "results": results}


def _gstins(q, limit):
	like = f"%{q}%"
	or_filters = [["name", "like", like]]
	business_ids = [
		str(b) for b in frappe.get_all("Business", filters={"business_name": ["like", like]}, pluck="name")
	]
	if business_ids:
		or_filters.append(["business_id", "in", business_ids])
	# get_list applies litwatch.scope.gstin_query: an Individual sees only their own GSTINs
	rows = frappe.get_list(
		"GSTIN",
		or_filters=or_filters,
		fields=["name", "business_id", "consent_status"],
		order_by="creation desc",
		limit_page_length=0,
	)
	mine = scope.get_gstin_scope()
	if mine is not None:
		rows = [r for r in rows if r.name in mine]
	names = _business_names(r.business_id for r in rows[:limit])
	results = [
		{
			"gstin": r.name,
			"clientKey": str(r.business_id) if r.business_id else None,
			"clientName": names.get(str(r.business_id)),
			"consentStatus": r.consent_status,
			"open": {
				"page": PAGE,
				"clientKey": str(r.business_id) if r.business_id else None,
				"gstin": r.name,
			},
		}
		for r in rows[:limit]
	]
	return {"total": len(rows), "results": results}


@frappe.whitelist(methods=["GET"])
def global_search(q=None, limit=5):
	q = str(q or "").strip()
	empty = {"total": 0, "results": []}
	if len(q) < MIN_LENGTH:
		return {"query": q, "total": 0, "notices": empty, "clients": empty, "gstins": empty}
	if frappe.session.user == "Guest":
		frappe.throw(_("Login required"), frappe.AuthenticationError)
	limit = min(max(cint(limit) or 5, 1), 20)

	found = search_notices(q, limit)
	notices = {
		"total": found["total"],
		"results": [
			{**r, "open": {"page": PAGE, "clientKey": r["clientKey"], "noticeId": r["id"]}}
			for r in found["results"]
		],
	}
	clients = _clients(q, limit)
	gstins = _gstins(q, limit)
	return {
		"query": q,
		"total": notices["total"] + clients["total"] + gstins["total"],
		"notices": notices,
		"clients": clients,
		"gstins": gstins,
	}
