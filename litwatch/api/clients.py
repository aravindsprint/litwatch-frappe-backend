# apps/litwatch/litwatch/api/clients.py
"""
Client APIs used by the frontend (roster, create, active client, onboarding
pipeline). They now run on the Business doctype: a "client" is a Business and
its "key" is the Business ID. GST registrations come from the GSTIN doctype.
Endpoint paths and response shapes are unchanged.
"""

import frappe
from frappe import _
from frappe.utils import add_months, get_first_day, get_last_day, getdate, nowdate

from litwatch import scope
from litwatch.api.business import new_business, onboarding_stages
from litwatch.gstin_status import effective_consent


def _request_params():
	"""JSON body + form_dict + query string (first non-empty wins in that order)."""
	body = {}
	if frappe.request and frappe.request.data:
		try:
			body = frappe.request.get_json(silent=True) or {}
		except Exception:
			body = {}
	fd = dict(frappe.form_dict or {})
	qs = dict(frappe.request.args or {}) if frappe.request else {}
	return [s for s in (body, fd, qs) if isinstance(s, dict)]


def _pick(sources, *keys):
	for src in sources:
		for k in keys:
			v = src.get(k)
			if v not in (None, ""):
				return v
	return None


def _resolve_business(key):
	"""Business ID from a key; also accepts a short name (e.g. old client codes like 'GT').
	The Business must be one the caller may see (litwatch/scope.py)."""
	key = str(key).strip()
	business_id = None
	if frappe.db.exists("Business", key):
		business_id = key
	else:
		alt = frappe.db.get_value("Business", {"short_name": key.upper()}, "name")
		if alt:
			business_id = str(alt)
	if not business_id:
		frappe.throw(_("Client {0} not found").format(key), frappe.DoesNotExistError)
	scope.check_business(business_id)
	return business_id


# ---------------------------------------------------------------------------
# GET litwatch.api.clients.get_clients
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_clients(gstUser=None):
	"""
	Client roster with summary metrics: only the Businesses that belong to the
	GST User (see litwatch/scope.py). The GST User comes from the logged-in user,
	or, for System Manager / the shared API key, from gstUser=<email> or the
	X-LitWatch-GST-User header.

	  [{ "key": "1", "name": "...", "shortName": "...", "pan": "...", "sector": "...",
	     "notices": 2, "demand": 0, "overdue": 0,
	     "registrations": [{"gstin": "...", "state": null, "consent": "active"}],
	     "trendData": [12 monthly counts of notices received], "resolvedData": [12 zeros] }]

	notices / trendData count Notice records with this Business ID (trendData by
	the month the notice was imported). demand, overdue and resolvedData are 0:
	Notice has no structured demand, due-date or resolved fields yet.
	"""
	allowed = scope.get_scope()  # gstUser / X-LitWatch-GST-User, see litwatch/scope.py
	if allowed is not None and not allowed:
		return []

	businesses = frappe.get_all(
		"Business",
		filters={"name": ["in", allowed]} if allowed is not None else None,
		fields=["name", "business_name", "short_name", "pan", "sector", "approval_status"],
		order_by="name asc",
		limit_page_length=0,
	)
	if not businesses:
		return []

	gstins = frappe.get_all(
		"GSTIN", filters={"name": scope.gstin_filter()} if scope.gstin_filter() else None,
		fields=["name", "business_id", "state", "consent_status", "valid_until"], limit_page_length=0
	)
	regs_by_business = {}
	for g in gstins:
		regs_by_business.setdefault(str(g.business_id), []).append(
			{"gstin": g.name, "state": g.state, "consent": effective_consent(g.consent_status, g.valid_until)}
		)

	today = getdate(nowdate())
	months = [add_months(today, -i) for i in range(11, -1, -1)]
	window_start = get_first_day(months[0])
	window_end = get_last_day(months[-1])

	visible = scope.visible_notices()  # Individual: only notices of their own GSTINs
	if visible is None:
		counts = dict(
			frappe.db.sql(
				f"""SELECT business_id, COUNT(*) FROM `tabNotice`
				WHERE IFNULL(business_id, '') != '' AND {scope.notice_exclusion_sql()} GROUP BY business_id"""
			)
		)
		monthly_rows = frappe.db.sql(
			f"""SELECT business_id, DATE_FORMAT(creation, '%%Y-%%m'), COUNT(*) FROM `tabNotice`
			WHERE IFNULL(business_id, '') != '' AND {scope.notice_exclusion_sql()} AND creation BETWEEN %s AND %s
			GROUP BY business_id, DATE_FORMAT(creation, '%%Y-%%m')""",
			(f"{window_start} 00:00:00", f"{window_end} 23:59:59"),
		)
	else:
		counts, monthly_rows = scope.notice_counts(), []
		for r in frappe.get_all(
			"Notice",
			filters={"name": ["in", visible or ["__none__"]], "business_id": ["is", "set"],
			         "creation": ["between", [f"{window_start} 00:00:00", f"{window_end} 23:59:59"]]},
			fields=["business_id", "creation"],
			limit_page_length=0,
		):
			monthly_rows.append((r.business_id, r.creation.strftime("%Y-%m"), 1))
	monthly = {}
	for business_id, ym, n in monthly_rows:
		monthly[(str(business_id), ym)] = monthly.get((str(business_id), ym), 0) + n

	result = []
	for b in businesses:
		key = str(b.name)
		result.append(
			{
				"key": key,
				"name": b.business_name,
				"shortName": b.short_name,
				"pan": b.pan,
				"sector": b.sector,
				"approval": b.approval_status or "Approved",
				"notices": counts.get(key, 0),
				"demand": 0,
				"overdue": 0,
				"registrations": regs_by_business.get(key, []),
				"trendData": [monthly.get((key, m.strftime("%Y-%m")), 0) for m in months],
				"resolvedData": [0] * len(months),
			}
		)
	return result


# ---------------------------------------------------------------------------
# POST litwatch.api.clients.create_client
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def create_client(name=None, pan=None, sector=None, firstGstin=None, shortName=None):
	"""Creates a Business (and its first GSTIN). Same as business.create_business,
	in the client response shape. shortName: optional code the user typed (2-6 letters or
	digits, unique); made from the name when empty. Returns HTTP 201."""
	sources = _request_params()
	name = name or _pick(sources, "name")
	pan = pan or _pick(sources, "pan")
	sector = sector or _pick(sources, "sector")
	firstGstin = firstGstin or _pick(sources, "firstGstin", "gstin")
	portal_user_id = _pick(sources, "portalUserId")
	shortName = shortName or _pick(sources, "shortName", "short_name")

	business, gstins = new_business(
		name, pan, sector, firstGstin, portal_user_id=portal_user_id, short_name=shortName
	)
	frappe.db.commit()

	frappe.local.response.http_status_code = 201
	return {
		"key": str(business.name),
		"name": business.business_name,
		"shortName": business.short_name,
		"notices": 0,
		"registrations": gstins,
	}


# ---------------------------------------------------------------------------
# PATCH litwatch.api.clients.set_active_client   (raw JSON response)
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["PATCH", "POST"])
def set_active_client(clientKey=None):
	"""Stores the caller's active Business. Returns { "clientKey": "<Business ID>" }."""
	client_key = clientKey or _pick(_request_params(), "clientKey", "client_key", "key", "businessId")
	if not client_key:
		frappe.throw(_("clientKey is required"))

	business_id = _resolve_business(client_key)
	frappe.defaults.set_user_default("active_client", business_id)

	frappe.local.response.update({"clientKey": business_id})
	frappe.local.response.http_status_code = 200
	return


# ---------------------------------------------------------------------------
# GET litwatch.api.clients.get_active_client   (raw JSON response)
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_active_client():
	"""Returns { "clientKey": "<Business ID>" } or { "clientKey": null }."""
	client_key = frappe.defaults.get_user_default("active_client") or None
	if client_key and not frappe.db.exists("Business", client_key):
		client_key = None  # stale value (e.g. an old Client code)
	if client_key and not scope.business_allowed(client_key):
		client_key = None  # not one of this GST User's businesses

	frappe.local.response.update({"clientKey": client_key})
	frappe.local.response.http_status_code = 200
	return


# ---------------------------------------------------------------------------
# GET litwatch.api.clients.get_client_pipeline   (response wrapped in "data")
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_client_pipeline():
	"""Businesses still onboarding (stage not Complete), sorted by stage then date."""
	filters = {"onboarding_stage": ["!=", "Complete"]}
	allowed = scope.get_scope()
	if allowed is not None:
		if not allowed:
			frappe.local.response.update({"data": []})
			frappe.local.response.http_status_code = 200
			return
		filters["name"] = ["in", allowed]
	businesses = frappe.get_all(
		"Business",
		filters=filters,
		fields=["name", "business_name", "sector", "onboarding_stage", "onboarding_date"],
		limit_page_length=0,
	)
	gstin_counts = dict(
		frappe.db.sql(
			"""SELECT business_id, COUNT(*) FROM `tabGSTIN`
			WHERE IFNULL(business_id, '') != '' GROUP BY business_id"""
		)
	)
	if scope.gstin_filter():  # Individual: count only their own GSTINs
		gstin_counts = {}
		for b in frappe.get_all("GSTIN", filters={"name": scope.gstin_filter()}, pluck="business_id"):
			if b:
				gstin_counts[b] = gstin_counts.get(b, 0) + 1

	result = []
	for b in businesses:
		when = b.get("onboarding_date")
		result.append(
			{
				"id": str(b.name),
				"name": b.business_name,
				"sector": b.sector,
				"stage": b.onboarding_stage,
				"gstins": gstin_counts.get(str(b.name), 0),
				"when": str(getdate(when)) if when else None,
			}
		)

	stage_order = {stage: i for i, stage in enumerate(onboarding_stages(), start=1)}
	result.sort(key=lambda r: (stage_order.get(r["stage"], 99), r.get("when") or ""))

	frappe.local.response.update({"data": result})
	frappe.local.response.http_status_code = 200
	return


# ---------------------------------------------------------------------------
# PATCH litwatch.api.clients.update_client_pipeline_stage   (raw JSON response)
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["PATCH", "POST"])
def update_client_pipeline_stage(id=None, stage=None):
	"""Moves a Business to another onboarding stage. Returns { "name": ..., "stage": ... }."""
	sources = _request_params()
	id = id or _pick(sources, "id", "clientKey", "client_key", "key", "businessId")
	stage = stage or _pick(sources, "stage", "onboarding_stage")

	if not id:
		frappe.throw(_("id is required"))
	if not stage:
		frappe.throw(_("stage is required"))

	valid_stages = onboarding_stages()
	if stage not in valid_stages:
		frappe.throw(_("Invalid stage: {0}. Must be one of {1}").format(stage, valid_stages))

	business_id = _resolve_business(id)
	frappe.db.set_value("Business", business_id, "onboarding_stage", stage)
	frappe.db.commit()

	frappe.local.response.update({"name": frappe.db.get_value("Business", business_id, "business_name"), "stage": stage})
	frappe.local.response.http_status_code = 200
	return


# ---------------------------------------------------------------------------
# GET litwatch.api.clients.check_short_name
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def check_short_name(shortName=None, name=None, clientKey=None):
	"""For the short-code box, as the user types. Returns
	{ "shortName": "VCLB", "valid": true, "available": true, "message": null, "suggestion": "VCLB" }.
	shortName: the typed code (may be empty). name: the business name, for the suggestion.
	clientKey: the client being edited, so its own code counts as available."""
	from litwatch.litwatch.doctype.business.business import SHORT_NAME_RE, suggest_short_name

	sources = _request_params()
	code = str(shortName or _pick(sources, "shortName", "short_name") or "").strip().upper()
	name = name or _pick(sources, "name", "businessName")
	clientKey = clientKey or _pick(sources, "clientKey", "key", "businessId")
	exclude = _resolve_business(clientKey) if clientKey else None
	if not name and exclude:
		name = frappe.db.get_value("Business", exclude, "business_name")

	valid = bool(SHORT_NAME_RE.fullmatch(code))
	other = None
	if valid:
		filters = {"short_name": code}
		if exclude:
			filters["name"] = ["!=", exclude]
		other = frappe.db.get_value("Business", filters, "name")
	message = None
	if not code:
		message = _("Enter a short code, or leave it empty to use the suggestion")
	elif not valid:
		message = _("Use 2 to 6 capital letters or digits, like VCLB")
	elif other:
		message = _("{0} is already used by another client").format(code)
	return {
		"shortName": code or None,
		"valid": valid,
		"available": valid and not other,
		"message": message,
		"suggestion": suggest_short_name(name, exclude=exclude) if name else None,
	}


# ---------------------------------------------------------------------------
# PATCH litwatch.api.clients.update_short_name
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["PATCH", "POST"])
def update_short_name(clientKey=None, shortName=None):
	"""Changes a client's short code. Returns { "key": ..., "name": ..., "shortName": ... }.
	Notices already named keep their names; new case names use the new code."""
	sources = _request_params()
	clientKey = clientKey or _pick(sources, "clientKey", "key", "id", "businessId")
	shortName = shortName or _pick(sources, "shortName", "short_name")
	if not clientKey:
		frappe.throw(_("clientKey is required"))
	code = str(shortName or "").strip().upper()
	if not code:
		frappe.throw(_("shortName is required"))

	business = frappe.get_doc("Business", _resolve_business(clientKey))
	business.short_name = code
	business.save(ignore_permissions=True)
	frappe.db.commit()
	return {"key": str(business.name), "name": business.business_name, "shortName": business.short_name}
