# apps/litwatch/litwatch/notice_ownership.py
"""Which Business a Notice really belongs to.

A Notice is filed under a Business (business_id) by whoever uploads it. The GSTIN printed on the
notice (taxpayer.gstin, filled by the AI Layer's extraction) can belong to another Business: a PDF
of one client uploaded under another. Scoping by business_id alone then shows that client's notice,
with its demand and legal name, to the wrong tenant (security review, 24 Dec 2026, findings 1 and 8).

Notice.validate calls set_taxpayer_fields():
  taxpayer_gstin     the GSTIN printed on the notice (taxpayer JSON), searchable
  notice_issue_date  the issue date printed on the notice (notice JSON), searchable
  business_mismatch  1 when that GSTIN is registered (GSTIN record) to a different Business than
                     business_id. A request scoped to a GST User never sees such a notice, its
                     payments or its notifications (litwatch/scope.py); firm staff do, and fix it with
                     litwatch.api.notice_admin (move it, or confirm it belongs here).
  gstin              filled from taxpayer_gstin when empty and the GSTIN is this Business's own.

A GSTIN that is not registered anywhere decides nothing: the notice follows its business_id.
"""

import json
import re

import frappe
from frappe.utils import getdate

GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z0-9]{10}[0-9A-Z]Z[0-9A-Z]$")
FIELDS = ("taxpayer_gstin", "notice_issue_date", "business_mismatch")


def _json(value):
	if isinstance(value, dict):
		return value
	if not value:
		return {}
	try:
		data = json.loads(value)
	except (TypeError, ValueError):
		return {}
	return data if isinstance(data, dict) else {}


def clean_gstin(value):
	value = re.sub(r"\s+", "", str(value or "")).upper()
	return value if GSTIN_RE.match(value) else None


def taxpayer_gstin_of(doc):
	"""The GSTIN printed on the notice, else the Notice's own gstin field."""
	return clean_gstin(_json(doc.get("taxpayer")).get("gstin")) or clean_gstin(doc.get("gstin"))


def issue_date_of(doc):
	value = _json(doc.get("notice")).get("issue_date")
	if not value:
		return None
	try:
		return getdate(value)
	except Exception:
		return None


def registered_business(gstin):
	if not gstin:
		return None
	owner = frappe.db.get_value("GSTIN", gstin, "business_id")
	return str(owner) if owner else None


def mismatch_of(business_id, taxpayer_gstin, gstin=None, confirmed=False):
	"""1 when a GSTIN on the notice is registered to another Business than business_id."""
	if confirmed or not business_id:
		return 0
	for value in {taxpayer_gstin, clean_gstin(gstin)}:
		owner = registered_business(value)
		if owner and owner != str(business_id):
			return 1
	return 0


def compute(doc):
	"""{field: value} for the fields this module keeps, plus gstin when it should be filled."""
	meta = frappe.get_meta("Notice")
	tp = taxpayer_gstin_of(doc)
	out = {}
	if meta.has_field("taxpayer_gstin"):
		out["taxpayer_gstin"] = tp
	if meta.has_field("notice_issue_date"):
		out["notice_issue_date"] = issue_date_of(doc)
	if meta.has_field("business_mismatch"):
		out["business_mismatch"] = mismatch_of(
			doc.get("business_id"), tp, doc.get("gstin"), bool(doc.get("ownership_confirmed"))
		)
	if (
		not doc.get("gstin")
		and tp
		and doc.get("business_id")
		and registered_business(tp) == str(doc.business_id)
	):
		out["gstin"] = tp
	return out


def set_taxpayer_fields(doc):
	for field, value in compute(doc).items():
		doc.set(field, value)
