# apps/litwatch/litwatch/api/filters.py
"""
Choices for the filter dropdowns on the notice pages, each with a count, plus one light call
with the facts of every notice in view (for filtering lists without loading the full register).

GET litwatch.api.filters.get_filter_businesses?source=notices|payments
GET litwatch.api.filters.get_filter_gstins?scope=<client key>&source=
GET litwatch.api.filters.get_filter_fys?scope=<client key>|portfolio&source=
GET litwatch.api.filters.get_filter_notice_types?scope=<client key>|portfolio&source=
GET litwatch.api.filters.get_notice_facts?scope=<client key>|portfolio

The same, one call per source and scope (no source / scope params):
  notices   get_notice_businesses, get_notice_gstins?client_key=, get_notice_fys?client_key=,
            get_portfolio_notice_fys, get_notice_types?client_key=, get_portfolio_notice_types
  payments  get_payment_businesses, get_payment_gstins?client_key=, get_payment_fys?client_key=,
            get_portfolio_payment_fys, get_payment_notice_types?client_key=, get_portfolio_payment_notice_types
And every dropdown of a page in one call: get_page_filters?page=<page>&scope=<client key>|portfolio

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


def _client(client_key):
	"""A client key for the one-business calls (portfolio is refused there)."""
	if not str(client_key or "").strip():
		frappe.throw(_("client_key is required"))
	return _scope_key(client_key, allow_portfolio=False)


def _fy_key(fy):
	try:
		return int(fy[:4])
	except (TypeError, ValueError):
		return 0


def _business_options(counts):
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


def _gstin_options(counts, business_id):
	if not counts:
		return []
	from litwatch.api.dashboard import GST_STATES

	states = dict(frappe.get_all("GSTIN", filters={"name": ["in", list(counts)]}, fields=["name", "state"], as_list=True))
	return [
		{"value": g, "state": states.get(g) or GST_STATES.get(g[:2]), "client_key": business_id, "count": counts[g]}
		for g in sorted(counts)
	]


def _fy_options(rows, source):
	if source == "notices":
		counts = _count(fy for r in rows for fy in r.fys)
	else:
		counts = _count(r.fy for r in rows)
	return [{"value": fy, "count": counts[fy]} for fy in sorted(counts, key=_fy_key, reverse=True)]


def _type_options(rows):
	counts = _count(r.notice_type for r in rows)
	return [{"value": t, "count": n} for t, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


@frappe.whitelist(methods=["GET"])
def get_filter_businesses(source=None):
	"""[{value: client key, label: short name (or full name), count}], every business in view, by label."""
	source = _source(source)
	return _business_options(_count(r.client_key for r in _records(source)))


@frappe.whitelist(methods=["GET"])
def get_filter_gstins(scope=None, source=None):
	"""[{value: GSTIN, state, client_key, count}] for one business (no portfolio), by GSTIN."""
	source = _source(source)
	business_id = _scope_key(scope, allow_portfolio=False)
	return _gstin_options(_count(r.gstin for r in _records(source, business_id)), business_id)


@frappe.whitelist(methods=["GET"])
def get_filter_fys(scope=None, source=None):
	"""[{value: "2024-25", count}], newest first. A notice covering several FYs counts under each."""
	source = _source(source)
	return _fy_options(_records(source, _scope_key(scope)), source)


@frappe.whitelist(methods=["GET"])
def get_filter_notice_types(scope=None, source=None):
	"""[{value: "DRC-01A", count}], most used first."""
	source = _source(source)
	return _type_options(_records(source, _scope_key(scope)))


@frappe.whitelist(methods=["GET"])
def get_notice_facts(scope=None):
	"""[{id, client_key, gstin, fy, fys, notice_type, has_documents}] for every notice in view:
	what a page needs to filter its list without loading the full notice register."""
	_source("notices")
	return [
		{k: r[k] for k in ("id", "client_key", "gstin", "fy", "fys", "notice_type", "has_documents")}
		for r in sorted(_records("notices", _scope_key(scope)), key=lambda r: r.id, reverse=True)
	]


# ---------------------------------------------------------------------------
# One call per source and scope (no source / scope=portfolio params), and one call per page
# ---------------------------------------------------------------------------
# Notices
@frappe.whitelist(methods=["GET"])
def get_notice_businesses():
	"""Business dropdown, counted from notices (Portfolio View)."""
	return get_filter_businesses(source="notices")


@frappe.whitelist(methods=["GET"])
def get_notice_gstins(client_key=None):
	"""GSTIN dropdown for one business, counted from notices."""
	return get_filter_gstins(scope=_client(client_key), source="notices")


@frappe.whitelist(methods=["GET"])
def get_notice_fys(client_key=None):
	"""FY dropdown for one business, counted from notices."""
	return get_filter_fys(scope=_client(client_key), source="notices")


@frappe.whitelist(methods=["GET"])
def get_portfolio_notice_fys():
	"""FY dropdown for every business in view, counted from notices."""
	return get_filter_fys(scope="portfolio", source="notices")


@frappe.whitelist(methods=["GET"])
def get_notice_types(client_key=None):
	"""Notice type dropdown for one business, counted from notices."""
	return get_filter_notice_types(scope=_client(client_key), source="notices")


@frappe.whitelist(methods=["GET"])
def get_portfolio_notice_types():
	"""Notice type dropdown for every business in view, counted from notices."""
	return get_filter_notice_types(scope="portfolio", source="notices")


# Payments
@frappe.whitelist(methods=["GET"])
def get_payment_businesses():
	"""Business dropdown, counted from payments (Portfolio View)."""
	return get_filter_businesses(source="payments")


@frappe.whitelist(methods=["GET"])
def get_payment_gstins(client_key=None):
	"""GSTIN dropdown for one business, counted from payments."""
	return get_filter_gstins(scope=_client(client_key), source="payments")


@frappe.whitelist(methods=["GET"])
def get_payment_fys(client_key=None):
	"""FY dropdown for one business, counted from payments."""
	return get_filter_fys(scope=_client(client_key), source="payments")


@frappe.whitelist(methods=["GET"])
def get_portfolio_payment_fys():
	"""FY dropdown for every business in view, counted from payments."""
	return get_filter_fys(scope="portfolio", source="payments")


@frappe.whitelist(methods=["GET"])
def get_payment_notice_types(client_key=None):
	"""Notice type dropdown for one business, counted from payments' linked notices."""
	return get_filter_notice_types(scope=_client(client_key), source="payments")


@frappe.whitelist(methods=["GET"])
def get_portfolio_payment_notice_types():
	"""Notice type dropdown for every business in view, counted from payments' linked notices."""
	return get_filter_notice_types(scope="portfolio", source="payments")


# Pages: every dropdown a page shows, in one call
PAGES = {
	"notice_register": "notices",
	"deadline_tracker": "notices",
	"command_hub": "notices",
	"filing_ack": "notices",
	"documents": "notices",
	"payment_register": "payments",
}


@frappe.whitelist(methods=["GET"])
def get_page_filters(page=None, scope=None):
	"""
	All dropdowns of one page at once.
	  page   notice_register | deadline_tracker | command_hub | filing_ack | documents | payment_register
	  scope  a client key, or portfolio
	Returns {page, source, scope, businesses (portfolio only), gstins (one business only), fys, notice_types}.
	"""
	page = str(page or "").strip().lower()
	if page not in PAGES:
		frappe.throw(_("page must be one of: {0}").format(", ".join(PAGES)))
	source = _source(PAGES[page])
	business_id = _scope_key(scope)
	rows = _records(source)  # read once, counted four ways
	in_view = rows if business_id is None else [r for r in rows if r.client_key == business_id]
	out = {"page": page, "source": source, "scope": "portfolio" if business_id is None else business_id}
	if business_id is None:
		out["businesses"] = _business_options(_count(r.client_key for r in rows))
	else:
		out["gstins"] = _gstin_options(_count(r.gstin for r in in_view), business_id)
	out["fys"] = _fy_options(in_view, source)
	out["notice_types"] = _type_options(in_view)
	return out
