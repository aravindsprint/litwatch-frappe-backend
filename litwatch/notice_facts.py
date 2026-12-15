# apps/litwatch/litwatch/notice_facts.py
"""
The facts the filter dropdowns and list rows share: which business, GSTIN, FY and notice type
a Notice or a Payment belongs to. One place, so the dropdown counts and the row values always agree.

Notice
  client_key   the Business that owns the notice's GSTIN (GSTIN.business_id); without one, Notice.business_id
  gstin        Notice.gstin, else portal_metadata.gstin, else taxpayer.gstin (AI extraction) when that
               GSTIN belongs to the notice's own business
  fys          every FY the notice covers, "2023-24" form, in the notice's own order:
               notice.financial_years, else the FYs of notice.tax_periods[].start_date,
               else portal_metadata.taxPeriod (fromYear + fromMonth)
  fy           the first of fys (None when unknown)
  notice_type  the form of its main document: the first proceeding_documents[].form_code, else
               document_identity.notice_form, else portal_metadata.noticeType (e.g. "REMINDER"), else
               notice.type / notice.notice_type / document_identity.type / notice.form

Payment
  client_key   the Business that owns Payment.gstin, else Payment.client
  gstin        Payment.gstin, else the linked notice's gstin
  fy           Payment.fy, else the linked notice's fy
  notice_type  the linked notice's notice_type (None when no notice is linked)
"""

import json
import re

import frappe

FY_RE = re.compile(r"(\d{4})\s*[-–—/]\s*(\d{4}|\d{2})")
MONTHS = {m: i for i, m in enumerate(
	["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}

# Notice columns read for the facts; JSON parts are cut out in SQL so big JSON (extracted text) is never
# loaded. A column a site does not have (proceeding_documents is a Custom Field on some sites) reads as NULL.
NOTICE_FACT_COLUMNS = [
	("portal_metadata", "`tabNotice`.portal_metadata", "portal_metadata"),
	("taxpayer", "JSON_EXTRACT(`tabNotice`.taxpayer, '$.gstin')", "tp_gstin"),
	("notice", "JSON_EXTRACT(`tabNotice`.notice, '$.financial_years')", "fin_years"),
	("notice", "JSON_EXTRACT(`tabNotice`.notice, '$.tax_periods[*].start_date')", "period_starts"),
	("proceeding_documents", "JSON_EXTRACT(`tabNotice`.proceeding_documents, '$[*].form_code')", "form_codes"),
	("document_identity", "JSON_EXTRACT(`tabNotice`.document_identity, '$.notice_form')", "notice_form"),
	("notice", "JSON_EXTRACT(`tabNotice`.notice, '$.type')", "type_1"),
	("notice", "JSON_EXTRACT(`tabNotice`.notice, '$.notice_type')", "type_2"),
	("document_identity", "JSON_EXTRACT(`tabNotice`.document_identity, '$.type')", "type_3"),
	("notice", "JSON_EXTRACT(`tabNotice`.notice, '$.form')", "type_4"),
]


def _notice_fact_sql(where):
	cols = []
	for column, expr, alias in NOTICE_FACT_COLUMNS:
		cols.append(f"{expr if frappe.db.has_column('Notice', column) else 'NULL'} AS {alias}")
	return f"""
		SELECT `tabNotice`.name, `tabNotice`.business_id, `tabNotice`.gstin, {", ".join(cols)},
			(SELECT COUNT(*) FROM `tabNotice Document File` f
				WHERE f.parenttype = 'Notice' AND f.parent = `tabNotice`.name) AS file_count
		FROM `tabNotice`
		WHERE {where or "1=1"}
	"""


def _load(value):
	if value is None or isinstance(value, (dict, list)):
		return value
	if isinstance(value, (bytes, bytearray)):
		value = value.decode()
	value = str(value).strip()
	if not value:
		return None
	try:
		return json.loads(value)
	except ValueError:
		return value


def _value(v):
	"""AI fields come as a plain value or as {"value": ..., "origin": ...}."""
	v = _load(v)
	if isinstance(v, dict):
		v = v.get("value")
	if isinstance(v, str):
		v = v.strip()
	return v or None


def normalize_fy(v):
	"""'FY 2021-22', '2021-22', '2021-2022', 'FY2021–22' -> '2021-22'; anything else -> None."""
	v = _value(v)
	if not isinstance(v, str):
		return None
	m = FY_RE.search(v)
	if not m:
		return None
	start, end = int(m.group(1)), m.group(2)
	if int(end[-2:]) != (start + 1) % 100:
		return None
	return f"{start}-{str(start + 1)[-2:]}"


def fy_of_date(d):
	"""'2023-04-01' -> '2023-24' (Indian FY starts 1 April)."""
	d = _value(d)
	if not isinstance(d, str) or not re.match(r"\d{4}-\d{2}", d):
		return None
	y, m = int(d[:4]), int(d[5:7])
	start = y if m >= 4 else y - 1
	return f"{start}-{str(start + 1)[-2:]}"


def _unique(items):
	out = []
	for i in items:
		if i and i not in out:
			out.append(i)
	return out


def notice_fys(fin_years=None, period_starts=None, portal_meta=None):
	years, starts = _load(fin_years), _load(period_starts)
	fys = _unique(normalize_fy(v) for v in years) if isinstance(years, list) else []
	if not fys and isinstance(starts, list):
		fys = _unique(fy_of_date(d) for d in starts)
	if not fys and isinstance(portal_meta, dict):
		tp = portal_meta.get("taxPeriod")
		if isinstance(tp, dict) and tp.get("fromYear"):
			month = MONTHS.get(str(tp.get("fromMonth") or "APR").upper()[:3], 4)
			try:
				fys = _unique([fy_of_date(f"{int(tp['fromYear']):04d}-{month:02d}-01")])
			except (TypeError, ValueError):
				fys = []
	return fys


def notice_type(form_codes=None, notice_form=None, portal_meta=None, other_types=None):
	codes = _load(form_codes)
	if isinstance(codes, list):
		for c in codes:
			c = _value(c)
			if c:
				return str(c)
	nf = _value(notice_form)
	if nf:
		return str(nf)
	if isinstance(portal_meta, dict):
		t = portal_meta.get("noticeType") or portal_meta.get("notice_type")
		if t:
			return str(t).strip()
	others = other_types if isinstance(other_types, list) else _load(other_types)
	# the Command Hub's other keys: notice.type / notice_type / form, document_identity.type
	for t in (others if isinstance(others, list) else []):
		t = _value(t)
		if t:
			return str(t)
	return None


def gstin_owners():
	"""{GSTIN: Business ID} for every GSTIN that has a Business."""
	return {g: str(b) for g, b in frappe.get_all(
		"GSTIN", filters={"business_id": ["is", "set"]}, fields=["name", "business_id"], as_list=True)}


def notice_fact(row, owners):
	meta = _load(row.get("portal_metadata"))
	meta = meta if isinstance(meta, dict) else {}
	business = str(row.get("business_id")) if row.get("business_id") else None
	gstin = (row.get("gstin") or meta.get("gstin") or "").strip().upper() or None
	client_key = owners.get(gstin) or business
	if not gstin:
		# a manual upload has no GSTIN field: use the extracted taxpayer GSTIN, but only when it is
		# one of the notice's own business's GSTINs (a PDF uploaded under another business stays there)
		tp = str(_value(row.get("tp_gstin")) or "").strip().upper()
		if tp and business and owners.get(tp) == business:
			gstin = tp
	fys = notice_fys(row.get("fin_years"), row.get("period_starts"), meta)
	return frappe._dict(
		id=row["name"],
		client_key=client_key,
		gstin=gstin,
		fy=fys[0] if fys else None,
		fys=fys,
		notice_type=notice_type(row.get("form_codes"), row.get("notice_form"), meta,
		                        [row.get(f"type_{i}") for i in range(1, 5)]),
		has_documents=bool(row.get("file_count")),
	)


def notice_facts(where="1=1", values=None, owners=None):
	"""Facts of the Notices matching a SQL condition on `tabNotice`."""
	owners = gstin_owners() if owners is None else owners
	rows = frappe.db.sql(_notice_fact_sql(where), values or {}, as_dict=True)
	return [notice_fact(r, owners) for r in rows]


def facts_by_name(names, owners=None):
	if not names:
		return {}
	return {f.id: f for f in notice_facts("`tabNotice`.name in %(names)s", {"names": tuple(names)}, owners)}


def payment_facts(where="1=1", values=None, owners=None):
	"""Facts of the Payments matching a SQL condition on `tabPayment`."""
	owners = gstin_owners() if owners is None else owners
	rows = frappe.db.sql(
		f"""SELECT name, client, gstin, fy, notice FROM `tabPayment` WHERE {where or '1=1'}""",
		values or {}, as_dict=True,
	)
	linked = facts_by_name(_unique(r.notice for r in rows if r.notice), owners)
	out = []
	for r in rows:
		n = linked.get(r.notice) if r.notice else None
		gstin = (r.gstin or (n.gstin if n else None) or "").strip().upper() or None
		out.append(frappe._dict(
			id=r.name,
			notice=r.notice or None,
			client_key=owners.get(gstin) or (str(r.client) if r.client else None),
			gstin=gstin,
			fy=normalize_fy(r.fy) or (n.fy if n else None),
			notice_type=n.notice_type if n else None,
		))
	return out


def notice_type_of(notice_name):
	f = facts_by_name([notice_name]).get(notice_name) if notice_name else None
	return f.notice_type if f else None


def sync_payment_notice_type(notice_name):
	"""Notice saved (e.g. after AI extraction): copy its type to the payments linked to it."""
	if not notice_name or not frappe.db.exists("Payment", {"notice": notice_name}):
		return
	t = notice_type_of(notice_name)
	frappe.db.sql(
		"""UPDATE `tabPayment` SET notice_type = %s WHERE notice = %s AND IFNULL(notice_type, '') != IFNULL(%s, '')""",
		(t, notice_name, t),
	)
