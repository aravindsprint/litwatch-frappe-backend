# apps/litwatch/litwatch/api/jobs.py
"""
Live progress of Litwatch background jobs (manual sync, Analysis, report, drafts, GST fetch, uploads).

Litwatch calls update() at every stage change and when a job ends; Frappe publishes it as the realtime
event "litwatch_job" to the users viewing that Notice, and keeps the latest state of each job for 7 days
so a screen without a realtime connection (or after a reload) can read it with get_progress().

    POST /api/method/litwatch.api.jobs.update          Litwatch only (role "Litwatch API")
    {"job_id", "reference_id", "action", "target", "status", "stage", "stage_label",
     "step", "total_steps", "progress": {"done", "total"} | null, "error": {...} (failed / interrupted)}
    -> {"ok": true, "published": true | false}

    GET  /api/method/litwatch.api.jobs.get_progress?reference_id=DRC-2026-00012   (or job_id=...)
    -> {"jobs": [latest event of each job, newest first]}

The job's result is not sent: the screen reads it from Litwatch (GET jobs/<job_id> through
litwatch.api.ai.proxy) or reloads the Notice.

Repeats are harmless: an event for a job that already ended is ignored, so a final event delivered twice
is published once, and a late stage event never moves a finished job backwards.
"""

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

EVENT = "litwatch_job"
ROLE = "Litwatch API"
KEEP_SECONDS = 7 * 24 * 3600
JOBS_PER_NOTICE = 20
STATUSES = ("queued", "running", "succeeded", "failed", "interrupted")
FINAL = ("succeeded", "failed", "interrupted")


def _job_key(job_id):
	return f"litwatch_job:{job_id}"


def _notice_key(reference_id):
	return f"litwatch_notice_jobs:{reference_id}"


def _check_litwatch_user():
	if frappe.session.user == "Guest":
		frappe.throw(_("Login required"), frappe.AuthenticationError)
	if frappe.session.user != "Administrator" and ROLE not in frappe.get_roles():
		frappe.throw(_("Only the Litwatch API user can send job updates"), frappe.PermissionError)


def _int(value):
	return None if value in (None, "") else cint(value)


def _dict(value):
	if isinstance(value, str) and value.strip():
		try:
			value = frappe.parse_json(value)
		except Exception:
			return None
	return value if isinstance(value, dict) else None


@frappe.whitelist(methods=["POST"])
def update(
	job_id=None,
	reference_id=None,
	action=None,
	status=None,
	stage=None,
	stage_label=None,
	step=None,
	total_steps=None,
	target=None,
	progress=None,
	error=None,
	**kwargs,
):
	"""A Litwatch job update: publish it to the open screens and remember it. Fast: no long work."""
	_check_litwatch_user()
	job_id = str(job_id or "").strip()
	reference_id = str(reference_id or "").strip()
	status = str(status or "").strip().lower()
	if not job_id or not reference_id:
		frappe.throw(_("job_id and reference_id are required"))
	if status not in STATUSES:
		frappe.throw(_("status must be one of {0}").format(", ".join(STATUSES)))

	event = {
		"job_id": job_id,
		"reference_id": reference_id,
		"action": action,
		"target": target,
		"status": status,
		"stage": stage,
		"stage_label": stage_label,
		"step": _int(step),
		"total_steps": _int(total_steps),
		"progress": _dict(progress),
	}
	if error:
		event["error"] = _dict(error) or {"message": str(error)}

	cache = frappe.cache()
	previous = cache.get_value(_job_key(job_id), expires=True)
	if previous and previous.get("status") in FINAL:
		# already ended: a repeat of the final event, or a late stage event; never publish twice / go back
		return {"ok": True, "published": False}

	event["received_at"] = str(now_datetime())
	cache.set_value(_job_key(job_id), event, expires_in_sec=KEEP_SECONDS)
	jobs = [j for j in (cache.get_value(_notice_key(reference_id), expires=True) or []) if j != job_id]
	cache.set_value(_notice_key(reference_id), [job_id, *jobs][:JOBS_PER_NOTICE], expires_in_sec=KEEP_SECONDS)
	frappe.publish_realtime(EVENT, event, doctype="Notice", docname=reference_id)
	return {"ok": True, "published": True}


def job_reference(job_id):
	"""The Notice a known job belongs to, or None (used by the proxy to keep GET jobs/<id> in scope)."""
	event = frappe.cache().get_value(_job_key(str(job_id or "").strip()), expires=True)
	return event.get("reference_id") if event else None


def check_notice_in_scope(reference_id):
	"""403 unless the caller may see this Notice (tenant scope, litwatch/scope.py)."""
	from litwatch import scope

	if not frappe.db.exists("Notice", reference_id):
		return
	doc = frappe.get_doc("Notice", reference_id)
	if not scope.doc_in_scope(doc):
		frappe.throw(_("Not permitted to see jobs of {0}").format(reference_id), frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def get_progress(reference_id=None, job_id=None):
	"""Latest state of the background jobs of a Notice (newest first), or of one job, as sent by Litwatch.
	For screens without a realtime connection, and after a reload. Costs no AI credits."""
	if frappe.session.user == "Guest":
		frappe.throw(_("Login required"), frappe.AuthenticationError)
	cache = frappe.cache()
	if job_id:
		event = cache.get_value(_job_key(str(job_id).strip()), expires=True)
		if event:
			check_notice_in_scope(event["reference_id"])
		return {"jobs": [event] if event else []}
	reference_id = str(reference_id or "").strip()
	if not reference_id:
		frappe.throw(_("reference_id or job_id is required"))
	check_notice_in_scope(reference_id)
	events = [
		cache.get_value(_job_key(j), expires=True)
		for j in cache.get_value(_notice_key(reference_id), expires=True) or []
	]
	return {"jobs": [e for e in events if e]}
