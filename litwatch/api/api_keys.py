# apps/litwatch/litwatch/api/api_keys.py
"""Show saved secrets again on desk forms: a user's API secret (User form) and a business's GSP
Client Secret (Adaequare Settings form).

Show a user's API secret again on the User form (Frappe shows it only once, right after
Generate Keys). Up to Frappe 15.132 the secret is stored encrypted, so it can be read back; from
15.133 Frappe keeps only a hash, so only the API key is returned (secret_viewable: false) and a new
secret has to be generated to see one. Only System Managers and the user themselves get it."""

import frappe
from frappe.utils.password import get_decrypted_password


@frappe.whitelist(methods=["GET", "POST"])
def get_api_secret(user=None):
	user = user or frappe.session.user
	me = frappe.session.user
	if me != user and me != "Administrator" and "System Manager" not in frappe.get_roles(me):
		return {}
	api_key = frappe.db.get_value("User", user, "api_key")
	if not api_key:
		return {}
	if secret_is_hashed():
		# Frappe 15.133+ keeps only a hash of the secret: it is shown once, by Generate Keys
		return {"api_key": api_key, "api_secret": None, "secret_viewable": False}
	secret = get_decrypted_password("User", user, "api_secret", raise_exception=False)
	return {"api_key": api_key, "api_secret": secret, "secret_viewable": True} if secret else {}


def secret_is_hashed():
	"""Frappe 15.133.0 (27 Dec 2026, "store the API secret of a user as a hash") stores a user's API
	secret as an HMAC hash, so it can't be read back; older versions encrypt it."""
	from frappe.utils import password

	return hasattr(password, "check_api_secret")


@frappe.whitelist(methods=["GET", "POST"])
def get_gsp_client_secret(name=None):
	"""Adaequare Settings Client Secret, for System Managers only (never for a scoped GST User)."""
	from litwatch import scope

	me = frappe.session.user
	if me != "Administrator" and "System Manager" not in frappe.get_roles(me):
		return {}
	if scope.get_scope() is not None:  # request names a GST User: no GSP secrets
		return {}
	if not name or not frappe.db.exists("Adaequare Settings", name):
		return {}
	secret = get_decrypted_password("Adaequare Settings", name, "client_secret", raise_exception=False)
	return {"client_secret": secret} if secret else {}
