import json
from pathlib import Path


def extract_items(html: str) -> list[dict]:
    marker = '"region_id":"196"'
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
        start_at = i + 10
        if start is None:
            continue
        try:
            obj, _end = json.JSONDecoder().raw_decode(html[start:])
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or "point" not in obj or "name" not in obj:
            continue
        oid = obj.get("id")
        if oid in seen:
            continue
        seen.add(oid)
        items.append(obj)
    return items


html = Path("tmp_2gis_search.html").read_text(encoding="utf-8", errors="ignore")
items = extract_items(html)
print("items", len(items))
for obj in items:
    rubs = ",".join(r.get("name", "") for r in obj.get("rubrics") or [])
    name_ex = obj.get("name_ex")
    print(
        f"{obj['name']!s:30} | {obj.get('purpose_name')!s:24} | {obj.get('address_name')!s:40} | {obj['point']['lat']:.5f},{obj['point']['lon']:.5f} | {rubs} | {name_ex}"
    )
