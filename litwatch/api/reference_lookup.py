# apps/litwatch/litwatch/api/reference_lookup.py
"""
Reference lookup: the Frappe side of the upload flow (Litwatch API POST /notices/reference-lookup/).

The dashboard creates a temporary Notice (is_temporary = 1) with the uploaded PDFs, asks the
Litwatch API for its reference number, then (uploads are created in the TMP-.YYYY.- series):

    GET  /api/method/litwatch.api.reference_lookup.find_matching_notices
         ?client_key=34&reference_number=ZD330925101637D&reference_form=DRC-01A
          [&cited_reference=<the DRC-01A an SCN cites>][&exclude=TMP-...]
    POST /api/method/litwatch.api.reference_lookup.adopt_temporary_notice   {temporary, target}
         a match was found: move its files and their proceeding_documents entries to the match,
         then delete the temporary Notice (all in one transaction)
    POST /api/method/litwatch.api.reference_lookup.promote_notice           {temporary}
         no match: keep it as a new case named <short>-<GSTIN last 3>-<DRC|ASMT|OTH>-<FY>-<nnn>
    POST /api/method/litwatch.api.reference_lookup.discard_temporary_notice {temporary}
         the upload is not a notice: delete it

Temporary Notices are hidden from every notice list and count (litwatch/scope.py) and send no
notifications; a daily job deletes the ones left for more than 7 days (delete_stale_temporary_notices).
"""

import copy
import json

import frappe
from frappe import _
from frappe.model.naming import getseries
from frappe.utils import add_days, cint, getdate, now_datetime, today

from litwatch import scope
from litwatch.litwatch.doctype.business.business import SHORT_NAME_RE

REFERENCE_FIELDS = {"DRC-01A": "drc01a_reference", "DRC-01": "drc01_reference"}
TEMPORARY_DAYS = 7
USAGE_DOCTYPES = (("Litwatch Usage Log", "notice"), ("AI Usage Log", "notice"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _notice(name, ptype="write"):
	if not name or not frappe.db.exists("Notice", name):
		frappe.throw(_("Notice {0} not found").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc("Notice", name)
	if not doc.has_permission(ptype):
		frappe.throw(_("Not permitted to change notice {0}").format(name), frappe.PermissionError)
	return doc


def _temporary(name):
	doc = _notice(name)
	if not cint(doc.get("is_temporary")):
		frappe.throw(_("Notice {0} is not a temporary upload").format(name))
	return doc


def _entries(doc):
	"""proceeding_documents as a list ([] when the field is missing or empty)."""
	value = doc.get("proceeding_documents") if doc.meta.has_field("proceeding_documents") else None
	if not value:
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			return []
	return value if isinstance(value, list) else []


def _source(entry):
	source = entry.get("source_file") if isinstance(entry, dict) else None
	return source if isinstance(source, dict) else {}


def _move_usage_rows(old, new):
	"""Usage rows of the temporary Notice (the lookup's OCR / AI cost) follow it to the case."""
	for doctype, field in USAGE_DOCTYPES:
		if frappe.db.table_exists(doctype):
			frappe.db.set_value(doctype, {field: old}, field, new, update_modified=False)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def find_matching_notices(
	reference_number=None, reference_form=None, client_key=None, exclude=None, cited_reference=None
):
	"""Existing cases of this Business that the upload belongs to: {"fields", "matches": [{name, ...}]}.

	reference_form DRC-01A          drc01a_reference = reference_number
	reference_form DRC-01           drc01_reference = reference_number
	  + cited_reference             ... OR drc01a_reference = cited_reference (an SCN finds the
	                                DRC-01A case it belongs to)
	no reference, cited_reference   drc01a_reference = cited_reference (status not_printed)
	nothing                         no search: {"fields": [], "matches": []}

	Never temporary uploads, never another client's notices; each match once. Several matches = the
	same notice was entered twice: let the user pick."""
	form = str(reference_form or "").strip().upper()
	reference_number = str(reference_number or "").strip()
	cited_reference = str(cited_reference or "").strip()
	if reference_number and form not in REFERENCE_FIELDS:
		frappe.throw(_("reference_form must be DRC-01A or DRC-01"))
	keys = []  # (field, value)
	if reference_number:
		keys.append((REFERENCE_FIELDS[form], reference_number))
	if cited_reference and (form != "DRC-01A" or not reference_number):
		keys.append(("drc01a_reference", cited_reference))
	keys = list(dict.fromkeys(keys))

	if not client_key:
		frappe.throw(_("client_key is required"))
	from litwatch.api.notices import _resolve_business

	business_id = _resolve_business(client_key)
	scope.check_business(business_id)
	if not keys:
		return {"field": None, "fields": [], "matches": []}

	filters = [["business_id", "=", business_id], *scope.notice_exclusion_filters()]
	if exclude:
		filters.append(["name", "!=", exclude])
	rows = frappe.get_all(
		"Notice",
		filters=filters,
		or_filters=[[field, "=", value] for field, value in keys],
		fields=[
			"name",
			"business_id",
			"gstin",
			"drc01a_reference",
			"drc01_reference",
			"proceeding_stage",
			"notice_issue_date",
			"creation",
		],
		order_by="creation asc",
	)
	for r in rows:
		r["creation"] = str(r.creation)
		r["notice_issue_date"] = str(r.notice_issue_date) if r.notice_issue_date else None
		r["matched_on"] = [field for field, value in keys if r.get(field) == value]
	fields = [field for field, _value in keys]
	return {"field": fields[0], "fields": fields, "matches": rows}


# ---------------------------------------------------------------------------
# Decide
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def adopt_temporary_notice(temporary, target):
	"""Move the temporary Notice's PDFs (and each one's proceeding_documents entry, so no OCR runs
	again) to the matched case, then delete the temporary Notice.

	A PDF the case already has (same file, or an entry with the same sha256) is skipped.
	Returns {target, moved: [file], skipped: [file], entries_copied: n}."""
	temp = _temporary(temporary)
	case = _notice(target)
	if case.name == temp.name:
		frappe.throw(_("A notice cannot be merged into itself"))
	if cint(case.get("is_temporary")):
		frappe.throw(_("Notice {0} is itself a temporary upload").format(case.name))
	if str(case.business_id or "") != str(temp.business_id or ""):
		frappe.throw(_("Notice {0} belongs to another client").format(case.name))

	case_files = {r.file_name for r in case.get("document_files") or [] if r.file_name}
	case_entries = _entries(case)
	case_hashes = {_source(e).get("sha256") for e in case_entries} - {None, ""}
	temp_entries = _entries(temp)
	keep_entries = case.meta.has_field("proceeding_documents")

	moved, skipped, copied = [], [], 0
	for row in temp.get("document_files") or []:
		url = row.file_name
		if not url:
			continue
		entry = next((e for e in temp_entries if _source(e).get("file_url") == url), None)
		sha = _source(entry).get("sha256") if entry else None
		if url in case_files or (sha and sha in case_hashes):
			skipped.append(url)  # the same PDF uploaded again
			continue
		# 1. the file: a row on the case, and its File record re-attached (deleting the temporary
		#    Notice would otherwise delete it)
		case.append("document_files", {"file_name": url})
		case_files.add(url)
		for file_name in frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Notice", "attached_to_name": temp.name, "file_url": url},
			pluck="name",
		):
			frappe.db.set_value("File", file_name, {"attached_to_name": case.name}, update_modified=False)
		moved.append(url)
		# 2. then its entry, exactly as stored
		if entry is not None and keep_entries:
			case_entries.append(copy.deepcopy(entry))
			if sha:
				case_hashes.add(sha)
			copied += 1

	if keep_entries and copied:
		case.proceeding_documents = json.dumps(case_entries)
	if moved:
		case.save()
	_move_usage_rows(temp.name, case.name)
	# 3. only now delete the temporary Notice (its moved files are attached to the case)
	frappe.delete_doc("Notice", temp.name, ignore_permissions=True)
	return {"target": case.name, "moved": moved, "skipped": skipped, "entries_copied": copied}


def _fy(day):
	"""Indian financial year (April to March) of a date: 24 Oct 2025 -> "25-26"."""
	start = day.year if day.month >= 4 else day.year - 1
	return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def _lookup(doc):
	value = doc.get("reference_lookup") if doc.meta.has_field("reference_lookup") else None
	if isinstance(value, str):
		try:
			value = json.loads(value) if value.strip() else {}
		except ValueError:
			value = {}
	return value if isinstance(value, dict) else {}


def case_name_parts(doc):
	"""(short name, last 3 of GSTIN, type, financial year) for a new case's name; throws a message
	the dashboard can show when the short name or the GSTIN is missing."""
	short = (frappe.db.get_value("Business", doc.business_id, "short_name") or "").strip().upper()
	if not SHORT_NAME_RE.fullmatch(short):
		frappe.throw(
			_("Set the business short name first (2 to 6 capital letters or digits)"),
			title=_("Short name missing"),
		)
	lookup = _lookup(doc)
	gstin = (doc.get("gstin") or doc.get("taxpayer_gstin") or lookup.get("gstin") or "").strip().upper()
	if len(gstin) != 15:
		frappe.throw(_("Set the GSTIN first"), title=_("GSTIN missing"))
	kind = doc.get("notice_type") if doc.get("notice_type") in ("DRC", "ASMT") else "OTH"
	issued = lookup.get("issue_date") or doc.get("notice_issue_date")
	try:
		day = getdate(issued) if issued else getdate(today())
	except Exception:
		day = getdate(today())
	return short, gstin[-3:], kind, _fy(day)


def next_case_name(doc):
	"""VCLB-1ZE-DRC-25-26-001. The number counts per short name + GSTIN part + year, shared by all
	types (getseries locks its counter row, so two promotions never get the same number)."""
	short, gst3, kind, year = case_name_parts(doc)
	while True:
		name = f"{short}-{gst3}-{kind}-{year}-{getseries(f'{short}-{gst3}-{year}-', 3)}"
		if not frappe.db.exists("Notice", name):
			return name


@frappe.whitelist(methods=["POST"])
def promote_notice(temporary):
	"""No existing case: keep the upload as a new case and give it its case name, e.g.
	VCLB-1ZE-DRC-25-26-001. Returns {"notice": the new name, "renamed_from": the upload's name}.
	Refused, leaving the upload temporary, when the business has no short name or there is no GSTIN.
	Use the returned name for Manual Sync and everything after."""
	frappe.db.sql("SELECT name FROM `tabNotice` WHERE name = %s FOR UPDATE", temporary)
	temp = _temporary(temporary)
	old = temp.name
	new = next_case_name(temp)
	frappe.rename_doc("Notice", old, new, force=True, show_alert=False)
	_move_usage_rows(old, new)
	frappe.db.set_value("Payment", {"notice": old}, "notice", new, update_modified=False)
	temp = frappe.get_doc("Notice", new)
	temp.is_temporary = 0
	temp.save()  # notification_events announces it as a new notice now
	return {"notice": temp.name, "renamed_from": old}


@frappe.whitelist(methods=["POST"])
def discard_temporary_notice(temporary):
	"""The upload is not a notice (or the user cancelled): delete it and its files."""
	temp = _temporary(temporary)
	frappe.delete_doc("Notice", temp.name, ignore_permissions=True)
	return {"deleted": temp.name}


# ---------------------------------------------------------------------------
# Daily clean-up (hooks.py)
# ---------------------------------------------------------------------------
def delete_stale_temporary_notices(days=TEMPORARY_DAYS):
	"""Delete temporary Notices older than 7 days, with their files."""
	if not frappe.db.has_column("Notice", "is_temporary"):
		return 0
	cutoff = add_days(now_datetime(), -cint(days))
	names = frappe.get_all("Notice", filters={"is_temporary": 1, "creation": ["<", cutoff]}, pluck="name")
	deleted = 0
	for name in names:
		try:
			frappe.delete_doc("Notice", name, ignore_permissions=True, force=True)
			frappe.db.commit()
			deleted += 1
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="Temporary notice clean-up failed", message=f"{name}\n{frappe.get_traceback()}"
			)
	return deleted
