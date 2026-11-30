import json
from collections import Counter
from pathlib import Path

from tmp_fetch_agzs import extract_items

pages = sorted(Path("tmp_2gis_pages").glob("p*.html"))
all_items = {}
for page in pages:
    for obj in extract_items(page.read_text(encoding="utf-8", errors="ignore")):
        all_items[str(obj["id"])] = obj

purposes = Counter((obj.get("purpose_name") or "—") for obj in all_items.values())
print("orgs", len(all_items))
print("purposes", purposes)
exts = Counter()
for obj in all_items.values():
    name_ex = obj.get("name_ex") or {}
    ext = name_ex.get("extension") if isinstance(name_ex, dict) else None
    exts[ext or "—"] += 1
print("extensions", exts.most_common(30))

print("--- purpose АГЗС sample names ---")
ag = [o for o in all_items.values() if o.get("purpose_name") == "АГЗС"]
print("count purpose AGZS", len(ag))
for obj in ag[:25]:
    print(obj["name"], "|", (obj.get("name_ex") or {}).get("extension"), "|", obj.get("address_name"))

print("--- NOT agzs purpose ---")
for obj in all_items.values():
    if obj.get("purpose_name") != "АГЗС":
        print(obj.get("purpose_name"), "|", obj["name"], "|", (obj.get("name_ex") or {}).get("extension"))
