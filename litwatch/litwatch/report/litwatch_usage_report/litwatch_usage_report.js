// Copyright (c) 2026, Litwatch and contributors
frappe.query_reports["Litwatch Usage Report"] = {
	filters: [
		{
			fieldname: "view",
			label: __("View"),
			fieldtype: "Select",
			options: [
				"Cost by business and month",
				"Cost per notice",
				"Cost by feature and model",
				"OCR pages",
				"GST call health",
				"Slow calls",
			].join("\n"),
			default: "Cost by business and month",
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From"),
			fieldtype: "Date",
			default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
			reqd: 1,
		},
		{ fieldname: "to_date", label: __("To"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
		{ fieldname: "business", label: __("Business"), fieldtype: "Data" },
		{ fieldname: "slow_ms", label: __("Slow above (ms)"), fieldtype: "Int", default: 60000 },
	],
};
