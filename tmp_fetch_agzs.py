"""Download 2GIS Aktau search pages and keep stations marked as AGZS."""

import json
import time
import urllib.request
from pathlib import Path

PAGES = range(1, 20)
OUT = Path("tmp_2gis_pages")
OUT.mkdir(exist_ok=True)


def fetch(page: int) -> str:
    dest = OUT / f"p{page}.html"
    if dest.exists() and dest.stat().st_size > 10000:
        return dest.read_text(encoding="utf-8", errors="ignore")
    if page == 1:
        url = "https://2gis.kz/aktau/search/%D0%90%D0%93%D0%97%D0%A1"
    else:
        url = f"https://2gis.kz/aktau/search/%D0%90%D0%93%D0%97%D0%A1/page/{page}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        data = resp.read()
    dest.write_bytes(data)
    time.sleep(0.4)
    return data.decode("utf-8", errors="ignore")


def extract_items(html: str) -> list[dict]:
    items = []
    seen = set()
    start_at = 0
    while True:
        i = html.find('"id":"7000000', start_at)
        if i < 0:
            break
        depth = 0
        start = None
        for pos in range(i, max(0, i - 80000), -1):
            ch = html[pos]
            if ch == "}":
                depth += 1
            elif ch == "{":
                if depth == 0:
                    start = pos
                    break
                depth -= 1
        start_at = i + 12
        if start is None:
            continue
        try:
            obj, _end = json.JSONDecoder().raw_decode(html[start:])
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or "point" not in obj or "name" not in obj:
            continue
        oid = str(obj.get("id"))
        if oid in seen:
            continue
        seen.add(oid)
        items.append(obj)
    return items


def is_agzs(obj: dict) -> bool:
    purpose = (obj.get("purpose_name") or "").upper()
    name = obj.get("name") or ""
    ext = ""
    name_ex = obj.get("name_ex") or {}
    if isinstance(name_ex, dict):
        ext = name_ex.get("extension") or ""
    blob = f"{name} {ext} {purpose}".lower()
    if "агнкс" in blob or "метан" in blob:
        return False
    if purpose == "АГЗС":
        return True
    if "агзс" in blob or "agzs" in blob or "автогаз" in blob or "газозаправ" in blob:
        return True
    return False


