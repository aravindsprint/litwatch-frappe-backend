# Copyright (c) 2026, Shahina and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _

SHORT_NAME_RE = re.compile(r"[A-Z0-9]{2,6}")
NAME_NOISE = {"PRIVATE", "PVT", "LIMITED", "LTD", "LLP", "OPC", "THE", "AND", "OF", "CO", "COMPANY"}


def suggest_short_name(business_name, exclude=None):
	"""A free 2-6 character code from a business name: the initials of its words when there are 3 or
	more (SRI MURUGAN TEXTILES -> SMT), else the first word plus initials (VCOLLAB ETIQUETTE ->
	VCOLLA); a number is added when the code is taken (SMT2). Words like PRIVATE / LIMITED are skipped."""
	words = [w for w in re.findall(r"[A-Z0-9]+", str(business_name or "").upper()) if w not in NAME_NOISE]
	if not words:
		words = ["BIZ"]
	initials = "".join(w[0] for w in words)[:6]
	base = initials if len(initials) >= 3 else (words[0] + "".join(w[0] for w in words[1:]))[:6]
	base = base if len(base) >= 2 else (base + "X")[:6]

	def free(code):
		filters = {"short_name": code}
		if exclude:
			filters["name"] = ["!=", exclude]
		return not frappe.db.exists("Business", filters)

	if free(base):
		return base
	for n in range(2, 1000):
		code = f"{base[: 6 - len(str(n))]}{n}"
		if free(code):
			return code
	return base


from frappe.model.document import Document


class Business(Document):
	def has_permission(self, permtype="read", *, debug=False, user=None):
		# Per-user scoping (litwatch/scope.py); also applies to Administrator / the shared API key
		from litwatch.scope import doc_in_scope

		if not doc_in_scope(self):
			return False
		return super().has_permission(permtype, debug=debug, user=user)

	def before_insert(self):
		# Require business approval (Sync Settings): a business created by a GST User waits as Pending.
		if self.flags.keep_approval_status:
			return
		from litwatch import scope, settings

		pending = settings.flag("require_business_approval") and scope.get_scope() is not None
		self.approval_status = "Pending" if pending else "Approved"

	def validate(self):
		if self.approval_status not in ("Approved", "Pending", "Rejected"):
			self.approval_status = "Approved"
		self._check_short_name()
		seen = set()
		rows = []
		for row in self.get("gstins") or []:
			if not row.gstin or row.gstin in seen:
				continue  # drop blanks and duplicates
			seen.add(row.gstin)
			owner = frappe.db.get_value("GSTIN", row.gstin, "business_id")
			if owner and str(owner) != str(self.name):
				frappe.throw(_("GSTIN {0} already belongs to Business {1}").format(row.gstin, owner))
			rows.append(row)
		if len(rows) != len(self.get("gstins") or []):
			self.set("gstins", rows)

	def _check_short_name(self):
		"""The first part of every new case name (litwatch/api/reference_lookup.py promote_notice):
		2 to 6 capital letters or digits, unique. Checked when it is set or changed, so a business
		saved before this rule keeps saving until its code is edited."""
		code = (self.short_name or "").strip().upper()
		if not code:  # mandatory: self-registration, invites and imports get one from the name
			code = suggest_short_name(self.business_name, exclude=self.name)
		self.short_name = code or None
		before = None if self.is_new() else self.get_doc_before_save()
		changed = self.is_new() or not before or (before.short_name or "").strip().upper() != code
		if not code or not changed:
			return
		if not SHORT_NAME_RE.fullmatch(code):
			frappe.throw(
				_("Short Name must be 2 to 6 capital letters or digits, like VCLB (not {0})").format(code),
				title=_("Short Name"),
			)
		other = frappe.db.get_value("Business", {"short_name": code, "name": ["!=", self.name or 0]}, "name")
		if other:
			frappe.throw(
				_("Short Name {0} is already used by Business {1}").format(code, other), title=_("Short Name")
			)

	def after_insert(self):
		# A client (or the frontend acting for one) creating a business keeps seeing it.
		from litwatch.scope import link_business_to_scope_user

		link_business_to_scope_user(self.name)

	def on_update(self):
		from litwatch import gstin_status

		if self.get_doc_before_save() and self.has_value_changed("approval_status"):
			# Approved: its GSTINs can become ready; Pending / Rejected: back to inactive.
			gstin_status.refresh_business_gstins(self.name)
		# Keep GSTIN.business_id in step with this table (skip when GSTIN is the one syncing us).
		if self.flags.from_gstin_sync:
			return
		before = self.get_doc_before_save()
		old = {row.gstin for row in (before.get("gstins") if before else []) or []}
		new = {row.gstin for row in self.get("gstins") or []}
		me = str(self.name)
		for gstin in new:
			if str(frappe.db.get_value("GSTIN", gstin, "business_id") or "") != me:
				frappe.db.set_value("GSTIN", gstin, "business_id", me)
				gstin_status.sync_auto_status(gstin)
		for gstin in old - new:
			if str(frappe.db.get_value("GSTIN", gstin, "business_id") or "") == me:
				frappe.db.set_value("GSTIN", gstin, "business_id", None)
				gstin_status.sync_auto_status(gstin)

	def on_trash(self):
		# scope first, before anything below changes related records (litwatch/scope.py)
		from litwatch.scope import check_delete

		check_delete(self)
		me = str(self.name)
		for row in self.get("gstins") or []:
			if str(frappe.db.get_value("GSTIN", row.gstin, "business_id") or "") == me:
				frappe.db.set_value("GSTIN", row.gstin, "business_id", None)
