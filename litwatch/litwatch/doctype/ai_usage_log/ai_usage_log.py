# Copyright (c) 2026, Litwatch and contributors
# For license information, please see license.txt

from frappe.model.document import Document
from frappe.utils import cint


class AIUsageLog(Document):
	def before_save(self):
		self.total_tokens = cint(self.input_tokens) + cint(self.output_tokens)
