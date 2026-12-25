# apps/litwatch/litwatch/api/lists.py
"""
Server-side sorting, filtering and paging for the list pages.

    GET /api/method/litwatch.api.lists.get_list?resource=<resource>&...
    GET /api/method/litwatch.api.lists.get_filter_options?resource=<resource>[&search=ac&limit=20]

resource          DocType            page
  notices         Notice             Notice Register, Command Hub (client required; summary of due buckets)
  payments        Payment            Payment Register (summary of paid / balance)
  sync-runs       GST Sync Log       Portal Sync retrieval log
  returns         Filing             Returns / filings
  reports         Report Request     Reports (of one client: client=<Business ID>)
  clients         Business           Clients
  ai-usage        AI Usage Log       AI usage
  documents       Client Document    Documents
  users           GST User           Users
  activity-logs   Audit Log          Activity log

Query params (all optional):
  sort_by, sort_order   sort_by from the resource's allowlist (RESOURCES[...]["sort"]); asc | desc
  page, page_size       page from 1; page_size default 25, max 500
  search                text search over the resource's search fields
  date_from, date_to    YYYY-MM-DD, on the resource's date field
  status, type, client, user
                        page filters; several values comma-separated (status=pending,filed)
  amount_min, amount_max
                        number range, where the resource has one (ai-usage: credits)

Response: {"data": [...], "total_count": N, "page": 1, "page_size": 25, "sort_by": ..., "sort_order": ...}
(+ "summary" for notices and payments). Errors: 417 for a bad resource / param / value, 401 signed out,
403 no access. Several values of one filter match any of them; different filters combine with AND.
total_count counts only the rows that match the filters.

The rows are limited to the caller's businesses (X-LitWatch-GST-User, litwatch/scope.py).
"""

import re
from datetime import date, datetime
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from litwatch import scope

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 500

# Per resource:
#   doctype      the DocType listed
#   fields       columns returned in "data"
#   sort         sort_by value -> column (or SQL expression of this table's columns)
#   default_sort (sort_by, sort_order) when none is given
#   search       columns matched by search (LIKE %text%)
#   date         column date_from / date_to apply to
#   filters      filter param -> column
#   amount       column amount_min / amount_max apply to
#   business     column holding the Business ID, used to keep rows to the caller's businesses
#   options      dropdown param -> how get_filter_options builds it:
#                  ("select", column)    the column's Select options
#                  ("distinct", column)  the values present in the caller's rows
#                  "client"              the caller's businesses {id, name}
#                  ("user", column)      the users present in the caller's rows {id, name}
RESOURCES = {
	# SQL handlers (litwatch/api/list_sql.py): "filters" and "sort" are the allowlists
	"notices": {
		"doctype": "Notice",
		"handler": "litwatch.api.list_sql.notices",
		"options_handler": "litwatch.api.list_sql.notice_options",
		"sort": {"issue_date": "list_issue_date", "due_date": "list_due_date"},
		"default_sort": ("issue_date", "desc"),
		"filters": {"client": None, "gstin": None, "fy": None, "type": None, "due": None},
	},
	"payments": {
		"doctype": "Payment",
		"handler": "litwatch.api.list_sql.payments",
		"options_handler": "litwatch.api.list_sql.payment_options",
		"sort": {"payment_date": None, "amount_paid": None, "balance": None},
		"default_sort": ("payment_date", "desc"),
		"filters": {"client": None, "gstin": None, "fy": None, "type": None, "status": None},
	},
	"sync-runs": {
		"doctype": "GST Sync Log",
		"handler": "litwatch.api.list_sql.sync_runs",
		"options_handler": "litwatch.api.list_sql.sync_run_options",
		"sort": {"time": None},
		"default_sort": ("time", "desc"),
		"filters": {"outcome": None, "trigger": None, "gstin": None},
	},
	"returns": {
		"doctype": "Filing",
		"fields": [
			"name",
			"filing_id",
			"client",
			"notice",
			"filing_type",
			"status",
			"reply_status",
			"arn",
			"filed_date",
			"filed_by",
			"matter_closed",
			"creation",
			"modified",
		],
		"sort": {
			"filing_date": "filed_date",
			"filed_date": "filed_date",
			"status": "status",
			"type": "filing_type",
			"client": "client",
			"created": "creation",
			"modified": "modified",
		},
		"default_sort": ("filing_date", "desc"),
		"search": ["filing_id", "notice", "arn", "filing_type", "client"],
		"date": "filed_date",
		"filters": {"status": "status", "type": "filing_type", "client": "client", "user": "filed_by"},
		"business": "client",
		"options": {
			"status": ("select", "status"),
			"type": ("distinct", "filing_type"),
			"client": "client",
		},
	},
	"reports": {
		"doctype": "Report Request",
		"fields": [
			"name",
			"report_type",
			"client",
			"date_from",
			"date_to",
			"report_format",
			"status",
			"download_url",
			"requested_by",
			"error",
			"creation",
			"modified",
		],
		"sort": {
			"report_type": "report_type",
			"type": "report_type",
			"fetched_date": "modified",
			"created": "creation",
			"status": "status",
		},
		"default_sort": ("created", "desc"),
		"search": ["report_type", "name"],
		"date": "creation",
		"filters": {"status": "status", "type": "report_type", "client": "client", "user": "requested_by"},
		"business": "client",
		"options": {
			"status": ("select", "status"),
			"type": ("select", "report_type"),
			"client": "client",
			"user": ("user", "requested_by"),
		},
	},
	"clients": {
		"doctype": "Business",
		"fields": [
			"name",
			"business_name",
			"short_name",
			"pan",
			"sector",
			"status",
			"approval_status",
			"onboarding_stage",
			"firm_profile",
			"creation",
			"modified",
		],
		"sort": {
			"name": "business_name",
			"created": "creation",
			"created_date": "creation",
			"status": "status",
			"modified": "modified",
		},
		"default_sort": ("name", "asc"),
		"search": ["business_name", "short_name", "pan", "name"],
		"gstin_search": True,  # search also matches the business's GSTINs
		"date": "creation",
		"filters": {"status": "status", "type": "sector", "client": "name"},
		"business": "name",
		"options": {
			"status": ("select", "status"),
			"type": ("distinct", "sector"),
			"client": "client",
		},
	},
	"ai-usage": {
		"doctype": "AI Usage Log",
		"fields": [
			"name",
			"creation",
			"log_date",
			"action",
			"credits",
			"status",
			"source",
			"user",
			"gst_user",
			"business_id",
			"gstin",
			"notice",
			"model",
			"input_tokens",
			"output_tokens",
			"total_tokens",
			"duration_ms",
			"error",
		],
		"sort": {
			"date": "creation",
			"user": "user",
			"tokens": "total_tokens",
			"input_tokens": "input_tokens",
			"output_tokens": "output_tokens",
			"cost": "credits",
			"credits": "credits",
			"action": "action",
			"status": "status",
			"duration": "duration_ms",
		},
		"default_sort": ("date", "desc"),
		"search": ["action", "notice", "gstin", "user", "gst_user", "model"],
		"date": "log_date",
		"filters": {"status": "status", "type": "action", "client": "business_id", "user": "user"},
		"amount": "credits",
		"business": "business_id",
		"options": {
			"status": ("select", "status"),
			"type": ("distinct", "action"),
			"client": "client",
			"user": ("user", "user"),
		},
	},
	"documents": {
		"doctype": "Client Document",
		"fields": [
			"name",
			"file_name",
			"file",
			"client",
			"matter",
			"role",
			"document_type",
			"file_size",
			"upload_date",
			"creation",
		],
		"sort": {
			"name": "file_name",
			"uploaded_date": "upload_date",
			"upload_date": "upload_date",
			"type": "document_type",
			"size": "file_size",
		},
		"default_sort": ("uploaded_date", "desc"),
		"search": ["file_name", "matter"],
		"date": "upload_date",
		"filters": {"type": "document_type", "client": "client"},
		"amount": "file_size",
		"business": "client",
		"options": {
			"type": ("select", "document_type"),
			"client": "client",
		},
	},
	"users": {
		"doctype": "GST User",
		"fields": ["name", "user_email_id", "user_name", "user_type", "account_email_sent_on", "creation"],
		"sort": {
			"name": "user_name",
			"role": "user_type",
			"type": "user_type",
			"last_login": "last_login",  # on User: handled by _user_page
			"created": "creation",
		},
		"default_sort": ("name", "asc"),
		"search": ["user_name", "user_email_id"],
		"date": "creation",
		"filters": {"type": "user_type", "user": "name"},
		"options": {"type": ("select", "user_type")},
	},
	"activity-logs": {
		"doctype": "Audit Log",
		"fields": [
			"name",
			"log_time",
			"actor",
			"action",
			"detail",
			"kind",
			"user",
			"client",
			"reference_doctype",
			"reference_name",
		],
		"sort": {
			"timestamp": "log_time",
			"user": "actor",
			"action": "action",
			"type": "kind",
		},
		"default_sort": ("timestamp", "desc"),
		"search": ["action", "actor", "detail", "reference_name"],
		"date": "log_time",
		"filters": {"type": "kind", "client": "client", "user": "user", "action": "action"},
		"business": "client",
		"options": {
			"type": ("select", "kind"),
			"client": "client",
			"user": ("user", "user"),
		},
	},
}


# ---------------------------------------------------------------------------
# Request params
# ---------------------------------------------------------------------------
COMMON_PARAMS = {"sort_by", "sort_order", "page", "page_size", "search", "date_from", "date_to"}
AMOUNT_PARAMS = {"amount_min", "amount_max"}
IGNORED_PARAMS = {"cmd", "resource"}  # plus anything starting with "_" (cache busters)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _check_signed_in():
	if frappe.session.user == "Guest":
		frappe.throw(_("Sign in to see this list"), frappe.AuthenticationError)


def _resource_conf(resource):
	key = str(resource or "").strip().lower()
	conf = RESOURCES.get(key)
	if not conf:
		frappe.throw(_("resource must be one of {0}").format(", ".join(RESOURCES)))
	if not frappe.has_permission(conf["doctype"], "read"):
		frappe.throw(_("Not permitted to read {0}").format(key), frappe.PermissionError)
	return key, conf


def _resource(resource):
	return _resource_conf(resource)[1]


def _values(value):
	"""'a,b' or ['a', 'b'] -> ['a', 'b']; empty -> []."""
	if value is None:
		return []
	items = value if isinstance(value, (list, tuple)) else str(value).split(",")
	return [str(v).strip() for v in items if str(v).strip()]


def _blank(value):
	return value is None or (isinstance(value, str) and not value.strip())


def _int_param(value, name, default):
	if _blank(value):
		return default
	try:
		n = int(str(value).strip())
	except ValueError:
		frappe.throw(_("{0} must be a whole number, not {1}").format(name, value))
	if n < 1:
		frappe.throw(_("{0} must be 1 or more").format(name))
	return n


def _date_param(value, name):
	if _blank(value):
		return None
	value = str(value).strip()
	try:
		if not DATE_RE.match(value):
			raise ValueError
		return getdate(value)
	except Exception:
		frappe.throw(_("{0} must be a date as YYYY-MM-DD, not {1}").format(name, value))


def _paging(page=None, page_size=None):
	page = _int_param(page, "page", 1)
	size = min(_int_param(page_size, "page_size", DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE)
	return page, size


def parse_params(key, conf, params):
	"""The request's params, checked against the resource's allowlist (ValidationError -> HTTP 417)."""
	params = {k: v for k, v in (params or {}).items() if not k.startswith("_") and k not in IGNORED_PARAMS}
	allowed_filters = set(conf["filters"])
	amount_ok = bool(conf.get("amount"))
	unknown = sorted(
		k
		for k, v in params.items()
		if k not in COMMON_PARAMS
		and k not in allowed_filters
		and not (amount_ok and k in AMOUNT_PARAMS)
		and not _blank(v)
	)
	if unknown:
		frappe.throw(
			_("Filter {0} is not available for {1}. Filters: {2}").format(
				", ".join(unknown), key, ", ".join(sorted(allowed_filters)) or "none"
			)
		)
	page, size = _paging(params.get("page"), params.get("page_size"))
	date_from = _date_param(params.get("date_from"), "date_from")
	date_to = _date_param(params.get("date_to"), "date_to")
	if date_from and date_to and date_from > date_to:
		frappe.throw(_("date_from must not be after date_to"))
	amounts = {}
	for k in AMOUNT_PARAMS:
		if amount_ok and not _blank(params.get(k)):
			try:
				amounts[k] = float(str(params[k]).strip())
			except ValueError:
				frappe.throw(_("{0} must be a number, not {1}").format(k, params[k]))
	sort_by = str(params.get("sort_by") or "").strip() or conf["default_sort"][0]
	if sort_by not in conf["sort"]:
		frappe.throw(_("sort_by must be one of {0}, not {1}").format(", ".join(conf["sort"]), sort_by))
	sort_order = str(params.get("sort_order") or "").strip().lower() or (
		conf["default_sort"][1] if sort_by == conf["default_sort"][0] else "asc"
	)
	if sort_order not in ("asc", "desc"):
		frappe.throw(_("sort_order must be asc or desc, not {0}").format(sort_order))
	return frappe._dict(
		page=page,
		page_size=size,
		start=(page - 1) * size,
		search=str(params.get("search") or "").strip(),
		date_from=date_from,
		date_to=date_to,
		filters={k: _values(params.get(k)) for k in allowed_filters if _values(params.get(k))},
		amount_min=amounts.get("amount_min"),
		amount_max=amounts.get("amount_max"),
		sort_by=sort_by,
		sort_order=sort_order,
	)


# ---------------------------------------------------------------------------
# DocType resources (frappe.get_list; scope through the permission query hooks)
# ---------------------------------------------------------------------------
def _is_datetime(doctype, column):
	if column in ("creation", "modified"):
		return True
	field = frappe.get_meta(doctype).get_field(column)
	return bool(field and field.fieldtype == "Datetime")


def _scope_filter(conf):
	"""Filter keeping rows to the caller's businesses, or None when unscoped."""
	column = conf.get("business")
	if not column:
		return None
	allowed = scope.get_scope()
	if allowed is None:
		return None
	return [column, "in", list(allowed) or ["__none__"]]


def _filters(conf, p):
	doctype = conf["doctype"]
	filters = []
	allowed = _scope_filter(conf)
	if allowed:
		filters.append(allowed)
	for param, wanted in p.filters.items():
		column = conf["filters"][param]
		filters.append([column, "in", wanted] if len(wanted) > 1 else [column, "=", wanted[0]])
	column = conf.get("date")
	if column and (p.date_from or p.date_to):
		dt = _is_datetime(doctype, column)
		if p.date_from:
			filters.append([column, ">=", f"{p.date_from} 00:00:00" if dt else p.date_from])
		if p.date_to:
			filters.append([column, "<=", f"{p.date_to} 23:59:59.999999" if dt else p.date_to])
	column = conf.get("amount")
	if column and p.amount_min is not None:
		filters.append([column, ">=", p.amount_min])
	if column and p.amount_max is not None:
		filters.append([column, "<=", p.amount_max])

	or_filters = None
	if p.search:
		like = f"%{p.search}%"
		or_filters = [[f, "like", like] for f in conf["search"]]
		if conf.get("gstin_search"):  # clients: a GSTIN of the business
			owners = frappe.get_all(
				"GSTIN", filters={"name": ["like", like]}, pluck="business_id", limit_page_length=0
			)
			owners = [str(o) for o in owners if o]
			if owners:
				or_filters.append(["name", "in", owners])
	return filters, or_filters


def _count(doctype, filters, or_filters):
	rows = frappe.get_list(doctype, filters=filters, or_filters=or_filters, fields=["count(name) as total"])
	return cint(rows[0].total) if rows else 0


def _user_page(conf, filters, or_filters, direction, start, size):
	"""users sorted by last login, which lives on User."""
	names = frappe.get_list(
		conf["doctype"], filters=filters, or_filters=or_filters, pluck="name", limit_page_length=0
	)
	if not names:
		return []
	order = "DESC" if direction == "desc" else "ASC"
	page = frappe.db.sql(
		f"""SELECT g.name FROM `tabGST User` g LEFT JOIN `tabUser` u ON u.name = g.user_email_id
		WHERE g.name IN %(names)s ORDER BY u.last_login IS NULL, u.last_login {order}, g.name {order}
		LIMIT %(size)s OFFSET %(start)s""",
		{"names": tuple(names), "size": size, "start": start},
		pluck=True,
	)
	rows = frappe.get_all(conf["doctype"], filters={"name": ["in", page]}, fields=conf["fields"])
	by_name = {r.name: r for r in rows}
	return [by_name[n] for n in page if n in by_name]


def clean(value):
	"""Dates as YYYY-MM-DD, date-times as YYYY-MM-DD HH:mm:ss, Decimals as numbers."""
	if isinstance(value, datetime):
		return value.strftime("%Y-%m-%d %H:%M:%S")
	if isinstance(value, date):
		return value.isoformat()
	if isinstance(value, Decimal):
		return float(value)
	return value


def _decorate(resource, rows):
	"""Extra columns that live on other tables."""
	if resource == "clients" and rows:
		gstins = {}
		for g in frappe.get_all(
			"GSTIN",
			filters={"business_id": ["in", [r.name for r in rows]]},
			fields=["name", "business_id"],
			order_by="name asc",
		):
			gstins.setdefault(str(g.business_id), []).append(g.name)
		mine = scope.get_gstin_scope()
		for r in rows:
			r["gstins"] = [g for g in gstins.get(str(r.name), []) if mine is None or g in mine]
			r["name"] = str(r.name)  # Business names are integers: ids are always strings
	elif resource == "users" and rows:
		logins = dict(
			frappe.get_all(
				"User",
				filters={"name": ["in", [r.user_email_id for r in rows if r.user_email_id]]},
				fields=["name", "last_login"],
				as_list=True,
			)
		)
		for r in rows:
			r["last_login"] = logins.get(r.user_email_id)
	elif resource == "ai-usage":
		for r in rows:
			r["tokens"] = cint(r.pop("total_tokens", 0))
	return [{k: clean(v) for k, v in r.items()} for r in rows]


def _doctype_list(key, conf, p):
	filters, or_filters = _filters(conf, p)
	column = conf["sort"][p.sort_by]
	total = _count(conf["doctype"], filters, or_filters)
	if p.start >= total:
		rows = []
	elif key == "users" and column == "last_login":
		rows = _user_page(conf, filters, or_filters, p.sort_order, p.start, p.page_size)
	else:
		rows = frappe.get_list(
			conf["doctype"],
			filters=filters,
			or_filters=or_filters,
			fields=conf["fields"],
			# name is the tiebreaker, so no row repeats or goes missing between pages
			order_by=f"{column} {p.sort_order}, name {p.sort_order}",
			start=p.start,
			page_length=p.page_size,
		)
	return {"data": _decorate(key, rows), "total_count": total}


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"], allow_guest=True)  # signed-out callers get 401, not 403
def get_list(resource=None, **params):
	"""One page of a list, sorted and filtered on the server.

	{"data": [...], "total_count": N, "page": P, "page_size": S, "sort_by": ..., "sort_order": ...,
	 "summary": {...} (notices and payments only)}"""
	_check_signed_in()
	key, conf = _resource_conf(resource)
	p = parse_params(key, conf, params)
	handler = conf.get("handler")
	out = frappe.get_attr(handler)(p) if handler else _doctype_list(key, conf, p)
	result = {
		"data": out["data"],
		"total_count": out["total_count"],
		"page": p.page,
		"page_size": p.page_size,
		"sort_by": p.sort_by,
		"sort_order": p.sort_order,
	}
	if "summary" in out:
		result["summary"] = out["summary"]
	return result


@frappe.whitelist(methods=["GET"], allow_guest=True)  # signed-out callers get 401, not 403
def get_filter_options(resource=None, search=None, limit=20, client=None, **params):
	"""Values for the filter dropdowns of a list. A filter with no choices is left out.

	{"status": ["pending", "filed"], "type": [...], "client": [{"id", "name"}], "user": [{"id", "name"}]}
	search / limit narrow the client, user and open lists; client narrows notices and payments."""
	_check_signed_in()
	_key, conf = _resource_conf(resource)
	limit = min(_int_param(limit, "limit", 20), 200)
	text = str(search or "").strip()
	if conf.get("options_handler"):
		out = frappe.get_attr(conf["options_handler"])(text, limit, client)
		return {k: v for k, v in out.items() if v}

	allowed = _scope_filter(conf)
	base = [allowed] if allowed else []
	out = {}
	for param, how in conf.get("options", {}).items():
		if how == "client":
			out[param] = client_options(text, limit)
			continue
		kind, column = how
		if kind == "select":
			field = frappe.get_meta(conf["doctype"]).get_field(column)
			out[param] = [o for o in (field.options or "").split("\n") if o] if field else []
		elif kind in ("distinct", "user"):
			filters = [*base, [column, "is", "set"]]
			if text:
				filters.append([column, "like", f"%{text}%"])
			values = frappe.get_list(
				conf["doctype"],
				filters=filters,
				fields=[column],
				group_by=column,
				order_by=f"{column} asc",
				page_length=limit,
				pluck=column,
			)
			out[param] = user_options(values) if kind == "user" else values
	return {k: v for k, v in out.items() if v}


def client_options(text=None, limit=20):
	"""The caller's businesses as [{id, name}]."""
	filters = []
	businesses = scope.get_scope()
	if businesses is not None:
		filters.append(["name", "in", list(businesses) or ["__none__"]])
	or_filters = [["business_name", "like", f"%{text}%"], ["name", "like", f"%{text}%"]] if text else None
	return [
		{"id": str(b.name), "name": b.business_name or str(b.name)}
		for b in frappe.get_all(
			"Business",
			filters=filters,
			or_filters=or_filters,
			fields=["name", "business_name"],
			order_by="business_name asc",
			limit_page_length=limit,
		)
	]


def user_options(values):
	names = (
		dict(
			frappe.get_all(
				"User", filters={"name": ["in", values]}, fields=["name", "full_name"], as_list=True
			)
		)
		if values
		else {}
	)
	return [{"id": v, "name": names.get(v) or v} for v in values]
