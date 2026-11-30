"""Build the Mangystau AGZS seed from cached 2GIS search pages."""

import json
import math
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from tmp_fetch_agzs import extract_items, is_agzs

ROOT = Path(__file__).resolve().parent
PAGES = ROOT / "tmp_2gis_pages"
OUT = ROOT / "backend" / "app" / "data" / "mangystau_agzs.json"

HOME_LAT, HOME_LON = 43.6479, 51.2480


def locality(lat: float, lon: float, hints: str) -> str:
    h = hints.lower()
    if "бейнеу" in h:
        return "Бейнеу"
    if "форт" in h or "шевченко" in h:
        return "Форт-Шевченко"
    if "шетпе" in h:
        return "Шетпе"
    if "жанаозен" in h or "жаңаөзен" in h or "жанаозен" in h:
        return "Жанаозен"
    if "курык" in h or "құрық" in h:
        return "Курык"
    if "жетыбай" in h or "жетибай" in h or "жетібай" in h:
        return "Жетыбай"
    if "акшукур" in h or "ақшұқыр" in h or "акшукыр" in h:
        return "Акшукур"
    if "баскудук" in h:
        return "Баскудук"
    if any(token in h for token in ("кызылтобе", "қызылтөбе", "кызылтөбе")):
        return "Кызылтобе"
    if lat >= 44.85 or lon >= 54.3:
        return "Бейнеу"
    if lon <= 50.85 and lat >= 44.25:
        return "Форт-Шевченко"
    if 43.98 <= lat <= 44.40 and 51.85 <= lon <= 52.55:
        return "Шетпе"
    if lat >= 44.05 and 51.4 <= lon < 51.85:
        return "Тупкараганский р-н, Жынгылды"
    if lon >= 52.40 and 43.15 <= lat <= 43.95:
        if "кызылсай" in h or "қызылсай" in h:
            return "Каракиянский р-н, с. Кызылсай"
        return "Жанаозен"
    if lat <= 43.40 and lon <= 52.30:
        return "Курык"
    if 51.90 <= lon <= 52.40 and 43.45 <= lat <= 43.90:
        return "Жетыбай"
    if 43.73 <= lat < 43.83 and lon <= 51.22:
        return "Акшукур"
    if lat >= 43.83 and lon <= 51.25:
        return "Мунайлинский р-н"
    if "баскудук" in h:
        return "Баскудук"
    if any(token in h for token in ("кызылтобе", "қызылтөбе", "кызылтөбе")):
        return "Кызылтобе"
    if "мангистау" in h and "област" not in h:
        return "с. Мангистау"
    if lon >= 51.30 and 43.62 <= lat <= 43.76:
        return "с. Мангистау"
    if lat >= 43.76:
        return "Мунайлинский р-н"
    return "Актау"


def region_of(address: str, name: str) -> str:
    hay = f"{name} {address}".lower()
    if "актау" in hay or "akt" in hay:
        return "г. Актау"
    if any(token in hay for token in ("жанаозен", "рахат", "тенге", "zho")):
        return "г. Жанаозен"
    if any(token in hay for token in ("мунайл", "баскудук", "кызылтобе", "мангистау,", "с. мангистау", "mun")):
        return "Мунайлинский р-н"
    if any(token in hay for token in ("жетыбай", "курык", "караки", "zhb", "kur")):
        return "Каракиянский р-н"
    if any(token in hay for token in ("форт-шевченко", "акшукур", "тупкараган", "fsh", "tup")):
        return "Тупкараганский р-н"
    if any(token in hay for token in ("шетпе", "сай-утес", "мангистауский", "shp")):
        return "Мангистауский р-н"
    if any(token in hay for token in ("бейнеу", "боранкул", "bey")):
        return "Бейнеуский р-н"
    return "Мангистауская обл."


PREFIX = {
    "г. Актау": "AKT",
    "г. Жанаозен": "ZHO",
    "Мунайлинский р-н": "MUN",
    "Каракиянский р-н": "KAR",
    "Тупкараганский р-н": "TUP",
    "Мангистауский р-н": "SHP",
    "Бейнеуский р-н": "BEY",
    "Мангистауская обл.": "MNG",
}


def display_name(raw: str, place: str) -> str:
    name = raw.strip()
    lower = name.lower()
    for suffix in (", агзс", ", agzs", ", заправочная станция", ", газозаправочная станция"):
        if lower.endswith(suffix):
            name = name[: -len(suffix)].strip(" ,")
            lower = name.lower()
    if lower.startswith("агзс"):
        name = name[4:].strip(" ,.-")
        lower = name.lower()
    if lower in {"", "заправочная станция", "заправочные станции"}:
        return f"АГЗС {place}"
    return f"АГЗС {name}"


def clean_street(place: str, street: str | None) -> str | None:
    if not street or place == "Актау":
        return street
    import re

    text = re.sub(r"\s*[-–]?\s*актау", "", street, flags=re.IGNORECASE)
    text = re.sub(r"актау\s*[-–]?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+,", ",", text)
    text = " ".join(text.split()).strip(" ,.-")
    return text or None


def street_line(address_name: str | None) -> str | None:
    if not address_name:
        return None
    text = " ".join(address_name.split())
    if text.lower() in {"агзс", "азс", "сооружение", "заправочная станция"}:
        return None
    return text


def near_home(lat: float, lon: float) -> bool:
    # ~80 m
    return math.hypot((lat - HOME_LAT) * 111_000, (lon - HOME_LON) * 80_000) < 80


def main() -> None:
    found: dict[str, dict] = {}
    for page in sorted(PAGES.glob("p*.html")):
        for obj in extract_items(page.read_text(encoding="utf-8", errors="ignore")):
            if is_agzs(obj):
                found[str(obj["id"])] = obj

    rows = []
    skipped_home = []
    for oid, obj in found.items():
        lat = float(obj["point"]["lat"])
        lon = float(obj["point"]["lon"])
        if not (41.5 <= lat <= 46.3 and 50.0 <= lon <= 56.2):
            continue
        adm = " ".join(a.get("name") or "" for a in obj.get("adm_div") or [] if isinstance(a, dict))
        hints = f"{obj.get('name') or ''} {obj.get('address_name') or ''} {obj.get('full_name') or ''} {adm}"
        place = locality(lat, lon, hints)
        street = clean_street(place, street_line(obj.get("address_name")))
        address = f"{place}, {street}" if street else place
        if near_home(lat, lon):
            skipped_home.append((obj.get("name"), lat, lon, address))
            continue
        name = display_name(str(obj.get("name") or "АГЗС"), address)
        rows.append(
            {
                "gis_id": oid,
                "name": name,
                "address": address,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "region": region_of(address, name),
            }
        )

    seen_label: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row["name"], row["address"])
        seen_label[key] = seen_label.get(key, 0) + 1
        if seen_label[key] > 1:
            row["address"] = f"{row['address']} · {seen_label[key]}"
    rows.sort(key=lambda row: (row["region"], row["name"], row["address"], row["gis_id"]))
    counters = {key: 100 for key in PREFIX}
    stations = []
    seen_ids = set()
    for row in rows:
        region = row["region"]
        counters[region] = counters.get(region, 100) + 1
        code = f"AGZS-{PREFIX.get(region, 'MNG')}-{counters[region]:03d}"
        sid = str(uuid5(NAMESPACE_URL, f"2gis:firm:{row['gis_id']}"))
        if sid in seen_ids or code == "AGZS-AKT-12":
            raise SystemExit(f"collision {code} {sid}")
        seen_ids.add(sid)
        stations.append(
            {
                "id": sid,
                "code": code,
                "name": row["name"],
                "address": row["address"],
                "lat": row["lat"],
                "lon": row["lon"],
                "columns_mode": "none",
                "columns_count": 2,
            }
        )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "source": "2GIS, регион Актау, запрос «АГЗС», 2026-11-30. Метан (АГНКС) не включён. Своя АГЗС 12 мкр задаётся отдельно.",
                "stations": stations,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    from collections import Counter

    print("stations", len(stations))
    print("skipped near 12 mkr", skipped_home)
    print(Counter(region_of(row["address"], row["name"]) for row in stations))
    outliers = [
        row
        for row in stations
        if row["address"].startswith("Актау") and (row["lon"] > 51.6 or row["lat"] > 43.75 or row["lat"] < 43.55)
    ]
    print("aktau outliers", len(outliers))
    for row in outliers:
        print(" !", row["name"], row["address"], row["lat"], row["lon"])
    unknown = [row for row in stations if region_of(row["address"], row["name"]) == "Мангистауская обл."]
    print("unclassified", len(unknown))
    for row in unknown[:20]:
        print(" ?", row["name"], row["address"], row["lat"], row["lon"])


if __name__ == "__main__":
    main()
