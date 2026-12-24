# Copyright (c) 2026, Litwatch and contributors
"""Litwatch Usage Report: cost, tokens, OCR pages and GST call health from the Litwatch Usage Log."""

import frappe
from frappe import _
from frappe.utils import cint, getdate

T = "`tabLitwatch Usage Log`"


def _where(filters):
	cond = [f"{T}.started_at BETWEEN %(from)s AND %(to)s"]
	values = {
		"from": f"{getdate(filters.get('from_date'))} 00:00:00",
		"to": f"{getdate(filters.get('to_date'))} 23:59:59",
	}
	if filters.get("business"):
		cond.append(f"{T}.business = %(business)s")
		values["business"] = filters.get("business")
	return " AND ".join(cond), values


def _col(fieldname, label, fieldtype="Data", width=140, **extra):
	return {"fieldname": fieldname, "label": _(label), "fieldtype": fieldtype, "width": width, **extra}


MONEY = [
	_col("cost_inr", "Cost (INR)", "Float", 120, precision=2),
	_col("cost_usd", "Cost (USD)", "Float", 120, precision=4),
]

VIEWS = {
	"Cost by business and month": (
		[
			_col("business", "Business"),
			_col("month", "Month", width=90),
			*MONEY,
			_col("calls", "Calls", "Int", 80),
		],
		"business, DATE_FORMAT(started_at, '%%Y-%%m') AS month, SUM(cost_inr) cost_inr, SUM(cost_usd) cost_usd, COUNT(*) calls",
		"GROUP BY business, month ORDER BY month DESC, cost_inr DESC",
		"",
	),
	"Cost per notice": (
		[
			_col("notice", "Notice", "Link", 160, options="Notice"),
			_col("business", "Business"),
			*MONEY,
			_col("total_tokens", "Tokens", "Int", 110),
			_col("calls", "Calls", "Int", 80),
		],
		"notice, business, SUM(cost_inr) cost_inr, SUM(cost_usd) cost_usd, SUM(total_tokens) total_tokens, COUNT(*) calls",
		"GROUP BY notice, business ORDER BY cost_inr DESC",
		"AND IFNULL(notice, '') != ''",
	),
	"Cost by feature and model": (
		[
			_col("feature", "Feature"),
			_col("model", "Model"),
			*MONEY,
			_col("input_tokens", "Input Tokens", "Int", 120),
			_col("output_tokens", "Output Tokens", "Int", 120),
			_col("calls", "Calls", "Int", 80),
		],
		"feature, model, SUM(cost_inr) cost_inr, SUM(cost_usd) cost_usd, SUM(input_tokens) input_tokens, "
		"SUM(output_tokens) output_tokens, COUNT(*) calls",
		"GROUP BY feature, model ORDER BY cost_inr DESC",
		"",
	),
	"OCR pages": (
		[
			_col("business", "Business"),
			_col("month", "Month", width=90),
			_col("pages", "Pages", "Int", 90),
			*MONEY,
		],
		"business, DATE_FORMAT(started_at, '%%Y-%%m') AS month, SUM(pages) pages, SUM(cost_inr) cost_inr, SUM(cost_usd) cost_usd",
		"GROUP BY business, month ORDER BY month DESC, pages DESC",
		"AND service = 'azure_document_intelligence'",
	),
	"GST call health": (
		[
			_col("gst_return", "GST Return", width=110),
			_col("status", "Status", width=90),
			_col("error_code", "Error Code"),
			_col("calls", "Calls", "Int", 80),
			_col("avg_ms", "Avg ms", "Int", 90),
		],
		"gst_return, status, error_code, COUNT(*) calls, ROUND(AVG(duration_ms)) avg_ms",
		"GROUP BY gst_return, status, error_code ORDER BY calls DESC",
		"AND service = 'gst_provider'",
	),
}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	where, values = _where(filters)
	view = filters.get("view") or "Cost by business and month"
	if view == "Slow calls":
		values["slow"] = cint(filters.get("slow_ms")) or 60000
		columns = [
			_col("name", "Row", "Link", 170, options="Litwatch Usage Log"),
			_col("started_at", "Started At", "Datetime", 160),
			_col("duration_ms", "Duration (ms)", "Int", 110),
			_col("service", "Service"),
			_col("operation", "Operation"),
			_col("feature", "Feature"),
			_col("notice", "Notice", "Link", 150, options="Notice"),
			_col("status", "Status", width=80),
		]
		data = frappe.db.sql(
			f"""SELECT name, started_at, duration_ms, service, operation, feature, notice, status FROM {T}
			WHERE {where} AND duration_ms > %(slow)s ORDER BY started_at DESC LIMIT 500""",
			values,
			as_dict=True,
		)
		return columns, data
	if view not in VIEWS:
		frappe.throw(_("Unknown view {0}").format(view))
	columns, select, tail, extra = VIEWS[view]
	data = frappe.db.sql(f"SELECT {select} FROM {T} WHERE {where} {extra} {tail}", values, as_dict=True)
	return columns, data
