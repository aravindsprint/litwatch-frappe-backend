import re

import frappe

# Agreed 26 Dec 2026: (Business name, business_name) -> short_name. Applied only where the business
# still has that name, so other sites are untouched.
AGREED = {
	(12, "Umbrella Fashion"): "UMBF",
	(13, "test business"): "TBIZ",
	(14, "testt"): "TESTT",
	(18, "Test Portal Biz 2"): "TPB2",
	(34, "VCOLLAB ETIQUETTE PRIVATE LIMITED"): "VCLB",
	(35, "VCOLLAB ETIQUETTE PRIVATE LIMITED (SEZ)"): "VCLBS",
	(36, "URBSCALE TECHNOLOGIES PRIVATE LIMITED"): "URBS",
	(37, "THARM VENTURES PRIVATE LIMITED"): "THARM",
	(38, "CHINNU CONSUMER GOODS"): "CHNU",
	(39, "DAMAZETECH SOLUTIONS (OPC) PRIVATE LIMITED"): "DMZT",
	(40, "STARHOME ENTERPRISES"): "STRH",
	(41, "THRIVE FITNESS COMPANY"): "THRV",
	(42, "SG ENTERPRISES"): "SGENT",
	(43, "KOSHE BY SURABHI"): "KOSHE",
	(44, "REVOLUTE INFRA SOLUTIONS"): "RVLT",
	(45, "ABN WAREHOUSES"): "ABNW",
	(46, "ABN AUTO CARE"): "ABNA",
	(47, "AGASTYA IMPORTS"): "AGST",
	(48, "PLANKTON ENERGY SOLUTIONS"): "PLNK",
	(49, "NOVALITH"): "NOVA",
	(50, "EARENDEL"): "EARN",
	(51, "UNITED VENTURES"): "UNTV",
	(52, "SENSOPER CONTROLS AND RENEWABLES"): "SNSP",
	(60, "SARATHI GIZMO-CAPITAL LIMITED"): "SGCL",
	(62, "SARATHI GLOBAL-PROMOTERS LLP"): "SGPL",
	(70, "Sri Murugan Textiles"): "SMT2",
	(6, "Test"): "TEST",
	(33, "dw"): "DW",
	(9, "Acme Corporation"): "ACME",
	(11, "Beta Industries"): "BETA",
	(64, "Test 2"): "TST2",
	(66, "test business1"): "TB1",
	(69, "test business"): "TB2",
}
VALID = re.compile(r"[A-Z0-9]{2,6}")


def execute():
	"""Every Business gets a valid, unique short_name before the field becomes mandatory and unique
	(Notice case names start with it). Runs before the model sync adds the unique index."""
	from litwatch.litwatch.doctype.business.business import suggest_short_name

	rows = frappe.db.sql("SELECT name, business_name, short_name FROM `tabBusiness`", as_dict=True)
	for r in rows:
		code = AGREED.get((int(r.name) if str(r.name).isdigit() else r.name, r.business_name))
		if code:
			frappe.db.sql("UPDATE `tabBusiness` SET short_name = %s WHERE name = %s", (code, r.name))
	# anything still empty, invalid or used twice: upper-case it, else make one from the name
	seen = set()
	for r in frappe.db.sql(
		"SELECT name, business_name, short_name FROM `tabBusiness` ORDER BY creation, name", as_dict=True
	):
		code = (r.short_name or "").strip().upper()
		if not VALID.fullmatch(code) or code in seen:
			frappe.db.sql("UPDATE `tabBusiness` SET short_name = NULL WHERE name = %s", r.name)
			code = suggest_short_name(r.business_name, exclude=r.name)
			while code in seen:
				code = suggest_short_name(f"{r.business_name} {len(seen)}", exclude=r.name)
		frappe.db.sql("UPDATE `tabBusiness` SET short_name = %s WHERE name = %s", (code, r.name))
		seen.add(code)
