import json
from collections import Counter
from pathlib import Path

data = json.loads(Path("backend/app/data/mangystau_agzs.json").read_text(encoding="utf-8"))
rows = data["stations"]
print("count", len(rows), "codes", len({r["code"] for r in rows}), "ids", len({r["id"] for r in rows}))
names = Counter(r["name"] for r in rows)
dups = [name for name, n in names.items() if n > 1]
print("duplicate names", len(dups))
for name in dups[:25]:
    print(f"  {names[name]}x {name}")
    for row in rows:
        if row["name"] == name:
            print("   ", row["address"])

print("--- samples ---")
for needle in ("Шынар", "Qabyl", "Форт", "Шетпе", "Бейнеу", "Курык", "Жетыбай", "12 мкр"):
    hits = [r for r in rows if needle.lower() in (r["name"] + r["address"]).lower()]
    print(needle, len(hits))
    for row in hits[:3]:
        print(" ", row["code"], row["name"], "|", row["address"])
