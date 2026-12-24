# Copyright (c) 2026, Litwatch and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class LitwatchUsageLog(Document):
	"""Written only by the Litwatch API (litwatch.api.usage_log); no validation, no hooks."""

	pass
