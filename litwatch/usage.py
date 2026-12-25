# apps/litwatch/litwatch/usage.py
"""Usage tracking: AI actions (credits), LitWatch API calls and GST portal calls.

Three logs, one row per event:
  AI Usage Log         one row per AI action (litwatch.api.ai.proxy, or reported by the AI Layer)
  API Call Log         one row per call to the LitWatch API (/api/method/litwatch.*, /api/resource/...)
  GST Portal Call Log  one row per call to the GST portal (litwatch.api.gst_portal)

Each row carries who (user, GST User, firm, business, GSTIN), so usage can be counted per firm
today and per subscription later. Nothing is limited: this is tracking only.

A row must survive the request it describes even when that request fails: a failed AI call or
an OTP-required portal answer raises, and Frappe rolls the transaction back (GET requests are
always rolled back). record() inserts the row at once and, if the transaction is rolled back
instead of committed, inserts it again after the rollback and commits it.
"""

import json
import time
from urllib.parse import unquote

import frappe
from frappe.utils import cint, flt, now, nowdate

AI_LOG = "AI Usage Log"
API_LOG = "API Call Log"
PORTAL_LOG = "GST Portal Call Log"

# AI Layer path prefix -> (action, credits). Used when AI Settings has no credit rates.
DEFAULT_CREDIT_RATES = [
	("drafts/", "draft", 10),
	("analysis/gst-fetch/", "analysis", 5),
	("analysis/decisions/", "analysis_decision", 2),
	("manual-sync/", "manual_sync", 5),
	("notices/reference-lookup/", "reference_lookup", 2),
	("chat/", "chat", 1),
]
DEFAULT_OTHER_CREDITS = 1

# Calls written to the API Call Log (site_config "api_call_log_paths" replaces this list)
DEFAULT_API_PATHS = (
	"/api/method/litwatch.",
	"/api/resource/",
	"/api/v2/method/litwatch.",
	"/api/v2/document/",
	"/api/method/upload_file",
)
# API Call Log rows older than this are deleted by the daily job (site_config "api_call_log_days").
# AI Usage Log and GST Portal Call Log are kept.
DEFAULT_API_LOG_DAYS = 180

_PENDING = "litwatch_usage_pending"


# ---------------------------------------------------------------------------
# Writing rows
# ---------------------------------------------------------------------------
def record(doctype, values):
	"""Insert one usage row. It is kept even if the surrounding transaction is rolled back.
	Never raises: usage tracking must not break the call it tracks."""
	try:
		row = _row(doctype, values)
		_insert(row)
	except Exception:
		frappe.logger("litwatch").error({"usage_record_failed": doctype}, exc_info=True)
		return None
	pending = getattr(frappe.local, _PENDING, None)
	if pending is None:
		pending = []
		setattr(frappe.local, _PENDING, pending)
	pending.append(row)
	if len(pending) == 1:
		# commit: the rows are saved, forget them; rollback: they were undone, insert them again
		frappe.db.after_commit.add(_forget)
		frappe.db.after_rollback.add(_restore)
	return row["name"]


def _row(doctype, values):
	row = {k: v for k, v in (values or {}).items() if v is not None}
	for key in ("error",):
		if row.get(key):
			row[key] = str(row[key])[:1000]
	for key in ("business_id", "gstin", "notice", "gst_user", "endpoint", "action", "path"):
		if row.get(key) is not None:
			row[key] = str(row[key])[:140]
	stamp = now()
	who = row.get("user") or frappe.session.user
	row.update(
		{
			"doctype": doctype,
			"name": frappe.generate_hash(length=12),
			"log_date": row.get("log_date") or nowdate(),
			"creation": stamp,
			"modified": stamp,
			"owner": who,
			"modified_by": who,
		}
	)
	if doctype == AI_LOG:  # kept in step for sorting by tokens (litwatch.api.lists)
		row["total_tokens"] = cint(row.get("input_tokens")) + cint(row.get("output_tokens"))
	if not row.get("firm_profile"):
		row["firm_profile"] = firm_of(row.get("business_id"), row.get("user"))
	return row


def _insert(row, ignore_if_duplicate=False):
	doc = frappe.get_doc(dict(row))
	doc.db_insert(ignore_if_duplicate=ignore_if_duplicate)


def _forget():
	setattr(frappe.local, _PENDING, [])


def _restore():
	rows = getattr(frappe.local, _PENDING, None) or []
	setattr(frappe.local, _PENDING, [])
	if not rows or (frappe.flags.in_test and not frappe.flags.usage_restore_in_tests):
		return  # other test modules roll back on purpose: leave their rows out of the test site
	try:
		for row in rows:
			_insert(row, ignore_if_duplicate=True)
		frappe.db.commit()
	except Exception:
		frappe.logger("litwatch").error({"usage_restore_failed": len(rows)}, exc_info=True)


# ---------------------------------------------------------------------------
# Who: firm and business
# ---------------------------------------------------------------------------
def firm_of(business_id=None, user=None):
	"""The firm a row is counted against: the Business's firm, else the user's Firm User record."""
	try:
		if business_id and frappe.db.exists("Business", business_id):
			firm = frappe.db.get_value("Business", business_id, "firm_profile")
			if firm:
				return firm
		if user and user not in ("Guest",):
			return frappe.db.get_value("Firm User", {"user": user}, "firm_profile")
	except Exception:
		return None
	return None


def business_of_gstin(gstin):
	if not gstin:
		return None
	try:
		return frappe.db.get_value("GSTIN", str(gstin).strip().upper(), "business_id")
	except Exception:
		return None


def notice_context(notice):
	"""(business_id, gstin) of a Notice, or (None, None)."""
	if not notice:
		return None, None
	try:
		values = frappe.db.get_value("Notice", notice, ["business_id", "gstin"], as_dict=True)
	except Exception:
		return None, None
	return (values.business_id, values.gstin) if values else (None, None)


def gst_user():
	"""The GST User the request is scoped to (litwatch/scope.py), or None."""
	try:
		from litwatch import scope

		user = scope.scope_user()
	except Exception:
		return None
	return user if user and user != "Guest" else None


# ---------------------------------------------------------------------------
# AI credits
# ---------------------------------------------------------------------------
def credit_rates():
	"""[(path_prefix, action, credits)], longest prefix first, and the credits for other paths."""
	rates, other = [], DEFAULT_OTHER_CREDITS
	try:
		settings = frappe.get_cached_doc("AI Settings")
		rates = [
			(r.path_prefix.strip().strip("/") + "/", r.action, flt(r.credits))
			for r in settings.get("credit_rates") or []
			if (r.path_prefix or "").strip() and r.action
		]
		if settings.get("default_credits") is not None:
			other = flt(settings.default_credits)
	except Exception:
		rates = []
	if not rates:
		rates = list(DEFAULT_CREDIT_RATES)
	return sorted(rates, key=lambda r: len(r[0]), reverse=True), other


def ai_action(path):
	"""(action, credits) for an AI Layer path, e.g. "drafts/" -> ("draft", 10)."""
	path = str(path or "").strip().strip("/") + "/"
	rates, other = credit_rates()
	for prefix, action, credits in rates:
		if path.startswith(prefix):
			return action, credits
	return (path.strip("/").split("/")[0] or "other"), other


def _first(data, *keys):
	if not isinstance(data, dict):
		return None
	for key in keys:
		value = data.get(key)
		if value and isinstance(value, str | int):
			return str(value)
	return None


def ai_context(payload, query=None):
	"""Notice, business and GSTIN named in an AI call's payload or query."""
	data = {}
	for part in (query, payload):
		if isinstance(part, dict):
			data.update(part)
	notice = _first(data, "noticeId", "notice_id", "notice", "reference_id", "referenceId", "notice_name")
	if notice and not frappe.db.exists("Notice", notice):
		notice = None
	business_id = _first(data, "businessId", "business_id", "client_key", "clientKey")
	gstin = _first(data, "gstin", "GSTIN")
	n_business, n_gstin = notice_context(notice)
	business_id = business_id or n_business
	gstin = (gstin or n_gstin or "").upper() or None
	if not business_id and gstin:
		business_id = business_of_gstin(gstin)
	return {"notice": notice, "business_id": business_id, "gstin": gstin}


def record_ai(
	path,
	http_method,
	status,
	http_status=None,
	duration_ms=None,
	payload=None,
	query=None,
	request_id=None,
	error=None,
	source="Frappe proxy",
	action=None,
	credits=None,
	**extra,
):
	"""One AI Usage Log row. Credits come from AI Settings by path (0 when the call failed),
	unless the caller gives them."""
	rate_action, rate_credits = ai_action(path)
	if credits is None:
		credits = rate_credits if status == "Success" else 0
	values = {
		"action": action or rate_action,
		"credits": flt(credits),
		"status": status,
		"http_status": cint(http_status) or None,
		"duration_ms": cint(duration_ms) if duration_ms is not None else None,
		"source": source,
		"path": str(path or "")[:140],
		"http_method": http_method,
		"request_id": request_id,
		"error": error,
		"user": frappe.session.user,
		"gst_user": gst_user(),
	}
	values.update(ai_context(payload, query))
	values.update({k: v for k, v in extra.items() if v is not None})
	return record(AI_LOG, values)


# ---------------------------------------------------------------------------
# GST portal calls
# ---------------------------------------------------------------------------
def record_portal_call(
	endpoint, gstin=None, status="Success", http_status=None, started=None, error=None, mock=False
):
	gstin = (str(gstin).strip().upper() or None) if gstin else None
	record(
		PORTAL_LOG,
		{
			"endpoint": endpoint,
			"status": status,
			"http_status": cint(http_status) or None,
			"duration_ms": int((time.monotonic() - started) * 1000) if started else None,
			"mock": 1 if mock else 0,
			"error": error,
			"gstin": gstin,
			"business_id": business_of_gstin(gstin),
			"user": frappe.session.user if getattr(frappe.local, "session", None) else None,
			"gst_user": gst_user() if getattr(frappe.local, "request", None) else None,
		},
	)


# ---------------------------------------------------------------------------
# LitWatch API calls (hooks: before_request / after_request)
# ---------------------------------------------------------------------------
def before_request():
	frappe.local.litwatch_request_started = time.monotonic()


def _api_paths():
	paths = frappe.conf.get("api_call_log_paths")
	return tuple(paths) if isinstance(paths, list | tuple) and paths else DEFAULT_API_PATHS


def _endpoint(path):
	"""/api/method/litwatch.api.notices.get_client_notices -> litwatch.api.notices.get_client_notices,
	/api/resource/Notice/DRC-2026-00001 -> resource/Notice"""
	for prefix in ("/api/v2/method/", "/api/method/"):
		if path.startswith(prefix):
			return path[len(prefix) :].split("/")[0]
	for prefix, label in (("/api/resource/", "resource"), ("/api/v2/document/", "document")):
		if path.startswith(prefix):
			parts = [p for p in path[len(prefix) :].split("/") if p]
			doctype = unquote(parts[0]) if parts else ""
			return f"{label}/{doctype}"
	return path


def _auth():
	header = (frappe.get_request_header("Authorization") or "").strip().lower()
	if header.startswith(("token ", "basic ", "bearer ")):
		return "API Key"
	return "Guest" if frappe.session.user == "Guest" else "Session"


def _api_context():
	form = frappe.form_dict or {}
	business_id = _first(form, "client_key", "clientKey", "business_id", "businessId", "business")
	if business_id and not frappe.db.exists("Business", business_id):
		business_id = None
	gstin = _first(form, "gstin", "GSTIN")
	gstin = gstin.strip().upper() if gstin else None
	if not business_id and gstin:
		business_id = business_of_gstin(gstin)
	return business_id, gstin


def _error_text(response):
	try:
		data = json.loads(response.get_data(as_text=True) or "{}")
	except Exception:
		return None
	if not isinstance(data, dict):
		return None
	if data.get("_server_messages"):
		try:
			msgs = [json.loads(m) for m in json.loads(data["_server_messages"])]
			return "; ".join(str(m.get("message") if isinstance(m, dict) else m) for m in msgs)
		except Exception:
			pass
	message = data.get("message")
	return message if isinstance(message, str) and message else data.get("exc_type")


def after_request(response=None, request=None):
	"""One API Call Log row per LitWatch API call. Runs after Frappe has committed or rolled back."""
	try:
		request = request or getattr(frappe.local, "request", None)
		if not request or request.method == "OPTIONS":
			return
		path = request.path or ""
		if not path.startswith(_api_paths()):
			return
		started = getattr(frappe.local, "litwatch_request_started", None)
		status = cint(getattr(response, "status_code", 0))
		business_id, gstin = _api_context()
		# Anything the request left in the transaction was not committed by Frappe: drop it before committing the row
		frappe.db.rollback()
		_insert(
			_row(
				API_LOG,
				{
					"endpoint": _endpoint(path),
					"http_method": request.method,
					"http_status": status or None,
					"duration_ms": int((time.monotonic() - started) * 1000) if started else None,
					"auth": _auth(),
					"user": frappe.session.user,
					"gst_user": gst_user(),
					"business_id": business_id,
					"gstin": gstin,
					"ip_address": getattr(frappe.local, "request_ip", None),
					"error": _error_text(response) if status >= 400 else None,
				},
			)
		)
		frappe.db.commit()
	except Exception:
		frappe.logger("litwatch").error(
			{"api_call_log_failed": getattr(request, "path", None)}, exc_info=True
		)


# ---------------------------------------------------------------------------
# Daily cleanup
# ---------------------------------------------------------------------------
def delete_old_api_calls():
	days = cint(frappe.conf.get("api_call_log_days")) or DEFAULT_API_LOG_DAYS
	cutoff = frappe.utils.add_days(nowdate(), -days)
	frappe.db.delete(API_LOG, {"log_date": ["<", cutoff]})
	frappe.db.commit()
