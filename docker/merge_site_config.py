"""
Carry the old bench's site settings into the new Docker site.

Run inside the backend container after `bench new-site` + `bench restore`:
  python /home/frappe/frappe-bench/sites/merge_site_config.py <site> <old site_config.json>

Keeps the new site's database settings (db_name, db_password, db_type, db_host) and takes every other key
from the old config: encryption_key (needed to read saved passwords and secrets), adaequare_*, ai_layer_*,
host_name, domains, ... Then:
  - ai_layer_url: 127.0.0.1:8001 / localhost:8001 -> litwatch-api:8000 (the AI Layer on the Docker network)
  - developer_mode: 0 (in Docker, doctype edits in developer mode would be written inside the container
    and lost on the next image; pass --keep-developer-mode to keep the old value)
The new site's own config is saved next to it as site_config.before-merge.json.
"""

import json
import os
import shutil
import sys

KEEP_FROM_NEW = ("db_name", "db_password", "db_type", "db_host", "db_port")


def main(site, old_path, keep_dev=False):
	bench = "/home/frappe/frappe-bench/sites"
	new_path = os.path.join(bench, site, "site_config.json")
	old, new = json.load(open(old_path)), json.load(open(new_path))
	shutil.copy(new_path, os.path.join(bench, site, "site_config.before-merge.json"))

	merged = {k: v for k, v in old.items() if k not in KEEP_FROM_NEW}
	merged.update({k: new[k] for k in KEEP_FROM_NEW if k in new})

	url = merged.get("ai_layer_url") or ""
	for local in ("127.0.0.1:8001", "localhost:8001"):
		url = url.replace(local, "litwatch-api:8000")
	if url:
		merged["ai_layer_url"] = url
	if not keep_dev:
		merged["developer_mode"] = 0

	json.dump(merged, open(new_path, "w"), indent=1, sort_keys=True)
	changed = sorted(k for k in merged if new.get(k) != merged.get(k))
	print("site_config.json merged. Keys taken from the old config or changed:", ", ".join(changed))
	print("ai_layer_url ->", merged.get("ai_layer_url"))
	if "encryption_key" not in old:
		print("WARNING: the old config has no encryption_key; saved passwords will not decrypt.")


if __name__ == "__main__":
	args = [a for a in sys.argv[1:] if not a.startswith("--")]
	if len(args) != 2:
		sys.exit(__doc__)
	main(args[0], args[1], keep_dev="--keep-developer-mode" in sys.argv)
