#!/usr/bin/env python3
"""Sammelt täglich die Zahlen von WUHA und speichert sie in data/history.json.

Läuft ohne Zusatzpakete (nur Python-Standardbibliothek).
Zugangsdaten kommen aus Umgebungsvariablen (GitHub Secrets):
  META_PAGE_TOKEN        Facebook-Seiten-Token (deckt Facebook + Instagram ab)
  YOUTUBE_API_KEY        Google API-Schlüssel (YouTube Data API v3)
  TIKTOK_CLIENT_KEY      TikTok-App
  TIKTOK_CLIENT_SECRET
  TIKTOK_REFRESH_TOKEN
  BANDSINTOWN_APP_ID     Bandsintown-API-Schlüssel (Bandsintown for Artists → Settings → General)
GOOGLE_SERVICE_ACCOUNT_JSON  Google-Dienstkonto (Google Analytics 4, Website-Besucher)
Fehlt etwas, wird die Plattform übersprungen bzw. auf öffentliche Zahlen ausgewichen.
"""
import csv
import datetime as dt
import glob
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
HISTORY = os.path.join(DATA, "history.json")
UA = "Mozilla/5.0 (compatible; wuha-dashboard/1.0)"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130 Safari/537.36")

CFG = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
LOG = []
POSTS = {}  # wirklich veröffentlichte Beiträge je Kanal (für die Punkte in der Timeline)


def log(msg):
    # Zugangsschlüssel niemals ins (öffentliche) Protokoll schreiben
    msg = re.sub(r"(EAA|ya29\.|AIza|act\.)[A-Za-z0-9_\-.]{8,}", r"\1…[entfernt]", str(msg))
    for k in ("META_PAGE_TOKEN", "YOUTUBE_API_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_REFRESH_TOKEN", "BANDSINTOWN_APP_ID",
              "GOOGLE_SERVICE_ACCOUNT_JSON"):
        v = os.environ.get(k, "").strip()
        if len(v) > 8:
            msg = msg.replace(v, "[entfernt]")
    msg = msg[:300]
    LOG.append(msg)
    print(msg, file=sys.stderr)


def http(url, data=None, headers=None, ua=UA, as_json=True):
    h = {"User-Agent": ua, "Accept-Language": "de-DE,de;q=0.9,en;q=0.8"}
    h.update(headers or {})
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        # Fehlermeldung der Plattform mitloggen (enthält keine Zugangsdaten)
        detail = e.read().decode("utf-8", "replace")[:300]
        try:
            detail = json.loads(detail).get("error", {}).get("message", detail)
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"HTTP {e.code}: {detail}") from None
    return json.loads(body) if as_json else body


def num(s):
    """'1.234' / '1,2K' / '3 Mio.' -> int"""
    s = str(s).strip().replace(" ", " ")
    m = re.match(r"([\d.,]+)\s*([KkMm])?", s)
    if not m:
        return None
    n, suf = m.group(1), (m.group(2) or "").lower()
    if suf:
        return int(float(n.replace(",", ".")) * (1000 if suf == "k" else 1_000_000))
    return int(re.sub(r"[.,]", "", n))


def add_posts(channel, items):
    """items: [(ISO-Zeit, Text)] -> Datum/Uhrzeit in Wiener Zeit, erste Textzeile als Titel"""
    out = []
    for ts, text in items:
        ts = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", ts.replace("Z", "+00:00"))
        t = dt.datetime.fromisoformat(ts).astimezone(ZoneInfo("Europe/Vienna"))
        title = next((z.strip() for z in (text or "").splitlines() if z.strip()), "")[:90]
        out.append({"date": t.date().isoformat(), "time": t.strftime("%H:%M"), "title": title})
    POSTS[channel] = sorted(out, key=lambda x: (x["date"], x["time"]))


# ---------------------------------------------------------------- Plattformen

def meta():
    """Facebook-Seite + verknüpftes Instagram-Konto über einen Seiten-Token."""
    token = os.environ.get("META_PAGE_TOKEN", "")
    # Nur den eigentlichen Schlüssel nehmen, falls Anführungszeichen o. Ä. mitkopiert wurden
    m = re.search(r"EAA[A-Za-z0-9]+", token)
    token = m.group(0) if m else token.strip()
    if not token:
        log("Meta: kein META_PAGE_TOKEN gesetzt - übersprungen")
        return {}
    v = CFG.get("graph_api_version", "v25.0")
    base = f"https://graph.facebook.com/{v}"
    page_id = CFG.get("facebook_page_id") or "me"
    out = {}
    # Ist es ein Personen-/Systemnutzer-Token, den Seiten-Token selbst holen.
    try:
        pages = http(f"{base}/me/accounts?" + urllib.parse.urlencode(
            {"fields": "id,name,access_token", "access_token": token})).get("data", [])
        if pages:
            want = (CFG.get("facebook_page_id") or "").strip()
            pick = next((p for p in pages if p["id"] == want), None) or \
                next((p for p in pages if "wuha" in p.get("name", "").lower()), pages[0])
            token, page_id = pick["access_token"], pick["id"]
            log(f"Meta: Seite '{pick.get('name')}' über Personen-Token gefunden")
    except Exception:  # noqa: BLE001
        pass  # ist bereits ein Seiten-Token
    q = urllib.parse.urlencode({
        "fields": "id,name,followers_count,fan_count,"
                  "instagram_business_account{id,username,followers_count,media_count}",
        "access_token": token})
    page = http(f"{base}/{page_id}?{q}")
    fb = {"followers": page.get("followers_count"), "likes": page.get("fan_count")}
    ig_acc = page.get("instagram_business_account") or {}

    yesterday = dt.date.today() - dt.timedelta(days=1)
    since = yesterday.isoformat()
    until = dt.date.today().isoformat()

    # Facebook: tägliche Aufrufe/Reichweite. Meta benennt Metriken öfter um,
    # deshalb wird jede einzeln versucht.
    for key, metric in [("views", "page_media_view"),
                        ("reach", "page_total_media_view_unique"),
                        ("reach", "page_impressions_unique")]:
        if key in fb:
            continue
        try:
            r = http(f"{base}/{page['id']}/insights?" + urllib.parse.urlencode({
                "metric": metric, "period": "day", "since": since, "until": until,
                "access_token": token}))
            vals = r["data"][0]["values"]
            fb[key] = vals[-1]["value"]
        except Exception as e:  # noqa: BLE001
            log(f"Facebook: Metrik {metric} nicht verfügbar ({e})")
    out["facebook"] = fb
    try:
        r = http(f"{base}/{page['id']}/published_posts?" + urllib.parse.urlencode({
            "fields": "created_time,message,story,status_type,parent_id,attachments{type}", "limit": 100, "access_token": token}))
        # Profil-/Titelbildwechsel sind keine Postings
        add_posts("facebook", [(p["created_time"], p.get("message") or p.get("story")) for p in r["data"]
                               if not re.search(r"(cover photo|profile picture|Titelbild|Profilbild)", p.get("story", ""))])
        # Geteilte Beiträge markieren (Timeline blendet sie aus)
        info = {p["created_time"]: p for p in r["data"]}
        for x, ts in zip(POSTS["facebook"], sorted(k for k in info if not re.search(
                r"(cover photo|profile picture|Titelbild|Profilbild)", info[k].get("story", "")))):
            p = info[ts]
            x["art"] = "/".join([p.get("status_type") or "-"] + [
                a.get("type", "-") for a in p.get("attachments", {}).get("data", [])])
            x["shared"] = bool(p.get("parent_id"))
    except Exception as e:  # noqa: BLE001
        log(f"Facebook: Beiträge nicht verfügbar ({e})")

    if ig_acc:
        ig = {"followers": ig_acc.get("followers_count"), "posts": ig_acc.get("media_count")}
        for key, metric in [("reach", "reach"), ("views", "views"),
                            ("profile_views", "profile_views")]:
            try:
                r = http(f"{base}/{ig_acc['id']}/insights?" + urllib.parse.urlencode({
                    "metric": metric, "period": "day", "metric_type": "total_value",
                    "since": since, "until": until, "access_token": token}))
                ig[key] = r["data"][0]["total_value"]["value"]
            except Exception as e:  # noqa: BLE001
                log(f"Instagram: Metrik {metric} nicht verfügbar ({e})")
        out["instagram"] = ig
        try:
            r = http(f"{base}/{ig_acc['id']}/media?" + urllib.parse.urlencode({
                "fields": "timestamp,caption", "limit": 100, "access_token": token}))
            add_posts("instagram", [(p["timestamp"], p.get("caption")) for p in r["data"]])
        except Exception as e:  # noqa: BLE001
            log(f"Instagram: Beiträge nicht verfügbar ({e})")
    else:
        log("Instagram: kein Konto mit der Facebook-Seite verknüpft")
    return out


def youtube():
    key, ch = os.environ.get("YOUTUBE_API_KEY"), CFG.get("youtube_channel_id")
    if not key or not ch:
        log("YouTube: YOUTUBE_API_KEY oder youtube_channel_id fehlt - übersprungen")
        return {}
    r = http("https://www.googleapis.com/youtube/v3/channels?" + urllib.parse.urlencode(
        {"part": "statistics", "id": ch, "key": key}))
    s = r["items"][0]["statistics"]
    try:
        v = http("https://www.googleapis.com/youtube/v3/playlistItems?" + urllib.parse.urlencode(
            {"part": "snippet,contentDetails", "playlistId": "UU" + ch[2:], "maxResults": 50, "key": key}))
        add_posts("youtube", [(i["contentDetails"]["videoPublishedAt"], i["snippet"]["title"])
                              for i in v["items"] if i["contentDetails"].get("videoPublishedAt")])
    except Exception as e:  # noqa: BLE001
        log(f"YouTube: Videos nicht verfügbar ({e})")
    return {"youtube": {"followers": int(s.get("subscriberCount", 0)),
                        "views_total": int(s.get("viewCount", 0)),
                        "videos": int(s.get("videoCount", 0))}}


def tiktok_api():
    ck, cs = os.environ.get("TIKTOK_CLIENT_KEY"), os.environ.get("TIKTOK_CLIENT_SECRET")
    rt = os.environ.get("TIKTOK_REFRESH_TOKEN")
    if not (ck and cs and rt):
        return None
    tok = http("https://open.tiktokapis.com/v2/oauth/token/", data={
        "client_key": ck, "client_secret": cs,
        "grant_type": "refresh_token", "refresh_token": rt},
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    if "access_token" not in tok:
        raise RuntimeError(f"Token-Erneuerung fehlgeschlagen: {tok}")
    if tok.get("refresh_token") and tok["refresh_token"] != rt:
        # Der Workflow speichert den neuen Refresh-Token zurück in die Secrets.
        with open(os.path.join(ROOT, ".new_tiktok_refresh_token"), "w") as f:
            f.write(tok["refresh_token"])
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    u = http("https://open.tiktokapis.com/v2/user/info/?fields=follower_count,likes_count,video_count",
             headers=auth)["data"]["user"]
    views, cursor = 0, None
    for _ in range(25):  # max. 500 Videos
        body = {"max_count": 20}
        if cursor:
            body["cursor"] = cursor
        r = http("https://open.tiktokapis.com/v2/video/list/?fields=id,view_count",
                 data=json.dumps(body).encode(),
                 headers={**auth, "Content-Type": "application/json"})["data"]
        views += sum(v.get("view_count", 0) for v in r.get("videos", []))
        if not r.get("has_more"):
            break
        cursor = r.get("cursor")
    return {"followers": u.get("follower_count"), "likes": u.get("likes_count"),
            "videos": u.get("video_count"), "views_total": views}


def tiktok():
    try:
        d = tiktok_api()
        if d:
            return {"tiktok": d}
    except Exception as e:  # noqa: BLE001
        log(f"TikTok-API: {e} - weiche auf öffentliche Profilzahlen aus")
    html = http(CFG["tiktok_url"], ua=BROWSER_UA, as_json=False)
    g = lambda k: (re.search(rf'"{k}":(\d+)', html) or [None, None])[1]  # noqa: E731
    if not g("followerCount"):
        raise RuntimeError("öffentliche Profilzahlen nicht gefunden")
    return {"tiktok": {"followers": int(g("followerCount")), "likes": int(g("heartCount") or 0),
                       "videos": int(g("videoCount") or 0)}}


def soundcloud():
    html = http(CFG["soundcloud_url"], ua=BROWSER_UA, as_json=False)
    f = re.search(r'"followers_count":(\d+)', html)
    t = re.search(r'"track_count":(\d+)', html)
    if not f:
        raise RuntimeError("Follower-Zahl nicht gefunden")
    return {"soundcloud": {"followers": int(f[1]), "tracks": int(t[1]) if t else None}}


def deezer():
    r = http(f"https://api.deezer.com/artist/{CFG['deezer_artist_id']}")
    return {"deezer": {"followers": r.get("nb_fan"), "albums": r.get("nb_album")}}


def bandsintown():
    key = os.environ.get("BANDSINTOWN_APP_ID", "").strip()
    if not key:
        log("Bandsintown: BANDSINTOWN_APP_ID fehlt - übersprungen")
        return {}
    name = urllib.parse.quote(CFG.get("bandsintown_artist") or CFG.get("band", "WUHA"), safe="")
    r = http(f"https://rest.bandsintown.com/artists/{name}?app_id={urllib.parse.quote(key)}",
             headers={"Accept": "application/json"})
    if not isinstance(r, dict) or "tracker_count" not in r:
        raise RuntimeError(f"Antwort ohne Follower-Zahl: {str(r)[:120]}")
    return {"bandsintown": {"followers": r.get("tracker_count"), "events": r.get("upcoming_event_count")}}


def whatsapp():
    html = http(CFG["whatsapp_url"], ua=BROWSER_UA, as_json=False)
    m = re.search(r"([\d.,]+\s*[KkMm]?)\s*(?:followers|Abonnenten|Follower)", html)
    if not m:
        raise RuntimeError("Follower-Zahl nicht gefunden")
    return {"whatsapp": {"followers": num(m[1])}}


# ---------------------------------------------------------- Spotify (CSV-Import)

def _pick(headers, *needles):
    for h in headers:
        hl = h.lower()
        if any(n in hl for n in needles):
            return h
    return None


def _parse_date(s):
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError:
            pass
    return None


def spotify_imports(hist):
    """Liest alle CSV-Exporte aus Spotify for Artists in data/imports/spotify/."""
    daily = hist.setdefault("spotify_daily", {})
    for path in sorted(glob.glob(os.path.join(DATA, "imports", "spotify", "*.csv"))):
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            continue
        hdr = list(rows[0].keys())
        dcol = _pick(hdr, "date", "datum")
        cols = {"listeners": _pick(hdr, "listener", "hörer", "hoerer"),
                "streams": _pick(hdr, "stream"),
                "followers": _pick(hdr, "follower")}
        if not dcol or not any(cols.values()):
            continue
        n = 0
        for r in rows:
            d = _parse_date(r.get(dcol, ""))
            if not d:
                continue
            day = daily.setdefault(d, {})
            for k, c in cols.items():
                if c and str(r.get(c, "")).strip():
                    day[k] = num(r[c])
            n += 1
        log(f"Spotify-Import: {os.path.basename(path)} ({n} Tage)")


# ------------------------------------------------------ Apple Music (CSV-Import)

def _read_csv(path):
    """Liest eine CSV, egal ob mit Komma, Semikolon oder Tab getrennt."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(text.splitlines(), dialect))


def apple_imports(hist):
    """Liest Exporte aus Apple Music for Artists in data/imports/apple/.

    Mit Datumsspalte  -> Tageswerte in hist["apple_daily"]
    Ohne Datumsspalte -> Katalog-Tabelle (Songs) in hist["apple_catalog"]
                         + Summen in hist["apple_totals"]
    """
    files = sorted(glob.glob(os.path.join(DATA, "imports", "apple", "*.csv")))
    hist.pop("apple_catalog", None)
    hist.pop("apple_totals", None)
    hist.pop("apple_totals_stand", None)
    if not files:
        return
    daily = hist.setdefault("apple_daily", {})
    # Mehrere Song-Exporte: nur der neueste zählt (Enddatum im Dateinamen, sonst Änderungszeit)
    def _end(path):
        m = re.findall(r"(\d{4}-\d{2}-\d{2})", os.path.basename(path))
        return m[-1] if m else dt.datetime.fromtimestamp(os.path.getmtime(path)).date().isoformat()
    cats = [f for f in files if re.match(r"(songs|albums|playlists|tracks)_", os.path.basename(f).lower())]
    newest = max(cats, key=_end) if cats else None
    files = [f for f in files if f not in cats or f == newest]
    for path in files:
        try:
            rows = [r for r in _read_csv(path) if any(c.strip() for c in r)]
        except Exception as e:  # noqa: BLE001
            log(f"Apple-Import: {os.path.basename(path)} nicht lesbar ({e})")
            continue
        if len(rows) < 2:
            continue
        hdr = [h.strip() for h in rows[0]]
        dcol = _pick(hdr, "date", "datum")
        cols = {"plays": _pick(hdr, "plays", "wiedergabe", "streams"),
                "listeners": _pick(hdr, "listener", "hörer", "hoerer"),
                "shazams": _pick(hdr, "shazam"),
                "radio_spins": _pick(hdr, "spin"),
                "purchases": _pick(hdr, "purchase", "kauf", "käufe")}
        idx = {k: hdr.index(c) for k, c in cols.items() if c}
        if not idx:
            log(f"Apple-Import: {os.path.basename(path)} - keine bekannten Spalten ({', '.join(hdr)})")
            continue
        name = os.path.basename(path)
        # Katalog-Exporte (songs_…, albums_…) haben ein Veröffentlichungsdatum,
        # aber keine Tageswerte -> immer als Tabelle behandeln.
        is_catalog = re.match(r"(songs|albums|playlists|tracks)_", name.lower()) is not None
        dates = []
        if dcol and not is_catalog:
            di = hdr.index(dcol)
            dates = [_parse_date(r[di]) if di < len(r) else None for r in rows[1:]]
            valid = [d for d in dates if d]
            # nur echte Zeitreihe: jedes Datum höchstens einmal
            if not valid or len(set(valid)) < len(valid):
                dates = []
        if dates:
            n = 0
            for r, d in zip(rows[1:], dates):
                if not d:
                    continue
                day = daily.setdefault(d, {})
                for k, i in idx.items():
                    if i < len(r) and r[i].strip():
                        day[k] = num(r[i])
                n += 1
            log(f"Apple-Import: {name} ({n} Tage)")
        else:
            totals = {k: 0 for k in idx}
            for r in rows[1:]:
                for k, i in idx.items():
                    v = (num(r[i]) if i < len(r) else None) or 0
                    # Ø Hörer pro Tag lässt sich nicht addieren -> höchster Wert
                    totals[k] = max(totals[k], v) if k == "listeners" else totals[k] + v
            hist["apple_catalog"] = {
                "source": name,
                "updated": dt.datetime.fromtimestamp(os.path.getmtime(path)).date().isoformat(),
                "stand": _end(path), "headers": hdr, "rows": rows[1:]}
            hist["apple_totals"] = totals
            hist["apple_totals_stand"] = _end(path)
            log(f"Apple-Import: {name} ({len(rows) - 1} Songs, Spalten: {', '.join(hdr)})")


def apple_manual(hist):
    """Gesamtstand aus Apple Music for Artists (Übersicht → Insgesamt), von Hand in
    data/imports/apple_gesamt.csv: Datum;Wiedergaben;Hörer pro Tag;Shazams;Radio Spins;Käufe.
    Die neueste Zeile ersetzt die Summen aus dem Song-Export (Songtabelle bleibt)."""
    path = os.path.join(DATA, "imports", "apple_gesamt.csv")
    if not os.path.exists(path):
        return
    rows = [r for r in _read_csv(path) if any(c.strip() for c in r)]
    if len(rows) < 2:
        return
    hdr = [h.strip() for h in rows[0]]
    dcol = _pick(hdr, "datum", "date")
    cols = {"plays": _pick(hdr, "wiedergabe", "plays"), "listeners": _pick(hdr, "hörer", "hoerer", "listener"),
            "shazams": _pick(hdr, "shazam"), "radio_spins": _pick(hdr, "spin"), "purchases": _pick(hdr, "kauf", "käufe", "purchase")}
    best = None
    for r in rows[1:]:
        d = _parse_date(r[hdr.index(dcol)]) if dcol and hdr.index(dcol) < len(r) else None
        if d and (best is None or d >= best[0]):
            best = (d, r)
    if not best:
        return
    d, r = best
    csv_stand = (hist.get("apple_catalog") or {}).get("stand")
    if csv_stand and csv_stand >= d:
        log(f"Apple: Song-Export vom {csv_stand} ist aktueller als der Gesamtstand von Hand ({d}) - Export zählt.")
        return
    tot = dict(hist.get("apple_totals") or {})
    for k, c in cols.items():
        if c and hdr.index(c) < len(r) and r[hdr.index(c)].strip():
            tot[k] = num(r[hdr.index(c)])
    hist["apple_totals"] = tot
    hist["apple_totals_stand"] = d
    log(f"Apple-Gesamtstand von Hand: {d} ({tot})")


# --------------------------------------------- Google Analytics 4 (Website)

def ga4(hist):
    """Website-Besucher pro Tag aus Google Analytics 4 -> hist["ga4_daily"].

    Holt jedes Mal die letzten 90 Tage, damit Lücken automatisch aufgefüllt werden.
    Braucht: Secret GOOGLE_SERVICE_ACCOUNT_JSON + "ga4_property_id" in config.json.
    Das Dienstkonto muss in GA4 (Verwaltung -> Property-Zugriffsverwaltung) als Betrachter eingetragen sein.
    """
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    prop = str(CFG.get("ga4_property_id") or "").strip()
    if not raw or not prop:
        log("Google Analytics: GOOGLE_SERVICE_ACCOUNT_JSON oder ga4_property_id fehlt - übersprungen")
        return
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
    except ImportError:
        log("Google Analytics: Paket google-auth fehlt - übersprungen")
        return
    try:
        info = json.loads(raw)
    except ValueError:
        log("Google Analytics: GOOGLE_SERVICE_ACCOUNT_JSON ist kein gültiges JSON")
        return
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/analytics.readonly"])
    creds.refresh(Request())
    body = {"dateRanges": [{"startDate": "90daysAgo", "endDate": "yesterday"}],
            "dimensions": [{"name": "date"}],
            "metrics": [{"name": "activeUsers"}, {"name": "sessions"},
                        {"name": "screenPageViews"}, {"name": "newUsers"}],
            "limit": 1000}
    r = http(f"https://analyticsdata.googleapis.com/v1beta/properties/{prop}:runReport",
             data=json.dumps(body).encode(),
             headers={"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"})
    daily = hist.setdefault("ga4_daily", {})
    keys = ["users", "sessions", "views", "new_users"]
    n = 0
    for row in r.get("rows", []):
        d = row["dimensionValues"][0]["value"]  # JJJJMMTT
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        daily[iso] = {k: int(float(m["value"])) for k, m in zip(keys, row["metricValues"])}
        n += 1
    log(f"Google Analytics: {n} Tage geladen")

    # Besucher pro Land und Tag -> hist["ga4_countries"] = {datum: {land: besucher}}
    body = {"dateRanges": [{"startDate": "90daysAgo", "endDate": "yesterday"}],
            "dimensions": [{"name": "date"}, {"name": "country"}],
            "metrics": [{"name": "activeUsers"}],
            "limit": 25000}
    r = http(f"https://analyticsdata.googleapis.com/v1beta/properties/{prop}:runReport",
             data=json.dumps(body).encode(),
             headers={"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"})
    cdaily = hist.setdefault("ga4_countries", {})
    fresh = {}
    for row in r.get("rows", []):
        d = row["dimensionValues"][0]["value"]
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        land = row["dimensionValues"][1]["value"] or "(unbekannt)"
        fresh.setdefault(iso, {})[land] = int(float(row["metricValues"][0]["value"]))
    cdaily.update(fresh)
    log(f"Google Analytics: Länder für {len(fresh)} Tage geladen")

def playlists():
    """Wandelt data/imports/playlists*.csv in eine Tabelle für das Dashboard."""
    files = sorted(glob.glob(os.path.join(DATA, "imports", "playlists*.csv")) +
                   glob.glob(os.path.join(DATA, "imports", "spotify", "playlists*.csv")))
    if not files:
        return None
    path = files[-1]
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        return None
    return {"source": os.path.basename(path),
            "updated": dt.datetime.fromtimestamp(os.path.getmtime(path)).date().isoformat(),
            "headers": rows[0], "rows": [r for r in rows[1:] if any(c.strip() for c in r)]}


# ------------------------------------------------------------------- Ablauf

def main():
    os.makedirs(DATA, exist_ok=True)
    hist = json.load(open(HISTORY, encoding="utf-8")) if os.path.exists(HISTORY) else {}
    hist.setdefault("snapshots", {})
    today = dt.date.today().isoformat()
    snap = {}
    for name, fn in [("Meta", meta), ("YouTube", youtube), ("TikTok", tiktok),
                     ("SoundCloud", soundcloud), ("Deezer", deezer), ("WhatsApp", whatsapp),
                     ("Bandsintown", bandsintown)]:
        try:
            snap.update(fn())
        except Exception as e:  # noqa: BLE001
            log(f"{name}: Fehler - {e}")
    # Werte, die nicht geholt werden konnten, nicht mit leeren überschreiben
    old = hist["snapshots"].get(today, {})
    old.update({k: {kk: vv for kk, vv in v.items() if vv is not None} for k, v in snap.items()})
    hist["snapshots"][today] = old
    hist.setdefault("posts", {}).update(POSTS)  # nicht abrufbare Kanäle behalten den letzten Stand

    spotify_imports(hist)
    try:
        ga4(hist)
    except Exception as e:  # noqa: BLE001
        log(f"Google Analytics: Fehler - {e}")
    try:
        apple_imports(hist)
    except Exception as e:  # noqa: BLE001
        log(f"Apple-Import: Fehler - {e}")
    try:
        apple_manual(hist)
    except Exception as e:  # noqa: BLE001
        log(f"Apple-Gesamtstand: Fehler - {e}")
    hist["playlists"] = playlists()
    hist["updated"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    hist["log"] = LOG
    hist["config"] = {"band": CFG.get("band"), "links": CFG.get("links", {})}

    with open(HISTORY, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(json.dumps(old, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
