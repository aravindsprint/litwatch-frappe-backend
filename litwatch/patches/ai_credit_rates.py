import frappe

from litwatch.usage import DEFAULT_CREDIT_RATES, DEFAULT_OTHER_CREDITS


def execute():
	"""Fill AI Settings > Credit rates with the starting rates (only when the table is empty)."""
	frappe.reload_doc("litwatch", "doctype", "ai_credit_rate")
	frappe.reload_doc("litwatch", "doctype", "ai_settings")
	settings = frappe.get_single("AI Settings")
	if settings.get("credit_rates"):
		return
	for prefix, action, credits in DEFAULT_CREDIT_RATES:
		settings.append("credit_rates", {"path_prefix": prefix, "action": action, "credits": credits})
	if not settings.get("default_credits"):
		settings.default_credits = DEFAULT_OTHER_CREDITS
	settings.flags.ignore_permissions = True
	settings.flags.ignore_mandatory = True
	settings.save()
