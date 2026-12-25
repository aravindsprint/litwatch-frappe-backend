# apps/litwatch/litwatch/api/notices.py
"""
Notices for one client (Business).

GET /api/method/litwatch.api.notices.get_client_notices?client_key=<Business ID>

A notice belongs to a client when its business_id is the Business ID, or when
its gstin is one of the Business's GSTINs (covers notices imported before the
GSTIN was moved to this Business).
"""

import json

import frappe
from frappe import _

from litwatch import scope
from frappe.utils import cint, getdate

# Shown in the list view; everything else comes with full=1
SUMMARY_FIELDS = [
	"name", "business_id", "gstin", "portal_ref_id", "notice_source", "client_id",
	"proceeding_stage", "proceeding_id", "originating_scn_reference",
	"portal_metadata", "docstatus", "creation", "modified",
]
JSON_FIELDS = [
	"portal_metadata", "document_identity", "taxpayer", "notice", "jurisdiction_and_authority",
	"legal_basis", "demand", "issues", "hearing", "extensions", "related_proceedings",
	"document_contents", "artifacts", "review", "validation", "risk_mapping", "analysis",
	"draft", "demand_versions", "lifecycle_events",
]
# fields a notice search matches, besides its name (litwatch.api.notices.search_notices)
SEARCH_FIELDS = (
	"drc01a_reference", "drc01_reference", "portal_ref_id", "proceeding_id", "originating_scn_reference",
	"gstin", "taxpayer_gstin",
)

# Notice.notice_source -> value in the API ("source")
SOURCES = {"GST Portal": "gst_portal", "Manual Upload": "manual"}
SOURCE_FILTER = {v: k for k, v in SOURCES.items()}

SORTS = {
	"newest": "creation desc",
	"oldest": "creation asc",
	"modified": "modified desc",
}


def _resolve_business(key):
	key = str(key or "").strip()
	if not key:
		frappe.throw(_("client_key is required"))
	if frappe.db.exists("Business", key):
		return key
	alt = frappe.db.get_value("Business", {"short_name": key.upper()}, "name")
	if alt:
		return str(alt)
	frappe.throw(_("Client {0} not found").format(key), frappe.DoesNotExistError)


def _parse(value):
	if isinstance(value, str) and value.strip()[:1] in ("{", "["):
		try:
			return json.loads(value)
		except ValueError:
			return value
	return value


def _shape(row, files):
	meta = _parse(row.get("portal_metadata")) or {}
	if not isinstance(meta, dict):
		meta = {}
	out = {
		"id": row["name"],
		"businessId": row.get("business_id"),
		"gstin": row.get("gstin") or meta.get("gstin"),
		"portalRefId": row.get("portal_ref_id") or meta.get("refId"),
		# gst_portal = fetched by the GST portal sync, manual = uploaded by a user
		"source": SOURCES.get(row.get("notice_source")) or ("gst_portal" if row.get("portal_ref_id") else "manual"),
		"arn": meta.get("arn"),
		"noticeType": meta.get("noticeType"),
		"dateOfIssue": meta.get("dateOfIssueIso") or meta.get("dateOfIssue"),
		"dueDateOfReply": meta.get("dueDateOfReplyIso") or meta.get("dueDateOfReply"),
		"proceedingStage": row.get("proceeding_stage"),
		"proceedingId": row.get("proceeding_id"),
		"originatingScnReference": row.get("originating_scn_reference"),
		"status": {0: "Draft", 1: "Submitted", 2: "Cancelled"}.get(row.get("docstatus"), "Draft"),
		"importedOn": str(row["creation"]) if row.get("creation") else None,
		"modified": str(row["modified"]) if row.get("modified") else None,
		"files": files.get(row["name"], []),
	}
	return out


@frappe.whitelist(methods=["GET"])
def get_client_notices(
	client_key=None, gstin=None, proceeding_stage=None, from_date=None, to_date=None,
	search=None, full=0, sort="newest", limit=50, start=0, source=None,
):
	"""
	All notices for a client (Business).

	Query params:
	  client_key        required. Business ID (an old short code like "GT" also works)
	  gstin             only this GSTIN of the business
	  proceeding_stage  e.g. "Show Cause"
	  from_date/to_date import date range, YYYY-MM-DD
	  source            gst_portal | manual (only notices from that source)
	  search            matches notice id, reference numbers (DRC-01A / DRC-01 / portal / proceeding /
	                    SCN), GSTIN or the taxpayer GSTIN printed on the notice
	  full              1 = also return every JSON field (analysis, draft, demand, ...)
	  sort              newest (default) | oldest | modified
	  limit / start     paging (limit 0 = all)

	Returns {"total": N, "notices": [...]}; each notice also carries client_key, fy, fys and
	notice_type, worked out as the filter dropdowns count them (litwatch.api.filters).
	"""
	if not frappe.has_permission("Notice", "read"):
		frappe.throw(_("Not permitted to read notices"), frappe.PermissionError)

	business_id = _resolve_business(client_key)
	scope.check_business(business_id)  # only the caller's own businesses (litwatch/scope.py)
	meta = frappe.get_meta("Notice")
	has = lambda f: bool(meta.get_field(f)) or f in ("name", "docstatus", "creation", "modified")

	business_gstins = frappe.get_all("GSTIN", filters={"business_id": business_id}, pluck="name") \
		if frappe.db.table_exists("GSTIN") else []
	mine = scope.get_gstin_scope()
	if mine is not None:  # Individual: only their own GSTINs of this business
		business_gstins = [g for g in business_gstins if g in mine]

	if gstin:
		gstin = str(gstin).strip().upper()
		if gstin not in business_gstins:
			frappe.throw(_("GSTIN {0} does not belong to client {1}").format(gstin, business_id))

	# business_id = X  OR  gstin IN (business GSTINs)
	or_filters = [["business_id", "=", business_id]]
	if business_gstins and has("gstin"):
		or_filters.append(["gstin", "in", business_gstins])

	filters = scope.notice_exclusion_filters()  # no temporary uploads; no misfiled notices for clients
	visible = scope.visible_notices()
	if visible is not None:
		filters.append(["name", "in", visible or ["__none__"]])
	if gstin and has("gstin"):
		filters.append(["gstin", "=", gstin])
	if source:
		if source not in SOURCE_FILTER:
			frappe.throw(_("source must be gst_portal or manual"))
		if has("notice_source"):
			filters.append(["notice_source", "=", SOURCE_FILTER[source]])
	if proceeding_stage and has("proceeding_stage"):
		filters.append(["proceeding_stage", "=", proceeding_stage])
	if from_date:
		filters.append(["creation", ">=", f"{getdate(from_date)} 00:00:00"])
	if to_date:
		filters.append(["creation", "<=", f"{getdate(to_date)} 23:59:59"])
	if search:
		like = f"%{str(search).strip()}%"
		search_or = [["name", "like", like]] + [[f, "like", like] for f in SEARCH_FIELDS if has(f)]
		ids = frappe.get_all("Notice", or_filters=search_or, pluck="name", limit_page_length=0)
		filters.append(["name", "in", ids or ["__none__"]])

	fields = [f for f in SUMMARY_FIELDS if has(f)]
	if cint(full):
		fields += [f for f in JSON_FIELDS if has(f) and f not in fields]

	ids_all = frappe.get_all("Notice", filters=filters, or_filters=or_filters, pluck="name", limit_page_length=0)
	total = len(ids_all)

	rows = frappe.get_all(
		"Notice",
		filters=filters + [["name", "in", ids_all or ["__none__"]]],
		fields=fields,
		order_by=SORTS.get(sort, SORTS["newest"]),
		start=cint(start),
		limit_page_length=cint(limit),
	)

	files = {}
	if rows:
		for f in frappe.get_all(
			"Notice Document File",
			filters={"parenttype": "Notice", "parent": ["in", [r.name for r in rows]]},
			fields=["parent", "file_name"],
			order_by="idx asc",
		):
			files.setdefault(f.parent, []).append(f.file_name)

	from litwatch.notice_facts import facts_by_name

	facts = facts_by_name([r.name for r in rows])
	notices = []
	for r in rows:
		item = _shape(r, files)
		# the same business / GSTIN / FY / type the filter dropdowns count (litwatch/notice_facts.py)
		f = facts.get(r.name)
		if f:
			item.update({"client_key": f.client_key, "gstin": item["gstin"] or f.gstin, "fy": f.fy, "fys": f.fys,
			             "notice_type": f.notice_type, "noticeType": item["noticeType"] or f.notice_type})
		if cint(full):
			item["data"] = {f: _parse(r.get(f)) for f in JSON_FIELDS if f in r}
		notices.append(item)

	return {"total": total, "notices": notices}


@frappe.whitelist(methods=["POST"])
def remove_notice_document(notice=None, file_url=None):
	"""Remove one PDF from a Notice's document_files on purpose (an ordinary save keeps them all).
	The File itself stays in the file store."""
	if not notice or not file_url:
		frappe.throw(_("notice and file_url are required"))
	doc = frappe.get_doc("Notice", notice)
	doc.check_permission("write")
	rows = [r for r in doc.document_files if (r.file_name or "").strip() == str(file_url).strip()]
	if not rows:
		frappe.throw(_("{0} is not a document of {1}").format(file_url, notice), frappe.DoesNotExistError)
	for r in rows:
		doc.remove(r)
	frappe.flags.allow_document_file_removal = True
	try:
		doc.save()
	finally:
		frappe.flags.allow_document_file_removal = False
	return {"notice": doc.name, "removed": file_url, "documentFiles": [r.file_name for r in doc.document_files]}


@frappe.whitelist(methods=["GET"])
def search_notices(q=None, limit=10):
	"""Search box across all the caller's businesses: notice ID, reference number (DRC-01A, DRC-01,
	portal, proceeding, SCN), GSTIN, or client name. At least 3 characters.

	The caller's scope applies as everywhere (litwatch/scope.py): a GST User finds only notices of
	their own businesses; temporary uploads and misfiled notices never match.

	{"query", "total", "results": [{id, clientKey, clientName, gstin, form, referenceNumber, stage,
	source, created}]}  (newest first; total counts every match, results stops at limit, max 50)"""
	q = str(q or "").strip()
	if len(q) < 3:
		return {"query": q, "total": 0, "results": []}
	if not frappe.has_permission("Notice", "read"):
		frappe.throw(_("Not permitted to read notices"), frappe.PermissionError)
	limit = min(max(cint(limit) or 10, 1), 50)
	meta = frappe.get_meta("Notice")
	like = f"%{q}%"

	or_filters = [["name", "like", like]] + [[f, "like", like] for f in SEARCH_FIELDS if meta.get_field(f)]
	# client name -> its Businesses (the scope below still decides which of them the caller may see)
	business_ids = [str(b) for b in frappe.get_all("Business", filters={"business_name": ["like", like]}, pluck="name")]
	if business_ids:
		or_filters.append(["business_id", "in", business_ids])

	# get_list applies litwatch.scope.notice_query: the caller's businesses / GSTINs, no temporary or
	# misfiled notices
	names = frappe.get_list("Notice", or_filters=or_filters, pluck="name", order_by="creation desc", limit_page_length=0)
	visible = scope.visible_notices()  # an Individual: only their own GSTINs' notices
	if visible is not None:
		allowed = set(visible)
		names = [n for n in names if n in allowed]

	fields = [f for f in ("name", "business_id", "gstin", "taxpayer_gstin", "drc01a_reference", "drc01_reference",
	                      "portal_ref_id", "proceeding_id", "proceeding_stage", "notice_source", "creation")
	          if f in ("name", "creation") or meta.get_field(f)]
	rows = frappe.get_all("Notice", filters={"name": ["in", names[:limit] or ["__none__"]]}, fields=fields,
	                      order_by="creation desc")
	clients = {str(k): v for k, v in frappe.get_all(
		"Business", filters={"name": ["in", list({str(r.business_id) for r in rows if r.business_id}) or ["__none__"]]},
		fields=["name", "business_name"], as_list=True)}
	from litwatch.notice_facts import facts_by_name

	facts = facts_by_name([r.name for r in rows]) if rows else {}
	results = []
	for r in rows:
		form = (facts.get(r.name) or {}).get("notice_type")
		reference = r.get("drc01_reference") or r.get("drc01a_reference") or r.get("portal_ref_id") or r.get("proceeding_id")
		results.append({
			"id": r.name,
			"clientKey": str(r.business_id) if r.business_id else None,
			"clientName": clients.get(str(r.business_id)),
			"gstin": r.get("gstin") or r.get("taxpayer_gstin"),
			"form": form,
			"referenceNumber": reference or None,
			"stage": r.get("proceeding_stage"),
			"source": SOURCES.get(r.get("notice_source")),
			"created": str(r.creation),
		})
	return {"query": q, "total": len(names), "results": results}
