# apps/litwatch/litwatch/api/usage.py
"""
Usage: AI credits, LitWatch API calls and GST portal calls (tracking only, no limits).

    GET  /api/method/litwatch.api.usage.get_usage_summary
    GET  /api/method/litwatch.api.usage.get_ai_usage
    GET  /api/method/litwatch.api.usage.get_api_usage
    GET  /api/method/litwatch.api.usage.get_gst_portal_usage
    GET  /api/method/litwatch.api.usage.get_ai_usage_log
    GET  /api/method/litwatch.api.usage.get_ai_credit_rates
    POST /api/method/litwatch.api.usage.record_ai_usage        (for the AI Layer)

Common query params (all optional):
    from_date, to_date   YYYY-MM-DD; default: the 1st of this month to today
    client_key           one Business
    firm                 one Firm Profile
    user                 one login (User)
    group_by             see each method

A request scoped to a GST User (litwatch/scope.py) only counts that user's businesses.
The rows are written by litwatch/usage.py.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, get_first_day, getdate, nowdate

from litwatch import scope, usage

AI_GROUPS = {
	"action": "action",
	"day": "log_date",
	"business": "business_id",
	"gstin": "gstin",
	"user": "user",
	"firm": "firm_profile",
	"status": "status",
	"notice": "notice",
	"source": "source",
}
API_GROUPS = {
	"endpoint": "endpoint",
	"day": "log_date",
	"business": "business_id",
	"gstin": "gstin",
	"user": "user",
	"firm": "firm_profile",
	"status": "http_status",
	"auth": "auth",
	"method": "http_method",
}
PORTAL_GROUPS = {
	"endpoint": "endpoint",
	"day": "log_date",
	"business": "business_id",
	"gstin": "gstin",
	"user": "user",
	"firm": "firm_profile",
	"status": "status",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _period(from_date=None, to_date=None):
	to_d = getdate(to_date) if to_date else getdate(nowdate())
	from_d = getdate(from_date) if from_date else get_first_day(to_d)
	if from_d > to_d:
		frappe.throw(_("from_date must not be after to_date"))
	return from_d, to_d


def _business(client_key):
	if not client_key:
		return None
	key = str(client_key).strip()
	if not frappe.db.exists("Business", key):
		alt = frappe.db.get_value("Business", {"short_name": key.upper()}, "name")
		if not alt:
			frappe.throw(_("Client {0} not found").format(key), frappe.DoesNotExistError)
		key = str(alt)
	scope.check_business(key)
	return key


def _where(from_date=None, to_date=None, client_key=None, firm=None, user=None):
	"""SQL condition and values shared by the three logs."""
	from_d, to_d = _period(from_date, to_date)
	cond = ["`log_date` between %(from_date)s and %(to_date)s"]
	values = {"from_date": from_d, "to_date": to_d}
	business_id = _business(client_key)
	if business_id:
		cond.append("`business_id` = %(business_id)s")
		values["business_id"] = business_id
	allowed = scope.get_scope()
	if allowed is not None:  # a GST User: only their businesses
		cond.append("`business_id` in %(allowed)s")
		values["allowed"] = tuple(allowed) or ("__none__",)
	if firm:
		cond.append("`firm_profile` = %(firm)s")
		values["firm"] = firm
	if user:
		cond.append("`user` = %(user)s")
		values["user"] = user
	return " and ".join(cond), values, {"from_date": str(from_d), "to_date": str(to_d)}


def _check_read():
	if frappe.session.user == "Guest":
		frappe.throw(_("Login required"), frappe.AuthenticationError)


def _labels(group_by, keys):
	"""Display names for business / user keys."""
	keys = [k for k in keys if k]
	if not keys:
		return {}
	if group_by == "business":
		rows = frappe.get_all(
			"Business", filters={"name": ["in", keys]}, fields=["name", "business_name"], as_list=True
		)
	elif group_by == "user":
		rows = frappe.get_all(
			"User", filters={"name": ["in", keys]}, fields=["name", "full_name"], as_list=True
		)
	else:
		return {}
	# Business names are integers (autoincrement) but the row keys are strings
	return {str(name): label for name, label in rows}


def _grouped(doctype, groups, group_by, default, select, cond, values, order="calls desc", limit=0):
	group_by = group_by or default
	if group_by not in groups:
		frappe.throw(_("group_by must be one of {0}").format(", ".join(groups)))
	column = groups[group_by]
	order = "`key` asc" if group_by == "day" else order
	rows = frappe.db.sql(
		f"""SELECT `{column}` AS `key`, {select}
		FROM `tab{doctype}` WHERE {cond}
		GROUP BY `{column}` ORDER BY {order}{f" LIMIT {cint(limit)}" if cint(limit) else ""}""",
		values,
		as_dict=True,
	)
	labels = _labels(group_by, [r.key for r in rows])
	for r in rows:
		r["key"] = str(r.key) if r.key is not None else None
		if labels:
			r["label"] = labels.get(r.key) or r.key
	return group_by, rows


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_usage_summary(from_date=None, to_date=None, client_key=None, firm=None, user=None):
	"""Totals for the period and one row per day.

	{"period": {...},
	 "ai": {"credits", "calls", "failed"},
	 "api": {"calls", "errors"},                       errors = HTTP status 400 and above
	 "gst_portal": {"calls", "failed"},                failed = not Success / No Records
	 "by_day": [{"date", "ai_credits", "ai_calls", "api_calls", "gst_portal_calls"}]}"""
	_check_read()
	cond, values, period = _where(from_date, to_date, client_key, firm, user)

	ai = frappe.db.sql(
		f"""SELECT IFNULL(SUM(credits), 0) credits, COUNT(*) calls, SUM(status != 'Success') failed
		FROM `tab{usage.AI_LOG}` WHERE {cond}""",
		values,
		as_dict=True,
	)[0]
	api = frappe.db.sql(
		f"""SELECT COUNT(*) calls, SUM(http_status >= 400) errors FROM `tab{usage.API_LOG}` WHERE {cond}""",
		values,
		as_dict=True,
	)[0]
	portal = frappe.db.sql(
		f"""SELECT COUNT(*) calls, SUM(status not in ('Success', 'No Records')) failed
		FROM `tab{usage.PORTAL_LOG}` WHERE {cond}""",
		values,
		as_dict=True,
	)[0]

	days = {}
	for doctype, fields in (
		(usage.AI_LOG, {"ai_credits": "SUM(credits)", "ai_calls": "COUNT(*)"}),
		(usage.API_LOG, {"api_calls": "COUNT(*)"}),
		(usage.PORTAL_LOG, {"gst_portal_calls": "COUNT(*)"}),
	):
		select = ", ".join(f"{expr} AS {alias}" for alias, expr in fields.items())
		for r in frappe.db.sql(
			f"SELECT log_date, {select} FROM `tab{doctype}` WHERE {cond} GROUP BY log_date",
			values,
			as_dict=True,
		):
			day = days.setdefault(
				str(r.log_date),
				{
					"date": str(r.log_date),
					"ai_credits": 0,
					"ai_calls": 0,
					"api_calls": 0,
					"gst_portal_calls": 0,
				},
			)
			for alias in fields:
				day[alias] += flt(r[alias]) if alias == "ai_credits" else cint(r[alias])

	return {
		"period": period,
		"ai": {"credits": flt(ai.credits), "calls": cint(ai.calls), "failed": cint(ai.failed)},
		"api": {"calls": cint(api.calls), "errors": cint(api.errors)},
		"gst_portal": {"calls": cint(portal.calls), "failed": cint(portal.failed)},
		"by_day": [days[d] for d in sorted(days)],
	}


# ---------------------------------------------------------------------------
# Breakdowns
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_ai_usage(
	from_date=None, to_date=None, client_key=None, firm=None, user=None, group_by="action", limit=0
):
	"""AI credits and calls grouped by action | day | business | gstin | user | firm | status | notice | source.

	{"period", "group_by", "total": {"credits", "calls"},
	 "rows": [{"key", "label"?, "credits", "calls", "failed", "avg_ms", "input_tokens", "output_tokens"}]}"""
	_check_read()
	cond, values, period = _where(from_date, to_date, client_key, firm, user)
	group_by, rows = _grouped(
		usage.AI_LOG,
		AI_GROUPS,
		group_by,
		"action",
		"""IFNULL(SUM(credits), 0) credits, COUNT(*) calls, SUM(status != 'Success') failed,
		ROUND(AVG(duration_ms)) avg_ms, SUM(input_tokens) input_tokens, SUM(output_tokens) output_tokens""",
		cond,
		values,
		order="credits desc, calls desc",
		limit=limit,
	)
	reported = _litwatch_totals(AI_GROUPS[group_by], cond, values)
	for r in rows:
		lw = reported.get(r.key) or {}
		r.update(
			credits=flt(r.credits),
			calls=cint(r.calls),
			failed=cint(r.failed),
			avg_ms=cint(r.avg_ms),
			# the Litwatch API's own rows (Litwatch Usage Log, same request_id) are the source of truth
			input_tokens=cint(lw.get("input_tokens")) or cint(r.input_tokens),
			output_tokens=cint(lw.get("output_tokens")) or cint(r.output_tokens),
			cost_inr=flt(lw.get("cost_inr"), 4),
			cost_usd=flt(lw.get("cost_usd"), 6),
		)
	return {
		"period": period,
		"group_by": group_by,
		"total": {"credits": sum(r.credits for r in rows), "calls": sum(r.calls for r in rows)},
		"rows": rows,
	}


@frappe.whitelist(methods=["GET"])
def get_api_usage(
	from_date=None, to_date=None, client_key=None, firm=None, user=None, group_by="endpoint", limit=0
):
	"""LitWatch API calls grouped by endpoint | day | business | gstin | user | firm | status | auth | method.

	{"period", "group_by", "total": {"calls", "errors"}, "rows": [{"key", "label"?, "calls", "errors", "avg_ms"}]}"""
	_check_read()
	cond, values, period = _where(from_date, to_date, client_key, firm, user)
	group_by, rows = _grouped(
		usage.API_LOG,
		API_GROUPS,
		group_by,
		"endpoint",
		"COUNT(*) calls, SUM(http_status >= 400) errors, ROUND(AVG(duration_ms)) avg_ms",
		cond,
		values,
		limit=limit,
	)
	for r in rows:
		r.update(calls=cint(r.calls), errors=cint(r.errors), avg_ms=cint(r.avg_ms))
	return {
		"period": period,
		"group_by": group_by,
		"total": {"calls": sum(r.calls for r in rows), "errors": sum(r.errors for r in rows)},
		"rows": rows,
	}


@frappe.whitelist(methods=["GET"])
def get_gst_portal_usage(
	from_date=None, to_date=None, client_key=None, firm=None, user=None, group_by="endpoint", limit=0
):
	"""GST portal calls grouped by endpoint | day | business | gstin | user | firm | status.

	{"period", "group_by", "total": {"calls", "failed"}, "rows": [{"key", "label"?, "calls", "failed", "avg_ms"}]}"""
	_check_read()
	cond, values, period = _where(from_date, to_date, client_key, firm, user)
	group_by, rows = _grouped(
		usage.PORTAL_LOG,
		PORTAL_GROUPS,
		group_by,
		"endpoint",
		"COUNT(*) calls, SUM(status not in ('Success', 'No Records')) failed, ROUND(AVG(duration_ms)) avg_ms",
		cond,
		values,
		limit=limit,
	)
	for r in rows:
		r.update(calls=cint(r.calls), failed=cint(r.failed), avg_ms=cint(r.avg_ms))
	return {
		"period": period,
		"group_by": group_by,
		"total": {"calls": sum(r.calls for r in rows), "failed": sum(r.failed for r in rows)},
		"rows": rows,
	}


@frappe.whitelist(methods=["GET"])
def get_ai_usage_log(
	from_date=None,
	to_date=None,
	client_key=None,
	firm=None,
	user=None,
	action=None,
	notice=None,
	limit=50,
	start=0,
):
	"""The AI actions themselves, newest first: {"total", "rows": [{time, action, credits, status, notice, ...}]}"""
	_check_read()
	cond, values, period = _where(from_date, to_date, client_key, firm, user)
	if action:
		cond += " and `action` = %(action)s"
		values["action"] = action
	if notice:
		cond += " and `notice` = %(notice)s"
		values["notice"] = notice
	total = frappe.db.sql(f"SELECT COUNT(*) FROM `tab{usage.AI_LOG}` WHERE {cond}", values)[0][0]
	values.update(limit=cint(limit) or 50, start=cint(start))
	rows = frappe.db.sql(
		f"""SELECT creation AS time, action, credits, status, http_status, duration_ms, source, notice,
			business_id, gstin, `user`, gst_user, firm_profile, model, input_tokens, output_tokens, error,
			request_id
		FROM `tab{usage.AI_LOG}` WHERE {cond}
		ORDER BY creation desc LIMIT %(limit)s OFFSET %(start)s""",
		values,
		as_dict=True,
	)
	reported = _litwatch_by_request([r.request_id for r in rows if r.request_id])
	for r in rows:
		r["time"] = str(r.time)
		r["credits"] = flt(r.credits)
		lw = reported.get(r.pop("request_id", None)) or {}
		r["input_tokens"] = cint(lw.get("input_tokens")) or cint(r.input_tokens)
		r["output_tokens"] = cint(lw.get("output_tokens")) or cint(r.output_tokens)
		r["model"] = r.model or lw.get("models")
		r["cost_inr"] = flt(lw.get("cost_inr"), 4)
		r["cost_usd"] = flt(lw.get("cost_usd"), 6)
		r["ai_calls"] = cint(lw.get("ai_calls"))
	return {"period": period, "total": cint(total), "rows": rows}


# ---------------------------------------------------------------------------
# Tokens and cost reported by the Litwatch API (Litwatch Usage Log)
# ---------------------------------------------------------------------------
LW_LOG = "Litwatch Usage Log"


def _litwatch_by_request(request_ids):
	"""{request_id: {input_tokens, output_tokens, cost_inr, cost_usd, ai_calls, models}}. One proxied call
	can make several AI calls, so their rows are summed."""
	if not request_ids or not frappe.db.table_exists(LW_LOG):
		return {}
	return {
		r.request_id: r
		for r in frappe.db.sql(
			f"""SELECT request_id, SUM(input_tokens) input_tokens, SUM(output_tokens) output_tokens,
				SUM(cost_inr) cost_inr, SUM(cost_usd) cost_usd, COUNT(*) ai_calls,
				GROUP_CONCAT(DISTINCT model) models
			FROM `tab{LW_LOG}` WHERE request_id IN %(ids)s GROUP BY request_id""",
			{"ids": tuple(request_ids)},
			as_dict=True,
		)
	}


def _litwatch_totals(column, cond, values):
	"""The same sums per group of the AI Usage Log rows matching cond: {group key: sums}."""
	if not frappe.db.table_exists(LW_LOG):
		return {}
	rows = frappe.db.sql(
		f"""SELECT a.`{column}` AS `key`, SUM(l.input_tokens) input_tokens, SUM(l.output_tokens) output_tokens,
			SUM(l.cost_inr) cost_inr, SUM(l.cost_usd) cost_usd
		FROM (SELECT `{column}`, request_id FROM `tab{usage.AI_LOG}` WHERE {cond}) a
		JOIN (SELECT request_id, SUM(input_tokens) input_tokens, SUM(output_tokens) output_tokens,
				SUM(cost_inr) cost_inr, SUM(cost_usd) cost_usd
			FROM `tab{LW_LOG}` WHERE IFNULL(request_id, '') != '' GROUP BY request_id) l
			ON l.request_id = a.request_id
		GROUP BY a.`{column}`""",
		values,
		as_dict=True,
	)
	return {(str(r.key) if r.key is not None else None): r for r in rows}


@frappe.whitelist(methods=["GET"])
def get_ai_credit_rates():
	"""{"rates": [{"path_prefix", "action", "credits"}], "other_paths": credits} (AI Settings)."""
	_check_read()
	rates, other = usage.credit_rates()
	return {
		"rates": [{"path_prefix": p, "action": a, "credits": c} for p, a, c in rates],
		"other_paths": other,
	}


# ---------------------------------------------------------------------------
# Reported by the AI Layer
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def record_ai_usage(
	path=None,
	action=None,
	status="Success",
	credits=None,
	request_id=None,
	notice=None,
	client_key=None,
	gstin=None,
	user=None,
	duration_ms=None,
	http_status=None,
	model=None,
	input_tokens=None,
	output_tokens=None,
	error=None,
):
	"""For the AI Layer: report an AI action, or the model and tokens of one.

	- request_id of a call that came through Frappe (the X-Request-Id header the proxy sent): that row
	  gets model / input_tokens / output_tokens (and credits, if given). No second row, no double count.
	- otherwise (the frontend called the AI Layer directly): a new row, source "AI Layer report",
	  credits from AI Settings by path unless given. user = the X-Frappe-User the AI Layer received.
	Only System Manager (the AI Layer's API key)."""
	frappe.only_for("System Manager")
	if status not in ("Success", "Failed", "Timeout", "Unreachable"):
		frappe.throw(_("status must be Success, Failed, Timeout or Unreachable"))
	if not (path or action):
		frappe.throw(_("path or action is required"))

	if request_id:
		existing = frappe.db.get_value(usage.AI_LOG, {"request_id": request_id}, "name")
		if existing:
			update = {
				k: v
				for k, v in {
					"model": model,
					"input_tokens": cint(input_tokens) if input_tokens is not None else None,
					"output_tokens": cint(output_tokens) if output_tokens is not None else None,
					"credits": flt(credits) if credits is not None else None,
				}.items()
				if v is not None
			}
			if "input_tokens" in update or "output_tokens" in update:
				tokens = frappe.db.get_value(
					usage.AI_LOG, existing, ["input_tokens", "output_tokens"], as_dict=True
				)
				update["total_tokens"] = cint(update.get("input_tokens", tokens.input_tokens)) + cint(
					update.get("output_tokens", tokens.output_tokens)
				)
			if update:
				frappe.db.set_value(usage.AI_LOG, existing, update, update_modified=False)
			return {"name": existing, "updated": sorted(update)}

	if user and not frappe.db.exists("User", user):
		user = None
	business_id = _business(client_key) if client_key else None
	values = {
		"action": action or usage.ai_action(path)[0],
		"status": status,
		"http_status": cint(http_status) or None,
		"duration_ms": cint(duration_ms) if duration_ms is not None else None,
		"source": "AI Layer report",
		"path": str(path or "")[:140] or None,
		"request_id": request_id,
		"error": error,
		"model": model,
		"input_tokens": cint(input_tokens) if input_tokens is not None else None,
		"output_tokens": cint(output_tokens) if output_tokens is not None else None,
		"user": user or frappe.session.user,
	}
	ctx = usage.ai_context({"notice": notice, "business_id": business_id, "gstin": gstin})
	values.update(ctx)
	if credits is not None:
		values["credits"] = flt(credits)
	else:
		values["credits"] = (
			(usage.ai_action(path)[1] if path else usage.DEFAULT_OTHER_CREDITS) if status == "Success" else 0
		)
	if action and not path:
		# an action named without a path: the rate of that action, if one is set
		match = [c for p, a, c in usage.credit_rates()[0] if a == action]
		if match and credits is None and status == "Success":
			values["credits"] = match[0]
	return {"name": usage.record(usage.AI_LOG, values), "updated": []}
