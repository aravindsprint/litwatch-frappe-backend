# apps/litwatch/litwatch/api/list_sql.py
"""
The list resources that need SQL beyond frappe.get_list (litwatch.api.lists):

  notices    Notice Register and Command Hub: due-date buckets, any-FY match, NULL due dates last,
             a summary of the due buckets
  payments   Payment Register: GSTIN / FY fall back to the linked notice's, tax rows nested, a summary
  sync-runs  Portal Sync retrieval log (GST Sync Log): outcome and trigger

Every query carries the same tenant scope as the rest of the API (litwatch/scope.py).
"""

from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from litwatch import scope
from litwatch.api.lists import clean, client_options

DUE_BUCKETS = ("overdue", "due_7", "due_14", "due_30", "later", "no_date")
SOURCES = {"GST Portal": "gst_portal", "Manual Upload": "manual"}
OUTCOMES = {"success": "ok", "skipped": "skipped", "failed": "failed"}
TRIGGERS = ("scheduled", "manual")


class Query:
	"""WHERE conditions and their values, built up step by step."""

	def __init__(self):
		self.conds, self.values = [], {}

	def add(self, cond, **values):
		self.conds.append(f"({cond})")
		self.values.update(values)

	def any_of(self, parts, **values):
		"""parts: [(condition, {values})]; matches when any part does."""
		if parts:
			self.conds.append("(" + " OR ".join(c for c, _v in parts) + ")")
			for _c, v in parts:
				self.values.update(v)
		self.values.update(values)

	def like_any(self, columns, text):
		if text:
			self.add(" OR ".join(f"{c} LIKE %(search)s" for c in columns), search=f"%{text}%")

	def where(self, skip=()):
		conds = [c for c in self.conds if c not in skip]
		return " AND ".join(conds) or "1=1"


def _order(column, direction, tiebreak):
	"""NULLs last for both directions, then the tiebreaker."""
	d = "DESC" if direction == "desc" else "ASC"
	return f"{column} IS NULL, {column} {d}, {tiebreak} {d}"


def _client(key):
	"""A client key the caller may see, or None when it does not exist (no rows, not an error)."""
	key = str(key or "").strip()
	business = key if frappe.db.exists("Business", key) else None
	if not business:
		alt = frappe.db.get_value("Business", {"short_name": key.upper()}, "name")
		business = str(alt) if alt else None
	if business:
		scope.check_business(business)  # another tenant's client: 403
	return business


def _business_gstins(business):
	return frappe.get_all("GSTIN", filters={"business_id": business}, pluck="name") if business else []


def _date_range(q, column, p, name="d"):
	if p.date_from:
		q.add(f"{column} >= %({name}_from)s", **{f"{name}_from": f"{p.date_from} 00:00:00"})
	if p.date_to:
		q.add(f"{column} <= %({name}_to)s", **{f"{name}_to": f"{p.date_to} 23:59:59.999999"})


# ---------------------------------------------------------------------------
# notices
# ---------------------------------------------------------------------------
def _due_parts(buckets, today):
	t = lambda days: today + timedelta(days=days)  # noqa: E731
	sql = {
		"overdue": ("n.list_due_date < %(due_today)s", {}),
		"due_7": ("n.list_due_date BETWEEN %(due_today)s AND %(due_7)s", {}),
		"due_14": ("n.list_due_date BETWEEN %(due_8)s AND %(due_14)s", {}),
		"due_30": ("n.list_due_date BETWEEN %(due_15)s AND %(due_30)s", {}),
		"later": ("n.list_due_date > %(due_30)s", {}),
		"no_date": ("n.list_due_date IS NULL", {}),
	}
	values = {
		"due_today": today,
		"due_7": t(7),
		"due_8": t(8),
		"due_14": t(14),
		"due_15": t(15),
		"due_30": t(30),
	}
	return [sql[b] for b in buckets], values


def _bucket_case(today):
	return """CASE
		WHEN n.list_due_date IS NULL THEN 'no_date'
		WHEN n.list_due_date < %(due_today)s THEN 'overdue'
		WHEN n.list_due_date <= %(due_7)s THEN 'due_7'
		WHEN n.list_due_date <= %(due_14)s THEN 'due_14'
		WHEN n.list_due_date <= %(due_30)s THEN 'due_30'
		ELSE 'later' END"""


def notices(p):
	f = p.filters
	if not f.get("client"):
		frappe.throw(_("client is required for notices"))
	if len(f["client"]) > 1:
		frappe.throw(_("notices takes one client"))
	business = _client(f["client"][0])
	empty = {"data": [], "total_count": 0, "summary": {b: 0 for b in DUE_BUCKETS}}
	if not business:
		return empty

	today = getdate(nowdate())
	q = Query()
	gstins = _business_gstins(business)
	mine = scope.get_gstin_scope()
	if mine is not None:  # Individual: only their own GSTINs of this business
		gstins = [g for g in gstins if g in mine]
	own = "n.business_id = %(business)s"
	q.add(
		own + (" OR n.gstin IN %(business_gstins)s" if gstins else ""),
		business=business,
		business_gstins=tuple(gstins) or ("",),
	)
	cond = scope.notice_query()  # tenant scope + no temporary uploads + no misfiled notices for clients
	if cond:
		q.add(cond.replace("`tabNotice`", "n"))
	else:
		q.add(scope.notice_exclusion_sql("n"))

	if f.get("gstin"):
		q.add("n.list_gstin IN %(gstins)s", gstins=tuple(g.upper() for g in f["gstin"]))
	if f.get("fy"):
		q.any_of([(f"n.list_fys LIKE %(fy_{i})s", {f"fy_{i}": f"%,{fy},%"}) for i, fy in enumerate(f["fy"])])
	if f.get("type"):
		q.add("n.list_family IN %(families)s", families=tuple(t.upper() for t in f["type"]))
	q.like_any(["n.name", "n.list_gstin", "n.list_state", "n.list_form", "n.list_section"], p.search)
	column = "n.list_due_date" if p.sort_by == "due_date" else "n.list_issue_date"
	if p.date_from:
		q.add(f"{column} >= %(d_from)s", d_from=p.date_from)
	if p.date_to:
		q.add(f"{column} <= %(d_to)s", d_to=p.date_to)

	# the due buckets: the cards ignore them
	parts, due_values = _due_parts([b for b in f.get("due", []) if b in DUE_BUCKETS], today)
	bad = [b for b in f.get("due", []) if b not in DUE_BUCKETS]
	if bad:
		frappe.throw(_("due must be one of {0}, not {1}").format(", ".join(DUE_BUCKETS), ", ".join(bad)))
	before_due = q.where()
	q.values.update(due_values)
	if parts:
		q.any_of(parts)

	summary = {b: 0 for b in DUE_BUCKETS}
	for bucket, count in frappe.db.sql(
		f"SELECT {_bucket_case(today)} AS bucket, COUNT(*) FROM `tabNotice` n WHERE {before_due} GROUP BY bucket",
		q.values,
	):
		summary[bucket] = cint(count)

	where = q.where()
	total = cint(frappe.db.sql(f"SELECT COUNT(*) FROM `tabNotice` n WHERE {where}", q.values)[0][0])
	rows = []
	if p.start < total:
		rows = frappe.db.sql(
			f"""SELECT n.name, n.business_id, n.gstin AS own_gstin, n.list_gstin, n.list_form, n.list_section,
				n.list_state, n.list_fy, n.list_fys, n.list_amount, n.list_risk, n.list_status,
				n.list_issue_date, n.list_due_date, n.docstatus, n.creation, n.proceeding_stage,
				n.proceeding_id, n.originating_scn_reference, n.notice_source, n.portal_ref_id
			FROM `tabNotice` n WHERE {where}
			ORDER BY {_order(column, p.sort_order, "n.name")}
			LIMIT %(limit)s OFFSET %(offset)s""",
			{**q.values, "limit": p.page_size, "offset": p.start},
			as_dict=True,
		)
	return {"data": _notice_rows(rows, business, today), "total_count": total, "summary": summary}


def _notice_rows(rows, business, today):
	if not rows:
		return []
	b = frappe.db.get_value("Business", business, ["business_name", "default_consultant"], as_dict=True) or {}
	consultant = b.get("default_consultant")  # Consultant is named by its consultant_name
	cities = dict(
		frappe.get_all(
			"GSTIN",
			filters={"name": ["in", list({r.list_gstin for r in rows if r.list_gstin}) or ["__none__"]]},
			fields=["name", "city"],
			as_list=True,
		)
	)
	out = []
	for r in rows:
		due = getdate(r.list_due_date) if r.list_due_date else None
		fys = [fy for fy in (r.list_fys or "").split(",") if fy]
		out.append(
			{
				"id": r.name,
				"client": str(r.business_id) if r.business_id else None,
				"gstin": r.list_gstin or r.own_gstin,
				"type": r.list_form,
				"section": r.list_section,
				"state": r.list_state,
				"fy": r.list_fy,
				"fys": fys,
				"amount": flt(r.list_amount),
				"risk": r.list_risk,
				"status": r.list_status or "Extraction",
				"issue_date": clean(r.list_issue_date),
				"due_date": clean(r.list_due_date),
				"due_in_days": (due - today).days if due else None,
				"doc_status": {0: "Draft", 1: "Submitted", 2: "Cancelled"}.get(cint(r.docstatus), "Draft"),
				"added_on": clean(getdate(r.creation)) if r.creation else None,
				"proceeding_stage": r.proceeding_stage,
				"proceeding_id": r.proceeding_id,
				"scn_reference": r.originating_scn_reference,
				"source": SOURCES.get(r.notice_source) or ("gst_portal" if r.portal_ref_id else "manual"),
				# Command Hub
				"label": b.get("business_name"),
				"city": cities.get(r.list_gstin),
				"consultant": consultant,
			}
		)
	return out


def _notice_scope_where(client=None):
	"""Notices the caller may see (optionally one client), as (where, values) on alias n."""
	q = Query()
	if client:
		business = _client(client)
		if not business:
			return None
		gstins = _business_gstins(business)
		q.add(
			"n.business_id = %(business)s" + (" OR n.gstin IN %(business_gstins)s" if gstins else ""),
			business=business,
			business_gstins=tuple(gstins) or ("",),
		)
	cond = scope.notice_query()
	q.add(cond.replace("`tabNotice`", "n") if cond else scope.notice_exclusion_sql("n"))
	return q


def notice_options(text=None, limit=20, client=None):
	q = _notice_scope_where(client)
	if q is None:
		return {}
	where, values = q.where(), q.values

	def distinct(column):
		like = f" AND {column} LIKE %(opt)s" if text else ""
		return frappe.db.sql(
			f"""SELECT DISTINCT {column} FROM `tabNotice` n WHERE {where} AND IFNULL({column}, '') != ''{like}
			ORDER BY {column} LIMIT %(opt_limit)s""",
			{**values, "opt": f"%{text}%", "opt_limit": limit},
			pluck=True,
		)

	fys = set()
	for value in frappe.db.sql(
		f"SELECT DISTINCT n.list_fys FROM `tabNotice` n WHERE {where} AND IFNULL(n.list_fys, '') != ''",
		values,
		pluck=True,
	):
		fys.update(fy for fy in value.split(",") if fy and (not text or text in fy))
	return {
		"type": distinct("n.list_family"),
		"gstin": distinct("n.list_gstin"),
		"fy": sorted(fys, reverse=True)[:limit],
	}


# ---------------------------------------------------------------------------
# payments
# ---------------------------------------------------------------------------
PAY_GSTIN = "COALESCE(NULLIF(`tabPayment`.gstin, ''), n.list_gstin, n.gstin)"
PAY_FY = "COALESCE(NULLIF(`tabPayment`.fy, ''), n.list_fy)"
PAY_FROM = "`tabPayment` LEFT JOIN `tabNotice` n ON n.name = `tabPayment`.notice"
PAY_SORT = {
	"payment_date": "`tabPayment`.payment_date",
	"amount_paid": "`tabPayment`.amount_paid",
	"balance": "`tabPayment`.balance",
}


def _payment_scope(q, client=None):
	cond = scope.payment_query()  # tenant scope + no payments of misfiled notices
	if cond:
		q.add(cond)
	if client:
		business = _client(client)
		if not business:
			return False
		gstins = _business_gstins(business)
		q.add(
			"`tabPayment`.client = %(business)s"
			+ (f" OR {PAY_GSTIN} IN %(business_gstins)s" if gstins else ""),
			business=business,
			business_gstins=tuple(gstins) or ("",),
		)
	return True


def payments(p):
	f = p.filters
	empty = {
		"data": [],
		"total_count": 0,
		"summary": {"total_paid": 0, "total_balance": 0, "outstanding_count": 0, "cleared_count": 0},
	}
	if len(f.get("client", [])) > 1:
		frappe.throw(_("payments takes one client"))
	q = Query()
	if not _payment_scope(q, (f.get("client") or [None])[0]):
		return empty
	if f.get("gstin"):
		q.add(f"{PAY_GSTIN} IN %(gstins)s", gstins=tuple(g.upper() for g in f["gstin"]))
	if f.get("fy"):
		q.add(f"{PAY_FY} IN %(fys)s", fys=tuple(f["fy"]))
	if f.get("type"):
		q.add("`tabPayment`.payment_type IN %(types)s", types=tuple(f["type"]))
	q.like_any(
		[
			"`tabPayment`.notice",
			"`tabPayment`.bank_reference",
			PAY_GSTIN,
			"`tabPayment`.remarks",
			"`tabPayment`.name",
		],
		p.search,
	)
	if p.date_from:
		q.add("`tabPayment`.payment_date >= %(d_from)s", d_from=p.date_from)
	if p.date_to:
		q.add("`tabPayment`.payment_date <= %(d_to)s", d_to=p.date_to)
	before_status = q.where()

	status = f.get("status", [])
	bad = [s for s in status if s not in ("outstanding", "cleared")]
	if bad:
		frappe.throw(_("status must be outstanding or cleared, not {0}").format(", ".join(bad)))
	parts = []
	if "outstanding" in status:
		parts.append(("IFNULL(`tabPayment`.balance, 0) > 0", {}))
	if "cleared" in status:
		parts.append(("IFNULL(`tabPayment`.balance, 0) <= 0", {}))
	if parts and len(parts) < 2:
		q.any_of(parts)

	s = frappe.db.sql(
		f"""SELECT IFNULL(SUM(`tabPayment`.amount_paid), 0) paid, IFNULL(SUM(`tabPayment`.balance), 0) balance,
			SUM(IFNULL(`tabPayment`.balance, 0) > 0) outstanding, SUM(IFNULL(`tabPayment`.balance, 0) <= 0) cleared
		FROM {PAY_FROM} WHERE {before_status}""",
		q.values,
		as_dict=True,
	)[0]
	summary = {
		"total_paid": flt(s.paid),
		"total_balance": flt(s.balance),
		"outstanding_count": cint(s.outstanding),
		"cleared_count": cint(s.cleared),
	}

	where = q.where()
	total = cint(frappe.db.sql(f"SELECT COUNT(*) FROM {PAY_FROM} WHERE {where}", q.values)[0][0])
	rows = []
	if p.start < total:
		rows = frappe.db.sql(
			f"""SELECT `tabPayment`.name, `tabPayment`.client, `tabPayment`.notice, `tabPayment`.notice_type,
				{PAY_GSTIN} AS gstin, `tabPayment`.payment_type, {PAY_FY} AS fy, `tabPayment`.payment_date,
				`tabPayment`.amount_paid, `tabPayment`.bank_reference, `tabPayment`.demand,
				`tabPayment`.voluntary_payment, `tabPayment`.payment_under_protest, `tabPayment`.pre_deposit,
				`tabPayment`.balance, `tabPayment`.interest, `tabPayment`.penalty, `tabPayment`.remarks,
				`tabPayment`.receipt, `tabPayment`.recorded_by
			FROM {PAY_FROM} WHERE {where}
			ORDER BY {_order(PAY_SORT[p.sort_by], p.sort_order, "`tabPayment`.name")}
			LIMIT %(limit)s OFFSET %(offset)s""",
			{**q.values, "limit": p.page_size, "offset": p.start},
			as_dict=True,
		)
	# page the payments first, then nest their tax rows
	taxes = {}
	if rows:
		for t in frappe.get_all(
			"Tax Breakdown",
			filters={"parenttype": "Payment", "parent": ["in", [r.name for r in rows]]},
			fields=["parent", "idx", "tax_type", "amount", "rate"],
			order_by="idx asc",
		):
			taxes.setdefault(t.parent, []).append(
				{"idx": t.idx, "tax_type": t.tax_type, "amount": flt(t.amount), "rate": flt(t.rate)}
			)
	money = (
		"amount_paid",
		"demand",
		"voluntary_payment",
		"payment_under_protest",
		"pre_deposit",
		"balance",
		"interest",
		"penalty",
	)
	data = []
	for r in rows:
		row = {k: clean(v) for k, v in r.items()}
		for k in money:
			row[k] = flt(r.get(k))
		row["client"] = str(r.client) if r.client else None
		row["tax_breakdown"] = taxes.get(r.name, [])
		data.append(row)
	return {"data": data, "total_count": total, "summary": summary}


def payment_options(text=None, limit=20, client=None):
	q = Query()
	if not _payment_scope(q, client):
		return {}
	where, values = q.where(), q.values

	def distinct(expr):
		like = f" AND {expr} LIKE %(opt)s" if text else ""
		return frappe.db.sql(
			f"""SELECT DISTINCT {expr} AS v FROM {PAY_FROM} WHERE {where} AND IFNULL({expr}, '') != ''{like}
			ORDER BY v LIMIT %(opt_limit)s""",
			{**values, "opt": f"%{text}%", "opt_limit": limit},
			pluck=True,
		)

	fys = distinct(PAY_FY)
	return {
		"type": distinct("`tabPayment`.payment_type"),
		"gstin": distinct(PAY_GSTIN),
		"fy": sorted(fys, reverse=True),
		"client": client_options(text, limit),
	}


# ---------------------------------------------------------------------------
# sync-runs (GST Sync Log)
# ---------------------------------------------------------------------------
OUTCOME_SQL = "CASE l.status WHEN 'ok' THEN 'success' WHEN 'skipped' THEN 'skipped' ELSE 'failed' END"


def _sync_scope(q):
	allowed = scope.get_scope()
	if allowed is not None:
		gstins = scope.scope_gstins(allowed)
		q.add("l.gstin IN %(scope_gstins)s", scope_gstins=tuple(gstins) or ("",))


def sync_runs(p):
	f = p.filters
	q = Query()
	_sync_scope(q)
	if f.get("outcome"):
		bad = [o for o in f["outcome"] if o not in OUTCOMES]
		if bad:
			frappe.throw(_("outcome must be one of {0}, not {1}").format(", ".join(OUTCOMES), ", ".join(bad)))
		q.add("l.status IN %(statuses)s", statuses=tuple(OUTCOMES[o] for o in f["outcome"]))
	if f.get("trigger"):
		bad = [t for t in f["trigger"] if t not in TRIGGERS]
		if bad:
			frappe.throw(_("trigger must be scheduled or manual, not {0}").format(", ".join(bad)))
		q.add("IFNULL(l.`trigger`, 'manual') IN %(triggers)s", triggers=tuple(f["trigger"]))
	if f.get("gstin"):
		q.add("l.gstin IN %(gstins)s", gstins=tuple(g.upper() for g in f["gstin"]))
	q.like_any(["l.gstin"], p.search)
	_date_range(q, "l.sync_time", p)

	where = q.where()
	total = cint(frappe.db.sql(f"SELECT COUNT(*) FROM `tabGST Sync Log` l WHERE {where}", q.values)[0][0])
	rows = []
	if p.start < total:
		rows = frappe.db.sql(
			f"""SELECT l.sync_time AS time, l.gstin, l.seen, l.found, l.status, {OUTCOME_SQL} AS outcome,
				IFNULL(l.`trigger`, 'manual') AS `trigger`, l.triggered_by, l.error AS reason,
				l.duration_seconds, l.name
			FROM `tabGST Sync Log` l WHERE {where}
			ORDER BY {_order("l.sync_time", p.sort_order, "l.name")}
			LIMIT %(limit)s OFFSET %(offset)s""",
			{**q.values, "limit": p.page_size, "offset": p.start},
			as_dict=True,
		)
	data = []
	for r in rows:
		row = {k: clean(v) for k, v in r.items()}
		row["seen"], row["found"] = cint(r.seen), cint(r.found)
		# Float columns store 0 for "not recorded" (syncs before 25 Dec 2026): send null
		row["duration_seconds"] = flt(r.duration_seconds) if r.duration_seconds else None
		data.append(row)
	return {"data": data, "total_count": total}


def sync_run_options(text=None, limit=20, client=None):
	q = Query()
	_sync_scope(q)
	like = " AND l.gstin LIKE %(opt)s" if text else ""
	gstins = frappe.db.sql(
		f"""SELECT DISTINCT l.gstin FROM `tabGST Sync Log` l WHERE {q.where()} AND IFNULL(l.gstin, '') != ''{like}
		ORDER BY l.gstin LIMIT %(opt_limit)s""",
		{**q.values, "opt": f"%{text}%", "opt_limit": limit},
		pluck=True,
	)
	return {"outcome": list(OUTCOMES), "trigger": list(TRIGGERS), "gstin": gstins}
