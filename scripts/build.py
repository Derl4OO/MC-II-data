#!/usr/bin/env python3
"""MotoCesta data build: roads (tiles), speed cameras and fuel stations for CZ + SK.

Input: OPL files made by osmium-tool (see .github/workflows/data.yml):
  roads-*.opl   ways with node locations (osmium add-locations-to-ways)
  cams-*.opl    speed camera nodes
  fuel-*.opl    fuel nodes and ways with node locations
Output (site/v1/):
  roads/<x>_<y>.bin  raw-DEFLATE JSON array of roads per tile (0.075° lon × 0.05° lat)
  radars.json        Overpass-like {"elements": [...]} with speed cameras
  fuel.json          Overpass-like {"elements": [...]} with fuel stations (ways as "center")
  sights.json        {"sights": [[lat, lon, name, kind], ...]} named castles, chateaux, ruins, viewpoints,
                     mountain passes, waterfalls, peaks, cafés and motorests for "Překvap mě" (extracted here from <cc>.osm.pbf with osmium,
                     so the workflow file does not need to change)
  meta.json          build time and counts
Data © OpenStreetMap contributors, ODbL.
"""
import array, glob, json, math, os, re, shutil, subprocess, sys, time, zlib
from collections import Counter, defaultdict

import translit

TILE_LAT, TILE_LON = 0.05, 0.075
KINDS = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street"}
ESC = re.compile(r"%([0-9a-fA-F]+)%")

def unescape(text):
    return ESC.sub(lambda m: chr(int(m.group(1), 16)), text)

def parse_tags(field):
    tags = {}
    if not field:
        return tags
    for pair in field.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            tags[unescape(k)] = unescape(v)
    return tags

def parse_line(line):
    """Returns (type, id, tags, extra) where extra is node coords or way node list."""
    parts = line.rstrip("\n").split(" ")
    head = parts[0]
    kind, oid = head[0], int(head[1:])
    tags, nodes, x, y = {}, None, None, None
    for p in parts[1:]:
        if not p:
            continue
        c, val = p[0], p[1:]
        if c == "T":
            tags = parse_tags(val)
        elif c == "N":
            nodes = []
            for ref in val.split(",") if val else []:
                m = re.match(r"n(-?\d+)(?:x(-?[\d.]+)y(-?[\d.]+))?", ref)
                if m:
                    nodes.append((int(m.group(1)),
                                  float(m.group(2)) if m.group(2) else None,
                                  float(m.group(3)) if m.group(3) else None))
        elif c == "x":
            x = float(val) if val else None
        elif c == "y":
            y = float(val) if val else None
    return kind, oid, tags, nodes if kind == "w" else (x, y)

VARIABLE = ("signals", "variable")

def _variable(raw):
    """F-0756: "signals" / "variable" anywhere in a value, also in a list ("signals;130", "30 mph;signals")."""
    return any(part in VARIABLE for part in re.split(r"[ ;]+", raw.lower()))

def variable_signs(tags):
    """F-0717: the limit is shown only by variable signs ("maxspeed=signals") – the road gets no limit at all.
    F-0756: also "maxspeed:type=signals" and lists like "signals;130"."""
    return any(_variable(tags.get(k, "")) for k in ("maxspeed", "maxspeed:forward", "maxspeed:backward", "maxspeed:type"))

VARIABLE_WORD_RE = re.compile(r"\b(?:signals|variable)\b", re.I)
# Tags that may give a part of the road (a direction, a lane) or a motorcycle its own number.
OWN_LIMIT_RE = re.compile(r"maxspeed:(?:forward|backward|lanes|motorcycle)(?::forward|:backward)?(?::conditional)?")

def no_limit(tags, kind):
    """Z-034: why a motorway piece has no limit number – "variable" (only variable signs, they may show 80 or 120),
    "none" (mapped as having no general limit, German Autobahn) or None (not known). The apps must never take the
    other two for "none", so variable signs in any maxspeed tag come first (also source:maxspeed=signals and notes),
    and "none" needs an explicit tag, a country without a general motorway limit, no other number for a direction, a
    lane or motorcycles, and no condition that the build can not read."""
    if kind.replace("_link", "") != "motorway":
        return None
    if tags.get("maxspeed:variable", "no").lower() != "no" or "maxspeed:variable:max" in tags \
            or "maxspeed:variable:default" in tags \
            or any("maxspeed" in key and VARIABLE_WORD_RE.search(value) for key, value in tags.items()):
        return "variable"
    if tags.get("maxspeed", "").strip().lower() != "none" or RULES.get("motorway") is not None:
        return None
    if any(OWN_LIMIT_RE.fullmatch(key) and set(re.split(r"[|;\s]+", value.lower())) - {"none", ""}
           for key, value in tags.items()):
        return None
    if unread_conditions(tags) or len(_conditions(tags)) != tags.get("maxspeed:conditional", "").count("@"):
        return None
    return "none"

ZONE_RE = re.compile(r"^[a-z]{2}(?:-[a-z0-9]+)?:(?:zone:?)?(\d{1,3})$")  # country code first: not "survey:2020"

def speed_limit(tags, kind):
    # Order: the posted limit, then its legal type ("CZ:urban"), then the traffic zone the road lies in
    # ("zone:traffic=CZ:rural", "zone:maxspeed=CZ:50"). Direction-only limits (the app has no per-direction
    # limits yet): a one-way road takes its own direction; otherwise the lower of the two (F-0615) – a wrong
    # "too fast" in one direction is safer than a missing lower limit.
    fw, bw = tags.get("maxspeed:forward", ""), tags.get("maxspeed:backward", "")
    if not tags.get("maxspeed") and (fw or bw):
        way = oneway(tags, kind)
        if way:
            chosen = fw if way == 1 else bw
        elif fw and bw and fw != bw:
            a, b = speed_limit({"maxspeed": fw}, ""), speed_limit({"maxspeed": bw}, "")
            chosen = fw if b is None or (a is not None and a <= b) else bw
        else:
            chosen = fw or bw
        if chosen:
            tags = dict(tags, maxspeed=chosen)
    for key in ("maxspeed", "maxspeed:type", "source:maxspeed", "zone:maxspeed", "zone:traffic"):
        raw = tags.get(key, "").lower()
        if not raw:
            continue
        if _variable(raw):
            return None  # F-0717, F-0756: only variable signs (motorway gantries) – no default limit either
        first = raw.split(" ")[0]
        if first.isdigit() and int(first) > 0:
            return int(int(first) * 1.609) if "mph" in raw else int(first)
        if first == "none":
            return None  # no general limit (German Autobahn) – the app shows no sign
        # F-0510: zone limits "DE:30", "CZ:zone30", "DE:zone:30" (e.g. zone:maxspeed) – the number at the end.
        zone = ZONE_RE.search(first)
        if zone and 5 <= int(zone.group(1)) <= 130:
            return int(zone.group(1))
        rules = rules_for(raw)
        if raw.endswith(":urban"):
            # F-0707: a motorway or motorroad inside a town (only when tagged so, never guessed from built-up areas):
            # CZ 80 (361/2000 Sb. § 18 odst. 4). Elsewhere the urban limit.
            fast = kind.replace("_link", "") == "motorway" or tags.get("motorroad") == "yes"
            return rules.get("urban_motorway", rules.get("urban")) if fast else rules.get("urban")
        if raw.endswith(":rural"): return rules.get("rural")
        if raw.endswith(":motorway"): return rules.get("motorway")
        if raw.endswith(":trunk") or raw.endswith(":motorroad"): return rules.get("motorroad")
        if raw.endswith(":living_street"): return 20
    return {"motorway": RULES.get("motorway"), "living_street": 20}.get(kind)

# Legal default limits of the country being built (config/limits.json; region.py sets the country).
def _load_rules():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "limits.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)["rules"]
    except (OSError, ValueError, KeyError):
        return {"cz": {"urban": 50, "rural": 90, "motorroad": 110, "motorway": 130}}

ALL_RULES = _load_rules()
RULES = dict(ALL_RULES.get("cz", {}))

def rules_for(raw):
    """Rules of the country named in a tag value like "DE:rural" (the build's country otherwise); a region code like
    "BE-BRU:urban" adds the region's own rules (F-0710: Brussels 30, not the national 50)."""
    code = raw.split(":")[0] if ":" in raw else ""
    rules = ALL_RULES.get(code.split("-")[0], RULES)
    region = rules.get("regions", {}).get(code.upper()) if "-" in code else None
    return dict(rules, **region) if region else rules

def set_country(cc):
    RULES.clear()
    RULES.update(ALL_RULES.get(cc, {}))
    REGION_CELLS.clear()

# --- Regions with their own default limits (rules "regions": {"BE-VLG": {...}}) ---
# Region borders come from OSM admin boundaries (ISO3166-2), rasterised into ~500 m cells.
REGION_CELL = 0.005
REGION_CELLS = {}

def load_regions(geojson_path):
    """Fills REGION_CELLS from an osmium export of the country's admin_level=4 boundaries."""
    wanted = RULES.get("regions", {})
    if not wanted:
        return 0
    with open(geojson_path, encoding="utf-8") as f:
        features = json.load(f)["features"]
    for feature in features:
        code = feature.get("properties", {}).get("ISO3166-2")
        geometry = feature.get("geometry") or {}
        if code not in wanted or geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
        for polygon in polygons:
            outer = polygon[0]
            lons = [p[0] for p in outer]; lats = [p[1] for p in outer]
            for cy in range(math.floor(min(lats) / REGION_CELL), math.floor(max(lats) / REGION_CELL) + 1):
                py = (cy + 0.5) * REGION_CELL
                xs = []
                for ring in polygon:  # holes subtract themselves by the even-odd rule
                    xs += [xi + (py - yi) * (xj - xi) / (yj - yi)
                           for (xi, yi), (xj, yj) in zip(ring, ring[1:]) if (yi > py) != (yj > py)]
                xs.sort()
                for k in range(0, len(xs) - 1, 2):
                    for cx in range(math.floor(xs[k] / REGION_CELL - 0.5) + 1, math.floor(xs[k + 1] / REGION_CELL - 0.5) + 1):
                        REGION_CELLS[(cx, cy)] = code
    return len(REGION_CELLS)

def region_rules(lat, lon):
    if lat is None or not REGION_CELLS:
        return RULES
    code = REGION_CELLS.get((math.floor(lon / REGION_CELL), math.floor(lat / REGION_CELL)))
    return dict(RULES, **RULES["regions"][code]) if code else RULES

# --- Conditional limits: "maxspeed:conditional" (time of day, wet road) and the law's wet-road limits ---
COND_RE = re.compile(r"(\d+)\s*@\s*(?:\(([^()]*)\)?|([^;()]*))")  # "30 @ (Mo-Fr 07:00-17:00; PH off)", "80 @ wet"
_HOURS = r"\d{1,2}:\d{2}-\d{1,2}:\d{2}"
_DAYS = r"(?:mo|tu|we|th|fr|sa|su|ph|sh)(?:-(?:mo|tu|we|th|fr|sa|su))?"
_DAYS = rf"{_DAYS}(?:,{_DAYS})*"
_GROUP = rf"(?:{_DAYS}(?: {_HOURS}(?:,{_HOURS})*)?|{_HOURS}(?:,{_HOURS})*)"
RULE_RE = re.compile(rf"{_GROUP}(?:,{_GROUP})*")
OFF_RE = re.compile(rf"{_DAYS} off")
WEEK = ("mo", "tu", "we", "th", "fr", "sa", "su")
# Conditions that never concern a motorcycle in the riding season: not read on purpose, not counted as unread.
NOT_FOR_US_RE = re.compile(r"snow|weight|length|axle|trailer|hgv|goods|bus|hazmat|caravan")

DAYS_RE = re.compile(r"\b(mo|tu|we|th|fr|sa|su|ph|sh)\b")
SEASON_RE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b|summer|winter|\d{4}")
# F-0620: conditions that are not read, by the kind (counted once per OSM way, in stats.json and meta.json).
# "higher": days with a higher limit than the usual one – not given to the apps (a holiday would show too much).
CONDITIONAL_UNREAD = {"days": 0, "season": 0, "other": 0, "higher": 0}

def _conditions(tags):
    """[(value, condition)] of "maxspeed:conditional", lower case, "22:00 - 06:00" as "22:00-06:00"."""
    return [(int(value), re.sub(r"\s*([-,;])\s*", r"\1", (inside or plain).strip().lower()))
            for value, inside, plain in COND_RE.findall(tags.get("maxspeed:conditional", ""))]

def week_times(condition):
    """F-0620: [(days, hours)] of a condition with times of day and days of the week, None when any part of it can not
    be read (never half of a condition). days = "1111100" from Monday, "" = every day; hours "00:00-24:00" = whole day.
    "PH off", "Su off" are left out (the limit then stays also on those days, as before F-0620), and so are holidays
    ("Sa,Su,PH" = Sa,Su): the data do not know them."""
    result = []
    for rule in condition.split(";"):
        if not rule or OFF_RE.fullmatch(rule):
            continue
        if not RULE_RE.fullmatch(rule):
            return None
        groups = []  # [days, hours] – days after hours start the next group
        for part in re.split(r"[ ,]", rule):
            is_hours = re.fullmatch(_HOURS, part) is not None
            if not groups or not is_hours and groups[-1][1]:
                groups.append(([], []))
            groups[-1][is_hours].append(part)
        for days, hours in groups:
            week = _week(days)
            mask = "".join("1" if day in week else "0" for day in WEEK) if days else ""
            if mask != "0000000":
                result += [(mask, h) for h in hours or ["00:00-24:00"]]
    return result or None  # None also for "PH" or "SH" alone: nothing the week can say

def _first_hours(condition):
    """The hours before the first ";" when a later part can not be read ("22:00-06:00;oct-mar", "06:00-20:00;dec 25 off"):
    they were always read as every day, so F-0620 must not lose them. Still counted as unread."""
    hours = condition.split(";")[0]
    return [("", hours)] if re.fullmatch(_HOURS, hours) else []

def higher_days(tags, limit):
    """A condition for days of the week has a higher limit than the usual one – not given to the apps."""
    return limit is not None and any(
        value > limit and days not in ("", "1111111")
        for value, condition in _conditions(tags) for days, _ in week_times(condition) or ())

def _week(parts):
    found = set()
    for part in parts:
        first, _, last = part.partition("-")
        if first not in WEEK:
            continue  # ph, sh
        a, b = WEEK.index(first), WEEK.index(last or first)
        found.update(WEEK[k % 7] for k in range(a, (b if b >= a else b + 7) + 1))
    return found

def unread_conditions(tags):
    """Kinds of the conditions of "maxspeed:conditional" that may apply to the rider but the build can not read."""
    found = []
    for _, condition in _conditions(tags):
        if condition == "wet" or week_times(condition) or NOT_FOR_US_RE.search(condition):
            continue
        # a date with days in it is a season
        found.append("season" if SEASON_RE.search(condition) else "days" if DAYS_RE.search(condition) else "other")
    return found

def conditional_limits(tags, limit):
    """{"wet": 110, "times": [{"limit": 130, "hours": "19:00-06:00"}]} for the road piece (only what differs).
    F-0620: "timesDays": [{"limit": 30, "days": "1111100", "hours": "07:00-17:00"}] for days of the week, only lower
    than the usual limit. A key of its own: apps without it skip it and show the usual limit as before."""
    extra, times, days_times = {}, [], []
    for value, condition in _conditions(tags):
        if condition == "wet":
            extra["wet"] = value
            continue
        for days, hours in week_times(condition) or _first_hours(condition):
            if not days or days == "1111111":
                times.append({"limit": value, "hours": hours})
            elif limit is None or value < limit:
                days_times.append({"limit": value, "days": days, "hours": hours})
    if "wet" not in extra and limit:
        wet = RULES.get("wet", {}).get(str(limit))
        if wet:  # only fast limits have a wet value (FR 130→110, 110→100, 90→80; IT; LU)
            extra["wet"] = wet
    if times:
        extra["times"] = times
    if days_times:
        extra["timesDays"] = days_times
    return extra

# --- Default (implied) limits for roads without a maxspeed tag (Czech/Slovak rules) ---
# Most rural roads in OSM have no maxspeed; the law gives 90 outside and 50 inside built-up areas.
# Built-up areas are approximated by OSM landuse polygons (residential, retail, commercial),
# rasterised into ~100 m cells.
CELL_LAT, CELL_LON = 0.0009, 0.0013
# "a/" = areas: closed ways AND multipolygon relations (bigger villages are often relations – they were missed
# before, so roads there got 90 instead of 50, e.g. Kožušany, Julien 8. 11.).
URBAN_FILTER = ["a/landuse=residential,retail,commercial"]
# Fallback where landuse is not drawn at all: many buildings close together = a village. Only for countries with
# "buildings" in config/countries.json: true (F-0712: CZ, SK, HR, HU, SI), or "signs" (F-0618: DE, AT, PL) – there the
# buildings count only when a town sign stands next to them. Scattered farms and hillside houses are no village: in
# Styria the plain rule would put 50 on 312 km of open road in one sample, with the signs 27 km.
def _countries(key):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "countries.json"), encoding="utf-8") as f:
        return {c["id"]: c[key] for c in json.load(f)["countries"] if c.get(key)}

BUILDING_COUNTRIES = _countries("buildings")  # {"cz": True, "de": "signs", ...}
TOWN_SIGNS = _countries("townSigns")          # {"de": ["DE:310", "DE:311"], ...}
BUILDINGS_PER_CELL = 4
SIGN_REACH = 2  # cells (~200 m) between a town sign and the nearest dense cell of the village

def extract_urban(work):
    for pbf in sorted(glob.glob("*.osm.pbf")):
        c = os.path.basename(pbf).split(".")[0]
        try:
            subprocess.run(["osmium", "tags-filter", pbf, *URBAN_FILTER, "-o", f"urban-{c}.pbf", "--overwrite"], check=True)
            subprocess.run(["osmium", "export", f"urban-{c}.pbf", "-f", "geojsonseq", "--geometry-types=polygon",
                            "-o", os.path.join(work, f"urban-{c}.geojsonseq"), "--overwrite"], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            # F-0508: without built-up areas villages get the rural limit (90 instead of 50) – stop the country.
            raise RuntimeError(f"Zástavbu se nepodařilo vybrat: {error}") from error
        if c not in BUILDING_COUNTRIES:
            continue
        try:
            print(f"Volné místo před budovami: {shutil.disk_usage(work).free / 1e9:.0f} GB")
            subprocess.run(["osmium", "tags-filter", pbf, "w/building", "-o", f"buildings-{c}.pbf", "--overwrite"], check=True)
            # Read through a pipe: as text the buildings of Germany would take over 10 GB of the disk.
            with subprocess.Popen(["osmium", "add-locations-to-ways", f"buildings-{c}.pbf", "-f", "opl,add_metadata=false"],
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8") as osmium:
                houses = array.array("i")
                dense = _dense_cells(osmium.stdout, houses)
            if osmium.returncode:
                raise subprocess.CalledProcessError(osmium.returncode, osmium.args)
            os.remove(f"buildings-{c}.pbf")
            with open(os.path.join(work, f"buildings-{c}.json"), "w", encoding="utf-8") as f:
                json.dump(sorted(dense), f)
            path = os.path.join(work, f"houses-{c}.bin")  # F-1366; Germany about 0.3 GB
            with open(path, "wb") as f:
                houses.tofile(f)
            HOUSE_FILES.append(path)
        except (OSError, subprocess.CalledProcessError) as error:
            raise RuntimeError(f"Budovy se nepodařilo vybrat: {error}") from error

def _fill_ring(cells, pts):
    """Marks the ~100 m cells inside one closed ring (scanline fill) and the ring's own corners."""
    if len(pts) < 4:
        return
    lons = [p[0] for p in pts]; lats = [p[1] for p in pts]
    x0, x1 = math.floor(min(lons) / CELL_LON), math.floor(max(lons) / CELL_LON)
    y0, y1 = math.floor(min(lats) / CELL_LAT), math.floor(max(lats) / CELL_LAT)
    if (x1 - x0 + 1) * (y1 - y0 + 1) > 40000:
        return  # absurdly large area (mapping error)
    edges = list(zip(pts, pts[1:]))
    for cy in range(y0, y1 + 1):
        py = (cy + 0.5) * CELL_LAT
        xs = sorted(xi + (py - yi) * (xj - xi) / (yj - yi)
                    for (xi, yi), (xj, yj) in edges if (yi > py) != (yj > py))
        for k in range(0, len(xs) - 1, 2):
            for cx in range(math.floor(xs[k] / CELL_LON - 0.5) + 1, math.floor(xs[k + 1] / CELL_LON - 0.5) + 1):
                cells.add((cx, cy))
    for lo, la in pts:
        cells.add((math.floor(lo / CELL_LON), math.floor(la / CELL_LAT)))

def build_urban_cells(work):
    cells = set()
    SIGN_VILLAGE_CELLS.clear()
    for path in sorted(glob.glob(os.path.join(work, "urban-*.geojsonseq"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip().lstrip("\x1e")
                if not line:
                    continue
                try:
                    geometry = json.loads(line).get("geometry") or {}
                except ValueError:
                    continue
                polygons = geometry.get("coordinates") or []
                if geometry.get("type") == "Polygon":
                    polygons = [polygons]
                for polygon in polygons:
                    if polygon:
                        _fill_ring(cells, [tuple(p[:2]) for p in polygon[0]])  # outer ring; holes ignored
    landuse = len(cells)
    # Building fallback: a cell with several buildings counts as built-up.
    # Countries without the sign rule first: a cell known also from them is not "only at a sign".
    files = [(BUILDING_COUNTRIES.get(os.path.basename(path)[len("buildings-"):-len(".json")]) == "signs", path)
             for path in glob.glob(os.path.join(work, "buildings-*.json"))]
    for at_sign, path in sorted(files):
        with open(path, encoding="utf-8") as f:
            dense = {tuple(key) for key in json.load(f)}
        if at_sign:
            dense = _with_town_sign(dense)
            SIGN_VILLAGE_CELLS.update(dense - cells)
        cells |= dense
    print(f"Zástavba: {landuse} buněk z ploch, {len(cells) - landuse} navíc podle budov")
    return cells

FIRST_NODE_RE = re.compile(r" Nn-?\d+x(-?[\d.]+)y(-?[\d.]+)")

def _dense_cells(lines, houses=None):
    """Cells with at least BUILDINGS_PER_CELL buildings (by the first corner of each), from OPL lines.
    houses: gets the position of every building, lon and lat in millionths of a degree (load_gap_houses)."""
    counts = {}
    for line in lines:
        if not line.startswith("w"):
            continue
        m = FIRST_NODE_RE.search(line)  # not parse_line: tens of millions of buildings in Germany
        if m:
            lon, lat = float(m.group(1)), float(m.group(2))
        else:
            _, _, _, nodes = parse_line(line)
            lon, lat = next((n[1:] for n in nodes or [] if n[1] is not None and n[2] is not None), (None, None))
            if lon is None:
                continue
        key = (math.floor(lon / CELL_LON), math.floor(lat / CELL_LAT))
        counts[key] = counts.get(key, 0) + 1
        if houses is not None:
            houses.extend((round(lon * 1e6), round(lat * 1e6)))
    return {key for key, count in counts.items() if count >= BUILDINGS_PER_CELL}

def _with_town_sign(dense):
    """F-0618: groups of touching dense cells with a town sign within SIGN_REACH cells (load_city_limits first)."""
    around = range(-SIGN_REACH, SIGN_REACH + 1)
    todo = []
    for signs in CITY_LIMITS.values():
        for lon, lat in signs:
            cx, cy = math.floor(lon / CELL_LON), math.floor(lat / CELL_LAT)
            todo += [(cx + dx, cy + dy) for dx in around for dy in around if (cx + dx, cy + dy) in dense]
    found = set(todo)
    while todo:
        cx, cy = todo.pop()
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                key = (cx + dx, cy + dy)
                if key in dense and key not in found:
                    found.add(key)
                    todo.append(key)
    return found

# --- Village / town signs (start and end of a built-up area) ---
# The legal 50 km/h starts exactly at the sign, so where landuse says the road enters or leaves a built-up
# area and such a sign stands within 400 m along the road, the change is moved to the sign.
# CZ: IS 12a/12b, SK: IS 36/IS 37, everywhere also traffic_sign=city_limit; F-0618: other countries have their codes in
# config/countries.json "townSigns" (sources in LIMITY-EVROPA.md).
SIGN_RE = re.compile(r"city_limit|IS ?12[ab]|IS ?3[67]", re.I)

def is_town_sign(values, cc=""):
    codes = "|".join(re.escape(code) for code in TOWN_SIGNS.get(cc, ()))
    return bool(SIGN_RE.search(values) or codes and re.search(rf"(?<![\w.])(?:{codes})(?![\w.])", values, re.I))

CITY_LIMITS = defaultdict(list)  # cell -> [(lon, lat)]
SIGN_CELL = 0.002

def extract_city_limits(work):
    for pbf in sorted(glob.glob("*.osm.pbf")):
        c = os.path.basename(pbf).split(".")[0]
        try:
            subprocess.run(["osmium", "tags-filter", pbf, "n/traffic_sign", "-f", "opl,add_metadata=false",
                            "-o", os.path.join(work, f"signs-{c}.opl"), "--overwrite"], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            if BUILDING_COUNTRIES.get(c) == "signs":  # F-0618: villages there depend on the signs – stop the country
                raise RuntimeError(f"Značky obcí se nepodařilo vybrat: {error}") from error
            print("Značky obcí se nepodařilo vybrat:", error)

def load_city_limits(work):
    count = 0
    for path in sorted(glob.glob(os.path.join(work, "signs-*.opl"))):
        cc = os.path.basename(path)[len("signs-"):-len(".opl")]
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.startswith("n"):
                    continue
                _, _, tags, (x, y) = parse_line(line)
                if x is None or y is None:
                    continue
                values = " ".join(v for k, v in tags.items() if k.startswith("traffic_sign"))
                if is_town_sign(values, cc):
                    CITY_LIMITS[(math.floor(x / SIGN_CELL), math.floor(y / SIGN_CELL))].append((x, y))
                    count += 1
    return count

def near_city_limit(lon, lat, meters=30):
    cx, cy = math.floor(lon / SIGN_CELL), math.floor(lat / SIGN_CELL)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for (x, y) in CITY_LIMITS.get((cx + dx, cy + dy), ()):
                if distance_m(lon, lat, x, y) <= meters:
                    return True
    return False

def distance_m(lon1, lat1, lon2, lat2):
    dx = (lon2 - lon1) * 111320 * math.cos(math.radians((lat1 + lat2) / 2))
    dy = (lat2 - lat1) * 110540
    return math.hypot(dx, dy)

def _along(lons, lats):
    along = [0.0]
    for i in range(1, len(lons)):
        along.append(along[-1] + distance_m(lons[i - 1], lats[i - 1], lons[i], lats[i]))
    return along

def snap_to_signs(flags, lons, lats, reach=400, before=None, after=None):
    """Moves each urban/rural change to a village sign within `reach` metres along the road.
    F-1316: with one sign mapped, both ends of a village moved to it and the village was gone (90 instead of 50). So
    a part of the village stays when each sign may move only the change nearest to it (_own_signs).
    before / after: metres from the way's first / last node to the next change on the road that continues there (_beyond)."""
    if not CITY_LIMITS:
        return flags
    along = _along(lons, lats)
    signs = [i for i in range(len(flags)) if near_city_limit(lons[i], lats[i])]
    if not signs:
        return flags
    moved = list(flags)
    for i in range(1, len(moved)):
        if moved[i] == moved[i - 1]:
            continue
        best = min(signs, key=lambda j: abs(along[j] - along[i]))
        if abs(along[best] - along[i]) > reach or best == i:
            continue
        if best < i:
            for k in range(best, i):
                moved[k] = moved[i]
        else:
            for k in range(i, best):
                moved[k] = moved[i - 1]
    # Town where either says so: a gap in the drawn houses right behind the sign stays filled as before.
    return [a or b for a, b in zip(moved, _own_signs(flags, along, signs, reach, before, after))]

def _own_signs(flags, along, signs, reach, before, after):
    """The flags with each sign moving only the change nearest to it, so no part of the road can disappear."""
    changes = [i for i in range(1, len(flags)) if flags[i] != flags[i - 1]]
    if not changes:
        return flags
    # The next changes on the roads this way continues into: a sign nearer to them is theirs.
    ends = ([-before] if before is not None else []) + ([along[-1] + after] if after is not None else [])
    groups = []  # nodes next to one another by the same sign
    for i in signs:
        if groups and groups[-1][-1] == i - 1 and along[i] - along[i - 1] <= 60:
            groups[-1].append(i)
        else:
            groups.append([i])
    own = {}
    for group in groups:
        gap, change = min((min(abs(along[j] - along[i]) for j in group), i) for i in changes)
        # Against a change behind the end the farthest node counts: a sign at the very cut belongs to one way only.
        widest = max(abs(along[j] - along[change]) for j in group)
        if gap <= reach and all(widest < min(abs(along[j] - end) for j in group) for end in ends):
            own.setdefault(change, []).extend(group)
    result, start, flag = [], 0, flags[0]
    for i in changes:
        to = min(own.get(i, [i]), key=lambda j: abs(along[j] - along[i]))
        to = max(to, start)
        result += [flag] * (to - start)
        start, flag = to, flags[i]
    return result + [flag] * (len(flags) - start)

def _near_sign(lon, lat, meters):
    cx, cy = math.floor(lon / SIGN_CELL), math.floor(lat / SIGN_CELL)
    ry = math.ceil(meters / 110540 / SIGN_CELL)
    rx = math.ceil(meters / 111320 / math.cos(math.radians(lat)) / SIGN_CELL)
    return any(distance_m(lon, lat, x, y) <= meters for dx in range(-rx, rx + 1) for dy in range(-ry, ry + 1)
               for x, y in CITY_LIMITS.get((cx + dx, cy + dy), ()))

def add_ends(ends, wid, kind, nodes, flags, lons, lats, reach=400):
    """F-1316: a village often lies on several ways. For both ends of a way near a town sign: metres from the end to
    the first urban/rural change on this way, or its whole length and the node at its other end when there is none."""
    along = None
    last = len(nodes) - 1
    for end in (0, last):
        if not _near_sign(lons[end], lats[end], 2 * reach):
            continue
        along = along or _along(lons, lats)
        # The change is at the first node of the new part in the direction of the way, as in snap_to_signs: nodes
        # can be hundreds of metres apart, so the node before it would give another distance.
        changes = [i for i in range(1, last + 1) if flags[i] != flags[i - 1]]
        change = (changes[0] if end == 0 else changes[-1]) if changes else None
        far = last - end if change is None else change
        ends[nodes[end]].append((wid, kind.replace("_link", ""), abs(along[far] - along[end]),
                                 nodes[far] if change is None else None, flags[end]))

def _beyond(ends, node, wid, kind, urban, reach=400, seen=()):
    """Metres from this end of a way to the next change on the road behind it (the same class first). When not sure
    the village (lower limit) wins: a road that starts in a village starts at its edge (0)."""
    base, seen = kind.replace("_link", ""), (*seen, wid)
    others = [e for e in ends.get(node, ()) if e[0] not in seen]
    others = [e for e in others if e[1] == base] or others
    if not others:
        return 0 if urban else None
    found = []
    for other, other_base, metres, far, flag in others:
        if flag != urban:  # passes_villages: the road behind does not count this village – the change is right here
            metres = 0
        elif far is not None and metres < reach and len(seen) < 8:  # no change on this short way: look behind it too
            more = _beyond(ends, far, other, other_base, urban, reach - metres, seen)
            metres = None if more is None else metres + more
        found.append(metres)
    if urban:
        return min(found)
    return None if None in found else max(found)

# --- Short gaps in a village (F-1366) ---
# The built-up area is guessed from the map, so inside a village a short piece without drawn houses got the rural limit
# (Plzeň, Bílá Hora: 50, then 90 for 107 m, then 50). Such a piece is town when a village follows on both sides within
# SHORT_GAP metres, no village sign stands by it and at least GAP_HOUSES buildings do: the guessed area reaches up to
# 200 m behind the last house, so without that condition most of the gaps were fields and woods between two villages.
# Only ever adds town, never takes it away (F-1316). Countries without "buildings" (BUILDING_COUNTRIES) stay as they are.
SHORT_GAP = 150
GAP_HOUSES = 2
GAP_HOUSE_REACH = 60  # metres from the line of the gap to the first corner of a building
GAP_SIGN = 50     # metres from the gap in which a sign keeps it
GAP_LENGTHS = (50, 100, 150, 200, 300, 400)
TOWN_GAPS = Counter()  # quality check for meta.json: gaps by length ("150" = 101–150 m), "ways" = over more ways, "sign";
                       # "filled" = made town
HOUSE_FILES = []           # positions of all buildings (extract_urban)
GAP_CELLS = set()          # cells where a building can stand by a short gap (add_gap_ends)
HOUSES = defaultdict(list)  # cell -> [(lon, lat)] of the buildings in GAP_CELLS

def _gap_road(tags, kind, limit):
    """Roads whose gaps may be filled: no posted limit, and a kind that leads through villages."""
    return limit is None and kind.replace("_link", "") == kind and kind not in ("motorway", "residential", "living_street") \
        and not passes_villages(tags, kind) and not variable_signs(tags) and tags.get("maxspeed", "").strip().lower() != "none"

def _cells_by(line, reach, cell_lon, cell_lat):
    """For each segment of a line [(lon, lat)]: the segment and the cells within reach metres of it."""
    for (lon1, lat1), (lon2, lat2) in zip(line, line[1:]):
        rx, ry = reach / (111320 * math.cos(math.radians(lat1))), reach / 110540
        yield (lon1, lat1, lon2, lat2), [
            (cx, cy) for cx in range(math.floor((min(lon1, lon2) - rx) / cell_lon), math.floor((max(lon1, lon2) + rx) / cell_lon) + 1)
            for cy in range(math.floor((min(lat1, lat2) - ry) / cell_lat), math.floor((max(lat1, lat2) + ry) / cell_lat) + 1)]

def _to_segment(x, y, lon1, lat1, lon2, lat2):
    """Metres from a point to the segment (not only to its ends)."""
    kx, ky = 111320 * math.cos(math.radians(lat1)), 110540
    dx, dy, px, py = (lon2 - lon1) * kx, (lat2 - lat1) * ky, (x - lon1) * kx, (y - lat1) * ky
    t = min(max((px * dx + py * dy) / (dx * dx + dy * dy), 0), 1) if dx or dy else 0
    return math.hypot(px - t * dx, py - t * dy)

def _sign_by(lons, lats, a, b):
    """A village sign within GAP_SIGN metres of the line between nodes a and b."""
    line = list(zip(lons[a:b + 1], lats[a:b + 1]))
    return any(_to_segment(x, y, *segment) <= GAP_SIGN
               for segment, cells in _cells_by(line if len(line) > 1 else line * 2, GAP_SIGN, SIGN_CELL, SIGN_CELL)
               for key in cells for x, y in CITY_LIMITS.get(key, ()))

def _houses_by(lines):
    """Number of buildings within GAP_HOUSE_REACH metres of the lines [[(lon, lat)]] of one gap, each counted once."""
    found = set()
    for line in lines:
        for segment, cells in _cells_by(line, GAP_HOUSE_REACH, CELL_LON, CELL_LAT):
            found.update((key, i) for key in cells for i, (x, y) in enumerate(HOUSES.get(key, ()))
                         if _to_segment(x, y, *segment) <= GAP_HOUSE_REACH)
    return len(found)

def load_gap_houses():
    """Only the buildings by the short gaps: all of them (Germany tens of millions) would not fit in the memory."""
    HOUSES.clear()
    for path in HOUSE_FILES:
        with open(path, "rb") as f:
            while chunk := f.read(8 << 20):  # whole pairs of 4-byte numbers
                numbers = array.array("i", chunk)
                for x, y in zip(numbers[::2], numbers[1::2]):
                    key = (math.floor(x / 1e6 / CELL_LON), math.floor(y / 1e6 / CELL_LAT))
                    if key in GAP_CELLS:
                        HOUSES[key].append((x / 1e6, y / 1e6))
    GAP_CELLS.clear()

def add_gap_ends(gaps, wid, kind, nodes, flags, lons, lats, limit, may_fill):
    """For both ends of a way: metres from the end to the village on this way and whether a sign stands by them; the whole
    length and the node at the other end when there is no village on it; the line of those metres; None = the village
    does not follow here. Also marks the cells where the buildings by a short gap are looked for."""
    along, last = _along(lons, lats), len(nodes) - 1
    town = flags if limit is None or limit <= 60 else [False] * len(flags)
    points = list(zip(lons, lats))
    # The piece between nodes i and i + 1 has the flag of node i (build_roads).
    i = 0
    while may_fill and i < last:
        end = next((k for k in range(i, last) if flags[k] != flags[i]), last)
        if not flags[i] and along[end] - along[i] <= SHORT_GAP:
            for _, cells in _cells_by(points[i:end + 1], GAP_HOUSE_REACH, CELL_LON, CELL_LAT):
                GAP_CELLS.update(cells)
        i = end
    for end, parts in ((0, range(last)), (last, range(last - 1, -1, -1))):
        first = next((i for i in parts if town[i]), None)
        far = last - end if first is None else first if end == 0 else first + 1
        metres = abs(along[far] - along[end])
        entry = None
        if metres == 0 and first is not None:
            entry = (0, False, None, ())
        elif may_fill and metres <= GAP_LENGTHS[-1]:
            entry = (metres, _sign_by(lons, lats, min(end, far), max(end, far)), nodes[far] if first is None else None,
                     points[min(end, far):max(end, far) + 1] if metres <= SHORT_GAP else ())
        gaps[nodes[end]].append((wid, kind, entry))

def _gap_behind(gaps, node, wid, kind, reach, seen=()):
    """(metres, sign, ways, lines) to the village on the road that continues behind this node (the same class). Where it goes on
    in more ways, a village must follow on all of them, the farthest counts. None = no village there."""
    seen, worst = (*seen, wid), None
    for other, other_kind, entry in gaps.get(node, ()):
        if other in seen or other_kind != kind:
            continue
        if entry is None:
            return None
        metres, sign, far, line = entry
        ways, lines = ((other,), (line,)) if metres else ((), ())
        if far is not None:
            more = _gap_behind(gaps, far, other, kind, reach - metres, seen) if metres <= reach and len(seen) < 8 else None
            if more is None:
                return None
            metres, sign, ways, lines = metres + more[0], sign or more[1], ways + more[2], lines + more[3]
        if metres > reach:
            return None
        worst = (max(metres, worst[0]), sign or worst[1], ways + worst[2], lines + worst[3]) if worst else (metres, sign, ways, lines)
    return worst

def fill_short_gaps(flags, lons, lats, before=None, after=None, wid=0):
    """before / after: _gap_behind the first / last node of the way."""
    along, last = _along(lons, lats), len(flags) - 1
    filled, i = list(flags), 0
    while i < last:
        if flags[i]:
            i += 1
            continue
        end = next((k for k in range(i, last) if flags[k]), last)
        left = (0, False, (), ()) if i else before
        right = (0, False, (), ()) if end < last else after
        if left and right:
            metres = along[end] - along[i] + left[0] + right[0]
            ways = left[2] + right[2]
            sign = left[1] or right[1] or _sign_by(lons, lats, i, end)
            once = all(wid < other for other in ways)  # a gap over more ways counts once
            if metres <= GAP_LENGTHS[-1] and once:
                name = next(str(length) for length in GAP_LENGTHS if metres <= length)
                TOWN_GAPS[name + (" ways" if ways else "") + (" sign" if sign else "")] += 1
            # The joined piece takes the limit of the region where it starts (Belgium): no higher one behind the gap.
            start = i
            while start and filled[start - 1]:
                start -= 1
            same = end == last or region_rules(lats[start], lons[start]) == region_rules(lats[end], lons[end])
            if metres <= SHORT_GAP and not sign and same and \
                    _houses_by((list(zip(lons[i:end + 1], lats[i:end + 1])), *left[3], *right[3])) >= GAP_HOUSES:
                TOWN_GAPS["filled"] += once
                filled[i:end] = [True] * (end - i)
                if end == last:
                    filled[last] = True
        i = end
    return filled

def is_urban(cells, lon, lat):
    cx, cy = math.floor(lon / CELL_LON), math.floor(lat / CELL_LAT)
    return any((cx + dx, cy + dy) in cells for dx in (-1, 0, 1) for dy in (-1, 0, 1))

def implied_limit(tags, kind, urban, lat=None, lon=None):
    """Legal default limit of the build's country (RULES), with the region's own rules where they differ
    (Belgium: Flanders / Wallonia / Brussels). Same order as before for CZ/SK."""
    rules = region_rules(lat, lon)
    base = kind.replace("_link", "")
    if base == "motorway": return rules.get("motorway")
    if base == "living_street": return 20
    try:
        lanes = int(tags.get("lanes", "0").split(";")[0])
    except ValueError:
        lanes = 0
    # F-0708: one carriageway of a divided road – not a slip road (*_link is one-way, but not a divided road).
    # F-0755: nor a roundabout (one-way too, but a junction, not a divided road).
    roundabout = tags.get("junction") in ("roundabout", "circular")
    dual = oneway(tags, kind) != 0 and base in ("trunk", "primary") and not kind.endswith("_link") and not roundabout
    # F-0762: a divided motorroad drawn as another class (secondary, tertiary) – only with 2+ lanes tagged
    # (town streets and 1-lane pieces with motorroad=yes keep the lower limit).
    if not dual and tags.get("motorroad") == "yes" and oneway(tags, kind) != 0 and not kind.endswith("_link") \
            and not roundabout and lanes >= 2:
        dual = True
    if urban or base == "residential":
        # F-0760: a motorroad in a built-up area – CZ 80 (361/2000 Sb. § 18 odst. 4), elsewhere the urban limit.
        # Motorways are never guessed to be in a town (they return above).
        if tags.get("motorroad") == "yes" and rules.get("urban_motorway"):
            return rules["urban_motorway"]
        wide = lanes >= 4 or (oneway(tags, kind) != 0 and lanes >= 2)
        if wide and rules.get("urban_multilane"):
            return rules["urban_multilane"]
        return rules.get("urban")
    motorroad = tags.get("motorroad") == "yes" or base == "trunk" and rules.get("trunk_is_motorroad")
    # F-0709: FR/IT/ES/BE give the motorroad limit only to divided roads (FR R413-2, IT CdS art. 2 c. 3 B + art. 142,
    # ES RGC art. 48, BE art. 11.2). Divided = one carriageway drawn as a one-way way; a two-way way is not divided,
    # even with 4 lanes (a lower limit is the safe side when a divided road is drawn as one way).
    if motorroad and rules.get("motorroad_needs_dual") and not dual:
        motorroad = False
    # F-0761: SI 110 only on a hitra cesta (ref H…); another road reserved for motor vehicles 90 (ZPrCP čl. 46 odst. 3).
    prefix = rules.get("motorroad_ref")
    if motorroad and prefix and not any(r.strip().upper().startswith(prefix) for r in tags.get("ref", "").split(";")):
        motorroad = False
    if motorroad:
        if dual and rules.get("motorroad_dual"):
            return rules["motorroad_dual"]
        return rules.get("motorroad", rules.get("rural"))
    # PL: 100 only with at least 2 lanes in each direction (PoRD art. 20 ust. 3 pkt 1 c); no lanes tag = 90.
    if dual and rules.get("rural_dual") and lanes >= rules.get("rural_dual_min_lanes", 0):
        return rules["rural_dual"]
    # F-0759: FR 90 on sections with at least 2 lanes in one direction (Code de la route R413-2), not on slip roads
    # or roundabouts; no lanes tags = the plain rural limit.
    if rules.get("rural_multilane") and not roundabout and not kind.endswith("_link") and multilane(tags, kind):
        return rules["rural_multilane"]
    # F-0719: AD main roads (CG = trunk/primary in OSM) 90, the rest 60 (Llei 12/2021, art. 8).
    if base in ("trunk", "primary") and rules.get("rural_main"):
        return rules["rural_main"]
    return rules.get("rural")

URBAN_CELLS = set()
# F-0618: the part of URBAN_CELLS known only from buildings at a town sign (DE, AT, PL). Not used where
# passes_villages() says so (DE 25 km of such roads would get 50 instead of 100).
SIGN_VILLAGE_CELLS = set()
# Quality check written to meta.json: road pieces with a posted limit, with a default limit, and without any.
LIMIT_STATS = {"signed": 0, "implied": 0, "none": 0}
# Z-034: motorway pieces without a number, by the reason. Kept apart: region.none_share adds up LIMIT_STATS.
NO_LIMIT_STATS = {"none": 0, "variable": 0, "unknown": 0}

def _lanes(tags, key):
    try:
        return int(tags.get(key, "0").split(";")[0])
    except ValueError:
        return 0

def multilane(tags, kind):
    """F-0759: at least 2 lanes in one direction. Per-direction tags decide when present (lanes:forward/backward
    >= 2); otherwise a one-way road with 2+ lanes or a two-way road with 4+ lanes (a shared centre turn lane,
    lanes:both_ways, does not count). Three lanes without directions may be 1+1 with a turn lane – not counted
    (a lower limit is the safe side, review D2)."""
    if "lanes:forward" in tags or "lanes:backward" in tags:
        return _lanes(tags, "lanes:forward") >= 2 or _lanes(tags, "lanes:backward") >= 2
    lanes = _lanes(tags, "lanes")
    if oneway(tags, kind) != 0:
        return lanes >= 2
    return lanes - _lanes(tags, "lanes:both_ways") >= 4

def oneway(tags, kind):
    v = tags.get("oneway")
    if v in ("yes", "1", "true"): return 1
    if v in ("-1", "reverse"): return -1
    if v in ("no", "0", "false"): return 0
    return 1 if kind in ("motorway", "motorway_link") or tags.get("junction") == "roundabout" else 0

def passes_villages(tags, kind):
    """F-0618: a motorroad, a slip road or one carriageway of a trunk road runs past houses without entering the village.
    A plain two-way trunk road does lead through villages, and so does a roundabout on it."""
    if tags.get("junction") in ("roundabout", "circular"):
        return False
    return tags.get("motorroad") == "yes" or kind == "trunk_link" or kind == "trunk" and oneway(tags, kind) != 0

def tiles_for(lats, lons):
    keys = set()
    for i in range(len(lats)):
        keys.add((math.floor(lons[i] / TILE_LON), math.floor(lats[i] / TILE_LAT)))
        if i:
            # long segments (motorways) may cross a tile without a point in it
            steps = int(max(abs(lats[i] - lats[i-1]) / TILE_LAT, abs(lons[i] - lons[i-1]) / TILE_LON) * 2)
            for s in range(1, steps + 1):
                t = s / (steps + 1)
                la = lats[i-1] + (lats[i] - lats[i-1]) * t
                lo = lons[i-1] + (lons[i] - lons[i-1]) * t
                keys.add((math.floor(lo / TILE_LON), math.floor(la / TILE_LAT)))
    return keys

def piece_id(wid, k, count):
    """Id of the k-th piece of an OSM way cut into `count` pieces. The first 100 are wid * 100 + k: the apps know a
    split road by wid * 100 (they skip it when they add roads from Overpass). F-0865: the 101st piece would take the
    ids of the way wid + 1, so from k = 100 the ids are in a range of their own. A way has at most 2000 nodes."""
    if count == 1:
        return wid
    return wid * 100 + k if k < 100 else 10**15 + wid * 10000 + k

def _in_town(tags, kind, lons, lats, fast_cells):
    cells = fast_cells if passes_villages(tags, kind) else URBAN_CELLS
    return [is_urban(cells, lon, lat) for lon, lat in zip(lons, lats)]

def road_ends(files, fast_cells):
    """Node -> what the ways ending there look like behind it, for the village signs (F-1316, add_ends) and for the short
    gaps (F-1366, add_gap_ends). Read before the roads are built."""
    ends, gaps = defaultdict(list), defaultdict(list)
    if not URBAN_CELLS:
        return ends, gaps
    moved = []  # ways whose village edge can move to a sign: their gaps are known only when all the ends are
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.startswith("w"):
                    continue
                m = HIGHWAY_RE.search(line)  # most ways are streets and end here, before the slow parse_line
                if not m or m.group(1) in ("residential", "living_street", "motorway", "motorway_link") \
                        or m.group(1).replace("_link", "") not in KINDS:
                    continue
                _, wid, tags, nodes = parse_line(line)
                if not nodes or len(nodes) < 2 or any(n[1] is None or n[2] is None for n in nodes):
                    continue
                lons, lats = [round(n[1], 6) for n in nodes], [round(n[2], 6) for n in nodes]
                kind, ids = m.group(1), [n[0] for n in nodes]
                flags = _in_town(tags, kind, lons, lats, fast_cells)
                if CITY_LIMITS and any(_near_sign(lons[i], lats[i], 800) for i in (0, -1)):
                    add_ends(ends, wid, kind, ids, flags, lons, lats)
                if kind.endswith("_link"):
                    continue
                limit = speed_limit(tags, kind)
                way = (wid, kind, ids, flags, lons, lats, limit, _gap_road(tags, kind, limit))
                if CITY_LIMITS and flags.count(flags[0]) != len(flags) and any(map(near_city_limit, lons, lats)):
                    moved.append(way)
                else:
                    add_gap_ends(gaps, *way)
    for wid, kind, ids, flags, lons, lats, limit, may_fill in moved:
        flags = _at_signs(ends, wid, kind, ids, flags, lons, lats)
        add_gap_ends(gaps, wid, kind, ids, flags, lons, lats, limit, may_fill)
    load_gap_houses()
    return ends, gaps

def _at_signs(ends, wid, kind, ids, flags, lons, lats):
    if not CITY_LIMITS or flags.count(flags[0]) == len(flags):  # no change to move
        return flags
    return snap_to_signs(flags, lons, lats, before=_beyond(ends, ids[0], wid, kind, flags[0]),
                         after=_beyond(ends, ids[-1], wid, kind, flags[-1]))

HIGHWAY_RE = re.compile(r"[ ,T]highway=(\w+)")

def build_roads(files, out_dir):
    fast_cells = URBAN_CELLS - SIGN_VILLAGE_CELLS
    ends, gaps = road_ends(files, fast_cells)
    tiles = defaultdict(dict)  # tile -> {way id: json}
    count, over_100 = 0, 0
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.startswith("w"):
                    continue
                _, wid, tags, nodes = parse_line(line)
                kind = tags.get("highway", "")
                if kind.replace("_link", "") not in KINDS or not nodes or len(nodes) < 2:
                    continue
                if any(n[1] is None or n[2] is None for n in nodes):
                    continue
                lats = [round(n[2], 6) for n in nodes]
                lons = [round(n[1], 6) for n in nodes]
                limit = speed_limit(tags, kind)
                # "signed": the limit is posted in OSM (sign, zone), not just the road-class default.
                signed = speed_limit(tags, "") is not None
                # F-0763: built-up area (after the village signs) along the road – the apps take "town" from here
                # instead of guessing it from a 50 limit (wrong in AL 40, GR 30 and on a signed 50 outside villages).
                flags = None
                if URBAN_CELLS:
                    ids = [n[0] for n in nodes]
                    flags = _at_signs(ends, wid, kind, ids, _in_town(tags, kind, lons, lats, fast_cells), lons, lats)
                    if not all(flags) and _gap_road(tags, kind, limit):  # F-1366
                        flags = fill_short_gaps(flags, lons, lats, _gap_behind(gaps, ids[0], wid, kind, GAP_LENGTHS[-1]),
                                                _gap_behind(gaps, ids[-1], wid, kind, GAP_LENGTHS[-1]), wid)
                base = kind.replace("_link", "")
                street = base in ("residential", "living_street")
                # F-0848: a road with a posted limit is split at the village edge too, when its town flag can differ
                # along it (limit up to 60, not a motorway; a residential street is town anyway). Before, the whole
                # piece took the flag of most of its points, so a 60 road leaving a village into bends was "town"
                # beyond the village (milder curve threshold, curves at turns skipped).
                whole = not URBAN_CELLS or variable_signs(tags) or \
                    (limit is not None and (limit > 60 or base == "motorway" or street))
                if whole:
                    # Not split: town = most of its points in a built-up area, but never with a posted limit over 60
                    # (a bypass along a retail zone is no village street: it must keep the sensitive curve threshold –
                    # review B1b) and never on a motorway.
                    town = None if flags is None else 2 * sum(flags) > len(flags) and (limit is None or limit <= 60) \
                        and base != "motorway"
                    pieces = [(0, len(nodes) - 1, limit, town)]
                else:
                    # Split where the road enters or leaves a built-up area (pieces share the node, so the road
                    # network stays connected). A posted limit stays on every piece; without a tag the implied
                    # limit of the piece (50 in the village, 90 outside).
                    pieces, start = [], 0
                    for i in range(1, len(nodes)):
                        if i == len(nodes) - 1 or flags[i] != flags[start]:
                            piece_limit = limit if limit is not None else \
                                implied_limit(tags, kind, flags[start], lats[start], lons[start])
                            # Same rule as above: a motorway or a motorroad in a town (CZ 80) is no village street.
                            pieces.append((start, i, piece_limit, flags[start] and (piece_limit is None or piece_limit <= 60)
                                           and base != "motorway"))
                            start = i
                    if limit is not None and len(pieces) > 100:
                        # F-0848: a posted limit is the same on every piece, so with more than 100 pieces the road is
                        # kept whole, and town only with most points in a village and at most 50 (a 51–60 road
                        # stays out of town: the sensitive curve threshold is the safe side).
                        pieces = [(0, len(nodes) - 1, limit, 2 * sum(flags) > len(flags) and limit <= 50)]
                over_100 += len(pieces) > 100
                for unread in unread_conditions(tags):
                    CONDITIONAL_UNREAD[unread] += 1
                # Once per road, not per piece: a road split at village signs is still one road.
                CONDITIONAL_UNREAD["higher"] += any(higher_days(tags, piece[2]) for piece in pieces)
                for k, (a, b, piece_limit, town) in enumerate(pieces):
                    pid = piece_id(wid, k, len(pieces))
                    piece = {"id": pid, "nodes": [n[0] for n in nodes[a:b + 1]], "lats": lats[a:b + 1], "lons": lons[a:b + 1],
                             "kind": kind, "limit": piece_limit, "oneway": oneway(tags, kind)}
                    if signed:
                        piece["signed"] = True  # JSON true (Swift Bool decodes only true/false)
                    if town is not None:
                        # JSON true/false; residential streets count as town (as the apps), but not with a limit
                        # over 60 (F-0849: same rule as every other road).
                        piece["town"] = bool(town or (street and (piece_limit is None or piece_limit <= 60)))
                    # Wet road / time of day (apps use it when it rains, from the weather they already load).
                    piece.update(conditional_limits(tags, piece_limit))
                    if piece_limit is None and base == "motorway":
                        reason = no_limit(tags, kind)
                        if reason:
                            piece["noLimit"] = reason
                        NO_LIMIT_STATS[reason or "unknown"] += 1
                    LIMIT_STATS["none" if piece_limit is None else "signed" if signed else "implied"] += 1
                    road = json.dumps(piece, separators=(",", ":"))
                    for key in tiles_for(lats[a:b + 1], lons[a:b + 1]):
                        tiles[key][pid] = road
                count += 1
    del ends, gaps  # memory: the tiles are packed next
    HOUSES.clear()
    os.makedirs(os.path.join(out_dir, "roads"), exist_ok=True)
    for (x, y), roads in tiles.items():
        payload = ("[" + ",".join(roads.values()) + "]").encode("utf-8")
        compressor = zlib.compressobj(9, zlib.DEFLATED, -15)  # raw DEFLATE for Apple's .zlib
        with open(os.path.join(out_dir, "roads", f"{x}_{y}.bin"), "wb") as f:
            f.write(compressor.compress(payload) + compressor.flush())
    print("Silnice nad 100 dílů: %d" % over_100)
    return count, len(tiles)

def build_points(files, out_path, want):
    elements, seen = [], set()
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line or line[0] not in "nw":
                    continue
                kind, oid, tags, extra = parse_line(line)
                if not want(tags) or (kind, oid) in seen:
                    continue
                seen.add((kind, oid))
                if kind == "n":
                    x, y = extra
                    if x is None or y is None:
                        continue
                    elements.append({"type": "node", "id": oid, "lat": y, "lon": x, "tags": tags})
                else:
                    pts = [(n[1], n[2]) for n in extra or [] if n[1] is not None and n[2] is not None]
                    if not pts:
                        continue
                    lon = sum(p[0] for p in pts) / len(pts)
                    lat = sum(p[1] for p in pts) / len(pts)
                    elements.append({"type": "way", "id": oid, "center": {"lat": lat, "lon": lon}, "tags": tags})
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"elements": elements}, f, ensure_ascii=False, separators=(",", ":"))
    return len(elements)

SIGHT_FILTERS = ["nw/historic=castle,ruins", "nw/tourism=viewpoint", "n/mountain_pass=yes",
                 "n/natural=waterfall,peak", "nw/amenity=cafe,restaurant"]

# Restaurants only when the name says it is a roadside stop for riders/drivers (motorest, motel, bikers).
MOTOREST_RE = re.compile(r"motorest|motel|biker|motork[aá]ř|moto ?caf|moto ?bar", re.I)

def extract_sights(work):
    """Runs osmium on the downloaded country files (cz.osm.pbf, sk.osm.pbf in the current folder)."""
    for pbf in sorted(glob.glob("*.osm.pbf")):
        c = os.path.basename(pbf).split(".")[0]
        try:
            subprocess.run(["osmium", "tags-filter", pbf, *SIGHT_FILTERS, "-o", f"sights-{c}.pbf", "--overwrite"], check=True)
            subprocess.run(["osmium", "add-locations-to-ways", f"sights-{c}.pbf", "-f", "opl,add_metadata=false",
                            "-o", os.path.join(work, f"sights-{c}.opl"), "--overwrite"], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            print("Zajímavá místa se nepodařilo vybrat:", error)

def sight_kind(tags):
    if tags.get("historic") == "castle":
        return "chateau" if tags.get("castle_type") in ("palace", "stately", "manor", "chateau") else "castle"
    if tags.get("historic") == "ruins":
        return "ruins"
    if tags.get("tourism") == "viewpoint":
        return "viewpoint"
    if tags.get("mountain_pass") == "yes":
        return "pass"
    if tags.get("natural") == "waterfall":
        return "waterfall"
    if tags.get("natural") == "peak" and tags.get("ele"):
        return "peak"
    if tags.get("amenity") == "cafe" and seems_open(tags):
        return "cafe"
    if tags.get("amenity") == "restaurant" and MOTOREST_RE.search(tags.get("name", "")) and seems_open(tags):
        return "motorest"
    return None

# Cafés and motorests only when someone keeps them up to date in OpenStreetMap: opening hours, a website
# or a phone; never ones marked closed. Fewer closed places in "Překvap mě" and on the map (Julien 4. 11.).
ALIVE_TAGS = ("opening_hours", "website", "contact:website", "phone", "contact:phone", "contact:facebook")
CLOSED_RE = re.compile(r"zavřen|zatvoren|closed|geschlossen|ferm[ée]", re.I)

def seems_open(tags):
    if any(k.startswith(("disused:", "abandoned:", "was:")) for k in tags) or tags.get("opening_hours") == "closed":
        return False
    if CLOSED_RE.search(tags.get("name", "")) or CLOSED_RE.search(tags.get("note", "")):
        return False
    return any(tags.get(k) for k in ALIVE_TAGS)

def build_sights(work, out_path):
    tmp = out_path + ".tmp.json"
    build_points(sorted(glob.glob(os.path.join(work, "sights-*.opl"))), tmp,
                 lambda t: bool(t.get("name")) and sight_kind(t) is not None)
    with open(tmp, encoding="utf-8") as f:
        elements = json.load(f)["elements"]
    os.remove(tmp)
    sights = []
    for e in elements:
        lat = e["lat"] if "lat" in e else e["center"]["lat"]
        lon = e["lon"] if "lon" in e else e["center"]["lon"]
        sights.append([round(lat, 5), round(lon, 5), e["tags"]["name"], sight_kind(e["tags"])])
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"sights": sights, "license": "© OpenStreetMap contributors, ODbL 1.0"}, f, ensure_ascii=False, separators=(",", ":"))
    return len(sights)

# --- Catalogue of places for search (IKEA, Lidl, cafés, motorcycle services…), free and identical on iOS/Android ---
POI_FILTERS = ["nw/shop", "nw/amenity=cafe,restaurant,fast_food,pub,bar,fuel,motorcycle_parking,parking,pharmacy,hospital",
               "nw/tourism=hotel,motel,guest_house,hostel,camp_site,museum,attraction,viewpoint", "nw/historic=castle,ruins",
               # Obce a města: hledání cíle bez Mapboxu (okamžitě a i bez signálu).
               "n/place=city,town,village,hamlet,suburb"]

# Other countries (region.py): the same, but of shops only motorcycle shops and big shops (smaller files).
POI_FILTERS_FOREIGN = ["nw/shop=motorcycle,motorcycle_repair,mall,department_store,supermarket"] + POI_FILTERS[1:]

def extract_pois(work, filters=None):
    for pbf in sorted(glob.glob("*.osm.pbf")):
        c = os.path.basename(pbf).split(".")[0]
        try:
            subprocess.run(["osmium", "tags-filter", pbf, *(filters or POI_FILTERS), "-o", f"pois-{c}.pbf", "--overwrite"], check=True)
            subprocess.run(["osmium", "add-locations-to-ways", f"pois-{c}.pbf", "-f", "opl,add_metadata=false",
                            "-o", os.path.join(work, f"pois-{c}.opl"), "--overwrite"], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            print("Katalog míst se nepodařilo vybrat:", error)

# Fuel stations: only real ones (a car dealer or a garage with a pump for its own cars is not one) and with
# today's brand names (Benzina is ORLEN since 2024). Same rules as in the apps (Julien 4. 11.).
NOT_FUEL_RE = re.compile(r"\bauto|servis|service|pneu|autosalon|car ?wash|myčk|karosár|garáž|garage", re.I)

def is_fuel_station(tags):
    if tags.get("amenity") != "fuel" or tags.get("shop") == "car" or tags.get("disused") == "yes":
        return False
    if any(k.startswith(("disused:", "abandoned:")) for k in tags):
        return False
    return bool(tags.get("brand")) or not NOT_FUEL_RE.search(tags.get("name", ""))

def fuel_name(tags):
    raw = tags.get("brand") or tags.get("name") or tags.get("operator") or "Čerpací stanice"
    return "ORLEN" if "benzina" in raw.lower() else raw

def poi_kind(tags):
    shop, amenity, tourism, historic = tags.get("shop"), tags.get("amenity"), tags.get("tourism"), tags.get("historic")
    place = tags.get("place")
    if place in ("city", "town"): return "city"
    if place in ("village", "hamlet", "suburb"): return "village"
    if shop in ("motorcycle", "motorcycle_repair") or tags.get("service:vehicle:motorcycle") == "yes": return "moto"
    if shop in ("mall", "department_store"): return "mall"
    if shop in ("supermarket", "convenience"): return "supermarket"
    if shop: return "shop"
    if amenity == "cafe": return "cafe"
    if amenity == "restaurant": return "motorest" if MOTOREST_RE.search(tags.get("name", "")) else "restaurant"
    if amenity == "fast_food": return "fast_food"
    if amenity in ("pub", "bar"): return "pub"
    if amenity == "fuel": return "fuel" if is_fuel_station(tags) else None
    if amenity == "motorcycle_parking": return "parking_moto"
    if amenity == "parking": return "parking"
    if amenity == "pharmacy": return "pharmacy"
    if amenity == "hospital": return "hospital"
    if tourism in ("hotel", "motel", "guest_house", "hostel"): return "hotel"
    if tourism == "camp_site": return "camp"
    if tourism in ("museum", "attraction"): return "attraction"
    if tourism == "viewpoint": return "viewpoint"
    if historic in ("castle", "ruins"): return "castle"
    return None

def normalize(text):
    """Search key (F-0713): the letter table of config/translit.json, same as the apps."""
    return translit.normalize(text)

def search_keys(texts, length, words=5):
    """File keys of the names: the first `length` letters of each of the first `words` words, by the new key and by the
    key of data before B1b (apps older than iOS 0.8.39 / Android 0.5.40 search only with that one)."""
    keys = set()
    for text in texts:
        if not text:
            continue
        for key_of in (translit.normalize, translit.legacy_normalize):
            keys.update(w[:length] for w in key_of(text).split()[:words] if len(w) >= length)
    return keys

def latin_name(tags, lang):
    """(Latin name, original) – Z-028: shown and found in Latin as on road signs; the original in another script
    stays as an extra name (row field 6). Serbian etc.: name:<lang>-Latn, else the official transliteration of the
    country, else name:latin / name:en (country without rules), else the name as it is."""
    name = tags.get("name") or ""
    if not name or translit.is_latin(name):
        return name, ""
    latin = (tags.get(f"name:{lang}-Latn") if lang else None) \
        or (translit.official(name, lang) if lang in translit.OFFICIAL else None) \
        or tags.get("name:latin") or tags.get("name:en")
    if not latin or not translit.is_latin(latin):
        return name, ""
    return latin, name

def write_bin(path, rows):
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)  # raw DEFLATE, same as road tiles
    with open(path, "wb") as f:
        f.write(compressor.compress(payload) + compressor.flush())

def build_pois(work, out_dir):
    """pois/n/<2 letters>.bin: places whose name has a word starting with those letters (name search);
    pois/t/<x>_<y>.bin: places in a road tile ("near me" chips). Row = [lat, lon, name, kind, town(, other names)]."""
    rows = poi_rows(work, out_dir)
    write_pois(rows, out_dir)
    return len(rows)

def poi_rows(work, tmp_dir, lang=None):
    """Rows [lat, lon, name, kind, town, brand, other names] from pois-*.opl (also used per country by region.py).
    lang = config/countries.json "translit" of the country (Z-028). Other names (F-0713, Z-028): the original name in
    another script first, then name:cs / name:en when they differ – joined by " | ", found by search, shown by new apps."""
    tmp = os.path.join(tmp_dir, "pois.tmp.json")
    build_points(sorted(glob.glob(os.path.join(work, "pois-*.opl"))), tmp,
                 lambda t: poi_kind(t) is not None and (bool(t.get("name")) or t.get("amenity") == "motorcycle_parking")
                 and not (t.get("amenity") == "parking" and not t.get("name")))
    with open(tmp, encoding="utf-8") as f:
        elements = json.load(f)["elements"]
    os.remove(tmp)
    rows = []
    for e in elements:
        lat = e["lat"] if "lat" in e else e["center"]["lat"]
        lon = e["lon"] if "lon" in e else e["center"]["lon"]
        tags = e["tags"]
        kind = poi_kind(tags)
        if kind == "fuel":
            name, original = fuel_name(tags), ""
        elif tags.get("name"):
            name, original = latin_name(tags, lang)
        else:
            name, original = tags.get("brand") or "Parkování motorek", ""
        town = tags.get("addr:city") or tags.get("addr:place") or ""
        town_original = ""
        if town and not translit.is_latin(town):
            latin_town = translit.official(town, lang)
            if latin_town != town and translit.is_latin(latin_town):
                town, town_original = latin_town, town
        others = []
        for other in (original, tags.get("name:cs"), tags.get("name:en"), town_original):
            if other and other != name and other not in others:
                others.append(other)
        # 8th field (N6b): the OSM place type, only between the steps of the build (pois.json.gz) – the European
        # index of towns (write_places) leaves out hamlets by it. Published rows keep their fields (write_pois).
        rows.append([round(lat, 5), round(lon, 5), name, kind, town, tags.get("brand", ""), " | ".join(others),
                     tags.get("place", "")])
    return rows

# --- European index of towns (N6b, F-0821): every town of every country, found by name wherever the rider is ---
INDEX_PLACES = ("city", "town", "village", "suburb")  # no hamlets (Julien 10. 12., plan N6b R1: 3x bigger)

def place_index_rows(rows_by_country):
    """Rows [lat, lon, name, kind, town, other names, country] of the towns of all countries. A country built before
    N6b (rows without the place type) gives only its cities, so a kept old build does not bring in hamlets.
    The same place in two countries' extracts (border) is kept once."""
    out, seen = [], set()
    for cc in sorted(rows_by_country):
        rows = rows_by_country[cc]
        typed = any(len(r) > 7 for r in rows)
        for r in rows:
            if r[3] not in ("city", "village"):
                continue
            wanted = (len(r) > 7 and r[7] in INDEX_PLACES) if typed else r[3] == "city"
            if not wanted:
                continue
            key = (r[2], round(r[0], 3), round(r[1], 3))
            if key in seen:
                continue
            seen.add(key)
            out.append([r[0], r[1], r[2], r[3], r[4], r[6] if len(r) > 6 else "", cc])
    return out

def write_places(rows_by_country, out_dir):
    """v1/places/<letter>.bin: the index by the first letter of each word of the name and the other names (search
    key of config/translit.json, as pois/n). Older apps never ask for it. Returns (places, files, bytes)."""
    by_letter = defaultdict(list)
    rows = place_index_rows(rows_by_country)
    for row in rows:
        letters = set()
        for text in [row[2], *row[5].split(" | ")]:
            letters.update(w[0] for w in translit.normalize(text).split())
        for letter in letters:
            by_letter[letter].append(row)
    folder = os.path.join(out_dir, "places")
    os.makedirs(folder, exist_ok=True)
    size = 0
    for letter, part in by_letter.items():
        path = os.path.join(folder, f"{letter}.bin")
        write_bin(path, part)
        size += os.path.getsize(path)
    return len(rows), len(by_letter), size

def write_pois(rows, out_dir, name_dir=("pois", "n"), tiles=True):
    """Name index (name_dir/<2 letters>.bin) and, with tiles, pois/t/<x>_<y>.bin. Files keep 5 fields, plus a 6th
    (other names) when the row has them – older apps read only the first 5."""
    by_name, by_tile = defaultdict(list), defaultdict(list)
    for row in rows:
        lat, lon, name = row[0], row[1], row[2]
        brand = row[5] if len(row) > 5 else ""
        others = row[6] if len(row) > 6 else ""
        short = row[:5] + ([others] if others else [])
        if name_dir:
            for key in search_keys([name + " " + brand, *others.split(" | ")], 2):
                by_name[key].append(short)
        if tiles:
            by_tile[(math.floor(lon / TILE_LON), math.floor(lat / TILE_LAT))].append(short)
    if name_dir:
        os.makedirs(os.path.join(out_dir, *name_dir), exist_ok=True)
    for key, part in by_name.items():
        write_bin(os.path.join(out_dir, *name_dir, f"{key}.bin"), part)
    if tiles:
        os.makedirs(os.path.join(out_dir, "pois", "t"), exist_ok=True)
        for (x, y), part in by_tile.items():
            write_bin(os.path.join(out_dir, "pois", "t", f"{x}_{y}.bin"), part)

def main(work, site):
    out = os.path.join(site, "v1")
    os.makedirs(out, exist_ok=True)
    extract_urban(work)
    extract_city_limits(work)
    signs = load_city_limits(work)  # before the built-up area: F-0618
    print("Značky obcí: %d" % signs)
    URBAN_CELLS.update(build_urban_cells(work))
    print("Zástavba: %d buněk" % len(URBAN_CELLS))
    roads, tiles = build_roads(sorted(glob.glob(os.path.join(work, "roads-*.opl"))), out)
    print("Limity: %s" % LIMIT_STATS)
    if LIMIT_STATS["none"] > 0.05 * max(1, sum(LIMIT_STATS.values())):
        print("::warning::Víc než 5 % úseků silnic nemá limit – zkontroluj zástavbu (urbanCells) a značky obcí.")
    cams = build_points(sorted(glob.glob(os.path.join(work, "cams-*.opl"))), os.path.join(out, "radars.json"),
                        lambda t: t.get("highway") == "speed_camera")
    fuel = build_points(sorted(glob.glob(os.path.join(work, "fuel-*.opl"))), os.path.join(out, "fuel.json"), is_fuel_station)
    extract_sights(work)
    # Not critical: without sights "Překvap mě" uses its built-in list, so a failure does not stop the deploy.
    sights = build_sights(work, os.path.join(out, "sights.json"))
    # Not critical either: without the catalogue the app searches addresses and Mapbox as before.
    try:
        extract_pois(work)
        pois = build_pois(work, out)
    except Exception as error:
        print("Katalog míst selhal:", error)
        pois = 0
    print("Katalog míst: %d" % pois)
    # Adresy ČR z RÚIAN (ČÚZK, CC BY 4.0): smí se ukládat do oblíbených, fungují bez signálu. Není kritické.
    addresses, address_files = 0, 0
    try:
        import ruian
        addresses, address_files, address_source = ruian.build_addresses(work, out)
        print("Adresy RÚIAN: %d bodů, %d souborů (%s)" % (addresses, address_files, address_source))
    except Exception as error:
        print("::warning::Adresy RÚIAN selhaly:", error)
    # Přepínač poskytovatele tras pro aplikace (config/app.json → v1/config.json), viz RoutingConfig v aplikacích.
    try:
        import shutil
        shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "app.json"), os.path.join(out, "config.json"))
    except Exception as error:
        print("::warning::config.json chybí:", error)
    # Vlastní styl mapy pro MapLibre (den/noc), v1/style/*.json, viz map_style.py.
    try:
        import map_style
        map_style.main(out)
    except Exception as error:
        print("::warning::Styl mapy selhal:", error)
    # Vlastní vrstva mapy: zatáčkovité silnice (2 úrovně) a naše místa, v1/moto/{z}/{x}/{y}.pbf, viz moto_tiles.py.
    moto = {}
    try:
        import moto_tiles
        moto = moto_tiles.main(work, out)
    except Exception as error:
        print("::warning::Vrstva zatáček selhala:", error)
    # Uzavírky z oficiálních zdrojů (zatím Německo). Měsíčně jen na zkoušku, ostrý provoz poběží častěji na serveru.
    try:
        import closures
        closures.main(out)
    except Exception as error:
        print("::warning::Uzavírky selhaly:", error)
    meta = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "roads": roads, "tiles": tiles,
            "speedCameras": cams, "fuelStations": fuel, "sights": sights, "urbanCells": len(URBAN_CELLS), "citySigns": signs, "pois": pois, "addresses": addresses, "addressFiles": address_files,
            "limits": dict(LIMIT_STATS, noneShare=round(LIMIT_STATS["none"] / max(1, sum(LIMIT_STATS.values())), 4)), "license": "© OpenStreetMap contributors, ODbL 1.0", "addressLicense": "RÚIAN © ČÚZK, CC BY 4.0", "mapLayer": moto}
    with open(os.path.join(out, "meta.json"), "w") as f:
        json.dump(meta, f, indent=1)
    with open(os.path.join(site, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>MotoCesta data</title>"
                "<p>Data pro aplikaci MotoCesta z OpenStreetMap (ČR + SK). "
                "© <a href='https://www.openstreetmap.org/copyright'>přispěvatelé OpenStreetMap</a>, ODbL.</p>"
                f"<pre>{json.dumps(meta, indent=1, ensure_ascii=False)}</pre>")
    print(json.dumps(meta, indent=1))
    if roads == 0 or cams == 0 or fuel == 0:
        sys.exit("Některá data chybí – nasazení zastaveno.")

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
