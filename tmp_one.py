from tmp_fetch_agzs import extract_items, is_agzs
from pathlib import Path

for page in sorted(Path("tmp_2gis_pages").glob("p*.html")):
    for obj in extract_items(page.read_text(encoding="utf-8", errors="ignore")):
        lat = float(obj["point"]["lat"])
        lon = float(obj["point"]["lon"])
        if abs(lat - 44.31493) < 0.01 and abs(lon - 53.56252) < 0.01:
            print("FOUND", is_agzs(obj), obj["name"], obj.get("purpose_name"))
            print(" address", obj.get("address_name"))
            print(" full", obj.get("full_name"))
            for a in obj.get("adm_div") or []:
                print(" ", a.get("type"), a.get("name"))
        if abs(lat - 45.33887) < 0.02:
            print("BEYTOWN", is_agzs(obj), obj["name"], obj.get("full_name"), lat, lon)
