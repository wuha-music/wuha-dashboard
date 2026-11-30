#!/usr/bin/env python3
"""Übernimmt den Postingplan aus dem Cowork-Dashboard "WUHA – Weekly Social Plan"
in data/postingplan.json (wird im WUHA Dashboard angezeigt).

Aufruf:  python3 postingplan_sync.py <seite.html> <status.json>
  seite.html   veröffentlichte Seite des Weekly Social Plan (Termine, Titel, Songs)
  status.json  Dokument status/plan aus dessen Datenbank, z. B. {"pc1":"posted",...}
               (auch die Hülle {"data": {...}} wird akzeptiert)
Nur Python-Standardbibliothek.
"""
import datetime as dt
import html
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "data", "postingplan.json")
QUELLE = "https://claude.ai/artifact/SX5fwoxsR56E2j7smNAA9P"
WIEN = ZoneInfo("Europe/Vienna")
STATUS = {"posted": "Gepostet", "planned": "Geplant", "todo": "Entwurf"}
WT = {"Mo": 0, "Di": 1, "Mi": 2, "Do": 3, "Fr": 4, "Sa": 5, "So": 6}


def strip(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def datum(tag, monat, stand):
    """Jahr so wählen, dass das Datum am nächsten am Stand-Datum liegt."""
    kand = [dt.date(stand.year + d, monat, tag) for d in (-1, 0, 1)]
    return min(kand, key=lambda x: abs((x - stand).days))


def parse(page, status, stand):
    # Default-Status, wie ihn die Seite selbst benutzt, wenn noch nichts gespeichert ist
    m = re.search(r"var DEF=\{([^}]*)\}", page)
    default = dict(re.findall(r"(\w+):'(\w+)'", m.group(1))) if m else {}
    posts = []
    for cid, inner in re.findall(r'<td class="ev" data-id="(\w+)">(.*?)</td>', page, re.S):
        d = strip(re.search(r'<span class="d">(.*?)</span>', inner).group(1))
        titel = strip(re.search(r"<b>(.*?)</b>", inner).group(1))
        sub = re.search(r'<span class="s">(.*?)</span>', inner)
        sub = strip(sub.group(1)) if sub else ""
        # "So 22.11. · 13:00"  oder  "So 13.12. · Mo 02:00" (Uhrzeit am Folgetag)
        mm = re.match(r"(\w\w)\s+(\d{1,2})\.(\d{1,2})\.\s*·\s*(?:(\w\w)\s+)?(\d{1,2}:\d\d)?", d)
        tag = datum(int(mm.group(2)), int(mm.group(3)), stand)
        if mm.group(4) and mm.group(4) in WT:
            tag += dt.timedelta(days=(WT[mm.group(4)] - WT.get(mm.group(1), tag.weekday())) % 7)
        zeit = mm.group(5) or ""

        nr = re.search(r"#\s*(\d+)", titel)
        nr = nr.group(1) if nr else ""
        if cid.startswith("mm"):
            nummer, ziel = f"MM #{nr}", f"Midnight Mile · {sub}"
        elif cid.startswith("li"):
            nummer, ziel = f"Listen #{nr}", f"Listen · {sub}" if sub else "Listen · wuha.world/listen"
        else:
            ort = titel.split("→", 1)[1].strip() if "→" in titel else titel
            nummer, ziel = f"#{nr}", f"{ort} · {sub}" if sub else ort
        s = status.get(cid) or default.get(cid) or "todo"
        posts.append({"id": cid, "nr": nummer, "date": tag.isoformat(), "time": zeit,
                      "platform": "IG · TikTok · FB", "target": ziel,
                      "status": STATUS.get(s, "Entwurf"), "file": "", "url": "", "clip_fehlt": False})
    if not posts:
        raise SystemExit("Keine Termine in der Seite gefunden – Aufbau geändert?")
    posts.sort(key=lambda p: (p["date"], p["time"]))
    return posts


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    page = open(sys.argv[1], encoding="utf-8").read()
    status = json.load(open(sys.argv[2], encoding="utf-8"))
    if isinstance(status.get("data"), dict):
        status = status["data"]
    jetzt = dt.datetime.now(WIEN)
    m = re.search(r"Stand\s+(\d{1,2})\.(\d{1,2})\.(\d{4})", page)
    stand = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else jetzt.date()

    alt = json.load(open(OUT, encoding="utf-8")) if os.path.exists(OUT) else {}
    # Links/Dateien, die schon im Dashboard standen, behalten
    alt_by_id = {p.get("id"): p for p in alt.get("posts", []) if p.get("id")}
    posts = parse(page, status, stand)
    for p in posts:
        a = alt_by_id.get(p["id"], {})
        for k in ("file", "url", "clip_fehlt"):
            if a.get(k):
                p[k] = a[k]

    vorher = {p.get("id"): p.get("status") for p in alt.get("posts", []) if p.get("id")}
    geaendert = [f"{p['nr']}: {vorher.get(p['id'], 'neu')} → {p['status']}"
                 for p in posts if vorher.get(p["id"]) != p["status"]]
    plan = {"stand": stand.isoformat(), "quelle": "WUHA – Weekly Social Plan (Cowork)",
            "quelle_url": QUELLE,
            "abgleich": {"zeit": jetzt.isoformat(timespec="minutes"), "geaendert": geaendert},
            "posts": posts}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"{len(posts)} Posts übernommen, {len(geaendert)} Änderungen")
    for g in geaendert:
        print(" ", g)


if __name__ == "__main__":
    main()
