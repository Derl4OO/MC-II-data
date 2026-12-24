#!/usr/bin/env python3
"""Joins the per-country builds (region.py) into the published site (.github/workflows/data.yml, job "site").

    python3 scripts/merge.py <parts> <work> <site> [<pages>]

<site> = all data (Cloudflare R2), <pages> = the copy for GitHub Pages, shortened to 1 GB if needed.

<parts>/<cc>/ are the countries. Output <site>/v1/ keeps the paths the apps already use:
  roads/…               countries with verified limits (tiles on a border are joined)
  radars.json, fuel.json, sights.json   CZ + SK as before (the apps download these whole); radars also say the state of
                        OSM (osmTimestamp) and the license
  <kind>/<cc>.json      the same per country, for the apps' coming update (abroad)
  pois/n/…              name search CZ + SK as before; pois/n/<cc>/… per country for search abroad
  pois/t/…              places by tile, all countries ("near me" works everywhere)
  places/<letter>.bin   European index of towns (N6b), found by name wherever the rider is
  moto/{z}/{x}/{y}.pbf  map layer: curvy roads and our places, all countries
  style/, config.json, closures/, addr/ (CZ, RÚIAN), meta.json with stats per country
"""
import glob
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build  # noqa: E402
import moto_tiles  # noqa: E402
import rounds  # noqa: E402

HOME = ("cz", "sk")  # what today's apps download as whole files
LICENSE = "© OpenStreetMap contributors, ODbL 1.0"


def inflate(path):
    with open(path, "rb") as f:
        return json.loads(zlib.decompress(f.read(), -15))


HOME_TILES = set()  # road tiles CZ + SK need (kept even when the site would be too big)


def country_of(path):
    return os.path.basename(os.path.dirname(os.path.dirname(path)))


def road_order(paths):
    """F-0523: a road on a border is in the tiles of both countries, each computed by its own rules. The later
    file wins, so the order is fixed: abroad alphabetically, then the home countries (CZ, SK) – a Czech road
    near the border keeps the Czech limit, not the one from Germany's or Austria's rules."""
    return sorted(paths, key=lambda p: (country_of(p) in HOME, country_of(p), os.path.basename(p)))


def segments(row):
    nodes = row.get("nodes", [])
    return {(min(a, b), max(a, b)) for a, b in zip(nodes, nodes[1:])}


def without_same_road(existing, home_rows):
    """F-0523: each country may cut the same OSM way differently (one piece "id" or pieces split at built-up
    areas, build.piece_id), so ids alone do not match. Pieces already in the tile that share a stretch of road (two
    neighbouring OSM nodes) with the home version are dropped – the home version replaces them whole."""
    home = set()
    for row in home_rows:
        home |= segments(row)
    return [r for r in existing if not (segments(r) & home)]


def merge_roads(parts, out):
    folder = os.path.join(out, "roads")
    os.makedirs(folder, exist_ok=True)
    count = 0
    for path in road_order(glob.glob(os.path.join(parts, "*", "roads", "*.bin"))):
        if os.path.basename(os.path.dirname(os.path.dirname(path))) in HOME:
            HOME_TILES.add(os.path.basename(path))
        target = os.path.join(folder, os.path.basename(path))
        if os.path.exists(target):
            rows = inflate(path)
            existing = inflate(target)
            if country_of(path) in HOME:
                existing = without_same_road(existing, rows)
            roads = {r["id"]: r for r in existing}
            roads.update({r["id"]: r for r in rows})
            build.write_bin(target, list(roads.values()))
        else:
            shutil.copy(path, target)
            count += 1
    return len(os.listdir(folder))


def folder_size(folder):
    return sum(os.path.getsize(p) for p in glob.glob(os.path.join(folder, "**"), recursive=True) if os.path.isfile(p))


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# F-0867: a country that was not downloaded used to be reported as "bad data".
KEPT_WHY = {rounds.NOT_DOWNLOADED: "nestáhla se ze zdroje", rounds.BAD_DATA: "data vypadala špatně",
            rounds.NOTHING: "úloha země nedoběhla"}


def report_problems(stats, countries, size, pages_size=0, extra=()):
    """problems.md in the current folder when something needs a look; the workflow then opens a GitHub issue
    (GitHub e-mails the repository owner). Julien 3. 11.: a drop in the data must reach us."""
    here = os.path.dirname(os.path.abspath(__file__))
    wanted = [c["id"] for c in read_json(os.path.join(here, "..", "config", "countries.json"), {"countries": []})["countries"]]
    lines = []
    for cc in wanted:
        if cc not in countries:
            lines.append(f"- **{cc}**: nová data nejsou a minulá verze také ne – země v datech chybí.")
        elif stats.get(cc, {}).get("kept"):
            why = KEPT_WHY.get(stats[cc].get("reason"), KEPT_WHY[rounds.BAD_DATA])
            lines.append(f"- **{cc}**: {why} ({'; '.join(stats[cc].get('problems', []))}), zůstává minulá verze.")
    if size > 900e6:
        lines.append(f"- Data mají {round(size / 1e6)} MB, limit GitHub Pages je 1 GB – přejít na Cloudflare R2 (zahraniční data se na Pages zkrátila).")
    if pages_size > 990e6:
        lines.append(f"- I zkrácená data pro GitHub Pages mají {round(pages_size / 1e6)} MB – nasazení může selhat.")
    lines += [f"- {line}" for line in extra]
    if lines:
        with open("problems.md", "w", encoding="utf-8") as f:
            f.write("Kontrola dat MotoCesty našla problém (" + time.strftime("%d. %m. %Y") + "):\n\n" + "\n".join(lines)
                    + "\n\nPodrobnosti jsou v logu workflow a ve v1/meta.json. Napiš to Claudovi, opraví to.\n")
        print("::warning::" + " | ".join(lines))


PREVIOUS_ADDR = os.environ.get("RUIAN_PREVIOUS", "ruian-prev")  # last good RÚIAN addresses (workflow cache)


def keep_addresses(out, addresses, problems):
    """F-0520: fresh RÚIAN addresses are saved for the next build; when RÚIAN fails, the previous ones are
    used, so the address search in Czechia does not disappear. Returns the number of addresses (0 = kept)."""
    folder = os.path.join(out, "addr")
    previous = os.path.join(PREVIOUS_ADDR, "addr")
    if addresses > 0:
        shutil.rmtree(previous, ignore_errors=True)
        os.makedirs(previous, exist_ok=True)
        for path in glob.glob(os.path.join(folder, "*.bin")):  # CZ only; abroad is in addr/<cc>/
            shutil.copy(path, previous)
        with open(os.path.join(PREVIOUS_ADDR, "FRESH"), "w") as f:
            f.write("ok")
        return addresses
    kept = glob.glob(os.path.join(previous, "*.bin"))
    if kept:
        for path in glob.glob(os.path.join(folder, "*.bin")):  # half-written files of the failed RÚIAN run
            os.remove(path)
        os.makedirs(folder, exist_ok=True)
        for path in kept:
            shutil.copy(path, folder)
        problems.append(f"Adresy RÚIAN: 0 nových, zůstávají minulé ({len(kept)} souborů).")
    else:
        # Bez nových i minulých adres by z webu zmizelo hledání adres v Česku – nasazení se zastaví (F-0520).
        problems.append("Adresy RÚIAN: 0 a minulé nejsou – nasazení zastaveno, web zůstává z minula.")
        return None
    return 0


def trim_for_pages(site, pages, countries):
    """Copy for GitHub Pages (at most 1 GB). The full data go to Cloudflare R2 when it is set up; Pages keeps
    what today's apps use: first the extras for abroad go (name search, addresses, whole files per foreign
    country), then the speed limits abroad. The map layer stays."""
    shutil.rmtree(pages, ignore_errors=True)
    shutil.copytree(site, pages)
    out = os.path.join(pages, "v1")
    size = folder_size(pages)
    if size > 950e6:
        for cc in countries:
            if cc in HOME:
                continue
            shutil.rmtree(os.path.join(out, "pois", "n", cc), ignore_errors=True)
            shutil.rmtree(os.path.join(out, "addr", cc), ignore_errors=True)
            for name in ("fuel", "sights"):  # radars stay: today's apps use radars/<cc>.json abroad
                path = os.path.join(out, name, f"{cc}.json")
                if os.path.exists(path):
                    os.remove(path)
        size = folder_size(pages)
        print("::warning::GitHub Pages: vynecháno hledání a soubory pro zahraničí (%d MB)." % (size / 1e6))
    if size > 950e6:
        folder = os.path.join(out, "roads")
        for name in os.listdir(folder):
            if name not in HOME_TILES:
                os.remove(os.path.join(folder, name))
        size = folder_size(pages)
        print("::warning::GitHub Pages: vynechány i limity v zahraničí (%d MB)." % (size / 1e6))
    return size


def home_missing(stats, countries):
    """F-0688: without Czechia or Slovakia (failed build and no previous version in the cache, e.g. the first
    run on main) the site would go out without their limits, radars, fuel and search – the deploy stops and
    the web stays as it was. Checked per country (a sum would hide one missing country)."""
    missing = []
    for cc in HOME:
        got = stats.get(cc, {})
        if cc not in countries:
            missing.append(f"data země {cc.upper()} (sestavení selhalo a minulá verze není)")
        elif got.get("roads", 0) == 0 or got.get("fuel", 0) == 0:
            missing.append(f"data země {cc.upper()} (silnice {got.get('roads', 0)}, benzinky {got.get('fuel', 0)})")
    if sum(stats.get(cc, {}).get("cams", 0) for cc in HOME) == 0:
        missing.append("radary v Česku a na Slovensku (0)")
    return missing


def live_countries():
    """Countries on the server now (v1/meta.json on R2), None when it can not be read."""
    here = os.path.dirname(os.path.abspath(__file__))
    url = read_json(os.path.join(here, "..", "config", "app.json"), {}).get("data", {}).get("url", "")
    try:
        text = subprocess.run(["curl", "-sSfL", "--max-time", "60", "--retry", "3", "--retry-all-errors", url + f"meta.json?t={int(time.time())}"],
                              stdout=subprocess.PIPE, check=True).stdout
        return set(json.loads(text)["countries"])
    except Exception as error:  # noqa: BLE001
        print("::warning::Data na serveru se nepodařilo přečíst:", error)
        return None


def would_vanish(wanted, countries, live):
    """D5 (Julien 15. 12., R3): a country without new data and without a backup, which is on the server now, stops the
    deploy. Deleting nothing is not enough: places/, pois/t/, moto/ and the road tiles on borders are common to all
    countries and would be replaced by files without it. A new country is not on the server yet, so it does not stop
    the others; an unreadable server counts as having it."""
    return [cc for cc in wanted if cc not in countries and (live is None or cc in live)]


def publish_countries(out):
    """Z-013: v1/countries.json – the countries of the data with their rough box, so the apps learn new countries
    (B2) without a new version. Only public keys; the apps ignore keys they do not know."""
    here = os.path.dirname(os.path.abspath(__file__))
    config = read_json(os.path.join(here, "..", "config", "countries.json"), {"countries": []})["countries"]
    keys = ("id", "name", "bbox", "limits", "translit")
    with open(os.path.join(out, "countries.json"), "w", encoding="utf-8") as f:
        json.dump({"countries": [{k: c[k] for k in keys if k in c} for c in config]}, f, ensure_ascii=False,
                  separators=(",", ":"))


def radar_info(stats, countries):
    """F-0716: how old the cameras are and their license. A kept country has the date of its kept build in its
    stats.json. More countries in one file: the oldest date, and none when one of them is not known – the file must
    not look newer than it is."""
    dates = [stats.get(cc, {}).get("osmTimestamp") for cc in countries]
    return {**({"osmTimestamp": min(dates)} if dates and all(dates) else {}), "license": LICENSE}


def main(parts, work, site, pages=None):
    out = os.path.join(site, "v1")
    os.makedirs(out, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    countries = sorted(os.path.basename(p) for p in glob.glob(os.path.join(parts, "*")) if os.path.isdir(p))
    stats = {cc: read_json(os.path.join(parts, cc, "stats.json"), {}) for cc in countries}
    print("Země:", ", ".join(countries))

    road_tiles = merge_roads(parts, out)
    # Addresses abroad from OSM: v1/addr/<cc>/<3 letters>.bin (CZ stays v1/addr/… from RÚIAN).
    for cc in countries:
        source = os.path.join(parts, cc, "addr")
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(out, "addr", cc), dirs_exist_ok=True)
    # Whole-file data: CZ + SK as today, every country also on its own.
    for name, key in (("radars", "elements"), ("fuel", "elements"), ("sights", "sights")):
        os.makedirs(os.path.join(out, name), exist_ok=True)
        home = []
        for cc in countries:
            data = read_json(os.path.join(parts, cc, f"{name}.json"), {key: []})
            if name == "radars":
                data.update(radar_info(stats, [cc]))
            with open(os.path.join(out, name, f"{cc}.json"), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            if cc in HOME:
                home += data.get(key, [])
        result = {key: home}
        if name == "radars":
            result.update(radar_info(stats, [cc for cc in countries if cc in HOME]))
        if name == "sights":
            result["license"] = LICENSE
        with open(os.path.join(out, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    # Places: tiles for everyone, name search CZ + SK as today and per country.
    all_rows, home_rows, by_country = [], [], {}
    for cc in countries:
        path = os.path.join(parts, cc, "pois.json.gz")
        if not os.path.exists(path):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as f:
            rows = json.load(f)
        build.write_pois(rows, out, name_dir=("pois", "n", cc), tiles=False)
        all_rows += rows
        by_country[cc] = rows
        if cc in HOME:
            home_rows += rows
    build.write_pois(home_rows, out, tiles=False)
    build.write_pois(all_rows, out, name_dir=None, tiles=True)
    # N6b (F-0821): European index of towns, searched in the phone wherever the rider is.
    index_places, index_files, index_bytes = build.write_places(by_country, out)
    print("Rejstřík obcí: %d míst, %d souborů, %.1f MB" % (index_places, index_files, index_bytes / 1e6))
    if index_bytes > 7e6:
        print("::warning::Rejstřík obcí má %.1f MB (plán N6b: nejvýš 7 MB)." % (index_bytes / 1e6))

    # Map layer: curves + our places of all countries.
    runs, places = [], []
    for cc in countries:
        path = os.path.join(parts, cc, "curves.json.gz")
        if os.path.exists(path):
            with gzip.open(path, "rt") as f:
                runs += [(level, [tuple(p) for p in coords]) for level, coords in json.load(f)]
        for lat, lon, name, kind in read_json(os.path.join(parts, cc, "sights.json"), {"sights": []})["sights"]:
            if kind in moto_tiles.PLACES:
                places.append((lon, lat, name, moto_tiles.PLACES[kind]))
        places += moto_tiles.fuel_places(os.path.join(parts, cc, "fuel.json"))
    tiles = moto_tiles.build_tiles(runs, places, out)
    print("Vrstva mapy: %d úseků zatáček, %d míst, %d dlaždic" % (len(runs), len(places), tiles))

    # F-0520: without config.json the apps do not know where to compute routes, without the style there is
    # no map – both stop the deploy. Closures are not critical, but the failure is reported.
    here = os.path.dirname(os.path.abspath(__file__))
    problems, fatal = [], []
    for label, action, critical in (
        ("config.json", lambda: shutil.copy(os.path.join(here, "..", "config", "app.json"), os.path.join(out, "config.json")), True),
        ("styl mapy", lambda: __import__("map_style").main(out), True),
        ("uzavírky", lambda: __import__("closures").main(out), False),
    ):
        try:
            action()
        except Exception as error:  # noqa: BLE001
            print(f"::warning::{label} selhal:", error)
            (fatal if critical else problems).append(f"{label} selhal: {error}")
    if not os.path.exists(os.path.join(out, "config.json")) and not any(p.startswith("config.json") for p in fatal):
        fatal.append("config.json chybí")
    if not os.path.exists(os.path.join(out, "style", "day.json")) and not any(p.startswith("styl mapy") for p in fatal):
        fatal.append("styl mapy chybí (v1/style/day.json)")
    fatal += home_missing(stats, countries)
    wanted = [c["id"] for c in rounds.countries() if c["id"] not in HOME]  # HOME is in home_missing
    if any(cc not in countries for cc in wanted):
        fatal += [f"data země {cc.upper()} (nová ani minulá)" for cc in would_vanish(wanted, countries, live_countries())]
    addresses = 0
    try:
        import ruian
        addresses, _, _ = ruian.build_addresses(work, out)
    except Exception as error:  # noqa: BLE001
        print("::warning::Adresy RÚIAN selhaly:", error)
        problems.append(f"Adresy RÚIAN selhaly: {error}")
    addresses = keep_addresses(out, addresses, problems)
    if addresses is None:
        fatal.append("adresy RÚIAN (nové ani minulé)")
        addresses = 0

    size = folder_size(site)
    meta = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "countries": stats,
            "roadTiles": road_tiles, "mapLayerTiles": tiles,
            "placesIndex": {"places": index_places, "files": index_files, "kB": round(index_bytes / 1e3)}, "addresses": addresses, "sizeMB": round(size / 1e6),
            "license": "© OpenStreetMap contributors, ODbL 1.0", "addressLicense": "RÚIAN © ČÚZK, CC BY 4.0"}
    # Kept for today's apps (they read these keys).
    home = [stats.get(cc, {}) for cc in HOME]
    meta.update({"roads": sum(s.get("roads", 0) for s in home), "speedCameras": sum(s.get("cams", 0) for s in home),
                 "fuelStations": sum(s.get("fuel", 0) for s in home), "sights": sum(s.get("sights", 0) for s in home),
                 "pois": sum(s.get("pois", 0) for s in home)})
    with open(os.path.join(out, "meta.json"), "w") as f:
        json.dump(meta, f, indent=1, ensure_ascii=False)
    publish_countries(out)
    with open(os.path.join(site, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>MotoCesta data</title><h1>MotoCesta data</h1>"
                "<p>Data © <a href='https://www.openstreetmap.org/copyright'>přispěvatelé OpenStreetMap</a>, ODbL.</p>"
                f"<pre>{json.dumps(meta, indent=1, ensure_ascii=False)}</pre>")
    print(json.dumps(meta, indent=1, ensure_ascii=False))
    pages_size = trim_for_pages(site, pages, countries) if pages else size
    report_problems(stats, countries, size if not os.environ.get("R2_BUCKET") else 0, pages_size, problems + fatal)
    if fatal:
        sys.exit("Chybí " + "; ".join(fatal) + " – nasazení zastaveno.")


if __name__ == "__main__":
    main(*sys.argv[1:5])
