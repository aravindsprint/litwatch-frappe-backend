# apps/litwatch/litwatch/api/lists.py
"""
Server-side sorting, filtering and paging for the list pages.

    GET /api/method/litwatch.api.lists.get_list?resource=<resource>&...
    GET /api/method/litwatch.api.lists.get_filter_options?resource=<resource>[&search=ac&limit=20]

resource          DocType            page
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

Response: {"data": [...], "total_count": N, "page": 1, "page_size": 25}
total_count counts only the rows that match the filters.

The rows are limited to the caller's businesses (X-LitWatch-GST-User, litwatch/scope.py).
"""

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
# Helpers
# ---------------------------------------------------------------------------
def _resource(resource):
	conf = RESOURCES.get(str(resource or "").strip().lower())
	if not conf:
		frappe.throw(_("resource must be one of {0}").format(", ".join(RESOURCES)))
	if not frappe.has_permission(conf["doctype"], "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return conf


def _values(value):
	"""'a,b' or ['a', 'b'] -> ['a', 'b']."""
	if value is None:
		return []
	if isinstance(value, (list, tuple)):
		items = value
	else:
		items = str(value).split(",")
	return [str(v).strip() for v in items if str(v).strip()]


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


def _filters(conf, search=None, date_from=None, date_to=None, amount_min=None, amount_max=None, **params):
	doctype = conf["doctype"]
	filters = []
	allowed = _scope_filter(conf)
	if allowed:
		filters.append(allowed)

	for param, column in conf["filters"].items():
		wanted = _values(params.get(param))
		if wanted:
			filters.append([column, "in", wanted] if len(wanted) > 1 else [column, "=", wanted[0]])

	column = conf.get("date")
	if column and (date_from or date_to):
		dt = _is_datetime(doctype, column)
		if date_from:
			start = getdate(date_from)
			filters.append([column, ">=", f"{start} 00:00:00" if dt else start])
		if date_to:
			end = getdate(date_to)
			filters.append([column, "<=", f"{end} 23:59:59" if dt else end])
		if date_from and date_to and getdate(date_from) > getdate(date_to):
			frappe.throw(_("date_from must not be after date_to"))

	column = conf.get("amount")
	if column:
		if amount_min not in (None, ""):
			filters.append([column, ">=", flt(amount_min)])
		if amount_max not in (None, ""):
			filters.append([column, "<=", flt(amount_max)])
	elif amount_min not in (None, "") or amount_max not in (None, ""):
		frappe.throw(_("amount_min / amount_max are not available for this list"))

	or_filters = None
	text = str(search or "").strip()
	if text:
		like = f"%{text}%"
		or_filters = [[f, "like", like] for f in conf["search"]]
		if conf.get("gstin_search"):  # clients: a GSTIN of the business
			owners = frappe.get_all(
				"GSTIN", filters={"name": ["like", like]}, pluck="business_id", limit_page_length=0
			)
			owners = [str(o) for o in owners if o]
			if owners:
				or_filters.append(["name", "in", owners])
	return filters, or_filters


def _order(conf, sort_by=None, sort_order=None):
	sort_by = str(sort_by or "").strip() or conf["default_sort"][0]
	if sort_by not in conf["sort"]:
		frappe.throw(_("sort_by must be one of {0}").format(", ".join(conf["sort"])))
	direction = str(sort_order or "").strip().lower() or (
		conf["default_sort"][1] if sort_by == conf["default_sort"][0] else "asc"
	)
	if direction not in ("asc", "desc"):
		frappe.throw(_("sort_order must be asc or desc"))
	column = conf["sort"][sort_by]
	# name is the tiebreaker, so no row repeats or goes missing between pages
	return sort_by, column, direction, f"{column} {direction}, name {direction}"


def _paging(page=None, page_size=None):
	page = max(cint(page) or 1, 1)
	size = cint(page_size) or DEFAULT_PAGE_SIZE
	size = min(max(size, 1), MAX_PAGE_SIZE)
	return page, size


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


def _decorate(resource, rows):
	"""Extra columns that live on other tables."""
	if not rows:
		return rows
	if resource == "clients":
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
	elif resource == "users":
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
	for r in rows:
		for k, v in list(r.items()):
			if hasattr(v, "isoformat"):
				r[k] = str(v)
	return rows


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_list(
	resource=None,
	sort_by=None,
	sort_order=None,
	page=1,
	page_size=DEFAULT_PAGE_SIZE,
	search=None,
	date_from=None,
	date_to=None,
	status=None,
	type=None,
	client=None,
	user=None,
	action=None,
	amount_min=None,
	amount_max=None,
):
	"""One page of a list, sorted and filtered on the server.

	{"data": [...], "total_count": N, "page": P, "page_size": S, "sort_by": ..., "sort_order": ...}"""
	conf = _resource(resource)
	resource = str(resource).strip().lower()
	params = {"status": status, "type": type, "client": client, "user": user, "action": action}
	unknown = [p for p, v in params.items() if _values(v) and p not in conf["filters"]]
	if unknown:
		frappe.throw(_("Filter {0} is not available for {1}").format(", ".join(unknown), resource))

	filters, or_filters = _filters(conf, search, date_from, date_to, amount_min, amount_max, **params)
	sort_key, column, direction, order_by = _order(conf, sort_by, sort_order)
	page, size = _paging(page, page_size)
	start = (page - 1) * size

	total = _count(conf["doctype"], filters, or_filters)
	if start >= total:
		rows = []
	elif resource == "users" and column == "last_login":
		rows = _user_page(conf, filters, or_filters, direction, start, size)
	else:
		rows = frappe.get_list(
			conf["doctype"],
			filters=filters,
			or_filters=or_filters,
			fields=conf["fields"],
			order_by=order_by,
			start=start,
			page_length=size,
		)

	return {
		"data": _decorate(resource, rows),
		"total_count": total,
		"page": page,
		"page_size": size,
		"sort_by": sort_key,
		"sort_order": direction,
	}


@frappe.whitelist(methods=["GET"])
def get_filter_options(resource=None, search=None, limit=20):
	"""Values for the filter dropdowns of a list.

	{"status": ["pending", "filed"], "type": [...], "client": [{"id", "name"}], "user": [{"id", "name"}]}
	search / limit narrow the client and user lists (and the distinct-value lists)."""
	conf = _resource(resource)
	limit = min(max(cint(limit) or 20, 1), 200)
	text = str(search or "").strip()
	allowed = _scope_filter(conf)
	base = [allowed] if allowed else []
	out = {}

	for param, how in conf.get("options", {}).items():
		if how == "client":
			filters = []
			businesses = scope.get_scope()
			if businesses is not None:
				filters.append(["name", "in", list(businesses) or ["__none__"]])
			or_filters = (
				[["business_name", "like", f"%{text}%"], ["name", "like", f"%{text}%"]] if text else None
			)
			out[param] = [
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
			if kind == "user":
				names = (
					dict(
						frappe.get_all(
							"User",
							filters={"name": ["in", values]},
							fields=["name", "full_name"],
							as_list=True,
						)
					)
					if values
					else {}
				)
				out[param] = [{"id": v, "name": names.get(v) or v} for v in values]
			else:
				out[param] = values
	return out
