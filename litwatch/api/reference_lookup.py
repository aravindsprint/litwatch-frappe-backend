# apps/litwatch/litwatch/api/reference_lookup.py
"""
Reference lookup: the Frappe side of the upload flow (Litwatch API POST /notices/reference-lookup/).

The dashboard creates a temporary Notice (is_temporary = 1) with the uploaded PDFs, asks the
Litwatch API for its reference number, then:

    GET  /api/method/litwatch.api.reference_lookup.find_matching_notices
         ?reference_number=ZD330925101637D&reference_form=DRC-01A&client_key=34[&exclude=TMP-...]
    POST /api/method/litwatch.api.reference_lookup.adopt_temporary_notice   {temporary, target}
         a match was found: move its files and their proceeding_documents entries to the match,
         then delete the temporary Notice (all in one transaction)
    POST /api/method/litwatch.api.reference_lookup.promote_notice           {temporary}
         no match: keep it as a new case (is_temporary = 0; a TMP- name gets the normal series)
    POST /api/method/litwatch.api.reference_lookup.discard_temporary_notice {temporary}
         the upload is not a notice: delete it

Temporary Notices are hidden from every notice list and count (litwatch/scope.py) and send no
notifications; a daily job deletes the ones left for more than 7 days (delete_stale_temporary_notices).
"""

import copy
import json

import frappe
from frappe import _
from frappe.model.naming import make_autoname
from frappe.utils import add_days, cint, now_datetime

from litwatch import scope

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
def find_matching_notices(reference_number, reference_form, client_key, exclude=None):
	"""Existing cases of this Business with this reference: {"field", "matches": [{name, ...}]}.
	Several matches = the same notice was entered twice: let the user pick."""
	field = REFERENCE_FIELDS.get(str(reference_form or "").strip().upper())
	if not field:
		frappe.throw(_("reference_form must be DRC-01A or DRC-01"))
	reference_number = str(reference_number or "").strip()
	if not reference_number:
		frappe.throw(_("reference_number is required"))
	from litwatch.api.notices import _resolve_business

	business_id = _resolve_business(client_key)
	scope.check_business(business_id)
	filters = [
		[field, "=", reference_number],
		["business_id", "=", business_id],
		*scope.notice_exclusion_filters(),
	]
	if exclude:
		filters.append(["name", "!=", exclude])
	rows = frappe.get_all(
		"Notice",
		filters=filters,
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
	return {"field": field, "matches": rows}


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


def _case_name(doc):
	"""A temporary name (another series, e.g. TMP-) gets the usual Notice series; None when the name
	is already in it."""
	series = frappe.get_meta("Notice").get_field("naming_series")
	default = ((series.default if series else None) or "DRC-.YYYY.-").strip()
	fixed = default.split(".")[0]  # e.g. "DRC-": the usual names start with it, whatever the year
	if fixed and doc.name.startswith(fixed):
		return None
	if "#" not in default:
		default = default.rstrip(".") + ".#####"
	return make_autoname(default, "Notice")


@frappe.whitelist(methods=["POST"])
def promote_notice(temporary):
	"""No existing case: keep the upload as a new case. Returns {"notice": its (new) name}.
	Promote before sending it to Manual Sync."""
	temp = _temporary(temporary)
	old = temp.name
	new = _case_name(temp)
	if new and new != old:
		frappe.rename_doc("Notice", old, new, force=True, show_alert=False)
		_move_usage_rows(old, new)
		frappe.db.set_value("Payment", {"notice": old}, "notice", new, update_modified=False)
		temp = frappe.get_doc("Notice", new)
	temp.is_temporary = 0
	temp.save()  # notification_events announces it as a new notice now
	return {"notice": temp.name, "renamed_from": old if temp.name != old else None}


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
