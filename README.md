# tv-guide

Builds one combined XMLTV guide for a TiviMate playlist, twice a day, and
publishes it at `https://dsobacari.github.io/tv-guide/guide.xml.gz`.

- `build_guide.py` reads the playlist's channel names, finds each channel's
  schedule in several public guide sources, and writes a guide whose channel
  names exactly match the playlist (TiviMate matches by name).
- The playlist link is the repository secret `PLAYLIST_URL`; it is never
  written to the published guide.
- Run it by hand: Actions → Build TV guide → Run workflow.

Local test with already-downloaded files:

```
python build_guide.py --playlist playlist.m3u --cache DIR --out guide.xml.gz --report report.tsv
```

`DIR` holds the sources named `epgone.gz`, `iptvx.gz`, `RO1.gz`, `RO2.gz`,
`US2.gz`, `TR1.gz`, `IL1.gz`, `ALL.gz`. A channel that gets the wrong schedule
can be blocked by adding its guide id to `BLOCK_IDS`.

A few Romanian channels that no guide file covers are read directly from
programetv.ro (`PROGRAMETV` in the script, today and tomorrow only).

Logos: each channel keeps its guide's logo only if TiviMate can load it;
otherwise a logo is borrowed by name (epg.one first). Links in `BAD_LOGO`
don't load (cinemagia.ro answers 403 to apps; some Turkish hosts give posters
or dead links). Channels without any schedule still get a logo.

Channels whose guide name is completely different (US call signs like WNBC,
Hebrew names in the Israeli guide, rebrands) are matched by hand in `MANUAL`.
US West Coast ("Pacific") feeds are ignored because they run 3 hours late.

What's left without a guide (~470 of 3,894) is mostly provider loop/event
channels (Окко Event, Триколор, StrahTV, PG, Z!, FRESH, Tviksel, VF, ...),
small regional stations, and channels no public guide carries (most
Azerbaijani, Uzbek, Tajik, small Turkish locals, beIN Arabia).

Checked and not useful (Dec 2026): epg.it999.ru (same database as epg.one),
iptv-org/epg sites, StarNet/Moldtelecom/Orange Moldova (schedules only inside
subscriber apps). About 30 small Moldovan channels (7TV, Vocea Basarabiei, GRT,
Busuioc, Tezaur, One TV, Global 24, Zona M, ...) have no public schedule.
