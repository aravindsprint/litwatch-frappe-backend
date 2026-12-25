# Copyright (c) 2026, Litwatch and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class Notice(Document):
	def has_permission(self, permtype="read", *, debug=False, user=None):
		# Per-user scoping (litwatch/scope.py); also applies to Administrator / the shared API key
		from litwatch.scope import doc_in_scope

		if not doc_in_scope(self):
			return False
		return super().has_permission(permtype, debug=debug, user=user)

	def validate(self):
		# An API save may not drop the notice's PDFs (document_files); see notice_files.keep_document_files
		from litwatch.notice_files import keep_document_files

		keep_document_files(self)
		# Only the GST portal sync sets portal_ref_id, so it decides the source (a client can't change it)
		self.notice_source = "GST Portal" if self.portal_ref_id else "Manual Upload"
		# taxpayer GSTIN / issue date, and whether it is filed under the wrong Business (litwatch/notice_ownership.py)
		from litwatch.notice_ownership import set_taxpayer_fields

		set_taxpayer_fields(self)
		# sortable copies of values inside the JSON fields (litwatch/notice_listing.py)
		from litwatch.notice_listing import set_list_fields

		set_list_fields(self)
		self._check_temporary()
		self._keep_lookup_fields_visible()

	def _keep_lookup_fields_visible(self):
		"""GET /api/resource/Notice/<name> leaves out fields that are null. The Litwatch API checks
		that the reference-lookup fields exist by finding them in that answer, so they are stored as
		"" / {} instead of null."""
		for field in ("drc01a_reference", "drc01_reference", "notice_type", "notice_form"):
			if self.meta.has_field(field) and self.get(field) is None:
				self.set(field, "")
		if self.meta.has_field("reference_lookup") and not self.get("reference_lookup"):
			self.reference_lookup = "{}"

	def _check_temporary(self):
		"""A temporary upload (reference lookup) can become a case, never the other way round."""
		if self.is_new() or not self.meta.has_field("is_temporary"):
			return
		before = self.get_doc_before_save()
		if before and not before.get("is_temporary") and self.get("is_temporary"):
			frappe.throw(_("A notice cannot be made temporary again"))

	def on_update(self):
		# PDFs in document_files must be attached to this Notice, or the AI Layer gets 403 on them
		from litwatch.notice_files import attach_notice_files

		attach_notice_files(self)
		# payments linked to this notice carry its type (Payment.notice_type)
		from litwatch.notice_facts import sync_payment_notice_type

		sync_payment_notice_type(self.name)
