import frappe


def execute():
	"""Fill AI Usage Log.total_tokens (input + output) for rows logged before the field existed."""
	frappe.db.sql(
		"""UPDATE `tabAI Usage Log`
		SET total_tokens = IFNULL(input_tokens, 0) + IFNULL(output_tokens, 0)"""
	)
