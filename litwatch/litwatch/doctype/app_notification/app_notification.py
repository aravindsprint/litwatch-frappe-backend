# Copyright (c) 2026, Shahina and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class AppNotification(Document):
	def has_permission(self, permtype="read", *, debug=False, user=None):
		# Per-user scoping (litwatch/scope.py); also applies to Administrator / the shared API key
		from litwatch.scope import doc_in_scope

		if not doc_in_scope(self):
			return False
		return super().has_permission(permtype, debug=debug, user=user)

	def validate(self):
		# a record deleted before forget_deleted_reference existed: drop the link instead of failing
		if (
			self.reference_doctype
			and self.reference_name
			and not frappe.db.exists(self.reference_doctype, self.reference_name)
		):
			self.reference_doctype = None
			self.reference_name = None
