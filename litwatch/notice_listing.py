# apps/litwatch/litwatch/notice_listing.py
"""
Plain, indexed copies of the values the Notice Register and Command Hub sort and filter on.

Most of these values live inside JSON fields (portal_metadata, notice, demand, risk_mapping, ...),
which the database cannot sort or filter. Notice.validate calls set_list_fields() so every save
(GST portal import, Manual Sync, edits) keeps them current; the patch notice_list_fields fills
existing Notices. They are read by litwatch.api.lists (resource "notices" and "payments").

  list_gstin       GSTIN (litwatch/notice_facts.py)
  list_form        form name of the main document, e.g. DRC-01 (notice_facts.notice_type)
  list_family      the form's family: DRC, ASMT, EWAY (MOV / EWB forms), REMINDER, ...
  list_fy          first FY the notice covers, e.g. 2025-26
  list_fys         every FY, stored as ",2024-25,2025-26," so one FY matches with LIKE
  list_issue_date  issue date (litwatch/api/dashboard.py ISSUE_DATE_KEYS)
  list_due_date    reply due date (dashboard DUE_DATE_KEYS)
  list_amount      total demand (dashboard)
  list_risk        Critical | High | Medium | Low, or empty when unrated
  list_state       state of the taxpayer / GSTIN
  list_section     primary section, e.g. "74" (risk_mapping, else legal_basis.provisions)
  list_status      Extraction | Under Review | Drafting | Approved | Resolved
"""

import json
import re

import frappe

LIST_FIELDS = (
	"list_gstin",
	"list_form",
	"list_family",
	"list_fy",
	"list_fys",
	"list_issue_date",
	"list_due_date",
	"list_amount",
	"list_risk",
	"list_state",
	"list_section",
	"list_status",
)
APPROVED_WORDS = ("approved", "final", "filed", "submitted")


def _load(value):
	if value is None or isinstance(value, (dict, list)):
		return value
	try:
		return json.loads(value)
	except (TypeError, ValueError):
		return None


def _dict(value):
	value = _load(value)
	return value if isinstance(value, dict) else {}


def _unwrap(v):
	while isinstance(v, dict) and "value" in v:
		v = v["value"]
	return v


FAMILY_RE = re.compile(r"\b(DRC|ASMT|ADT|RVN|APL|REG|RFD|MOV|EWB|PMT|GSTR|CMP|ITC)\s*[-\s]?\s*\d")
EWAY = ("MOV", "EWB")


def family_of(form):
	"""'DRC-01A' -> 'DRC'; 'SHOW CAUSE NOTICE / DRC-01' -> 'DRC'; 'MOV-07' / 'EWB-01' -> 'EWAY';
	'REMINDER' -> 'REMINDER'."""
	f = str(form or "").strip().upper()
	if not f:
		return None
	m = FAMILY_RE.search(f)
	if m:
		return "EWAY" if m.group(1) in EWAY else m.group(1)
	if "E-WAY" in f or "EWAY" in f or "E WAY" in f:
		return "EWAY"
	m = re.match(r"[A-Z]+", f)
	return m.group(0) if m else None


def section_of(risk_mapping, legal_basis):
	for factor in _dict(risk_mapping).get("factors") or []:
		if isinstance(factor, dict) and factor.get("factor_id") == "section_severity":
			section = (factor.get("inputs") or {}).get("primary_section")
			if section:
				return str(section).strip()
	for p in _dict(legal_basis).get("provisions") or []:
		section = _unwrap(p.get("section")) if isinstance(p, dict) else None
		if section:
			return str(section).strip()
	return None


def status_of(doc, resolved):
	"""Where the notice is in the work: Extraction -> Under Review -> Drafting -> Approved; Resolved."""
	if resolved:
		return "Resolved"
	draft = _dict(doc.get("draft"))
	approval = str(draft.get("approval_state") or "").lower()
	if draft.get("approved_at") or any(w in approval for w in APPROVED_WORDS):
		return "Approved"
	if draft.get("drafts") or draft.get("body"):
		return "Drafting"
	notice = _dict(doc.get("notice"))
	review = _dict(doc.get("review"))
	if notice or review.get("extraction_state") or _load(doc.get("issues")):
		return "Under Review"
	return "Extraction"


def compute(doc):
	"""{list_* field: value} for a Notice document (saved or not)."""
	from litwatch.api import dashboard as dash
	from litwatch.notice_facts import notice_fact

	get = doc.get  # proceeding_documents is a Custom Field on some sites: read it whatever the meta says
	notice = _dict(get("notice"))
	identity = _dict(get("document_identity"))
	meta = _dict(get("portal_metadata"))
	documents = _load(get("proceeding_documents"))
	gstin = str(doc.get("gstin") or meta.get("gstin") or "").strip().upper() or None
	tp_gstin = str(_unwrap(_dict(get("taxpayer")).get("gstin")) or "").strip().upper() or None

	owners = {}
	wanted = [g for g in (gstin, tp_gstin) if g]
	if wanted:
		owners = {
			g: str(b)
			for g, b in frappe.get_all(
				"GSTIN",
				filters={"name": ["in", wanted], "business_id": ["is", "set"]},
				fields=["name", "business_id"],
				as_list=True,
			)
		}
	fact = notice_fact(
		{
			"name": doc.name,
			"business_id": doc.get("business_id"),
			"gstin": doc.get("gstin"),
			"portal_metadata": meta,
			"tp_gstin": tp_gstin,
			"fin_years": notice.get("financial_years"),
			"period_starts": [
				p.get("start_date") for p in notice.get("tax_periods") or [] if isinstance(p, dict)
			],
			"form_codes": [d.get("form_code") for d in documents or [] if isinstance(d, dict)],
			"notice_form": identity.get("notice_form"),
			"type_1": notice.get("type"),
			"type_2": notice.get("notice_type"),
			"type_3": identity.get("type"),
			"type_4": notice.get("form"),
			"file_count": len(doc.get("document_files") or []),
		},
		owners,
	)

	row = {f: get(f) for f in dash.JSON_FIELDS}
	row.update(
		name=doc.name,
		business_id=doc.get("business_id"),
		gstin=fact.gstin or gstin,
		proceeding_stage=doc.get("proceeding_stage"),
		docstatus=doc.docstatus,
		creation=doc.get("creation"),
		modified=doc.get("modified"),
	)
	states = {}
	if row["gstin"]:
		state = frappe.db.get_value("GSTIN", row["gstin"], "state")
		if state:
			states[row["gstin"]] = state
	prepared = dash._prepare(row, states)
	issue = dash._date(dash._first(row, dash.ISSUE_DATE_KEYS)) or doc.get("notice_issue_date")
	risk = prepared["risk"]
	form = (doc.get("notice_form") or "").strip() or fact.notice_type  # written by the Litwatch API
	family = (doc.get("notice_type") or "").strip() or family_of(form)
	return {
		"list_gstin": fact.gstin or gstin,
		"list_form": form,
		"list_family": family,
		"list_fy": fact.fy,
		"list_fys": ("," + ",".join(fact.fys) + ",") if fact.fys else None,
		"list_issue_date": issue or None,
		"list_due_date": prepared["due"],
		"list_amount": round(prepared["demand"] or 0, 2),
		"list_risk": None if risk == "Unrated" else risk,
		"list_state": None if prepared["state"] == "Unknown" else prepared["state"],
		"list_section": section_of(get("risk_mapping"), get("legal_basis")),
		"list_status": status_of(doc, prepared["resolvedOn"]),
	}


def set_list_fields(doc):
	"""Notice.validate: refresh the list columns. Never blocks a save."""
	if not doc.meta.has_field("list_status"):
		return  # before migrate
	try:
		values = compute(doc)
	except Exception:
		frappe.log_error(title=f"Notice list fields: {doc.name}", message=frappe.get_traceback())
		return
	for field, value in values.items():
		doc.set(field, value)


def refresh(names=None):
	"""Recompute the list columns of these Notices (all when None) without touching modified."""
	names = names if names is not None else frappe.get_all("Notice", pluck="name", limit_page_length=0)
	for name in names:
		doc = frappe.get_doc("Notice", name)
		try:
			values = compute(doc)
		except Exception:
			frappe.log_error(title=f"Notice list fields: {name}", message=frappe.get_traceback())
			continue
		frappe.db.set_value("Notice", name, values, update_modified=False)
