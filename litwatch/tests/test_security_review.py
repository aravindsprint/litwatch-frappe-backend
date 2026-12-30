# Run: bench --site <site> run-tests --module litwatch.tests.test_security_review
"""Security review of 24 Dec 2026 (findings 1, 1b, 6, 7, 8) and the reference-lookup flow.

Two tenants, as in the review: an Individual (own Business A, GSTIN A) and a Consultant who owns
Business V (GSTIN V, "VCOLLAB"). A PDF of V's notice uploaded under Business A must not show to A."""

import json
import re

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime

from litwatch import scope
from litwatch.api import notice_admin, notices, reference_lookup, usage_log

GSTIN_A = "33SECAA0001A1Z1"
GSTIN_V = "33SECVV0002B1Z2"
INDIVIDUAL = "sec-test-individual@example.com"
CONSULTANT = "sec-test-consultant@example.com"
PREFIX = "Security Test"


def _cleanup():
	businesses = [
		str(b)
		for b in frappe.get_all("Business", filters={"business_name": ["like", f"{PREFIX}%"]}, pluck="name")
	]
	notices_ = frappe.get_all(
		"Notice", filters={"business_id": ["in", businesses or ["__none__"]]}, pluck="name"
	)
	notices_ += frappe.get_all("Notice", filters={"name": ["like", "SECTMP-%"]}, pluck="name")
	if notices_:
		frappe.db.delete("File", {"attached_to_doctype": "Notice", "attached_to_name": ["in", notices_]})
		frappe.db.delete("Notice Document File", {"parent": ["in", notices_]})
		frappe.db.delete("Payment", {"notice": ["in", notices_]})
		frappe.db.delete("App Notification", {"reference_name": ["in", notices_]})
		frappe.db.delete("Notice", {"name": ["in", notices_]})
	if businesses:
		frappe.db.delete("App Notification", {"client": ["in", businesses]})
		frappe.db.delete("Payment", {"client": ["in", businesses]})
		frappe.db.delete("GST User Business", {"business": ["in", businesses]})
		frappe.db.delete("Business", {"name": ["in", businesses]})
	frappe.db.delete("Series", {"name": ["like", "SECRL-%"]})
	frappe.db.delete("GSTIN User", {"parent": ["in", [GSTIN_A, GSTIN_V]]})
	frappe.db.delete("GSTIN", {"name": ["in", [GSTIN_A, GSTIN_V]]})
	for email in (INDIVIDUAL, CONSULTANT):
		frappe.db.delete("App Notification", {"user": email})
		frappe.db.delete("GST User Business", {"parent": email})
		frappe.db.delete("GST User", {"name": email})
	frappe.db.delete("Litwatch Usage Log", {"call_id": ["like", "sec-test-%"]})
	frappe.db.commit()


def as_gst_user(email=None):
	"""The frontend: shared key (Administrator) + the GST User of the logged-in person."""
	frappe.set_user("Administrator")
	frappe.local.form_dict = frappe._dict({"gstUser": email} if email else {})
	scope.reset_cache()


def _user(email, kind, businesses):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Sec",
				"user_type": "Website User",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "GST User",
			"user_email_id": email,
			"user_name": email,
			"user_type": kind,
			"businesses": [{"business": b} for b in businesses],
		}
	).insert(ignore_permissions=True)


def _notice(business_id, taxpayer_gstin=None, **extra):
	doc = {"doctype": "Notice", "client_id": "Administrator", "business_id": business_id, **extra}
	if taxpayer_gstin:
		doc["taxpayer"] = json.dumps({"gstin": taxpayer_gstin, "legal_name": "X"})
	return frappe.get_doc(doc).insert(ignore_permissions=True)


class TestSecurityReview(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		as_gst_user(None)
		_cleanup()
		cls.a = str(
			frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} A"})
			.insert(ignore_permissions=True)
			.name
		)
		cls.v = str(
			frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} V"})
			.insert(ignore_permissions=True)
			.name
		)
		_user(INDIVIDUAL, "Individual", [cls.a])
		_user(CONSULTANT, "Consultant", [cls.v])
		frappe.get_doc(
			{
				"doctype": "GSTIN",
				"gstin": GSTIN_A,
				"business_id": cls.a,
				"consent_status": "active",
				"users": [{"user": INDIVIDUAL}],
			}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{"doctype": "GSTIN", "gstin": GSTIN_V, "business_id": cls.v, "consent_status": "active"}
		).insert(ignore_permissions=True)
		cls.misfiled = _notice(cls.a, GSTIN_V).name  # V's PDF uploaded under A
		cls.own = _notice(cls.a, GSTIN_A).name
		cls.plain = _notice(cls.a).name  # no taxpayer read yet
		cls.pay = (
			frappe.get_doc({"doctype": "Payment", "client": cls.a, "notice": cls.misfiled, "amount_paid": 1})
			.insert(ignore_permissions=True)
			.name
		)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		as_gst_user(None)
		_cleanup()
		super().tearDownClass()

	def tearDown(self):
		as_gst_user(None)

	def listed(self, doctype, **kw):
		return set(frappe.get_list(doctype, pluck="name", limit_page_length=0, **kw))

	# --- the fields ---------------------------------------------------------
	def test_misfiled_notice_is_flagged(self):
		m = frappe.get_doc("Notice", self.misfiled)
		self.assertEqual((GSTIN_V, 1), (m.taxpayer_gstin, m.business_mismatch))
		own = frappe.get_doc("Notice", self.own)
		self.assertEqual((GSTIN_A, GSTIN_A, 0), (own.taxpayer_gstin, own.gstin, own.business_mismatch))

	# --- finding 1: list, detail, write, delete -----------------------------
	def test_client_never_sees_a_misfiled_notice(self):
		as_gst_user(INDIVIDUAL)
		mine = {self.misfiled, self.own, self.plain}
		self.assertEqual({self.own, self.plain}, self.listed("Notice", filters={"name": ["in", list(mine)]}))
		got = {n["id"] for n in notices.get_client_notices(client_key=self.a, limit=0)["notices"]}
		self.assertNotIn(self.misfiled, got)
		self.assertIn(self.own, got)
		doc = frappe.get_doc("Notice", self.misfiled)
		for ptype in ("read", "write", "delete"):
			self.assertFalse(doc.has_permission(ptype), ptype)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Notice", self.misfiled)
		self.assertTrue(frappe.db.exists("Notice", self.misfiled))

	def test_other_tenant_cannot_open_or_change(self):
		as_gst_user(CONSULTANT)
		for name in (self.own, self.plain, self.misfiled):  # all filed under A
			self.assertFalse(frappe.get_doc("Notice", name).has_permission("write"))

	def test_delete_of_other_tenants_records_refused(self):
		"""DELETE /api/resource/... with the shared Administrator key + another tenant's gstUser."""
		as_gst_user(INDIVIDUAL)
		for doctype, name in (("Business", self.v), ("GSTIN", GSTIN_V), ("Payment", self.pay)):
			with self.assertRaises(frappe.PermissionError, msg=doctype):
				frappe.delete_doc(doctype, name)
			self.assertTrue(frappe.db.exists(doctype, name), doctype)
		self.assertEqual(
			self.v, str(frappe.db.get_value("GSTIN", GSTIN_V, "business_id"))
		)  # nothing unlinked
		as_gst_user(None)  # firm staff may still delete (rolled back below)
		frappe.db.savepoint("staff_delete")
		frappe.delete_doc("Payment", self.pay)
		frappe.db.rollback(save_point="staff_delete")

	# --- finding 1b: GSTINs in the request only narrow ----------------------
	def test_requested_gstins_cannot_widen(self):
		as_gst_user(INDIVIDUAL)
		self.assertEqual(set(), self.listed("Notice", filters={"gstin": ["in", [GSTIN_V]]}))
		self.assertEqual(set(), self.listed("Notice", filters={"taxpayer_gstin": ["in", [GSTIN_V]]}))
		with self.assertRaises(frappe.PermissionError):
			notices.get_client_notices(client_key=self.v)

	# --- the dashboard's search box -----------------------------------------
	def test_search_stays_in_scope(self):
		frappe.db.set_value("Notice", self.own, "drc01a_reference", "ZDSECOWN0001")
		frappe.db.set_value("Notice", self.misfiled, "drc01a_reference", "ZDSECMIS0001")
		as_gst_user(INDIVIDUAL)
		found = lambda q: {r["id"] for r in notices.search_notices(q)["results"]}
		self.assertEqual({self.own}, found("ZDSECOWN"))  # by reference number
		self.assertEqual(set(), found("ZDSECMIS"))  # misfiled: never found by a client
		self.assertEqual(set(), found(GSTIN_V))  # another tenant's GSTIN
		self.assertEqual(set(), found(f"{PREFIX} V"))  # another tenant's client name
		self.assertIn(self.own, found(GSTIN_A))
		self.assertEqual([], notices.search_notices("ZD")["results"])  # under 3 characters
		as_gst_user(None)  # firm staff find everything
		self.assertEqual({self.misfiled}, found("ZDSECMIS"))

	def test_global_search_stays_in_scope(self):
		from litwatch.api.search import global_search

		as_gst_user(INDIVIDUAL)
		out = global_search(PREFIX)  # matches both tenants' client names
		self.assertEqual([self.a], [r["clientKey"] for r in out["clients"]["results"]])
		self.assertEqual(
			{"page": "notice-register", "clientKey": self.a}, out["clients"]["results"][0]["open"]
		)
		self.assertEqual([], global_search(GSTIN_V)["gstins"]["results"])  # another tenant's GSTIN
		own = global_search(GSTIN_A)
		self.assertEqual([GSTIN_A], [r["gstin"] for r in own["gstins"]["results"]])
		self.assertIn(self.own, [r["id"] for r in own["notices"]["results"]])
		hit = next(r for r in own["notices"]["results"] if r["id"] == self.own)
		self.assertEqual({"page": "notice-register", "clientKey": self.a, "noticeId": self.own}, hit["open"])
		as_gst_user(CONSULTANT)
		self.assertEqual([self.v], [r["clientKey"] for r in global_search(PREFIX)["clients"]["results"]])

	# --- finding 7: payments of a misfiled notice ---------------------------
	def test_payment_of_misfiled_notice_hidden(self):
		as_gst_user(INDIVIDUAL)
		self.assertNotIn(self.pay, self.listed("Payment"))
		self.assertFalse(frappe.get_doc("Payment", self.pay).has_permission("read"))

	# --- finding 6: notifications -------------------------------------------
	def test_notifications_scoped(self):
		def note(user, client, ref=None):
			return (
				frappe.get_doc(
					{
						"doctype": "App Notification",
						"user": user,
						"title": "t",
						"kind": "system",
						"client": client,
						"reference_doctype": "Notice" if ref else None,
						"reference_name": ref,
					}
				)
				.insert(ignore_permissions=True)
				.name
			)

		ok = note(INDIVIDUAL, self.a, self.own)
		about_v = note(INDIVIDUAL, self.v)  # e.g. "GSTIN V waiting for verification" to a staff account
		about_misfiled = note(INDIVIDUAL, self.a, self.misfiled)
		someone_else = note(CONSULTANT, self.v)
		about_payment = (
			frappe.get_doc(
				{
					"doctype": "App Notification",
					"user": INDIVIDUAL,
					"title": "Payment recorded",
					"kind": "payment",
					"client": self.a,
					"reference_doctype": "Payment",
					"reference_name": self.pay,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		as_gst_user(INDIVIDUAL)
		names = [ok, about_v, about_misfiled, someone_else, about_payment]
		self.assertEqual({ok}, self.listed("App Notification", filters={"name": ["in", names]}))
		self.assertFalse(frappe.get_doc("App Notification", about_payment).has_permission("read"))
		self.assertFalse(frappe.get_doc("App Notification", someone_else).has_permission("write"))
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(
				{"doctype": "App Notification", "user": CONSULTANT, "title": "x", "kind": "system"}
			).insert()

	# --- finding 8: staff move it to the owner -------------------------------
	def test_staff_move_fixes_it(self):
		extra = _notice(self.a, GSTIN_V).name
		as_gst_user(None)
		self.assertIn(extra, {r["notice"] for r in notice_admin.get_misfiled_notices()})
		out = notice_admin.move_notice(extra, self.v)
		self.assertFalse(out["still_misfiled"])
		as_gst_user(CONSULTANT)
		self.assertTrue(frappe.get_doc("Notice", extra).has_permission("read"))
		as_gst_user(INDIVIDUAL)
		with self.assertRaises(frappe.PermissionError):
			notice_admin.move_notice(extra, self.a)


class TestReferenceLookup(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		as_gst_user(None)
		_cleanup()
		cls.a = str(
			frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} RL", "short_name": "SECRL"})
			.insert(ignore_permissions=True)
			.name
		)
		cls.b = str(
			frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} RL2"})  # no short name
			.insert(ignore_permissions=True)
			.name
		)
		frappe.db.delete("Series", {"name": ["like", "SECRL-%"]})
		cls.made_field = False
		if not frappe.get_meta("Notice").has_field("proceeding_documents"):  # a Custom Field on production
			frappe.get_doc(
				{
					"doctype": "Custom Field",
					"dt": "Notice",
					"fieldname": "proceeding_documents",
					"fieldtype": "JSON",
					"label": "Proceeding Documents",
					"insert_after": "document_files",
				}
			).insert()
			cls.made_field = True
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		as_gst_user(None)
		_cleanup()
		if cls.made_field:
			frappe.delete_doc("Custom Field", "Notice-proceeding_documents", force=True)
			frappe.db.commit()
		super().tearDownClass()

	def _file(self, notice, name, content):
		f = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": name,
				"content": content,
				"is_private": 1,
				"attached_to_doctype": "Notice",
				"attached_to_name": notice,
				"attached_to_field": "document_files",
			}
		).insert(ignore_permissions=True)
		return f.file_url

	def _temp(self, files, name=None):
		"""A temporary Notice with these {file name: (bytes, sha)} and one proceeding_documents entry each."""
		doc = frappe.get_doc(
			{"doctype": "Notice", "client_id": "Administrator", "business_id": self.a, "is_temporary": 1}
		)
		if name:
			doc.name = name
			doc.flags.name_set = True
		doc.insert(ignore_permissions=True, set_name=name)
		entries = []
		for fname, (content, sha) in files.items():
			url = self._file(doc.name, fname, content)
			doc.append("document_files", {"file_name": url})
			entries.append(
				{
					"document_id": f"doc-{sha}",
					"extracted_content": "text",
					"source_file": {"file_url": url, "sha256": sha},
				}
			)
		doc.proceeding_documents = json.dumps(entries)
		doc.save(ignore_permissions=True)
		return doc

	def test_temporary_hidden_from_lists(self):
		t = self._temp({})
		got = {n["id"] for n in notices.get_client_notices(client_key=self.a, limit=0)["notices"]}
		self.assertNotIn(t.name, got)
		self.assertNotIn(t.name, set(frappe.get_list("Notice", pluck="name", limit_page_length=0)))
		self.assertTrue(
			frappe.get_doc("Notice", t.name).has_permission("read")
		)  # the AI Layer reads it by name

	def test_cannot_become_temporary_again(self):
		n = _notice(self.a)
		n.is_temporary = 1
		with self.assertRaises(frappe.ValidationError):
			n.save()

	def test_find_and_adopt(self):
		case = _notice(self.a)
		case.drc01a_reference = "ZD330925101637D"
		self._file(case.name, "already.txt", b"already")
		case.append(
			"document_files",
			{"file_name": frappe.get_value("File", {"attached_to_name": case.name}, "file_url")},
		)
		case.proceeding_documents = json.dumps(
			[{"document_id": "doc-old", "source_file": {"sha256": "sha-dup"}}]
		)
		case.save(ignore_permissions=True)
		temp = self._temp({"new.txt": (b"new", "sha-new"), "dup.txt": (b"dup", "sha-dup")})
		temp.drc01a_reference = "ZD330925101637D"  # Litwatch writes it on the upload too
		temp.save(ignore_permissions=True)

		found = reference_lookup.find_matching_notices(
			"ZD330925101637D", "DRC-01A", self.a, exclude=temp.name
		)
		self.assertEqual([case.name], [m["name"] for m in found["matches"]])

		out = reference_lookup.adopt_temporary_notice(temp.name, case.name)
		self.assertEqual(1, len(out["moved"]))
		self.assertEqual(1, len(out["skipped"]))
		self.assertFalse(frappe.db.exists("Notice", temp.name))
		case.reload()
		entries = json.loads(case.proceeding_documents)
		self.assertEqual(["sha-dup", "sha-new"], sorted(e["source_file"]["sha256"] for e in entries))
		new_url = out["moved"][0]
		self.assertIn(new_url, [r.file_name for r in case.document_files])
		f = frappe.get_doc("File", {"file_url": new_url, "attached_to_name": case.name})
		self.assertTrue(f.exists_on_disk())  # still there after the temporary Notice was deleted

	def test_scn_finds_its_drc01a_case(self):
		case = _notice(self.a, drc01a_reference="ZD3309250000123")
		scn_case = _notice(self.a, drc01_reference="ZD3311250000456")
		both = _notice(self.a, drc01a_reference="ZD3309250000123", drc01_reference="ZD3311250000456")
		found = reference_lookup.find_matching_notices(
			"ZD3311250000456", "DRC-01", self.a, cited_reference="ZD3309250000123"
		)
		self.assertEqual([case.name, scn_case.name, both.name], [m["name"] for m in found["matches"]])
		self.assertEqual(["drc01_reference", "drc01a_reference"], found["fields"])
		self.assertEqual(
			["drc01_reference", "drc01a_reference"],
			next(m for m in found["matches"] if m["name"] == both.name)["matched_on"],
		)
		not_printed = reference_lookup.find_matching_notices(
			client_key=self.a, cited_reference="ZD3309250000123"
		)
		self.assertEqual({case.name, both.name}, {m["name"] for m in not_printed["matches"]})
		self.assertEqual([], reference_lookup.find_matching_notices(client_key=self.a)["matches"])

	def test_promote_names_the_case(self):
		def upload(**values):
			t = self._temp({}, name=f"TMP-SEC-{frappe.generate_hash(length=6)}")
			for k, v in values.items():
				t.set(k, v)
			t.save(ignore_permissions=True)
			return t

		first = upload(
			gstin="33SECRL1234A1ZE", notice_type="DRC", notice=json.dumps({"issue_date": "2025-09-09"})
		)
		out = reference_lookup.promote_notice(first.name)
		self.assertEqual("SECRL-1ZE-DRC-25-26-001", out["notice"])
		self.assertEqual(first.name, out["renamed_from"])
		self.assertEqual(0, frappe.db.get_value("Notice", out["notice"], "is_temporary"))
		# the counter is shared by all types; the year comes from the lookup's issue date
		asmt = upload(
			notice_type="ASMT",
			reference_lookup=json.dumps({"gstin": "33SECRL1234A1ZE", "issue_date": "2026-01-10"}),
		)
		self.assertEqual("SECRL-1ZE-ASMT-25-26-002", reference_lookup.promote_notice(asmt.name)["notice"])
		other = upload(
			taxpayer=json.dumps({"gstin": "33SECRL1234A7ZQ"}), notice=json.dumps({"issue_date": "2026-04-02"})
		)
		self.assertEqual("SECRL-7ZQ-OTH-26-27-001", reference_lookup.promote_notice(other.name)["notice"])
		# usage rows follow the rename
		logged = upload(gstin="33SECRL1234A1ZE")
		frappe.get_doc(
			{
				"doctype": "AI Usage Log",
				"notice": logged.name,
				"action": "reference_lookup",
				"status": "Success",
			}
		).insert(ignore_permissions=True)
		renamed = reference_lookup.promote_notice(logged.name)["notice"]
		self.assertEqual(1, frappe.db.count("AI Usage Log", {"notice": renamed}))
		frappe.db.delete("AI Usage Log", {"notice": renamed})

	def test_promote_refused_without_short_name_or_gstin(self):
		no_gstin = self._temp({}, name="TMP-SEC-NOGSTIN")
		with self.assertRaises(frappe.ValidationError):
			reference_lookup.promote_notice(no_gstin.name)
		self.assertEqual(1, frappe.db.get_value("Notice", no_gstin.name, "is_temporary"))
		frappe.db.set_value("Business", self.b, "short_name", None)  # e.g. a code removed by hand
		t = frappe.get_doc(
			{
				"doctype": "Notice",
				"client_id": "Administrator",
				"business_id": self.b,
				"is_temporary": 1,
				"gstin": "33SECRL1234A1ZE",
			}
		).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			reference_lookup.promote_notice(t.name)
		self.assertEqual(1, frappe.db.get_value("Notice", t.name, "is_temporary"))

	def test_short_name_rules(self):
		b = frappe.get_doc("Business", self.b)
		for bad in ("A", "TOOLONG7", "AB C", "SECRL"):  # too short, too long, space, taken
			b.short_name = bad
			with self.assertRaises(frappe.ValidationError):
				b.save(ignore_permissions=True)
			b.reload()
		b.short_name = "secr2"
		b.save(ignore_permissions=True)
		self.assertEqual("SECR2", b.short_name)  # upper-cased
		frappe.db.set_value("Business", self.b, "short_name", None)

	def test_new_business_gets_a_valid_code(self):
		# create_business and the clients API both go through new_business()
		from litwatch.api.business import new_business

		taken = None
		if not frappe.db.exists("Business", {"short_name": "TS"}):
			taken = frappe.get_doc(
				{"doctype": "Business", "business_name": f"{PREFIX} TS", "short_name": "TS"}
			)
			taken.insert(ignore_permissions=True)
		made = {}
		try:
			for label, name in (
				("one word", "Infosys"),
				("7+ words", "Alpha Beta Gamma Delta Epsilon Zeta Eta Theta"),
				("initials taken", "Tata Steel"),
			):
				business, _gstins = new_business(name)  # returns the Business document
				made[label] = (business.name, business.short_name)
			for label, (_b, code) in made.items():
				self.assertRegex(code or "", r"^[A-Z0-9]{2,6}$", label)
			self.assertTrue(made["one word"][1].startswith("INFOS"))  # INFOSY, or INFOS2 when taken
			self.assertNotEqual("TS", made["initials taken"][1])
		finally:
			frappe.db.delete("Business", {"name": ["in", [b for b, _c in made.values()] or ["__none__"]]})
			if taken:
				frappe.db.delete("Business", {"name": taken.name})

	def test_short_name_typed_by_the_user(self):
		# the frontend sends shortName on create, checks it while typing and can change it later
		from litwatch.api import clients

		made = []
		try:
			business, _g = clients.new_business(f"{PREFIX} Typed Code", short_name="tyc9")
			made.append(business.name)
			self.assertEqual("TYC9", business.short_name)
			with self.assertRaises(frappe.ValidationError):  # taken
				clients.new_business(f"{PREFIX} Typed Code 2", short_name="TYC9")
			with self.assertRaises(frappe.ValidationError):  # bad format
				clients.new_business(f"{PREFIX} Typed Code 3", short_name="T")

			r = clients.check_short_name(shortName="tyc9", name="Typed Code Two")
			self.assertEqual((True, False), (r["valid"], r["available"]))
			self.assertTrue(r["suggestion"])
			r = clients.check_short_name(shortName="TYC9", clientKey=str(business.name))
			self.assertTrue(r["available"])  # its own code
			r = clients.check_short_name(shortName="toolong7")
			self.assertEqual((False, False), (r["valid"], r["available"]))

			out = clients.update_short_name(clientKey=str(business.name), shortName="tyc8")
			self.assertEqual("TYC8", out["shortName"])
			self.assertEqual("TYC8", frappe.db.get_value("Business", business.name, "short_name"))
			with self.assertRaises(frappe.ValidationError):
				clients.update_short_name(clientKey=str(business.name), shortName="SECRL")  # taken
		finally:
			frappe.db.delete("Business", {"name": ["in", made or ["__none__"]]})

	def test_short_name_patch_fixes_bad_codes(self):
		from litwatch.patches import business_short_names

		bad = frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} Patch Bad"}).insert(
			ignore_permissions=True
		)
		empty = frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} Patch Empty"}).insert(
			ignore_permissions=True
		)
		frappe.db.sql("UPDATE tabBusiness SET short_name = 'd' WHERE name = %s", bad.name)
		frappe.db.sql("UPDATE tabBusiness SET short_name = NULL WHERE name = %s", empty.name)
		business_short_names.execute()
		codes = frappe.get_all("Business", pluck="short_name")
		self.assertTrue(all(re.fullmatch(r"[A-Z0-9]{2,6}", c or "") for c in codes), codes)
		self.assertEqual(len(codes), len(set(codes)))

	def test_short_name_filled_from_the_name(self):
		from litwatch.litwatch.doctype.business.business import suggest_short_name

		self.assertEqual("SMT", suggest_short_name("Sri Murugan Textiles Private Limited"))
		self.assertEqual("VCOLLA", suggest_short_name("VCOLLAB ETIQUETTE PRIVATE LIMITED"))
		b = frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} Auto Code"}).insert(
			ignore_permissions=True
		)
		self.assertRegex(b.short_name, r"^[A-Z0-9]{2,6}$")
		twin = frappe.get_doc({"doctype": "Business", "business_name": f"{PREFIX} Auto Code"}).insert(
			ignore_permissions=True
		)
		self.assertNotEqual(b.short_name, twin.short_name)  # a number is added when taken

	def test_discard_and_daily_cleanup(self):
		t1, t2, t3 = self._temp({}), self._temp({}), self._temp({})
		reference_lookup.discard_temporary_notice(t1.name)
		self.assertFalse(frappe.db.exists("Notice", t1.name))
		frappe.db.set_value("Notice", t2.name, "creation", add_days(now_datetime(), -8))
		reference_lookup.delete_stale_temporary_notices()
		self.assertFalse(frappe.db.exists("Notice", t2.name))
		self.assertTrue(frappe.db.exists("Notice", t3.name))
		with self.assertRaises(frappe.ValidationError):
			reference_lookup.discard_temporary_notice(_notice(self.a).name)  # not temporary


class TestUsageLog(FrappeTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Litwatch Usage Log", {"call_id": ["like", "sec-test-%"]})
		frappe.db.commit()

	def test_insert_many(self):
		rows = [
			{
				"call_id": "sec-test-1",
				"service": "azure_openai",
				"feature": "manual_sync",
				"operation": "notice_extraction",
				"status": "success",
				"started_at": "2026-12-24 10:15:02",
				"input_tokens": 100,
				"cost_inr": 1.2345,
				"name": "HACK",
				"unknown_key": 1,
			},
			{"call_id": "sec-test-1", "service": "azure_openai", "status": "success"},  # re-sent
			{"call_id": "sec-test-2", "service": "not-a-service", "status": "success"},  # bad option
			"nonsense",
		]
		out = usage_log.insert_many(rows)
		self.assertEqual((1, 1, 2), (out["inserted"], out["duplicates"], len(out["errors"])))
		name = frappe.db.get_value("Litwatch Usage Log", {"call_id": "sec-test-1"}, "name")
		self.assertTrue(name.startswith("ULOG-"))
		self.assertEqual(1, frappe.db.count("Litwatch Usage Log", {"call_id": "sec-test-1"}))

	def test_only_the_api_user_writes(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			usage_log.insert_many([{"call_id": "sec-test-3"}])
