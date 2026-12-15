# apps/litwatch/litwatch/api/filters.py
"""
Choices for the filter dropdowns on the notice pages, each with a count, plus one light call
with the facts of every notice in view (for filtering lists without loading the full register).

GET litwatch.api.filters.get_filter_businesses?source=notices|payments
GET litwatch.api.filters.get_filter_gstins?scope=<client key>&source=
GET litwatch.api.filters.get_filter_fys?scope=<client key>|portfolio&source=
GET litwatch.api.filters.get_filter_notice_types?scope=<client key>|portfolio&source=
GET litwatch.api.filters.get_notice_facts?scope=<client key>|portfolio

Rules (litwatch/notice_facts.py works out each record's business, GSTIN, FY and type):
- Only the records the caller may see (litwatch/scope.py, same as the Resource API lists).
- Only values with at least one record; count = records of that source.
- A record counts under the business that owns its GSTIN.
- A notice that covers several FYs counts under each of them.
- source=payments, notice type: the type of the linked notice; payments with no linked notice
  (or a notice with no known type) are left out, so those counts can add up to less than the total.
"""

import frappe
from frappe import _

from litwatch import notice_facts as nf
from litwatch import scope as sc

SOURCES = ("notices", "payments")


def _source(source):
	source = str(source or "notices").strip().lower()
	if source not in SOURCES:
		frappe.throw(_("source must be notices or payments"))
	doctype = "Notice" if source == "notices" else "Payment"
	if not frappe.has_permission(doctype, "read"):
		frappe.throw(_("Not permitted to read {0}").format(doctype), frappe.PermissionError)
	return source


def _scope_key(scope, allow_portfolio=True):
	"""None for portfolio, else the Business ID (checked against the caller's scope)."""
	scope = str(scope or "").strip()
	if not scope:
		frappe.throw(_("scope is required: a client key or portfolio"))
	if scope.lower() == "portfolio":
		if not allow_portfolio:
			frappe.throw(_("scope must be a client key here, not portfolio"))
		return None
	from litwatch.api.notices import _resolve_business

	business_id = _resolve_business(scope)
	sc.check_business(business_id)
	return business_id


def _records(source, business_id=None):
	"""The facts of every visible notice or payment, limited to one business when given."""
	if source == "notices":
		rows = nf.notice_facts(sc.notice_query() or "1=1")
	else:
		rows = nf.payment_facts(sc.payment_query() or "1=1")
	if business_id is not None:
		rows = [r for r in rows if r.client_key == business_id]
	return rows


def _count(values):
	out = {}
	for v in values:
		if v:
			out[v] = out.get(v, 0) + 1
	return out


def _fy_key(fy):
	try:
		return int(fy[:4])
	except (TypeError, ValueError):
		return 0


@frappe.whitelist(methods=["GET"])
def get_filter_businesses(source=None):
	"""[{value: client key, label: short name (or full name), count}], every business in view, by label."""
	source = _source(source)
	counts = _count(r.client_key for r in _records(source))
	if not counts:
		return []
	names = {
		str(b.name): b for b in frappe.get_all(
			"Business", filters={"name": ["in", list(counts)]}, fields=["name", "business_name", "short_name"])
	}
	out = [
		{"value": key, "label": (names[key].short_name or names[key].business_name or key), "count": n}
		for key, n in counts.items() if key in names
	]
	return sorted(out, key=lambda r: str(r["label"]).lower())


@frappe.whitelist(methods=["GET"])
def get_filter_gstins(scope=None, source=None):
	"""[{value: GSTIN, state, client_key, count}] for one business (no portfolio), by GSTIN."""
	source = _source(source)
	business_id = _scope_key(scope, allow_portfolio=False)
	counts = _count(r.gstin for r in _records(source, business_id))
	if not counts:
		return []
	from litwatch.api.dashboard import GST_STATES

	states = dict(frappe.get_all("GSTIN", filters={"name": ["in", list(counts)]}, fields=["name", "state"], as_list=True))
	return [
		{"value": g, "state": states.get(g) or GST_STATES.get(g[:2]), "client_key": business_id, "count": counts[g]}
		for g in sorted(counts)
	]


@frappe.whitelist(methods=["GET"])
def get_filter_fys(scope=None, source=None):
	"""[{value: "2024-25", count}], newest first. A notice covering several FYs counts under each."""
	source = _source(source)
	rows = _records(source, _scope_key(scope))
	if source == "notices":
		counts = _count(fy for r in rows for fy in r.fys)
	else:
		counts = _count(r.fy for r in rows)
	return [{"value": fy, "count": counts[fy]} for fy in sorted(counts, key=_fy_key, reverse=True)]


@frappe.whitelist(methods=["GET"])
def get_filter_notice_types(scope=None, source=None):
	"""[{value: "DRC-01A", count}], most used first."""
	source = _source(source)
	counts = _count(r.notice_type for r in _records(source, _scope_key(scope)))
	return [{"value": t, "count": n} for t, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


@frappe.whitelist(methods=["GET"])
def get_notice_facts(scope=None):
	"""[{id, client_key, gstin, fy, fys, notice_type, has_documents}] for every notice in view:
	what a page needs to filter its list without loading the full notice register."""
	_source("notices")
	return [
		{k: r[k] for k in ("id", "client_key", "gstin", "fy", "fys", "notice_type", "has_documents")}
		for r in sorted(_records("notices", _scope_key(scope)), key=lambda r: r.id, reverse=True)
	]
