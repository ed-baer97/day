import json
from pathlib import Path
from tmp_fetch_agzs import extract_items

wanted = {"Шынар, АГЗС", "Dos, АГЗС", "Жұма, АГЗС", "777, АГЗС", "Qazaq oil"}
for page in sorted(Path("tmp_2gis_pages").glob("p*.html")):
    for obj in extract_items(page.read_text(encoding="utf-8", errors="ignore")):
        if obj["name"] not in wanted:
            continue
        print("NAME", obj["name"])
        print(" purpose", obj.get("purpose_name"))
        print(" address_name", obj.get("address_name"))
        print(" full_name", obj.get("full_name"))
        print(" address", obj.get("address"))
        for a in obj.get("adm_div") or []:
            print("  ", a.get("type"), a.get("name"))
        print()
        wanted.discard(obj["name"])
    if not wanted:
        break
