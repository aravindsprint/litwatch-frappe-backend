# apps/litwatch/litwatch/api/gstin.py

import base64
from contextlib import contextmanager
import hashlib
import json
import time
from datetime import datetime

import frappe
from frappe import _
from frappe.utils import add_days, add_months, add_to_date, cint, get_datetime, getdate, now_datetime, nowdate

from litwatch import scope
from litwatch.api import gst_portal

VALID_CONSENT = ("inactive", "ready", "pending", "verifying", "active", "expired")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _request_params():
	"""JSON body + query string + form_dict merged (body wins).
	The Next.js proxy sends some params in the body and some in the query."""
	params = {}
	req = frappe.request
	if req:
		params.update({k: v for k, v in (req.args or {}).items() if v not in (None, "")})
		if req.data:
			try:
				body = req.get_json(silent=True) or {}
				if isinstance(body, dict):
					params.update({k: v for k, v in body.items() if v not in (None, "")})
			except Exception:
				pass
	for k, v in (frappe.form_dict or {}).items():
		if k != "cmd" and v not in (None, "") and k not in params:
			params[k] = v
	return params


def _pick(params, *keys):
	for k in keys:
		if params.get(k) not in (None, ""):
			return params[k]
	return None


@contextmanager
def _portal_errors_shown():
	"""Re-raise a GST portal error through frappe.throw so its text goes back in `_server_messages`.
	A bare raise only sends `exc_type` (the text is in `exception`, which Frappe drops unless tracebacks
	are allowed), so the frontend got the code but not the message or the steps."""
	try:
		yield
	except gst_portal.PortalError as e:
		frappe.throw(str(e), exc=type(e), title=_("GST portal"))


def _get_registration(gstin, ptype="write"):
	if not gstin:
		frappe.throw(_("gstin is required"))
	if not frappe.db.exists("GSTIN", gstin):
		frappe.throw(_("GSTIN {0} not found. Add it to a Business first.").format(gstin), frappe.DoesNotExistError)
	scope.check_gstin(gstin)  # only GSTINs of the caller's own businesses
	reg = frappe.get_doc("GSTIN", gstin)
	if ptype:
		reg.check_permission(ptype)
	return reg


def _iso(dt):
	return get_datetime(dt).isoformat() + "Z" if dt else None


def _save_portal_otp(reg, otp=None):
	"""Keep the OTP for notice calls while the portal session lasts (encrypted on the GSTIN and in the
	OTP field of the Business's Adaequare Settings), or clear any old one when no OTP was needed."""
	from frappe.utils.password import remove_encrypted_password

	if otp:
		reg.portal_otp = str(otp).strip()
	reg.save(ignore_permissions=True)
	gst_portal.store_otp(reg.name, otp)
	if not otp:
		remove_encrypted_password("GSTIN", reg.name, "portal_otp")
		reg.db_set("portal_otp", None, update_modified=False)


def _mark_verifying(reg, otp=None):
	"""OTP verified (or no OTP needed). With "Require GSTIN approval" on (Sync Settings) the GSTIN
	waits as verifying for approval in Frappe; with it off it is active straight away for consent_valid_days
	(Sync Settings, default 30).
	A GSTIN that is already active stays active (its connection was approved before)."""
	from litwatch import settings
	from litwatch.gstin_status import consent_lapsed

	# An active consent past its Valid Until (or with none) has lapsed: the portal session being open
	# does not renew it. It goes through approval again like an expired one.
	if consent_lapsed(reg.consent_status, reg.valid_until):
		reg.consent_status = "expired"
	if reg.consent_status != "active":
		if settings.flag("require_gstin_approval"):
			reg.consent_status = "verifying"
		else:
			reg.consent_status = "active"
			reg.valid_until = consent_valid_until()
		reg.rejection_reason = None
	reg.last_checked = now_datetime()
	_save_portal_otp(reg, otp)


def consent_valid_until(start=None):
	"""Valid Until of a newly connected GSTIN: start + Sync Settings consent_valid_days (default 30).
	30 days is the longest a taxpayer can enable API access on the GST portal, and the life of the
	Adaequare GSP token (expires_in: 30 days, seen on every authenticate since Oct 2026)."""
	from litwatch import settings

	days = int(settings.get("consent_valid_days") or 30)
	return add_days(start or nowdate(), max(days, 1))


def _activate(reg):
	"""Approved: consent active for consent_valid_days (default 30). The saved OTP is kept."""
	reg.consent_status = "active"
	reg.valid_until = consent_valid_until()
	reg.last_checked = now_datetime()
	reg.rejection_reason = None
	reg.save(ignore_permissions=True)


def _lapsed(reg):
	from litwatch.gstin_status import consent_lapsed

	return consent_lapsed(reg.consent_status, reg.valid_until)


def _consent(reg_or_row):
	from litwatch.gstin_status import effective_consent

	return effective_consent(reg_or_row.consent_status, reg_or_row.valid_until)


def _check_can_connect(reg):
	"""OTP requests need a GSP app for the Business, and none while an approval is waiting."""
	status = reg.consent_status or "inactive"
	if status == "inactive" and not gst_portal.is_mock():
		frappe.throw(
			_("GSTIN {0} is not set up yet: its Business has no active, verified Adaequare Settings (GSP app). "
			  "Add them in Frappe first.").format(reg.name),
			title=_("Not set up"),
		)
	approval = frappe.db.get_value("Business", reg.business_id, "approval_status") if reg.business_id else None
	if approval in ("Pending", "Rejected"):
		frappe.throw(
			_("Business {0} is {1}: its GSTINs can connect once the business is approved.").format(
				reg.business_id, _("waiting for approval") if approval == "Pending" else _("rejected")
			),
			title=_("Business not approved"),
		)
	if status == "verifying":
		frappe.throw(
			_("GSTIN {0} is waiting for approval in Frappe. A new OTP can be requested after it is approved or rejected.").format(reg.name),
			title=_("Awaiting verification"),
		)


def _connection_result(reg, otp_request_id=None, sent_to=None, otp_required=None):
	out = {
		"consent": _consent(reg),
		"validUntil": str(reg.valid_until) if reg.valid_until else None,
	}
	if otp_request_id is not None:
		out.update({"otpRequestId": otp_request_id, "otpSentTo": sent_to, "otpRequired": otp_required})
		out.update(_otp_timer(otp_request_id) if otp_required else {"expiresAt": None, "expiresInSeconds": 0})
	return out


def _otp_timer(otp_request_id):
	"""When the OTP request runs out: for the frontend's countdown."""
	expires = frappe.db.get_value("GST OTP Request", otp_request_id, "expires_at") if otp_request_id else None
	if not expires:
		return {"expiresAt": None, "expiresInSeconds": 0}
	left = int((get_datetime(expires) - now_datetime()).total_seconds())
	return {"expiresAt": _local(expires), "expiresInSeconds": max(left, 0)}


def _local(dt):
	"""Site time zone (Asia/Kolkata), no "Z": for countdowns use expiresInSeconds, not the clock."""
	return get_datetime(dt).replace(microsecond=0).isoformat() if dt else None


# ---------------------------------------------------------------------------
# 3.4a GET get_gstin_otp_status?gstin=   (OTP timer / polling)
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_gstin_otp_status(gstin=None):
	"""The GSTIN's connection status and its latest OTP request, for the OTP countdown and for polling
	after verify (verifying -> active once approved). An OTP request past its time is reported (and
	saved) as expired."""
	gstin = str(gstin or _pick(_request_params(), "gstin") or "").strip().upper()
	reg = _get_registration(gstin, ptype="read")
	latest = frappe.get_all(
		"GST OTP Request",
		filters={"gstin": gstin},
		fields=["name", "status", "otp_sent_to", "requested_at", "expires_at"],
		order_by="creation desc",
		limit=1,
	)
	latest = latest[0] if latest else None
	if latest and latest.status == "pending" and latest.expires_at and get_datetime(latest.expires_at) <= now_datetime():
		frappe.db.set_value("GST OTP Request", latest.name, "status", "expired", update_modified=False)
		latest.status = "expired"
		_expire_gstin_if_waiting(gstin)
		frappe.db.commit()
		reg.reload()
	timer = _otp_timer(latest.name) if latest and latest.status == "pending" else {"expiresAt": _local(latest.expires_at) if latest else None, "expiresInSeconds": 0}
	consent = _consent(reg)
	return {
		"gstin": gstin,
		"consent": consent,
		"validUntil": str(reg.valid_until) if reg.valid_until else None,
		"otpRequestId": latest.name if latest else None,
		"otpStatus": latest.status if latest else None,
		"otpSentTo": latest.otp_sent_to if latest else None,
		"requestedAt": _local(latest.requested_at) if latest else None,
		**timer,
		"otpValidityMinutes": gst_portal.otp_validity_minutes(),
		"canVerify": bool(latest and latest.status == "pending" and timer["expiresInSeconds"] > 0),
		"canRequestOtp": consent in ("ready", "pending", "expired", "active") or (consent == "inactive" and gst_portal.is_mock()),
		"rejectionReason": reg.get("rejection_reason") or None,
	}


def _new_otp_request(gstin, otp_sent_to, status="pending"):
	# Only one live OTP request per GSTIN.
	frappe.db.sql(
		"""UPDATE `tabGST OTP Request` SET status = 'expired'
		WHERE gstin = %s AND status = 'pending'""",
		gstin,
	)
	otp_request_id = f"OTP-{frappe.generate_hash(length=8).upper()}"
	frappe.get_doc(
		{
			"doctype": "GST OTP Request",
			"gstin": gstin,
			"otp_request_id": otp_request_id,
			"otp_sent_to": otp_sent_to,
			"status": status,
			"requested_at": now_datetime(),
			"expires_at": add_to_date(now_datetime(), minutes=gst_portal.otp_validity_minutes()),
		}
	).insert(ignore_permissions=True)
	return otp_request_id


# ---------------------------------------------------------------------------
# 3.1 GET get_gstin_connections
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_gstin_connections():
	"""Every GSTIN the caller may see (litwatch/scope.py) with its business, consent and notice count."""
	allowed = scope.get_scope()
	if allowed is not None and not allowed:
		return []
	gstin_filters = {"business_id": ["in", allowed]} if allowed is not None else {}
	if scope.gstin_filter():
		gstin_filters["name"] = scope.gstin_filter()  # Individual: only their own GSTINs
	gstins = frappe.get_all(
		"GSTIN",
		filters=gstin_filters or None,
		fields=["name", "city", "state", "business_id", "consent_status", "valid_until", "last_checked"],
		order_by="modified desc",
		limit_page_length=0,
	)
	if not gstins:
		return []

	state_codes = dict(frappe.get_all("State", fields=["name", "state_code"], as_list=True))
	business_names = {
		str(k): v for k, v in frappe.get_all("Business", fields=["name", "business_name"], as_list=True)
	}
	notice_counts = dict(
		frappe.db.sql(
			f"""SELECT gstin, COUNT(*) FROM `tabNotice`
			WHERE IFNULL(gstin, '') != '' AND {scope.notice_exclusion_sql()} GROUP BY gstin"""
		)
	)

	today = getdate(nowdate())
	result = []
	for g in gstins:
		consent = _consent(g)  # active past Valid Until = expired, same as every other endpoint

		state = g.state
		business_id = str(g.business_id) if g.business_id else None
		result.append(
			{
				"gstin": g.name,
				"code": state_codes.get(state) or (g.name[:2] if g.name else ""),
				"city": g.city,
				"state": state,
				"businessId": business_id,
				"businessName": business_names.get(business_id) if business_id else None,
				# kept for the existing frontend shape
				"client": business_names.get(business_id) if business_id else None,
				"clientKey": business_id,
				"consent": consent,
				"validUntil": str(g.valid_until) if g.valid_until else None,
				"lastChecked": _iso(g.last_checked),
				"notices": notice_counts.get(g.name, 0),
			}
		)
	return result


# ---------------------------------------------------------------------------
# 3.2 POST connect_gstin   body: gstin, portalUserId
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def connect_gstin(gstin=None, portalUserId=None):
	p = _request_params()
	gstin = gstin or _pick(p, "gstin")
	portalUserId = portalUserId or _pick(p, "portalUserId", "portal_user_id")

	if not portalUserId:
		frappe.throw(_("portalUserId is required"))

	reg = _get_registration(gstin)
	_check_can_connect(reg)

	with _portal_errors_shown():
		result = gst_portal.request_otp(gstin, portalUserId)
	reg.portal_user_id = portalUserId

	if result["session_active"]:
		# The portal answered without an OTP: same as a verified OTP, waits for approval.
		_mark_verifying(reg)
		otp_request_id = _new_otp_request(gstin, result["sent_to"], status="verified")
	else:
		if reg.consent_status != "active" or _lapsed(reg):
			reg.consent_status = "pending"
		reg.save(ignore_permissions=True)
		otp_request_id = _new_otp_request(gstin, result["sent_to"])
	frappe.db.commit()

	return _connection_result(reg, otp_request_id, result["sent_to"], not result["session_active"])


# ---------------------------------------------------------------------------
# 3.3 POST verify_gstin_otp   body: gstin, otpRequestId, otp
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def verify_gstin_otp(gstin=None, otpRequestId=None, otp=None):
	p = _request_params()
	gstin = gstin or _pick(p, "gstin", "GSTIN")
	otpRequestId = otpRequestId or _pick(p, "otpRequestId", "otp_request_id")
	otp = otp or _pick(p, "otp", "OTP")

	if not otpRequestId:
		frappe.throw(_("otpRequestId is required"))
	if not otp:
		frappe.throw(_("otp is required"))

	reg = _get_registration(gstin)

	if not frappe.db.exists("GST OTP Request", otpRequestId):
		frappe.throw(_("OTP request {0} not found").format(otpRequestId), frappe.DoesNotExistError)
	otp_req = frappe.get_doc("GST OTP Request", otpRequestId)

	if otp_req.gstin != gstin:
		frappe.throw(_("OTP request {0} does not belong to GSTIN {1}").format(otpRequestId, gstin))
	if otp_req.status == "verified":
		frappe.throw(_("OTP request {0} has already been verified").format(otpRequestId))
	if otp_req.status == "expired" or (
		otp_req.expires_at and get_datetime(otp_req.expires_at) < now_datetime()
	):
		if otp_req.status != "expired":
			otp_req.db_set("status", "expired")
		_expire_gstin_if_waiting(gstin)
		frappe.db.commit()
		frappe.throw(_("OTP request {0} has expired. Please resend the OTP.").format(otpRequestId))

	with _portal_errors_shown():
		verified = gst_portal.verify_otp(gstin, reg.portal_user_id, otp)
	if not verified:
		frappe.db.commit()  # keep the API usage count for the failed attempt
		frappe.throw(_("Invalid OTP"))

	_mark_verifying(reg, otp)

	otp_req.status = "verified"
	otp_req.save(ignore_permissions=True)
	frappe.db.commit()

	return _connection_result(reg)


# ---------------------------------------------------------------------------
# 3.4 POST resend_gstin_otp?gstin=
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def resend_gstin_otp(gstin=None):
	gstin = gstin or _pick(_request_params(), "gstin")
	reg = _get_registration(gstin)

	if not reg.portal_user_id:
		frappe.throw(_("GSTIN {0} has no portal user id. Call connect first.").format(gstin))

	_check_can_connect(reg)

	with _portal_errors_shown():
		result = gst_portal.request_otp(gstin, reg.portal_user_id)
	if result["session_active"]:
		_mark_verifying(reg)
		otp_request_id = _new_otp_request(gstin, result["sent_to"], status="verified")
	else:
		if reg.consent_status != "active" or _lapsed(reg):
			reg.consent_status = "pending"  # e.g. expired -> pending again
			reg.save(ignore_permissions=True)
		otp_request_id = _new_otp_request(gstin, result["sent_to"])
	frappe.db.commit()

	return _connection_result(reg, otp_request_id, result["sent_to"], not result["session_active"])


# ---------------------------------------------------------------------------
# OTP requests that ran out (scheduler, every minute; also on a late verify)
# ---------------------------------------------------------------------------
def _expire_gstin_if_waiting(gstin):
	"""An OTP request ran out unverified: a GSTIN still waiting for that OTP (pending) becomes expired,
	unless another OTP request for it is still live. Connected (active) GSTINs are not touched."""
	if frappe.db.get_value("GSTIN", gstin, "consent_status") != "pending":
		return False
	live = frappe.db.exists(
		"GST OTP Request", {"gstin": gstin, "status": "pending", "expires_at": [">", now_datetime()]}
	)
	if live:
		return False
	doc = frappe.get_doc("GSTIN", gstin)
	doc.consent_status = "expired"
	doc.flags.ignore_auto_status = True
	doc.flags.otp_expired = True
	doc.save(ignore_permissions=True)  # notifies "OTP expired" (litwatch/gstin_status.py)
	return True


def expire_otp_requests():
	"""Mark pending OTP requests past expires_at as expired, and their waiting GSTINs as expired."""
	stale = frappe.get_all(
		"GST OTP Request",
		filters={"status": "pending", "expires_at": ["<", now_datetime()]},
		fields=["name", "gstin"],
		limit_page_length=500,
	)
	if not stale:
		return 0
	frappe.db.sql(
		"UPDATE `tabGST OTP Request` SET status = 'expired' WHERE name IN %(n)s", {"n": [r.name for r in stale]}
	)
	count = 0
	for gstin in sorted({r.gstin for r in stale if r.gstin}):
		try:
			count += 1 if _expire_gstin_if_waiting(gstin) else 0
		except Exception:
			frappe.log_error(title=f"LitWatch OTP expiry failed for {gstin}", message=frappe.get_traceback())
	frappe.db.commit()
	return count


# ---------------------------------------------------------------------------
# 3.4b Approve / reject a verified connection (firm staff, in Frappe)
# ---------------------------------------------------------------------------
def _check_approver():
	from litwatch.api.approvals import check_approver

	check_approver()


@frappe.whitelist(methods=["POST"])
def approve_gstin_connection(gstin=None):
	"""verifying -> active (consent valid for consent_valid_days, default 30). Notifies the business's users."""
	_check_approver()
	gstin = str(gstin or _pick(_request_params(), "gstin") or "").strip().upper()
	reg = _get_registration(gstin)
	if reg.consent_status != "verifying":
		frappe.throw(_("GSTIN {0} is not waiting for verification (status: {1})").format(gstin, reg.consent_status))
	_activate(reg)
	frappe.db.commit()
	return _connection_result(reg)


@frappe.whitelist(methods=["POST"])
def reject_gstin_connection(gstin=None, reason=None):
	"""verifying -> ready (or inactive if the business's GSP app is gone). Clears the saved OTP."""
	_check_approver()
	p = _request_params()
	gstin = str(gstin or _pick(p, "gstin") or "").strip().upper()
	reason = str(reason or _pick(p, "reason") or "").strip()
	if not reason:
		frappe.throw(_("reason is required"))
	reg = _get_registration(gstin)
	if reg.consent_status != "verifying":
		frappe.throw(_("GSTIN {0} is not waiting for verification (status: {1})").format(gstin, reg.consent_status))
	from frappe.utils.password import remove_encrypted_password

	reg.rejection_reason = reason[:1000]
	reg.consent_status = "ready"  # GSTIN.validate turns it into inactive if the GSP app is no longer set up
	reg.save(ignore_permissions=True)
	# Clear this GSTIN's own OTP. The Business's Adaequare Settings OTP is shared with its other GSTINs.
	remove_encrypted_password("GSTIN", reg.name, "portal_otp")
	reg.db_set("portal_otp", None, update_modified=False)
	frappe.db.commit()
	return _connection_result(reg)


# ---------------------------------------------------------------------------
# Sync core (shared by "Sync now" and "Run all")
# ---------------------------------------------------------------------------
def _sync_starter():
	"""The person who started a sync: the GST User the request is scoped to (the dashboard calls with
	the shared Administrator key and sends the person in X-LitWatch-GST-User), else the session user."""
	user = scope.scope_user() if getattr(frappe.local, "session", None) else None
	user = user or (frappe.session.user if getattr(frappe.local, "session", None) else None)
	return user if user and user != "Guest" and frappe.db.exists("User", user) else None


def _start_sync(trigger="manual", triggered_by=None):
	"""Remember when, how and by whom this sync started, for its GST Sync Log row."""
	if trigger == "scheduled":
		by = None  # nobody started it
	elif triggered_by and frappe.db.exists("User", triggered_by):
		by = triggered_by
	else:
		by = _sync_starter()
	frappe.local.litwatch_sync = {"started": time.monotonic(), "trigger": trigger, "by": by}


def _write_sync_log(gstin, seen, found, status, sync_run=None, error=None):
	started = getattr(frappe.local, "litwatch_sync", None) or {}
	duration = round(time.monotonic() - started["started"], 1) if started.get("started") else None
	user = started.get("by") if "by" in started else _sync_starter()
	frappe.get_doc(
		{
			"doctype": "GST Sync Log",
			"gstin": gstin,
			"sync_time": now_datetime(),
			"seen": seen,
			"found": found,
			"status": status,
			"sync_run": sync_run,
			"error": error,
			"trigger": started.get("trigger") or "manual",
			"triggered_by": user,
			"duration_seconds": duration,
		}
	).insert(ignore_permissions=True)


def _portal_date(value):
	"""Portal dates are DD/MM/YYYY (or "NA"); return ISO or None."""
	if not value or value == "NA":
		return None
	try:
		return datetime.strptime(value, "%d/%m/%Y").date().isoformat()
	except ValueError:
		return None


def _business_id_for(reg):
	"""Business ID of the GSTIN (GSTIN.business_id)."""
	return str(reg.business_id) if reg.business_id else None


def _save_portal_document(notice_name, meta, payload):
	"""Decode the Base64 PDF, attach it to the Notice as a private file.
	Returns (file_url, hash_ok) where hash_ok is None when the portal sent no hash."""
	content = base64.b64decode(payload.get("data") or "")
	if not content:
		raise gst_portal.PortalError(_("Document {0} came back empty").format(meta.get("id")))
	file_name = payload.get("doc_nam") or meta.get("docName") or f"{meta.get('id')}.pdf"
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": file_name,
			"attached_to_doctype": "Notice",
			"attached_to_name": notice_name,
			"is_private": 1,
			"content": content,
		}
	).insert(ignore_permissions=True)
	expected = (meta.get("hash") or "").lower()
	hash_ok = None if not expected else hashlib.sha256(content).hexdigest() == expected
	return file_doc.file_url, hash_ok


def _import_portal_notice(reg, otp, item):
	"""Fetch details and documents for one portal notice and store it as a Notice."""
	ref_id = item["refId"]
	details = gst_portal.get_notice_details(reg.name, reg.portal_user_id, ref_id, otp=otp) or {}

	metadata = {
		"source": "gst_portal",
		"gstin": reg.name,
		"refId": ref_id,
		"arn": details.get("arn") or item.get("arn"),
		"noticeType": details.get("noticeType"),
		"alertCd": item.get("alertCd"),
		"moduleCd": item.get("moduleCd"),
		"dateOfIssue": details.get("dateOfIssue") or item.get("dateOfIssue"),
		"dateOfIssueIso": _portal_date(details.get("dateOfIssue") or item.get("dateOfIssue")),
		"dueDateOfReply": details.get("dueDateOfReply"),
		"dueDateOfReplyIso": _portal_date(details.get("dueDateOfReply")),
		"dateOfRespond": item.get("dateOfRespond"),
		"taxPeriod": details.get("taxPeriod") or {},
		"fetchedAt": now_datetime().isoformat(),
	}

	notice = frappe.get_doc(
		{
			"doctype": "Notice",
			"naming_series": "DRC-.YYYY.-",
			"client_id": frappe.session.user,
			"business_id": _business_id_for(reg),
			"gstin": reg.name,
			"portal_ref_id": ref_id,
			"portal_metadata": json.dumps(metadata),
		}
	)
	notice.flags.from_sync = True  # one summary notification per sync instead of one per notice
	notice.insert(ignore_permissions=True)

	documents = []
	for kind, entries in (("main", details.get("maindocs") or []), ("supporting", details.get("suppdocs") or [])):
		for entry in entries:
			meta = (entry or {}).get("dcupdtls") or {}
			if not meta.get("id"):
				continue
			payload = gst_portal.download_document(reg.name, reg.portal_user_id, meta["id"], otp=otp) or {}
			file_url, hash_ok = _save_portal_document(notice.name, meta, payload)
			notice.append("document_files", {"file_name": file_url})
			documents.append(
				{
					"kind": kind,
					"documentId": meta.get("id"),
					"docName": payload.get("doc_nam") or meta.get("docName"),
					"docType": meta.get("ty"),
					"contentType": payload.get("ct") or meta.get("ct"),
					"hash": meta.get("hash"),
					"hashVerified": hash_ok,
					"fileUrl": file_url,
				}
			)

	notice.document_identity = json.dumps({"refId": ref_id, "arn": metadata["arn"], "documents": documents})
	notice.save(ignore_permissions=True)
	return notice.name


def _end_session(reg, title, detail):
	"""Mark the GSTIN expired, forget its OTP and tell its users why."""
	from frappe.utils.password import remove_encrypted_password

	from litwatch.notifications import gstin_recipients, notify

	reg.db_set({"consent_status": "expired", "portal_otp": None}, update_modified=False)
	remove_encrypted_password("GSTIN", reg.name, "portal_otp")
	gst_portal.store_otp(reg.name, None)
	notify(
		gstin_recipients(reg.name, reg.business_id),
		title,
		detail,
		kind="sync",
		client=str(reg.business_id) if reg.business_id else None,
		reference_doctype="GSTIN",
		reference_name=reg.name,
	)
	frappe.db.commit()


def _sync_one(reg, sync_run=None):
	"""Pull notices for one registration from the GST portal, store the new ones
	as Notice records (with their PDFs attached) and write GST Sync Log.
	Returns {seen, found, status}."""
	# OTP: the Business's Adaequare Settings "OTP" field first, else the one saved on the GSTIN
	otp = gst_portal.saved_otp(reg.name) or (
		reg.get_password("portal_otp", raise_exception=False) if reg.get("portal_otp") else None
	)

	try:
		portal_notices = gst_portal.list_notices(reg.name, reg.portal_user_id, otp=otp) or []
	except gst_portal.PortalApiAccessDisabled as e:
		# The taxpayer switched API access off (or it lapsed): same as an ended session, with the steps
		_end_session(reg, _("Enable GST API access for {0}").format(reg.name), str(e))
		raise
	except gst_portal.PortalOtpRequired:
		# The portal session is over: the user must reconnect with a fresh OTP.
		from frappe.utils.password import remove_encrypted_password

		reg.db_set({"consent_status": "expired", "portal_otp": None}, update_modified=False)
		remove_encrypted_password("GSTIN", reg.name, "portal_otp")
		gst_portal.store_otp(reg.name, None)
		from litwatch.notifications import business_name, gstin_recipients, notify

		notify(
			gstin_recipients(reg.name, reg.business_id),
			_("Reconnect {0}").format(reg.name),
			_("The GST portal session of {0} ({1}) has ended. Connect it again with a new OTP to keep syncing notices.").format(
				reg.name, business_name(reg.business_id)
			),
			kind="sync",
			client=str(reg.business_id) if reg.business_id else None,
			reference_doctype="GSTIN",
			reference_name=reg.name,
		)
		frappe.db.commit()
		raise gst_portal.PortalError(
			_("GST portal session for {0} has expired. Reconnect the GSTIN with a new OTP.").format(reg.name)
		)

	seen = len(portal_notices)
	found = 0
	errors = []
	for item in portal_notices:
		ref_id = item.get("refId")
		if not ref_id or frappe.db.exists("Notice", {"portal_ref_id": ref_id}):
			continue
		frappe.db.savepoint("import_notice")
		try:
			_import_portal_notice(reg, otp, item)
			found += 1
		except (gst_portal.CallCapReached, gst_portal.PortalOtpRequired, gst_portal.PortalApiAccessDisabled):
			frappe.db.rollback(save_point="import_notice")
			raise
		except Exception as e:
			frappe.db.rollback(save_point="import_notice")
			errors.append(f"{ref_id}: {str(e)[:200]}")
			frappe.log_error(title=f"GST notice import failed: {ref_id}", message=frappe.get_traceback())

	status = "failed" if errors else "ok"
	reg.db_set("last_checked", now_datetime(), update_modified=False)
	_write_sync_log(reg.name, seen, found, status, sync_run=sync_run, error="\n".join(errors)[:1000] or None)
	if found:
		from litwatch.notifications import business_name, gstin_recipients, notify

		business_id = str(reg.business_id) if reg.business_id else None
		notify(
			gstin_recipients(reg.name, business_id),
			_("{0} new notice(s) for {1}").format(found, reg.name),
			_("A sync of {0} ({1}) found {2} new notice(s) on the GST portal.").format(
				reg.name, business_name(business_id), found
			),
			kind="sync",
			client=business_id,
			reference_doctype="GSTIN",
			reference_name=reg.name,
		)
	return {"seen": seen, "found": found, "status": status}


# ---------------------------------------------------------------------------
# 3.5 POST sync_gstin_notices?gstin=
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def sync_gstin_notices(gstin=None):
	gstin = gstin or _pick(_request_params(), "gstin")
	reg = _get_registration(gstin)

	if reg.consent_status != "active":
		frappe.throw(_("GSTIN {0} has no active consent. Connect it first.").format(gstin))

	_start_sync("manual")
	with _portal_errors_shown():
		try:
			result = _sync_one(reg)
			frappe.db.commit()
			return result
		except Exception as e:
			frappe.db.rollback()
			_write_sync_log(gstin, 0, 0, "failed", error=str(e)[:1000])
			frappe.db.commit()
			raise


def run_sync_job(gstin, run_id=None, trigger="manual", triggered_by=None):
	"""Background job queued by run_all_gstin_sync. Not whitelisted."""
	_start_sync(trigger, triggered_by)
	if run_id:
		frappe.db.sql(
			"UPDATE `tabSync Run` SET status = 'running' WHERE name = %s AND status = 'queued'",
			run_id,
		)
		frappe.db.commit()

	try:
		reg = frappe.get_doc("GSTIN", gstin)
		if reg.consent_status != "active":
			_write_sync_log(gstin, 0, 0, "skipped", sync_run=run_id, error="Consent not active")
		else:
			_sync_one(reg, sync_run=run_id)
		frappe.db.commit()
	except Exception as e:
		frappe.db.rollback()
		_write_sync_log(gstin, 0, 0, "failed", sync_run=run_id, error=str(e)[:1000])
		frappe.db.commit()
		frappe.log_error(title=f"GST sync failed for {gstin}", message=frappe.get_traceback())
	finally:
		if run_id:
			_mark_run_progress(run_id)


def _mark_run_progress(run_id):
	frappe.db.sql(
		"UPDATE `tabSync Run` SET gstins_done = IFNULL(gstins_done, 0) + 1 WHERE name = %s",
		run_id,
	)
	queued, done = frappe.db.get_value("Sync Run", run_id, ["gstins_queued", "gstins_done"])
	if (done or 0) >= (queued or 0):
		failed = frappe.db.count("GST Sync Log", {"sync_run": run_id, "status": "failed"})
		frappe.db.set_value(
			"Sync Run",
			run_id,
			{"status": "failed" if failed and failed >= queued else "done", "finished_at": now_datetime()},
		)
	frappe.db.commit()


# ---------------------------------------------------------------------------
# 3.6 POST run_all_gstin_sync
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def run_all_gstin_sync():
	# Only the caller's GSTINs (litwatch/scope.py); unscoped staff calls still sync every GSTIN.
	filters = {"consent_status": "active"}
	allowed = scope.get_scope()
	if allowed is not None:
		filters["business_id"] = ["in", allowed or ["__none__"]]
	if scope.gstin_filter():
		filters["name"] = scope.gstin_filter()  # Individual: only their own GSTINs
	gstins = [
		g
		for g in frappe.get_all("GSTIN", filters=filters, pluck="name", limit_page_length=0)
		if frappe.has_permission("GSTIN", "write", g)
	]

	run_id = f"RUN-{frappe.generate_hash(length=8).upper()}"
	frappe.get_doc(
		{
			"doctype": "Sync Run",
			"run_id": run_id,
			"gstins_queued": len(gstins),
			"gstins_done": 0,
			"started_at": now_datetime(),
			"status": "queued" if gstins else "done",
			"finished_at": None if gstins else now_datetime(),
		}
	).insert(ignore_permissions=True)

	for gstin in gstins:
		frappe.enqueue(
			"litwatch.api.gstin.run_sync_job",
			queue="long",
			timeout=600,
			gstin=gstin,
			run_id=run_id,
			triggered_by=_sync_starter(),  # the job runs without the request's X-LitWatch-GST-User
			enqueue_after_commit=True,
		)

	frappe.db.commit()
	frappe.local.response.http_status_code = 202
	return {"runId": run_id, "gstinsQueued": len(gstins)}


# ---------------------------------------------------------------------------
# Automatic sync (scheduler, 08:10 every day)
# ---------------------------------------------------------------------------
def due_for_auto_sync(now=None):
	"""GSTINs the automatic sync should pull now: active consent, consent not past its end date, and
	not synced (by hand or automatically) within the last auto_sync_every_hours."""
	now = get_datetime(now or now_datetime())
	every = max(cint(frappe.db.get_single_value("Sync Settings", "auto_sync_every_hours")) or 1, 1)
	# 10 minutes of slack, so a GSTIN synced 59 minutes ago isn't skipped when the setting is 1 hour
	recent = add_to_date(now, hours=-every, minutes=10)
	gstins = frappe.get_all(
		"GSTIN",
		filters={"consent_status": "active"},
		fields=["name", "valid_until"],
		limit_page_length=0,
	)
	synced = set(
		frappe.get_all(
			"GST Sync Log",
			filters={"sync_time": [">=", recent], "status": ["in", ["ok", "skipped"]]},
			pluck="gstin",
			limit_page_length=0,
		)
	)
	today_d = getdate(now)
	return [
		g.name
		for g in gstins
		if g.name not in synced and (not g.valid_until or getdate(g.valid_until) >= today_d)
	]


def run_scheduled_sync():
	"""Scheduler (08:10 every day, hooks.py): queue a GST portal sync for every GSTIN that is due, as one Sync Run with
	trigger "scheduled". Does nothing when Automatic sync is off, when the previous automatic run is
	still going, or when the daily GST portal call cap is used up."""
	settings = frappe.get_single("Sync Settings")
	if not cint(settings.get("auto_sync_enabled")):
		return None
	now = now_datetime()
	every = max(cint(settings.get("auto_sync_every_hours")) or 1, 1)
	last = settings.get("auto_sync_last_run")
	if last and get_datetime(last) > add_to_date(now, hours=-every, minutes=5):
		return None
	if frappe.db.exists(
		"Sync Run",
		{
			"trigger": "scheduled",
			"status": ["in", ["queued", "running"]],
			"started_at": [">", add_to_date(now, hours=-2)],
		},
	):
		return None  # the previous automatic run hasn't finished
	cap = gst_portal.call_cap()
	if cap and gst_portal.calls_used_today() >= cap:
		return None

	gstins = due_for_auto_sync(now)
	frappe.db.set_single_value("Sync Settings", "auto_sync_last_run", now)
	if not gstins:
		frappe.db.commit()
		return None
	run_id = f"RUN-{frappe.generate_hash(length=8).upper()}"
	frappe.get_doc(
		{
			"doctype": "Sync Run",
			"run_id": run_id,
			"trigger": "scheduled",
			"gstins_queued": len(gstins),
			"gstins_done": 0,
			"started_at": now,
			"status": "queued",
		}
	).insert(ignore_permissions=True)
	for gstin in gstins:
		frappe.enqueue(
			"litwatch.api.gstin.run_sync_job",
			queue="long",
			timeout=600,
			gstin=gstin,
			run_id=run_id,
			trigger="scheduled",
			enqueue_after_commit=True,
		)
	frappe.db.commit()
	return run_id


# ---------------------------------------------------------------------------
# 3.7 GET get_sync_usage
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_sync_usage():
	today = nowdate()
	today_d = getdate(today)

	token_valid_until = frappe.db.get_value(
		"API Usage Log",
		{"token_valid_until": ["is", "set"]},
		"token_valid_until",
		order_by="log_date desc, modified desc",
	)

	week_start = frappe.utils.add_days(today_d, -today_d.weekday())
	week_end = frappe.utils.add_days(week_start, 6)
	# Notice and skipped-run counts follow the caller's scope; the portal call cap,
	# token and per-endpoint calls are firm-wide (one GSP account) and stay global.
	allowed = scope.get_scope()
	my_gstins = scope.scope_gstins(allowed) if allowed is not None else None
	notice_filters = {
		"portal_ref_id": ["is", "set"],
		"creation": ["between", [f"{week_start} 00:00:00", f"{week_end} 23:59:59"]],
	}
	log_filters = {"status": "skipped"}
	if my_gstins is not None:
		notice_filters["gstin"] = ["in", my_gstins or ["__none__"]]
		log_filters["gstin"] = ["in", my_gstins or ["__none__"]]
	notices_this_week = frappe.db.count(
		"Notice", filters=[[k, *v] for k, v in notice_filters.items()] + scope.notice_exclusion_filters())

	skipped_runs = frappe.db.count("GST Sync Log", filters=log_filters)

	by_endpoint = frappe.db.sql(
		"""
		SELECT endpoint_name AS name, CAST(SUM(calls) AS SIGNED) AS calls, 'today' AS `when`
		FROM `tabAPI Usage Log`
		WHERE log_date = %(today)s
		GROUP BY endpoint_name
		ORDER BY calls DESC
		""",
		{"today": today},
		as_dict=True,
	)

	return {
		"callsUsed": gst_portal.calls_used_today(),
		"callsCap": gst_portal.call_cap(),
		"tokenValidUntil": str(token_valid_until) if token_valid_until else None,
		"noticesThisWeek": notices_this_week,
		"skippedRuns": skipped_runs,
		"byEndpoint": by_endpoint,
	}


# ---------------------------------------------------------------------------
# 3.8 GET get_sync_log?gstin=
# ---------------------------------------------------------------------------
@frappe.whitelist(methods=["GET"])
def get_sync_log(gstin=None):
	filters = {}
	if gstin:
		if not frappe.db.exists("GSTIN", gstin):
			frappe.throw(_("GSTIN {0} not found").format(gstin), frappe.DoesNotExistError)
		scope.check_gstin(gstin)
		filters["gstin"] = gstin
	else:
		allowed = scope.get_scope()
		if allowed is not None:
			filters["gstin"] = ["in", scope.scope_gstins(allowed) or ["__none__"]]

	rows = frappe.get_all(
		"GST Sync Log",
		filters=filters,
		fields=["sync_time as time", "gstin", "seen", "found", "status"],
		order_by="sync_time desc",
		limit_page_length=100,
	)
	for r in rows:
		r["time"] = _iso(r.get("time"))
	return rows
