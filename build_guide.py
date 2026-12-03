"""Build one combined TV guide (XMLTV) for the TiviMate playlist.

The playlist has no guide IDs, so TiviMate can only match a channel to the
guide by its exact name. This script reads the playlist's channel names, finds
each channel's schedule in several public guide sources (allowing for small
name differences like "HD" or a country tag), and writes a single guide where
every channel is named exactly as in the playlist.

Usage:
    python build_guide.py --out site/guide.xml.gz
        (playlist link comes from the PLAYLIST_URL environment variable)
    python build_guide.py --playlist playlist.m3u --cache DIR --out guide.xml.gz
        (local test with already-downloaded files)
"""
import argparse
import collections
import datetime as dt
import gzip
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

# name -> (download link, country assumed for names without a country tag)
SOURCES = {
    "epgone": ("http://cdn.epg.one/epg.xml.gz", "ru"),
    "iptvx": ("https://iptvx.one/EPG", "ru"),
    "RO1": ("https://epgshare01.online/epgshare01/epg_ripper_RO1.xml.gz", "ro"),
    "RO2": ("https://epgshare01.online/epgshare01/epg_ripper_RO2.xml.gz", "ro"),
    "US2": ("https://epgshare01.online/epgshare01/epg_ripper_US2.xml.gz", "us"),
    "TR1": ("https://epgshare01.online/epgshare01/epg_ripper_TR1.xml.gz", "tr"),
    "IL1": ("https://epgshare01.online/epgshare01/epg_ripper_IL1.xml.gz", "il"),
    # Every epgshare01 country in one big file; last resort, so it only fills
    # gaps. "zz" = never assume a country: a name must carry its own tag.
    "ALL": ("https://epgshare01.online/epgshare01/epg_ripper_ALL_SOURCES1.xml.gz", "zz"),
}
BASE = "epgone"  # the guide the playlist itself points to; must download

# Which sources to try first for a channel from a given country.
SOURCE_ORDER = {
    "ro": ["RO1", "RO2", "iptvx", "epgone", "ALL"],
    "md": ["RO1", "RO2", "iptvx", "epgone", "ALL"],
    "us": ["US2", "iptvx", "epgone", "ALL"],
    "tr": ["TR1", "iptvx", "epgone", "ALL"],
    "il": ["IL1", "iptvx", "epgone", "ALL"],
}
DEFAULT_ORDER = ["epgone", "iptvx", "RO1", "RO2", "US2", "TR1", "IL1", "ALL"]

# Channels no guide file has, read straight from programetv.ro (Romanian TV
# listings). Playlist name -> programetv.ro channel slug. Only used when no
# guide file covers the channel.
PROGRAMETV = {
    "Romania TV RO": "romania-tv",
    "Acasă TV HD RO": "acasa-hd",
    "Etno RO": "etno-tv",
    "Investigation Discovery RO": "id-investigation-discovery",
    "Viasat Epic Drama RO": "epic-drama",
    "MTV RO": "mtv-europe",
}
RO_DAYS = ["luni", "marti", "miercuri", "joi", "vineri", "sambata", "duminica"]  # Monday first

# Hand-checked matches for channels whose guide name is completely different
# (US call signs, Hebrew names, rebrands). Playlist name -> (source, guide id).
# Only used when nothing else matched. Checked 2026-12-03.
MANUAL = {
    # New York area locals (listed by call sign)
    "NBC New York HD US": ("ALL", "WNBC-DT.us_locals1"),
    "ABC7 HD US": ("ALL", "WABC-DT.us_locals1"),
    "Fox 5 WNYW HD US": ("ALL", "WNYW-DT.us_locals1"),
    "MY9 New Jersey HD US": ("ALL", "WWOR-DT.us_locals1"),
    "WPIX HD US": ("ALL", "WPIX-DT.us_locals1"),
    "Thirteen HD US": ("ALL", "WNET-DT.us_locals1"),
    "WLIW HD US": ("ALL", "WLIW-DT.us_locals1"),
    "New Jersey PBS HD US": ("ALL", "WNJT-DT.us_locals1"),
    "Telemundo HD US": ("ALL", "WNJU-DT.us_locals1"),
    "Univision HD US": ("ALL", "WXTV-DT.us_locals1"),
    "WKBW-TV (ABC) HD CA": ("ALL", "WKBW-DT.us_locals1"),
    "Peachtree TV HD CA": ("ALL", "WPCH.Cable.HD.ca2"),
    "CHCH HD CA": ("ALL", "CHCH-DT.ca2"),
    # US cable
    "USA HD US": ("US2", "USA.Network.HD.us2"),
    "USA US": ("US2", "USA.Network.HD.us2"),
    "A&E US": ("US2", "A.and.E.HD.East.us2"),
    "A&E HD US": ("US2", "A.and.E.HD.East.us2"),
    "OWN HD US": ("US2", "Oprah.Winfrey.Network.HD.us2"),
    "FYI HD US": ("US2", "FYI.Channel.HD.us2"),
    "E! HD US": ("US2", "E!.Entertainment.Television.HD.us2"),
    "Discovery Life US": ("US2", "Discovery.Life.Channel.us2"),
    "Discovery Family HD US": ("US2", "Discovery.Family.Channel.HD.us2"),
    "Crime + Investigation HD US": ("US2", "Crime.and.Investigation.Network.HD.us2"),
    "Fox Sports 1 HD US": ("US2", "FS1.Fox.Sports.1.HD.us2"),
    "Fox Sports 1 US": ("US2", "FS1.Fox.Sports.1.HD.us2"),
    "Fox Sports 2 HD US": ("US2", "FS2.Fox.Sports.2.HD.us2"),
    "Fox Sports 2 US": ("US2", "FS2.Fox.Sports.2.HD.us2"),
    "Smithsonian Channel HD US": ("US2", "Smithsonian.HD.Network.us2"),
    "Willow HD US": ("US2", "Willow.Cricket.HD.us2"),
    "SportsNet New York HD US": ("US2", "SNY.SportsNet.New.York.HD.us2"),
    "Cheddar News HD US": ("US2", "Cheddar.us2"),
    "Justice Central.TV HD US": ("US2", "Justice.Central.HD.us2"),
    "Ovation TV HD US": ("US2", "Ovation.HD.us2"),
    "i24 News US": ("US2", "i24.News.English.us2"),
    # Canada
    "A&E CA": ("ALL", "A.and.E.Canada.HD.ca2"),
    "E! HD CA": ("ALL", "E!.Entertainment.Television.Canada.HD.ca2"),
    "Crime + Investigation CA": ("ALL", "Crime.Plus.Investigation.SD.ca2"),
    "NFL Network CA": ("ALL", "NFL.Network.ALT.-.Canadian.Feed.HD.ca2"),
    "Bravo HD CA": ("ALL", "Bravo.Canada.HD.ca2"),
    "Showcase HD CA": ("ALL", "Showcase.Canada.HD.ca2"),
    "Showcase CA": ("ALL", "Showcase.Canada.HD.ca2"),
    "CMT Canada CA": ("ALL", "Country.Music.Television.(CMT).ca2"),
    "CTV Drama HD CA": ("ALL", "CTV.DRAMA.CHANNEL.HD.ca2"),
    "CTV Comedy HD CA": ("ALL", "CTV.COMEDY.CHANNEL.ca2"),
    "CTV SCI-FI HD CA": ("ALL", "CTV.SCI-FI.CHANNEL.HD.ca2"),
    "Game TV CA": ("ALL", "GameTV.Canada.ca2"),
    "CPAC English CA": ("ALL", "[CPAC].Cable.Public.Affairs.Channel.HD.ca2"),
    "CPAC French CA": ("ALL", "[CPACF].Cable.Public.Affairs.Channel.(French).ca2"),
    "CP 24 CA": ("ALL", "Cable.Pulse.24.(CP24).HD.ca2"),
    "Disney Channel HD CA": ("ALL", "Disney.Channel.Canada.HD.ca2"),
    "Cartoon Network CA": ("ALL", "Cartoon.Network.HD.Canada.ca2"),
    "AMC CA": ("ALL", "AMC.Canada.HD.ca2"),
    # Israel (the Israeli guide uses Hebrew names)
    "Channel 9 FHD IL": ("IL1", "ערוץ.9.il"),
    "Channel 9 HD IL": ("IL1", "ערוץ.9.il"),
    "Channel 11 HD IL": ("IL1", "כאן.11.il"),
    "Channel 11 IL": ("IL1", "כאן.11.il"),
    "Channel 14 FHD IL": ("IL1", "ערוץ.14.HD.il"),
    "Channel 14 HD IL": ("IL1", "ערוץ.14.HD.il"),
    "Channel 24 HD IL": ("IL1", "ערוץ.24.בשידור.חי.il"),
    "HOT 3 FHD IL": ("IL1", "ערוץ.3.שידור.חי.il"),
    "HOT 3 HD IL": ("IL1", "ערוץ.3.שידור.חי.il"),
    "HOT 8 IL": ("IL1", "ערוץ.8.שידור.חי.il"),
    "HOT 8 HD IL": ("IL1", "ערוץ.8.שידור.חי.il"),
    "Kan Educational IL": ("IL1", "כאן.חינוכית.il"),
    "Kan Educational HD IL": ("IL1", "כאן.חינוכית.il"),
    "Makan 33 IL": ("IL1", "מכאן.il"),
    "Knesset Channel IL": ("IL1", "ערוץ.הכנסת.il"),
    "Hidabrut IL": ("IL1", "ערוץ.הידברות.il"),
    "i24 News IL": ("IL1", "עברית.i24.il"),
    "Home Plus IL": ("IL1", "בית.+.HD.il"),
    "Good Life IL": ("IL1", "GOOD.LIFE+.il"),
    "Discovery Channel FHD IL": ("IL1", "Discovery.HD.il"),
    "Discovery Channel HD IL": ("IL1", "Discovery.HD.il"),
    "National Geographic IL": ("IL1", "נשיונל.ג’יאוגרפיק.il"),
    "National Geographic HD IL": ("IL1", "נשיונל.ג’יאוגרפיק.il"),
    "National Geographic Wild FHD IL": ("IL1", "נ..ג’יאוגרפיק.WILD.HD.il"),
    "National Geographic Wild HD IL": ("IL1", "נ..ג’יאוגרפיק.WILD.HD.il"),
    "History HD IL": ("IL1", "ערוץ.ההיסטוריה.il"),
    "History FHD IL": ("IL1", "ערוץ.ההיסטוריה.il"),
    "Disney Channel IL": ("IL1", "דיסני.il"),
    "Junior HD IL": ("IL1", "ג’וניור.il"),
    "Junior IL": ("IL1", "ג’וניור.il"),
    "TeenNick IL": ("IL1", "ערוץ.TeenNick.il"),
    "Yam Tichoni IL": ("IL1", "ים.תיכוני.il"),
    "Yam Tichoni HD IL": ("IL1", "ים.תיכוני.il"),
    "Yam Tichoni+ HD IL": ("IL1", "ים.תיכוני.+.il"),
    "Viva Istanbul IL": ("IL1", "ויוה.איסטנבול.il"),
    "Viva Premium HD IL": ("IL1", "ויוה.פרימיום.il"),
    "Viva Telenovelas IL": ("IL1", "ויוה.טלנובלות.il"),
    "Turkish Dramas Plus IL": ("IL1", "ערוץ.הדרמות.הטורקיות+.il"),
    "Turkish Dramas Plus HD IL": ("IL1", "ערוץ.הדרמות.הטורקיות+.il"),
    "Turkish Dramas Plus FHD IL": ("IL1", "ערוץ.הדרמות.הטורקיות+.il"),
    "Turkish Dramas 2 HD IL": ("IL1", "ערוץ.הדרמות.הטורקיות.2.il"),
    "Turkish Dramas 2 FHD IL": ("IL1", "ערוץ.הדרמות.הטורקיות.2.il"),
    "Turkish Dramas 3 HD IL": ("IL1", "ערוץ.הדרמות.הטורקיות.3.il"),
    "Turkish Dramas 3 FHD IL": ("IL1", "ערוץ.הדרמות.הטורקיות.3.il"),
    "Global Action 1 HD IL": ("IL1", "ערוץ.האקשן.העולמי.1.il"),
    "Global Action 2 HD IL": ("IL1", "ערוץ.האקשן.העולמי.2.il"),
    "Spanish Drama 1 HD IL": ("IL1", "ערוץ.הדרמות.הספרדיות.1.il"),
    "Spanish Drama 2 HD IL": ("IL1", "ערוץ.הדרמות.הספרדיות..2.il"),
    "Indian Drama 1 HD IL": ("IL1", "ערוץ.הדרמות.ההודיות.1.il"),
    "Indian Drama 2 HD IL": ("IL1", "ערוץ.הדרמות.ההודיות.2.il"),
    "Classic Comedy Channel HD IL": ("IL1", "ערוץ.הקומדיות.הקלאסיות.il"),
    "HOT Israeli Cinema HD IL": ("IL1", "ערוץ.הקולנוע.הישראלי.il"),
    "Game Show Channel HD IL": ("IL1", "ערוץ.השעשועונים.il"),
    "Reality Channel HD IL": ("IL1", "ערוץ.הריאליטי.il"),
    "Vacation Channel HD IL": ("IL1", "ערוץ.הנופש.il"),
    "Humor Channel HD IL": ("IL1", "ערוץ.ההומור.il"),
    "Humor Channel IL": ("IL1", "ערוץ.ההומור.il"),
    "Ego Channel IL": ("IL1", "ערוץ.אגו.שידור.חי.il"),
    # Turkey
    "A2 TV HD TR": ("TR1", "A2.HD.tr"),
    "A2 TV TR": ("TR1", "A2.HD.tr"),
    "360 TV HD TR": ("TR1", "360.HD.tr"),
    "Power HD TR": ("ALL", "POWER.TV.HD.tr"),
    "NR1 Turk HD TR": ("ALL", "NUMBER1.TURK.HD.tr"),
    "Lalegul TV TR": ("ALL", "LALEGÜL.tr"),
    "AS TV Bursa TR": ("ALL", "AS.TV.tr"),
    "Yaban HD TR": ("iptvx", "yaban-tr"),
    "Yaban TR": ("iptvx", "yaban-tr"),
    "Disney Jr. HD TR": ("ALL", "DISNEY.JUNIOR.tr"),
    "Disney Jr. TR": ("ALL", "DISNEY.JUNIOR.tr"),
    # Others
    "Red Bull TV HD": ("iptvx", "red-bull-tv"),
    "Eurosport 2 HD IT": ("ALL", "Eurosport.2.Italia.it"),
    "M+ LaLiga 2 HD ES": ("ALL", "M+.LALIGA.TV.2.es"),
    "M+ LaLiga 3 HD ES": ("ALL", "M+.LALIGA.TV.3.es"),
    "GEO News IN": ("ALL", "GEO.News.uk"),
    "ARY News IN": ("ALL", "ATN.ARY.News.ca"),
    "Navo UZ": ("iptvx", "navo-uz"),
    "Bolajon UZ": ("iptvx", "bolajon-uz"),
}

# Which guide countries are acceptable for a playlist channel's country.
COMPAT = {
    "md": ["md", "ro", "ru"],
    "ua": ["ua", "ru"],
    "by": ["by", "ru"],
    "kz": ["kz", "ru"],
    "gr": ["gr", "cy"],          # Greek-language sports channels listed in Cyprus
    "fr": ["fr", "be", "lu"],    # French channels in Belgian/Luxembourg listings
    "uk": ["uk", "gb"],
}

# Playlist group -> country, for channels whose name has no country tag.
GROUP_COUNTRY = {
    "USA": "us", "türk": "tr", "ישראלי": "il", "українські": "ua",
    "moldovenească": "md", "Հայկական": "am", "ქართული": "ge",
    "azərbaycan": "az", "o'zbek": "uz", "қазақстан": "kz",
    "беларускія": "by", "точик": "tj",
}

CC = ("ua ru md ro us uk gb tr il de pl pk cn ca br lt lv ee ge am az kz by uz "
      "tj fr it es in nl pt gr bg rs hu cz sk at ch se no dk fi ie au "
      "hr si ba mk al cy mt lu be ae qa eg sa nz mx ar").split()
CC_SET = set(CC)
QUALITY = {"uhd", "fhd", "hd", "sd", "4k", "hevc", "50", "orig", "original"}

PAST = dt.timedelta(days=1)
AHEAD = dt.timedelta(days=5)
UA = "TiviMate/5.1.6 (Android 11)"


def log(*a):
    print(*a, flush=True)


def fetch_programetv(slug, days=2):
    """Today's and tomorrow's shows for one programetv.ro channel."""
    shows, seen = [], set()
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=2))).date()  # Romania time
    for i in range(days):
        day = RO_DAYS[(today + dt.timedelta(days=i)).weekday()]
        url = f"https://www.programetv.ro/program-tv/{slug}/{day}/"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                html = r.read().decode("utf-8", "replace")
            m = re.search(r"var pageData = ({.+?});", html)
            data = json.loads(m.group(1)) if m else {}
        except Exception as e:  # noqa: BLE001 - one channel failing is fine
            log(f"  programetv {slug}/{day} failed: {e}")
            continue
        for s in data.get("shows") or []:
            if s.get("id") not in seen and s.get("start") and s.get("stop"):
                seen.add(s.get("id"))
                shows.append(s)
        time.sleep(1)
    return shows


def xmltv_time(t):
    return t.strftime("%Y%m%d%H%M%S %z")


def split_country(name):
    """'Pro TV Chisinau HD MD' -> ('Pro TV Chisinau HD', 'md');
    'Polsat Sport Extra 1 [PL]' -> ('Polsat Sport Extra 1', 'pl')."""
    parts = name.strip().split()
    if len(parts) > 1:
        raw = parts[-1]
        tag = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
        if tag.lower() in CC_SET:
            return " ".join(parts[:-1]), tag.lower()
    return name.strip(), None


def fold(s):
    """'CNN TÜRK' -> 'CNN TURK', 'Paris Première' -> 'Paris Premiere', '&' -> 'and'."""
    s = s.replace("ı", "i").replace("İ", "I").replace("&", " and ")
    out = []
    for ch in s:
        d = unicodedata.normalize("NFKD", ch)
        if d and d[0].isascii():  # only Latin letters lose accents; Cyrillic й stays й
            out.append("".join(c for c in d if not unicodedata.combining(c)))
        else:
            out.append(ch)
    return "".join(out)


def norm(name):
    s = fold(name).lower().replace("ё", "е")
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r"(\d)(uhd|fhd|hd|sd)\b", r"\1", s)  # 'Sports 1HD' -> 'Sports 1'
    words = [w for w in re.split(r"[^\w+]+", s) if w and w not in QUALITY]
    return "".join(words)


def id_country(cid):
    """Country tag inside a guide id: 'Antena.1.HD.ro' -> 'ro', 'star-tv-hd-tr' -> 'tr'."""
    if cid:
        for sep in (".", "-"):
            if sep in cid:
                tail = cid.rsplit(sep, 1)[1].lower().rstrip("0123456789")  # 'ca2' -> 'ca'
                if tail in CC_SET:
                    return tail
    return None


# Guide channels whose names collide with a different channel in the playlist.
BLOCK_IDS = {"5-taganrog"}

# Logo links that don't show in TiviMate: cinemagia.ro refuses apps (403),
# Turkish IPTV hosts give movie posters, dead links or a generic placeholder,
# and SVG / several-links-in-one / broken links don't load.
BAD_LOGO = re.compile(r"cinemagia\.ro|tvplus\.com\.tr|tivibu\.com\.tr|/poster/|\||\.svg|.https?:", re.I)


def good_logo(url):
    return bool(url) and url.startswith(("http://", "https://")) and not BAD_LOGO.search(url)


def name_keys(base):
    """Normalized names to look up; Russian regional copies also try the main channel:
    'Первый канал +0 (Липецк)' -> 'Первый канал', 'Россия 1 +7 (Владивосток)' -> 'Россия 1 +7'."""
    keys = [norm(base)]
    m = re.match(r"^(.*?)\s*\+(\d+)\s*(\(.*\))?$", base)
    if m:
        keys.append(norm(m.group(1)) if m.group(2) == "0"
                    else norm(f"{m.group(1)} +{m.group(2)}"))
    return keys


def fetch(url, path, required):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            if os.path.getsize(path) < 1000:
                raise IOError("file too small")
            log(f"  downloaded {url} ({os.path.getsize(path) / 1e6:.1f} MB)")
            return True
        except Exception as e:  # noqa: BLE001 - report and retry
            log(f"  attempt {attempt + 1} failed for {url}: {e}")
            time.sleep(10 * (attempt + 1))
    if required:
        sys.exit(f"could not download required source {url}")
    return False


def open_xml(path):
    f = open(path, "rb")
    magic = f.read(2)
    f.seek(0)
    return gzip.GzipFile(fileobj=f) if magic == b"\x1f\x8b" else f


def read_channels(path):
    """Return ({id: [display names]}, {id: icon}, Counter of programmes per id)."""
    names, icons, progs = {}, {}, collections.Counter()
    with open_xml(path) as f:
        for _, el in ET.iterparse(f, events=("end",)):
            if el.tag == "channel":
                cid = el.get("id")
                names[cid] = [(d.text or "").strip() for d in el.findall("display-name")]
                icon = el.find("icon")
                if icon is not None and icon.get("src"):
                    icons[cid] = icon.get("src")
                el.clear()
            elif el.tag == "programme":
                progs[el.get("channel")] += 1
                el.clear()
    return names, icons, progs


def read_playlist(text):
    chans, seen = [], set()
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith("#EXTINF"):
            continue
        name = line.split(",", 1)[1].strip() if "," in line else ""
        m = re.search(r'group-title="([^"]*)"', line)
        group = m.group(1) if m else None
        j = i + 1
        while j < len(lines) and lines[j].startswith("#"):
            if lines[j].startswith("#EXTGRP:"):
                group = lines[j][8:].strip()
            j += 1
        if name and name.lower() not in seen:
            seen.add(name.lower())
            chans.append((name, group))
    return chans


def parse_time(s):
    return dt.datetime.strptime(s.strip(), "%Y%m%d%H%M%S %z")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--playlist", help="playlist file (default: download PLAYLIST_URL)")
    ap.add_argument("--cache", help="folder with already-downloaded sources named <source>.gz")
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", help="optional file listing which guide each channel uses")
    args = ap.parse_args()

    work = args.cache or os.path.join(os.path.dirname(os.path.abspath(args.out)), "_sources")
    os.makedirs(work, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)

    # 1. Playlist channel names
    if args.playlist:
        text = open(args.playlist, encoding="utf-8-sig").read()
    else:
        url = os.environ.get("PLAYLIST_URL", "").strip().lstrip("﻿")
        if not url:
            sys.exit("set PLAYLIST_URL or pass --playlist")
        p = os.path.join(work, "playlist.m3u")
        fetch(url, p, required=True)
        text = open(p, encoding="utf-8-sig").read()
        os.remove(p)
    chans = read_playlist(text)
    log(f"playlist channels: {len(chans)}")
    if len(chans) < 100:
        sys.exit("playlist looks wrong (too few channels); keeping the old guide")

    # 2. Guide sources
    paths = {}
    for key, (url, _) in SOURCES.items():
        p = os.path.join(work, f"{key}.gz")
        if args.cache and os.path.exists(p):
            paths[key] = p
        elif fetch(url, p, required=(key == BASE)):
            paths[key] = p

    valid = {}       # source -> ids that have programmes
    exact_idx = {}   # source -> {lower name: id}
    key_idx = {}     # source -> {(norm, country): id}
    icons = {}
    all_names = {}   # source -> {id: [display names]}, incl. channels without schedules
    for key, p in paths.items():
        names, ic, progs = read_channels(p)
        icons[key], all_names[key] = ic, names
        ex, kx = {}, {}
        for cid, ns in names.items():
            if not progs[cid] or cid in BLOCK_IDS:
                continue
            for n in ns:
                # US West Coast feeds run 3 hours behind the East Coast ones
                # the playlist carries; a wrong-time guide is worse than none.
                if re.search(r"pacific", n + " " + cid, re.I):
                    continue
                ex.setdefault(n.lower(), cid)
                base, cc = split_country(n)
                cc = cc or id_country(cid) or SOURCES[key][1]
                kx.setdefault((norm(base), cc), cid)
        exact_idx[key], key_idx[key] = ex, kx
        valid[key] = {cid for cid in names if progs[cid]}
        log(f"  {key}: {len(ex)} names with schedules")

    # 3. Pick a schedule for every playlist channel
    pick = {}  # playlist name -> (source, source channel id, how)
    for name, group in chans:
        low = name.lower()
        base, cc = split_country(name)
        cc = cc or GROUP_COUNTRY.get(group, "ru")
        order = SOURCE_ORDER.get(cc, DEFAULT_ORDER)
        found = None
        if low in exact_idx.get(BASE, {}):
            found = (BASE, exact_idx[BASE][low], "exact")
        if not found:
            for src in order:
                if src in exact_idx and low in exact_idx[src]:
                    found = (src, exact_idx[src][low], "exact")
                    break
        if not found:
            for k in name_keys(base):
                for want in COMPAT.get(cc, [cc]):
                    for src in order:
                        if src in key_idx and (k, want) in key_idx[src]:
                            found = (src, key_idx[src][(k, want)], f"name~{want}")
                            break
                    if found:
                        break
                if found:
                    break
        if not found and name in MANUAL:
            src, cid = MANUAL[name]
            if cid in valid.get(src, ()):
                found = (src, cid, "manual")
        if found:
            pick[name] = found

    # Fill a few remaining gaps straight from programetv.ro
    scraped = {}
    names_in_playlist = {n for n, _ in chans}
    for name, slug in PROGRAMETV.items():
        if name in names_in_playlist and name not in pick:
            shows = fetch_programetv(slug)
            if shows:
                scraped[name] = shows
                pick[name] = ("programetv", slug, "site")

    by_src = collections.Counter(s for s, _, _ in pick.values())
    log(f"channels with a guide: {len(pick)} of {len(chans)}  " + str(dict(by_src)))

    # Logos: the matched guide's own logo if it loads, otherwise a working
    # logo found by name (epg.one first: those are what TiviMate showed before).
    logo_exact, logo_key = {}, {}
    for key in DEFAULT_ORDER:
        for cid, ns in all_names.get(key, {}).items():
            url = icons[key].get(cid)
            if cid in BLOCK_IDS or not good_logo(url):
                continue
            for n in ns:
                logo_exact.setdefault(n.lower(), url)
                base, cc = split_country(n)
                cc = cc or id_country(cid) or SOURCES[key][1]
                for k in name_keys(base):
                    logo_key.setdefault((k, cc), url)
    logos = {}
    for name, group in chans:
        url = None
        if name in pick and pick[name][0] in icons:
            src, cid, _ = pick[name]
            url = icons[src].get(cid)
        if not good_logo(url):
            base, cc = split_country(name)
            cc = cc or GROUP_COUNTRY.get(group, "ru")
            url = logo_exact.get(name.lower()) or next(
                (logo_key[(k, want)] for k in name_keys(base)
                 for want in COMPAT.get(cc, [cc]) if (k, want) in logo_key), None)
        if url:
            logos[name] = url
    log(f"channels with a logo: {len(logos)} of {len(chans)}")

    if args.report:
        with open(args.report, "w", encoding="utf-8") as r:
            for name, group in chans:
                s = pick.get(name)
                r.write(f"{group}\t{name}\t" + ("\t".join(s) if s else "-")
                        + "\t" + logos.get(name, "-") + "\n")

    # 4. Write the combined guide (channels without a schedule still get
    # their logo)
    out_ids = {name: f"c{i}" for i, (name, _) in enumerate(chans)
               if name in pick or name in logos}
    wanted = collections.defaultdict(lambda: collections.defaultdict(list))
    for name, (src, cid, _) in pick.items():
        wanted[src][cid].append(out_ids[name])

    now = dt.datetime.now(dt.timezone.utc)
    lo, hi = now - PAST, now + AHEAD
    tmp = args.out + ".tmp"
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    count = 0
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=9) as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="tv-guide">\n')
        for name, _ in chans:
            if name not in out_ids:
                continue
            out.write(f'<channel id="{out_ids[name]}"><display-name>{escape(name)}</display-name>')
            if name in logos:
                out.write(f"<icon src={quoteattr(logos[name])}/>")
            out.write("</channel>\n")
        for src, p in paths.items():
            targets = wanted.get(src)
            if not targets:
                continue
            with open_xml(p) as f:
                for _, el in ET.iterparse(f, events=("end",)):
                    if el.tag != "programme":
                        if el.tag == "channel":
                            el.clear()
                        continue
                    ids = targets.get(el.get("channel"))
                    if ids:
                        try:
                            ok = parse_time(el.get("stop")) >= lo and parse_time(el.get("start")) <= hi
                        except (TypeError, ValueError):
                            ok = False
                        if ok:
                            for oid in ids:
                                el.set("channel", oid)
                                out.write(ET.tostring(el, encoding="unicode").strip() + "\n")
                                count += 1
                    el.clear()
        for name, shows in scraped.items():
            oid = out_ids[name]
            for s in shows:
                try:
                    st = dt.datetime.fromisoformat(s["start"])
                    sp = dt.datetime.fromisoformat(s["stop"])
                except (TypeError, ValueError):
                    continue
                if sp < lo or st > hi:
                    continue
                out.write(f'<programme start="{xmltv_time(st)}" stop="{xmltv_time(sp)}" '
                          f'channel="{oid}"><title lang="ro">{escape(s.get("title") or "")}</title>')
                desc = s.get("desc") or s.get("obs")
                if desc:
                    out.write(f'<desc lang="ro">{escape(desc)}</desc>')
                for c in s.get("categories") or []:
                    out.write(f'<category lang="ro">{escape(c)}</category>')
                out.write("</programme>\n")
                count += 1
        out.write("</tv>\n")
    os.replace(tmp, args.out)
    log(f"wrote {args.out}: {len(out_ids)} channels, {count} programmes, "
        f"{os.path.getsize(args.out) / 1e6:.1f} MB")
    if count < 10000:
        sys.exit("too few programmes written; something is wrong")


if __name__ == "__main__":
    main()
