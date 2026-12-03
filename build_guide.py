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

# Which guide countries are acceptable for a playlist channel's country.
COMPAT = {
    "md": ["md", "ro", "ru"],
    "ua": ["ua", "ru"],
    "by": ["by", "ru"],
    "kz": ["kz", "ru"],
}

# Playlist group -> country, for channels whose name has no country tag.
GROUP_COUNTRY = {
    "USA": "us", "türk": "tr", "ישראלי": "il", "українські": "ua",
    "moldovenească": "md", "Հայկական": "am", "ქართული": "ge",
    "azərbaycan": "az", "o'zbek": "uz", "қазақстан": "kz",
    "беларускія": "by", "точик": "tj",
}

CC = ("ua ru md ro us uk gb tr il de pl pk cn ca br lt lv ee ge am az kz by uz "
      "tj fr it es in nl pt gr bg rs hu cz sk at ch se no dk fi ie au").split()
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
    """'Pro TV Chisinau HD MD' -> ('Pro TV Chisinau HD', 'md')."""
    parts = name.strip().split()
    if len(parts) > 1 and parts[-1].lower() in CC_SET:
        return " ".join(parts[:-1]), parts[-1].lower()
    return name.strip(), None


def norm(name):
    s = name.lower().replace("ё", "е")
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    words = [w for w in re.split(r"[^\w+]+", s) if w and w not in QUALITY]
    return "".join(words)


def id_country(cid):
    """Country tag inside a guide id: 'Antena.1.HD.ro' -> 'ro', 'star-tv-hd-tr' -> 'tr'."""
    if cid:
        for sep in (".", "-"):
            if sep in cid:
                tail = cid.rsplit(sep, 1)[1].lower()
                if tail in CC_SET:
                    return tail
    return None


# Guide channels whose names collide with a different channel in the playlist.
BLOCK_IDS = {"5-taganrog"}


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

    exact_idx = {}   # source -> {lower name: id}
    key_idx = {}     # source -> {(norm, country): id}
    icons = {}
    for key, p in paths.items():
        names, ic, progs = read_channels(p)
        icons[key] = ic
        ex, kx = {}, {}
        for cid, ns in names.items():
            if not progs[cid] or cid in BLOCK_IDS:
                continue
            for n in ns:
                ex.setdefault(n.lower(), cid)
                base, cc = split_country(n)
                cc = cc or id_country(cid) or SOURCES[key][1]
                kx.setdefault((norm(base), cc), cid)
        exact_idx[key], key_idx[key] = ex, kx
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
            k = norm(base)
            for want in COMPAT.get(cc, [cc]):
                for src in order:
                    if src in key_idx and (k, want) in key_idx[src]:
                        found = (src, key_idx[src][(k, want)], f"name~{want}")
                        break
                if found:
                    break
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
    if args.report:
        with open(args.report, "w", encoding="utf-8") as r:
            for name, group in chans:
                s = pick.get(name)
                r.write(f"{group}\t{name}\t" + ("\t".join(s) if s else "-") + "\n")

    # 4. Write the combined guide
    out_ids = {name: f"c{i}" for i, (name, _) in enumerate(chans) if name in pick}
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
            if name not in pick:
                continue
            src, cid, _ = pick[name]
            out.write(f'<channel id="{out_ids[name]}"><display-name>{escape(name)}</display-name>')
            icon = icons.get(src, {}).get(cid)
            if icon:
                out.write(f"<icon src={quoteattr(icon)}/>")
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
