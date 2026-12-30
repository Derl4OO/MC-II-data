#!/usr/bin/env python3
"""One country of the MotoCesta data build (run in parallel, one job per country, see .github/workflows/data.yml).

    python3 scripts/region.py <cc> <work> <out> [<previous>]

Expects <cc>.osm.pbf (download.py) in the current folder; without it the country was not downloaded and the previous
build is kept. Writes stav/<cc>.txt for the second round (rounds.py) and into <out>:
  roads/<x>_<y>.bin   speed limits and road network – for countries with legal rules in config/limits.json
                      ("limits": true in config/countries.json)
  radars.json, fuel.json, sights.json   as in build.py, for this country
  pois.json.gz        places for search ([lat, lon, name, kind, town, brand, other names, place type])
  curves.json.gz      curvy road stretches ([level, [[lon, lat], …]]) for the map layer (moto_tiles.py)
  stats.json          counts, compared with the previous accepted build of the country, and osmTimestamp (F-0716)
  ACCEPTED            only when the counts look sane; otherwise the previous build is kept (copied to <out>)
Data © OpenStreetMap contributors, ODbL.
"""
import gzip
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build  # noqa: E402
import moto_tiles  # noqa: E402
import osm_addresses  # noqa: E402
import rounds  # noqa: E402

CHECKED = ("pois", "sights", "fuel", "curvesKm", "roads", "addresses", "cams", "urbanCells", "citySigns")
DROP = 0.6  # a count below 60 % of the previous build means broken input data
NONE_RISE = 0.05  # F-0508: share of road pieces without any limit may grow by at most 5 percentage points


def country(cc):
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "config", "countries.json"), encoding="utf-8") as f:
        return next(c for c in json.load(f)["countries"] if c["id"] == cc)


def osmium(pbf, filters, opl, locations=True):
    if locations:
        subprocess.run(["osmium", "tags-filter", pbf, *filters, "-o", opl + ".pbf", "--overwrite"], check=True)
        subprocess.run(["osmium", "add-locations-to-ways", opl + ".pbf", "-f", "opl,add_metadata=false", "-o", opl, "--overwrite"], check=True)
        os.remove(opl + ".pbf")
    else:
        subprocess.run(["osmium", "tags-filter", pbf, *filters, "-f", "opl,add_metadata=false", "-o", opl, "--overwrite"], check=True)


def osm_timestamp(pbf):
    """F-0716: the state of OpenStreetMap in the downloaded file (from its header), "2026-12-20T21:20:55Z". None when
    it can not be read – that must not stop the country."""
    try:
        text = subprocess.run(["osmium", "fileinfo", "-g", "header.option.osmosis_replication_timestamp", pbf],
                              stdout=subprocess.PIPE, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        text = f"chyba: {error}"
    if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", text):
        return text
    print(f"::warning::{pbf}: datum stavu OSM se nepodařilo přečíst ({text or 'v souboru není'}).")
    return None


def run(cc, work, out):
    info = country(cc)
    pbf = f"{cc}.osm.pbf"
    os.makedirs(work, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    stats = {"country": cc}
    timestamp = osm_timestamp(pbf)
    if timestamp:
        stats["osmTimestamp"] = timestamp
    if info.get("limits"):
        kinds = "w/highway=motorway,motorway_link,trunk,trunk_link,primary,primary_link,secondary,secondary_link,tertiary,tertiary_link,unclassified,residential,living_street"
    else:
        kinds = "w/highway=trunk,primary,secondary,tertiary,unclassified"  # only for the curves layer
    osmium(pbf, [kinds], os.path.join(work, f"roads-{cc}.opl"))
    osmium(pbf, ["n/highway=speed_camera"], os.path.join(work, f"cams-{cc}.opl"), locations=False)
    osmium(pbf, ["nw/amenity=fuel"], os.path.join(work, f"fuel-{cc}.opl"))
    if info.get("limits"):
        build.set_country(cc)  # legal default limits of this country (config/limits.json)
        if build.RULES.get("regions"):
            # regions with their own default limits (Belgium): admin boundaries as polygons
            subprocess.run(["osmium", "tags-filter", pbf, "r/admin_level=4", "-o", os.path.join(work, "regions.pbf"), "--overwrite"], check=True)
            subprocess.run(["osmium", "export", os.path.join(work, "regions.pbf"), "-o", os.path.join(work, "regions.geojson"),
                            "--geometry-types=polygon", "--overwrite"], check=True)
            stats["regionCells"] = build.load_regions(os.path.join(work, "regions.geojson"))
        build.extract_urban(work)
        build.extract_city_limits(work)
        stats["citySigns"] = build.load_city_limits(work)  # before the built-up area: F-0618
        if not stats["citySigns"] and build.BUILDING_COUNTRIES.get(cc) == "signs":
            raise RuntimeError("žádná značka obce")  # villages known by buildings would silently disappear
        build.URBAN_CELLS.update(build.build_urban_cells(work))
        stats["urbanCells"] = len(build.URBAN_CELLS)
        stats["roads"], _ = build.build_roads([os.path.join(work, f"roads-{cc}.opl")], out)
        stats["limits"] = dict(build.LIMIT_STATS)
        stats["noLimit"] = dict(build.NO_LIMIT_STATS)
        stats["townGaps"] = dict(sorted(build.TOWN_GAPS.items()))
        stats["conditionalUnread"] = dict(build.CONDITIONAL_UNREAD)
    stats["cams"] = build.build_points([os.path.join(work, f"cams-{cc}.opl")], os.path.join(out, "radars.json"),
                                       lambda t: t.get("highway") == "speed_camera")
    stats["fuel"] = build.build_points([os.path.join(work, f"fuel-{cc}.opl")], os.path.join(out, "fuel.json"), build.is_fuel_station)
    build.extract_sights(work)
    stats["sights"] = build.build_sights(work, os.path.join(out, "sights.json"))
    # Rule 2 (4. 11.): cafés and motorests only with opening hours, web or phone – fewer on purpose.
    stats["sightsRule"] = 2
    build.extract_pois(work, None if info.get("limits") else build.POI_FILTERS_FOREIGN)
    rows = build.poi_rows(work, out, info.get("translit"))
    with gzip.open(os.path.join(out, "pois.json.gz"), "wt", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, separators=(",", ":"))
    stats["pois"] = len(rows)
    if cc != "cz":  # CZ has the complete RÚIAN (merge.py); elsewhere addresses from OSM, offline and storable
        osmium(pbf, ["nw/addr:housenumber", "nw/addr:conscriptionnumber"], os.path.join(work, f"addr-{cc}.opl"))
        stats["addresses"] = osm_addresses.build_addresses(os.path.join(work, f"addr-{cc}.opl"), out, info.get("translit"))
        os.remove(os.path.join(work, f"addr-{cc}.opl"))
    runs = moto_tiles.read_curves(work)
    with gzip.open(os.path.join(out, "curves.json.gz"), "wt") as f:
        json.dump([[level, [[round(x, 5), round(y, 5)] for x, y in coords]] for level, coords in runs], f, separators=(",", ":"))
    stats["curvesKm"] = round(sum((len(c) - 1) * moto_tiles.STEP for _, c in runs) / 1000)
    return stats


def sane(stats, previous):
    """List of problems: counts that dropped a lot against the previous accepted build."""
    problems = []
    for key in CHECKED:
        old, new = (previous or {}).get(key), stats.get(key)
        # A planned change of the rule (fewer places on purpose) is not a drop.
        if key == "sights" and (previous or {}).get("sightsRule") != stats.get("sightsRule"):
            continue
        if isinstance(old, (int, float)) and old >= 100 and (new or 0) < old * DROP:
            problems.append(f"{key}: {new} (minule {old})")
    old_share, new_share = none_share(previous), none_share(stats)
    if old_share is not None and new_share is not None and new_share > old_share + NONE_RISE:
        problems.append(f"silnice bez limitu: {new_share:.1%} (minule {old_share:.1%})")
    return problems


def none_share(stats):
    """Share of road pieces without any speed limit, or None when the build has no limits."""
    limits = (stats or {}).get("limits") or {}
    total = sum(v for v in limits.values() if isinstance(v, (int, float)))
    return limits.get("none", 0) / total if total else None


def keep_previous(previous_dir, out, reason, problems):
    """The previous accepted build instead of a new one, marked in stats.json (merge.py reports it)."""
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(previous_dir, out)
    with open(os.path.join(out, "stats.json"), encoding="utf-8") as f:
        kept = json.load(f)
    kept.update({"kept": True, "reason": reason, "problems": problems})
    with open(os.path.join(out, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(kept, f, ensure_ascii=False)
    if os.path.exists(os.path.join(out, "ACCEPTED")):
        os.remove(os.path.join(out, "ACCEPTED"))


def main(cc, work, out, previous_dir=None):
    previous = None
    if previous_dir and os.path.exists(os.path.join(previous_dir, "stats.json")):
        with open(os.path.join(previous_dir, "stats.json"), encoding="utf-8") as f:
            previous = json.load(f)
    if not os.path.exists(f"{cc}.osm.pbf"):  # F-0867: not downloaded is not "bad data"
        rounds.write_state(cc, rounds.NOT_DOWNLOADED)
        second = os.environ.get("KOLO") == "2"
        tries = "ani na druhý pokus" if second else "druhý pokus neproběhl"
        if previous is None:
            print(f"::warning::{cc}: nestaženo a minulá verze není.")
            if second:
                sys.exit(f"{cc}: nestaženo")
            return
        print(f"::warning::{cc}: nestaženo – {'zůstává minulá verze' if second else 'zkusí to druhé kolo'}.")
        keep_previous(previous_dir, out, rounds.NOT_DOWNLOADED, [tries])
        return
    try:
        stats = run(cc, work, out)
        problems = sane(stats, previous)
    except Exception as error:  # noqa: BLE001 - a broken country must not stop the others
        stats, problems = {"country": cc}, [f"chyba: {error}"]
    if problems and previous is not None:
        print(f"::warning::{cc}: data vypadají špatně ({'; '.join(problems)}) – zůstává minulá verze.")
        rounds.write_state(cc, rounds.BAD_DATA)
        keep_previous(previous_dir, out, rounds.BAD_DATA, problems)
        return
    if problems:
        print(f"::warning::{cc}: {'; '.join(problems)} (bez minulé verze k porovnání)")
        if any(p.startswith("chyba") for p in problems):
            rounds.write_state(cc, rounds.BAD_DATA)
            sys.exit(f"{cc}: sestavení selhalo")
    with open(os.path.join(out, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False)
    with open(os.path.join(out, "ACCEPTED"), "w") as f:
        f.write("ok")
    rounds.write_state(cc, rounds.DONE)
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main(*sys.argv[1:5])
