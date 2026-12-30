#!/usr/bin/env python3
"""Small tests of speed limit parsing (python3 -m unittest discover -s scripts -p 'test_*.py')."""
import array
import json
import math
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build  # noqa: E402


class SpeedLimitTest(unittest.TestCase):
    def setUp(self):
        build.set_country("cz")

    def limit(self, kind="residential", **tags):
        return build.speed_limit({k.replace("_", ":"): v for k, v in tags.items()}, kind)

    def test_number(self):
        self.assertEqual(self.limit(maxspeed="40"), 40)
        self.assertEqual(self.limit(maxspeed="30 mph"), 48)

    def test_zone_limits_f0510(self):
        self.assertEqual(self.limit(maxspeed="CZ:zone30"), 30)
        self.assertEqual(self.limit(maxspeed="DE:zone:30"), 30)
        self.assertEqual(self.limit(maxspeed="DE:30"), 30)
        self.assertEqual(self.limit(zone_maxspeed="DE:30"), 30)
        self.assertEqual(self.limit(zone_maxspeed="CZ:20"), 20)

    def test_not_a_zone_limit(self):
        self.assertIsNone(self.limit(source_maxspeed="survey:2020"))
        self.assertIsNone(self.limit(source_maxspeed="mapillary:12345"))
        self.assertIsNone(self.limit(zone_maxspeed="DE:0"))
        self.assertEqual(self.limit(zone_maxspeed="BE-VLG:30"), 30)

    def test_legal_types_unchanged(self):
        rules = build.RULES
        self.assertEqual(self.limit(maxspeed="CZ:urban"), rules.get("urban"))
        self.assertEqual(self.limit(maxspeed="CZ:rural"), rules.get("rural"))
        self.assertEqual(self.limit(zone_traffic="CZ:urban"), rules.get("urban"))
        self.assertEqual(self.limit(maxspeed="CZ:motorway"), rules.get("motorway"))
        self.assertEqual(self.limit(maxspeed="CZ:living_street"), 20)
        self.assertIsNone(self.limit(maxspeed="none"))

    def test_posted_limit_wins_over_zone(self):
        self.assertEqual(self.limit(maxspeed="50", zone_maxspeed="CZ:30"), 50)



class SlovakiaMotorroadTest(unittest.TestCase):
    """F-0698: SK 130 only on diaľnica / rýchlostná cesta (highway=motorway); other motorroads 90 (8/2009 § 16 ods. 3)."""
    def setUp(self):
        build.set_country("sk")

    def tearDown(self):
        build.set_country("cz")

    def test_motorroad_without_sign_is_90(self):
        self.assertEqual(build.implied_limit({"motorroad": "yes"}, "trunk", False), 90)
        self.assertEqual(build.implied_limit({"motorroad": "yes"}, "primary", False), 90)
        self.assertEqual(build.speed_limit({"maxspeed": "SK:motorroad"}, "trunk"), 90)

    def test_motorway_and_posted_limit_unchanged(self):
        self.assertEqual(build.implied_limit({}, "motorway", False), 130)
        self.assertEqual(build.speed_limit({"maxspeed": "SK:motorway"}, "motorway"), 130)
        self.assertEqual(build.speed_limit({"motorroad": "yes", "maxspeed": "100"}, "trunk"), 100)


class HomeCountriesTest(unittest.TestCase):
    """F-0688: without CZ or SK the deploy stops."""
    def setUp(self):
        import merge
        self.check = merge.home_missing
        self.ok = {"roads": 10, "fuel": 5, "cams": 3}

    def test_both_present(self):
        self.assertEqual(self.check({"cz": self.ok, "sk": self.ok}, ["at", "cz", "sk"]), [])

    def test_country_missing(self):
        problems = self.check({"cz": self.ok}, ["at", "cz"])
        self.assertTrue(any("SK" in p for p in problems))

    def test_country_empty(self):
        self.assertTrue(self.check({"cz": dict(self.ok, roads=0), "sk": self.ok}, ["cz", "sk"]))

    def test_no_cameras_anywhere(self):
        self.assertTrue(self.check({"cz": dict(self.ok, cams=0), "sk": dict(self.ok, cams=0)}, ["cz", "sk"]))

    def test_slovakia_without_cameras_is_fine(self):
        self.assertEqual(self.check({"cz": self.ok, "sk": dict(self.ok, cams=0)}, ["cz", "sk"]), [])

class RadarInfoTest(unittest.TestCase):
    """F-0716: the camera files say how old the data are and their license."""
    OLD, NEW = "2026-12-13T21:20:55Z", "2026-12-20T21:20:55Z"

    def info(self, countries, **dates):
        import merge
        return merge.radar_info({cc: {"osmTimestamp": d} if d else {} for cc, d in dates.items()}, countries)

    def test_one_country(self):
        self.assertEqual(self.info(["at"], at=self.NEW),
                         {"osmTimestamp": self.NEW, "license": "© OpenStreetMap contributors, ODbL 1.0"})

    def test_home_takes_the_older(self):
        self.assertEqual(self.info(["cz", "sk"], cz=self.NEW, sk=self.OLD)["osmTimestamp"], self.OLD)

    def test_unknown_date_is_left_out(self):  # a build kept from before F-0716 has no date
        self.assertEqual(list(self.info(["cz", "sk"], cz=self.NEW, sk=None)), ["license"])
        self.assertEqual(list(self.info(["at"], at=None)), ["license"])
        self.assertEqual(list(self.info([])), ["license"])


class RoadOrderTest(unittest.TestCase):
    """F-0523: on a border tile the home version (CZ, SK) is written last, so it wins; the rest is fixed."""
    def test_home_last(self):
        import merge
        paths = [f"p/{cc}/roads/1_2.bin" for cc in ("sk", "de", "cz", "at", "pl")]
        self.assertEqual([p.split("/")[1] for p in merge.road_order(paths)], ["at", "de", "pl", "cz", "sk"])


class DirectionLimitTest(unittest.TestCase):
    """F-0615: different limits per direction – the lower one; a one-way road only its own direction."""
    def setUp(self):
        build.set_country("cz")

    def limit(self, kind="secondary", **tags):
        return build.speed_limit({k.replace("_", ":"): v for k, v in tags.items()}, kind)

    def test_lower_of_two(self):
        self.assertEqual(self.limit(maxspeed_forward="70", maxspeed_backward="50"), 50)
        self.assertEqual(self.limit(maxspeed_forward="50", maxspeed_backward="90"), 50)

    def test_one_side_or_same(self):
        self.assertEqual(self.limit(maxspeed_forward="70"), 70)
        self.assertEqual(self.limit(maxspeed_forward="60", maxspeed_backward="60"), 60)

    def test_oneway_own_direction(self):
        self.assertEqual(self.limit(oneway="yes", maxspeed_forward="70", maxspeed_backward="50"), 70)
        self.assertEqual(self.limit(oneway="-1", maxspeed_forward="70", maxspeed_backward="50"), 50)

    def test_none_on_one_side(self):
        self.assertEqual(self.limit(kind="trunk", maxspeed_forward="none", maxspeed_backward="120"), 120)

    def test_posted_limit_wins(self):
        self.assertEqual(self.limit(maxspeed="80", maxspeed_forward="50", maxspeed_backward="70"), 80)

class BorderRoadTest(unittest.TestCase):
    """F-0523: the home version replaces a foreign version of the same road even when cut into other pieces."""
    def test_home_replaces_foreign_pieces(self):
        import shutil
        import tempfile
        import merge
        parts, out = tempfile.mkdtemp(), tempfile.mkdtemp()
        try:
            for cc in ("de", "cz"):
                os.makedirs(os.path.join(parts, cc, "roads"))
            road = {"lats": [0, 0, 0, 0], "lons": [0, 0, 0, 0], "kind": "secondary", "oneway": 0}
            de = [dict(road, id=7, nodes=[1, 2, 3, 4], limit=100),        # whole way, German rules
                  dict(road, id=8, nodes=[4, 5], limit=100)]               # joining road, only abroad
            cz = [dict(road, id=700, nodes=[1, 2], limit=50),              # same way split at a village
                  dict(road, id=701, nodes=[2, 3, 4], limit=90)]
            build.write_bin(os.path.join(parts, "de", "roads", "1_1.bin"), de)
            build.write_bin(os.path.join(parts, "cz", "roads", "1_1.bin"), cz)
            merge.merge_roads(parts, out)
            ids = sorted(r["id"] for r in merge.inflate(os.path.join(out, "roads", "1_1.bin")))
            self.assertEqual(ids, [8, 700, 701])
        finally:
            shutil.rmtree(parts)
            shutil.rmtree(out)

class CountryLimitTableTest(unittest.TestCase):
    """F-0718: legal default limit per country and road type, for roads without a posted limit.
    Adding a country (Balkans, B2) = adding a row here, with the law and paragraph checked in its official text.
    Columns: urban, rural, rural_dual (one carriageway of a divided primary/trunk), link (slip road of a divided
    trunk), motorroad_single / motorroad_dual (motorroad=yes, two-way / one carriageway of a divided road),
    motorway, roundabout (junction=roundabout on a primary with 2 lanes, F-0755: not a divided road). None = no general limit (the app shows no sign)."""
    COLUMNS = ("urban", "rural", "rural_dual", "link", "motorroad_single", "motorroad_dual", "motorway", "roundabout")
    TABLE = {
        "cz": (50, 90, 90, 90, 110, 110, 130, 90),     # 361/2000 Sb. § 18 odst. 3, 4
        "sk": (50, 90, 90, 90, 90, 90, 130, 90),       # 8/2009 Z. z. § 16 ods. 2, 4 (130 only on diaľnica)
        "pl": (50, 90, 100, 90, 100, 120, 140, 90),    # Prawo o ruchu drogowym art. 20 ust. 1, ust. 3 pkt 1
        "de": (50, 100, 100, 100, 100, 100, None, 100),  # StVO § 3 Abs. 3 (Autobahn: no general limit)
        "at": (50, 100, 100, 100, 100, 100, 130, 100),  # StVO 1960 § 20 Abs. 2
        "hu": (50, 90, 90, 90, 110, 110, 130, 90),     # KRESZ § 26
        "si": (50, 90, 90, 90, 90, 90, 130, 90),       # ZPrCP čl. 46 odst. 3 (110 only hitra cesta = ref H, F-0761)
        "hr": (50, 90, 90, 90, 110, 110, 130, 90),     # ZSPC čl. 53 odst. 1, čl. 54 odst. 1
        "ch": (50, 80, 80, 80, 100, 100, 120, 80),     # VRV Art. 4a
        "li": (50, 80, 80, 80, 80, 80, 80, 80),        # VRV (LI) Art. 4a
        "it": (50, 90, 90, 90, 90, 110, 130, 90),     # CdS art. 142 c. 1, art. 2 c. 3 B (110 only signed = motorroad, F-0758)
        "fr": (50, 80, 110, 80, 80, 110, 130, 80),    # Code de la route R413-2
        "es": (30, 90, 90, 90, 90, 120, 120, 90),     # RGC art. 48.1 a), art. 50.1
        "pt": (50, 90, 90, 90, 100, 100, 120, 90),     # Código da Estrada art. 27
        "be": (50, None, None, None, None, 120, 120, None),  # Code de la route art. 11 (outside towns: by region)
        "nl": (50, 80, 80, 80, 100, 100, 100, 80),     # RVV 1990 art. 20, 21
        "lu": (50, 90, 90, 90, 90, 90, 130, 90),       # Code de la route art. 139
        "ad": (50, 60, 90, 90, 90, 90, None, 90),      # Llei 12/2021 art. 8 (CG = trunk/primary 90, CS 60; no motorways)
    }
    # Belgium outside towns by region (Justel art. 11 per region): rural, motorroad_single.
    BE_REGIONS = {"BE-VLG": (70, 70), "BE-WAL": (90, 90), "BE-BRU": (70, 70)}  # BRU: art. 11.2 2° b) (F-0757)
    WET = {"it": {130: 110, 110: 90}, "fr": {130: 110, 110: 100, 90: 80}, "lu": {130: 110}}

    def tearDown(self):
        build.set_country("cz")

    @staticmethod
    def row(urban=False, lat=None, lon=None):
        f = build.implied_limit
        return (
            f({}, "secondary", True, lat, lon),
            f({}, "secondary", urban, lat, lon),
            f({"oneway": "yes", "lanes": "2"}, "primary", urban, lat, lon),
            f({"oneway": "yes"}, "trunk_link", urban, lat, lon),
            f({"motorroad": "yes"}, "trunk", urban, lat, lon),
            f({"motorroad": "yes", "oneway": "yes", "lanes": "2"}, "trunk", urban, lat, lon),
            f({}, "motorway", urban, lat, lon),
            f({"junction": "roundabout", "lanes": "2"}, "primary", urban, lat, lon),
        )

    def test_every_country_with_limits_has_a_row(self):
        import json
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "countries.json")
        with open(path, encoding="utf-8") as f:
            countries = {c["id"] for c in json.load(f)["countries"] if c.get("limits")}
        self.assertEqual(countries, set(self.TABLE))

    def test_table(self):
        for cc, expected in self.TABLE.items():
            with self.subTest(country=cc):
                build.set_country(cc)
                self.assertEqual(dict(zip(self.COLUMNS, self.row())), dict(zip(self.COLUMNS, expected)))

    def test_living_street_and_wide_urban_street(self):
        build.set_country("es")
        self.assertEqual(build.implied_limit({"lanes": "4"}, "primary", True), 50)   # RGC art. 50.1 c)
        self.assertEqual(build.implied_limit({}, "living_street", False), 20)

    def test_polish_divided_road_needs_two_lanes_f0708(self):
        build.set_country("pl")
        self.assertEqual(build.implied_limit({"oneway": "yes"}, "primary", False), 90)
        self.assertEqual(build.implied_limit({"oneway": "yes", "lanes": "1"}, "trunk", False), 90)
        self.assertEqual(build.implied_limit({"oneway": "yes", "lanes": "2"}, "trunk", False), 100)

    def test_roundabout_is_not_a_divided_road_f0755(self):
        build.set_country("pl")
        self.assertEqual(build.implied_limit({"junction": "roundabout", "motorroad": "yes", "lanes": "2"}, "trunk", False), 100)
        build.set_country("fr")
        self.assertEqual(build.implied_limit({"junction": "circular", "oneway": "yes"}, "trunk", False), 80)
        self.assertEqual(build.implied_limit({"junction": "roundabout", "motorroad": "yes"}, "trunk", False), 80)

    def test_french_two_lanes_in_one_direction_f0759(self):
        build.set_country("fr")
        f = build.implied_limit
        self.assertEqual(f({"lanes": "3", "lanes:forward": "2", "lanes:backward": "1"}, "primary", False), 90)
        self.assertEqual(f({"lanes": "4", "lanes:forward": "2", "lanes:backward": "2"}, "secondary", False), 90)
        self.assertEqual(f({"lanes": "4"}, "secondary", False), 90)
        self.assertEqual(f({"lanes": "3"}, "primary", False), 80)  # directions unknown (may be a turn lane)
        self.assertEqual(f({"lanes": "3", "lanes:forward": "1", "lanes:backward": "1"}, "primary", False), 80)
        self.assertEqual(f({"lanes": "4", "lanes:both_ways": "1"}, "primary", False), 80)  # centre turn lane
        self.assertEqual(f({"oneway": "yes", "lanes": "2;3"}, "secondary", False), 90)
        self.assertEqual(f({"oneway": "yes", "lanes": "2"}, "secondary", False), 90)
        self.assertEqual(f({"lanes": "2"}, "primary", False), 80)
        self.assertEqual(f({"motorroad": "yes", "lanes": "4"}, "trunk", False), 90)   # two-way, not divided
        self.assertEqual(f({"oneway": "yes", "lanes": "2"}, "primary", False), 110)   # divided road wins
        self.assertEqual(f({"junction": "roundabout", "lanes": "2"}, "primary", False), 80)
        self.assertEqual(f({"oneway": "yes", "lanes": "2"}, "primary_link", False), 80)
        self.assertEqual(f({"lanes": "4"}, "primary", True), 50)
        self.assertEqual(build.conditional_limits({}, 90), {"wet": 80})
        build.set_country("it")  # other countries unchanged
        self.assertEqual(f({"lanes": "3"}, "primary", False), 90)
        build.set_country("cz")
        self.assertEqual(f({"lanes": "4"}, "primary", False), 90)

    def test_slovenian_expressway_only_by_ref_f0761(self):
        build.set_country("si")
        f = build.implied_limit
        self.assertEqual(f({"motorroad": "yes", "ref": "H4"}, "trunk", False), 110)
        self.assertEqual(f({"motorroad": "yes", "ref": "111"}, "trunk", False), 90)
        self.assertEqual(f({"motorroad": "yes", "ref": "E61;H5"}, "trunk", False), 110)
        self.assertEqual(f({"motorroad": "yes"}, "trunk_link", False), 90)
        build.set_country("hr")  # HR: brza cesta and roads for motor vehicles both 110 (ZSPC čl. 54)
        self.assertEqual(f({"motorroad": "yes", "ref": "D1"}, "trunk", False), 110)

    def test_divided_motorroad_of_another_class_f0762(self):
        f = build.implied_limit
        build.set_country("fr")
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes", "lanes": "2"}, "secondary", False), 110)
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes", "lanes": "1"}, "secondary", False), 80)
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes", "lanes": "2;1"}, "secondary", False), 110)
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes"}, "tertiary", False), 80)
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes", "lanes": "2"}, "secondary_link", False), 80)
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes", "lanes": "2"}, "secondary", True), 50)
        build.set_country("it")
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes", "lanes": "2"}, "secondary", False), 110)
        build.set_country("pl")
        self.assertEqual(f({"motorroad": "yes", "oneway": "yes", "lanes": "2"}, "secondary", False), 120)

    def test_single_carriageway_motorroad_f0709(self):
        build.set_country("it")
        self.assertEqual(build.implied_limit({"motorroad": "yes", "lanes": "4"}, "trunk", False), 90)  # two-way, not divided
        self.assertEqual(build.implied_limit({"motorroad": "yes", "oneway": "yes", "lanes": "1"}, "trunk", False), 110)
        self.assertEqual(build.implied_limit({"motorroad": "yes", "oneway": "yes"}, "trunk_link", False), 90)
        build.set_country("cz")  # CZ: 110 also without divided carriageways (361/2000 Sb. § 18 odst. 3)
        self.assertEqual(build.implied_limit({"motorroad": "yes"}, "trunk", False), 110)

    def test_motorway_in_town_only_when_tagged_f0707(self):
        build.set_country("cz")
        self.assertEqual(build.speed_limit({"zone:traffic": "CZ:urban"}, "motorway"), 80)
        self.assertEqual(build.speed_limit({"maxspeed:type": "CZ:urban", "motorroad": "yes"}, "trunk"), 80)
        self.assertEqual(build.speed_limit({"zone:traffic": "CZ:urban"}, "primary"), 50)
        self.assertEqual(build.implied_limit({}, "motorway", True), 130)  # built-up area nearby is not a town sign
        # F-0760: a motorroad in a built-up area (town not tagged) 80, not 50; SK keeps 50
        self.assertEqual(build.implied_limit({"motorroad": "yes"}, "trunk", True), 80)
        self.assertEqual(build.implied_limit({"motorroad": "yes", "oneway": "yes"}, "trunk_link", True), 80)
        self.assertEqual(build.implied_limit({}, "trunk", True), 50)
        build.set_country("sk")  # SK: in a town 50 on every road (8/2009 Z. z. § 16 ods. 4)
        self.assertEqual(build.speed_limit({"zone:traffic": "SK:urban"}, "motorway"), 50)
        self.assertEqual(build.implied_limit({"motorroad": "yes"}, "trunk", True), 50)

    def test_andorra_secondary_roads_f0719(self):
        build.set_country("ad")
        self.assertEqual(build.implied_limit({}, "tertiary", False), 60)
        self.assertEqual(build.implied_limit({}, "primary", False), 90)
        self.assertEqual(build.implied_limit({}, "primary", True), 50)

    def test_belgian_regions(self):
        build.set_country("be")
        for code, (rural, motorroad) in self.BE_REGIONS.items():
            with self.subTest(region=code):
                build.REGION_CELLS.clear()
                build.REGION_CELLS[(0, 0)] = code
                self.assertEqual(build.implied_limit({}, "secondary", False, 0.001, 0.001), rural)
                self.assertEqual(build.implied_limit({"motorroad": "yes"}, "trunk", False, 0.001, 0.001), motorroad)
        build.REGION_CELLS.clear()
        build.REGION_CELLS[(0, 0)] = "BE-BRU"
        self.assertEqual(build.implied_limit({}, "secondary", True, 0.001, 0.001), 30)

    def test_region_in_tag_f0710(self):
        build.set_country("be")
        self.assertEqual(build.speed_limit({"maxspeed": "BE-BRU:urban"}, "residential"), 30)
        self.assertEqual(build.speed_limit({"maxspeed:type": "BE-VLG:rural"}, "secondary"), 70)
        self.assertEqual(build.speed_limit({"zone:traffic": "BE-WAL:rural"}, "secondary"), 90)
        self.assertEqual(build.speed_limit({"maxspeed": "BE:urban"}, "residential"), 50)
        build.set_country("cz")  # a foreign region tag at a border is read by its own country's rules
        self.assertEqual(build.speed_limit({"maxspeed": "BE-BRU:urban"}, "residential"), 30)
        self.assertEqual(build.speed_limit({"maxspeed": "CZ:urban"}, "residential"), 50)

    def test_variable_signs_give_no_limit_f0717(self):
        import shutil
        import tempfile
        import merge
        build.set_country("at")
        self.assertIsNone(build.speed_limit({"maxspeed": "signals"}, "motorway"))
        self.assertIsNone(build.speed_limit({"maxspeed": "variable"}, "trunk"))
        self.assertEqual(build.speed_limit({"maxspeed:forward": "signals", "maxspeed:backward": "100"}, "trunk"), 100)
        # F-0756: variable signs also in maxspeed:type and in value lists
        self.assertIsNone(build.speed_limit({"maxspeed": "signals;130"}, "motorway"))
        self.assertIsNone(build.speed_limit({"maxspeed": "30 mph;signals"}, "primary"))
        self.assertTrue(build.variable_signs({"maxspeed:type": "signals"}))
        self.assertTrue(build.variable_signs({"maxspeed": "signals;130"}))
        self.assertEqual(build.speed_limit({"maxspeed": "100", "maxspeed:type": "signals"}, "trunk"), 100)
        work = tempfile.mkdtemp()
        try:
            opl = os.path.join(work, "roads.opl")
            with open(opl, "w", encoding="utf-8") as f:
                f.write("w1 v1 Thighway=motorway,maxspeed=signals Nn1x16.0y48.0,n2x16.01y48.0\n")
                f.write("w2 v1 Thighway=motorway Nn3x16.0y48.01,n4x16.01y48.01\n")
                f.write("w3 v1 Thighway=motorway,maxspeed:type=signals Nn5x16.0y48.02,n6x16.01y48.02\n")
            build.URBAN_CELLS.add((0, 0))  # far away; the build only needs some built-up cells
            build.build_roads([opl], work)
            roads = {}
            for path in os.listdir(os.path.join(work, "roads")):
                roads.update({r["id"]: r["limit"] for r in merge.inflate(os.path.join(work, "roads", path))})
            self.assertEqual(roads, {1: None, 2: 130, 3: None})
        finally:
            build.URBAN_CELLS.clear()
            shutil.rmtree(work)

    def test_wet_road(self):
        for cc, table in self.WET.items():
            build.set_country(cc)
            for dry, wet in table.items():
                self.assertEqual(build.conditional_limits({}, dry), {"wet": wet})
        build.set_country("cz")
        self.assertEqual(build.conditional_limits({}, 130), {})



class TranslitTest(unittest.TestCase):
    """F-0713: one letter table for the data and both apps (config/translit.json)."""

    def test_table(self):
        import translit
        for letter, latin in translit.LETTERS.items():
            self.assertEqual(len(letter), 1, letter)
            self.assertEqual(letter, letter.lower(), letter)
            self.assertRegex(latin, r"^[a-z]*$", letter)

    def test_cases(self):
        import json
        import translit
        with open(translit._PATH, encoding="utf-8") as f:
            cases = json.load(f)["tests"]
        self.assertGreaterEqual(len(cases), 10)
        for text, key in cases:
            self.assertEqual(translit.normalize(text), key, text)

    def test_official(self):
        """Z-028: Latin as on road signs (ELOT 743, BG 2009, Serbian and Macedonian Latin), same cases in the apps."""
        import translit
        cases = translit._TABLE["officialTests"]
        for lang in ("el", "bg", "sr", "mk"):
            self.assertGreaterEqual(sum(1 for c in cases if c[0] == lang), 15, lang)
        for lang, text, latin in cases:
            self.assertEqual(translit.official(text, lang), latin, text)

    def test_official_without_rules(self):
        import translit
        self.assertEqual(translit.official("Ниш", None), "Ниш")
        self.assertEqual(translit.official("Ниш", "xx"), "Ниш")
        self.assertTrue(translit.is_latin("Kraków 2"))
        self.assertFalse(translit.is_latin("Ниш"))

    def test_search_rows_f0713(self):
        """F-0713, Z-028: names in another script in Latin (official, sr-Latn, name:en), originals as other names,
        file keys by the new and the old key; Latin names unchanged."""
        import shutil
        import tempfile
        import merge
        import osm_addresses
        work = tempfile.mkdtemp()
        try:
            with open(os.path.join(work, "pois-xx.opl"), "w", encoding="utf-8") as f:
                f.write("n1 v1 Tplace=town,name=Ниш x21.9 y43.3\n")
                f.write("n2 v1 Tplace=village,name=Аранђеловац,name:sr-Latn=Aranđelovac x20.5 y44.3\n")
                f.write("n3 v1 Tplace=city,name=Łódź,name:cs=Lodž x19.4 y51.7\n")
                f.write("n4 v1 Tamenity=restaurant,name=Θέρμη,addr:city=Θεσσαλονίκη x22.9 y40.6\n")
            rows = {r[0]: r for r in build.poi_rows(work, work, "sr")}
            self.assertEqual(rows[43.3][2], "Niš")
            self.assertEqual(rows[43.3][6], "Ниш")
            self.assertEqual(rows[44.3][2], "Aranđelovac")
            self.assertEqual(rows[51.7][2], "Łódź")
            self.assertEqual(rows[51.7][6], "Lodž")
            greek = {r[0]: r for r in build.poi_rows(work, work, "el")}[40.6]
            self.assertEqual(greek[2:7], ["Thermi", "restaurant", "Thessaloniki", "", "Θέρμη | Θεσσαλονίκη"])
            plain = {r[0]: r for r in build.poi_rows(work, work, None)}[43.3]
            self.assertEqual((plain[2], plain[6]), ("Ниш", ""))  # no rules and no Latin tag: as it is
            out = os.path.join(work, "out")
            build.write_pois(list(rows.values()), out, tiles=False)
            keys = set(os.listdir(os.path.join(out, "pois", "n")))
            self.assertTrue({"ni.bin", "lo.bin", "od.bin", "ar.bin", "th.bin"} <= keys, keys)  # od = old key of Łódź
            nis = [r for r in merge.inflate(os.path.join(out, "pois", "n", "ni.bin")) if r[0] == 43.3][0]
            self.assertEqual(nis, [43.3, 21.9, "Niš", "city", "", "Ниш"])
            lodz = [r for r in merge.inflate(os.path.join(out, "pois", "n", "lo.bin")) if r[0] == 51.7][0]
            self.assertEqual(len(lodz), 6)
            with open(os.path.join(work, "addr.opl"), "w", encoding="utf-8") as f:
                f.write("n9 v1 Taddr:housenumber=1,addr:street=Кнеза%20%Милоша,addr:city=Београд x20.46 y44.8\n")
                f.write("n8 v1 Taddr:housenumber=2,addr:street=Łąkowa,addr:city=Kraków x19.9 y50.0\n")
            osm_addresses.build_addresses(os.path.join(work, "addr.opl"), out, "sr")
            files = set(os.listdir(os.path.join(out, "addr")))
            self.assertTrue({"kne.bin", "mil.bin", "lak.bin", "ako.bin"} <= files, files)  # ako = old key of Łąkowa
            street = merge.inflate(os.path.join(out, "addr", "kne.bin"))[0]
            self.assertEqual(street[:2] + street[5:], ["Kneza Miloša", "Beograd", "Кнеза Милоша | Београд"])
        finally:
            shutil.rmtree(work)

    def test_places_index_n6b(self):
        """N6b (F-0821): towns of all countries in v1/places/<letter>.bin, no hamlets, country as 7th field; a country
        built before N6b (no place type) gives only cities; published pois rows keep their fields."""
        import shutil
        import tempfile
        import merge
        work = tempfile.mkdtemp()
        try:
            with open(os.path.join(work, "pois-xx.opl"), "w", encoding="utf-8") as f:
                f.write("n1 v1 Tplace=city,name=Lyon x4.83 y45.76\n")
                f.write("n2 v1 Tplace=hamlet,name=Les%20%Granges x4.9 y45.8\n")
                f.write("n3 v1 Tplace=suburb,name=Croix-Rousse x4.83 y45.77\n")
                f.write("n4 v1 Tamenity=cafe,name=Café%20%Lyon x4.84 y45.75\n")
            fr = build.poi_rows(work, work, None)
            self.assertEqual({r[2]: r[7] for r in fr}["Les Granges"], "hamlet")
            with open(os.path.join(work, "pois-xx.opl"), "w", encoding="utf-8") as f:
                f.write("n5 v1 Tplace=city,name=Београд x20.46 y44.82\n")
                f.write("n6 v1 Tplace=village,name=Ripanj x20.53 y44.64\n")
            rs = build.poi_rows(work, work, "sr")
            old_de = [[48.14, 11.58, "München", "city", "", "", "Mnichov"], [48.2, 11.6, "Kleindorf", "village", "", "", ""]]
            out = os.path.join(work, "out")
            places, files, size = build.write_places({"fr": fr, "rs": rs, "de": old_de, "cz": fr[:1]}, out)
            rows = {r[2]: r for f in os.listdir(os.path.join(out, "places"))
                    for r in merge.inflate(os.path.join(out, "places", f))}
            self.assertEqual(set(rows), {"Lyon", "Croix-Rousse", "Beograd", "Ripanj", "München"})  # no hamlet, café, old village
            self.assertEqual(places, 5)  # Lyon given twice (fr, cz) is kept once
            self.assertEqual(rows["Lyon"], [45.76, 4.83, "Lyon", "city", "", "", "cz"])
            self.assertEqual(rows["Beograd"][5:], ["Београд", "rs"])
            self.assertEqual(rows["München"][5:], ["Mnichov", "de"])
            names = lambda letter: {r[2] for r in merge.inflate(os.path.join(out, "places", f"{letter}.bin"))}
            self.assertIn("Croix-Rousse", names("r"))  # every word
            self.assertIn("München", names("m"))
            self.assertTrue({"Beograd"} <= names("b"))
            build.write_pois(fr, out, tiles=False)
            lyon = [r for r in merge.inflate(os.path.join(out, "pois", "n", "ly.bin")) if r[2] == "Lyon"][0]
            self.assertEqual(lyon, [45.76, 4.83, "Lyon", "city", ""])  # published row without the place type
        finally:
            shutil.rmtree(work)

    def test_legacy_key(self):
        import translit
        self.assertEqual(translit.legacy_normalize("Łódź"), "odz")
        self.assertEqual(translit.legacy_normalize("Maßmannstraße"), "ma mannstra e")


class MapLabelTest(unittest.TestCase):
    """Z-028 / F-0722: original name, Latin below only without a Czech name and when it differs (fields as in the
    OpenFreeMap tiles, read 8. 12. 2026 around Belgrade and Thessaloniki)."""

    @staticmethod
    def evaluate(expr, f):
        if not isinstance(expr, list):
            return expr
        op, args = expr[0], expr[1:]
        ev = lambda e: MapLabelTest.evaluate(e, f)  # noqa: E731
        if op == "get": return f.get(args[0])
        if op == "has": return args[0] in f
        if op == "!": return not ev(args[0])
        if op == "!=": return ev(args[0]) != ev(args[1])
        if op == "all": return all(ev(a) for a in args)
        if op == "coalesce": return next((v for v in map(ev, args) if v is not None), None)
        if op == "concat": return "".join(str(ev(a)) for a in args)
        if op == "to-string": return str(ev(args[0]))
        if op == "case":
            for k in range(0, len(args) - 1, 2):
                if ev(args[k]): return ev(args[k + 1])
            return ev(args[-1])
        if op == "format":
            return [(ev(args[k]), args[k + 1].get("font-scale", 1)) for k in range(0, len(args), 2)]
        raise ValueError(op)

    def test_labels(self):
        import map_style
        style = map_style.build("day")
        layer = next(l for l in style["layers"] if l["id"] == "place-village")["layout"]["text-field"]
        cases = [
            ({"name": "Ковачевац", "name:latin": "Kovacevac"}, [("Ковачевац", 1), ("\n", 1), ("Kovacevac", 0.8)]),
            ({"name": "Θέρμη", "name:latin": "Thermi"}, [("Θέρμη", 1), ("\n", 1), ("Thermi", 0.8)]),
            ({"name": "Θεσσαλονίκη", "name:cs": "Soluň", "name:latin": "Thessaloniki"}, [("Soluň", 1)]),
            ({"name": "Makarska", "name:latin": "Makarska"}, [("Makarska", 1)]),
            ({"name": "Jívová"}, [("Jívová", 1)]),
        ]
        for feature, text in cases:
            self.assertEqual(self.evaluate(layer, feature), text, feature)
        peak = next(l for l in style["layers"] if l["id"] == "peak")["layout"]["text-field"]
        self.assertEqual(self.evaluate(peak, {"name": "Олимп", "name:latin": "Olimp", "ele": 2917})[-1], ("\n2917 m", 1))
        for layer in style["layers"]:
            field = layer.get("layout", {}).get("text-field")
            if isinstance(field, list) and "name:cs" in json.dumps(field):
                self.assertEqual(field[0], "case", layer["id"])  # every name label goes through map_style.label


class BuildingCountriesTest(unittest.TestCase):
    """F-0712: villages by buildings where landuse is missing – the countries come from config/countries.json."""

    def test_from_config(self):
        self.assertEqual(build.BUILDING_COUNTRIES, {"cz": True, "sk": True, "hr": True, "hu": True, "si": True,
                                                    "de": "signs", "at": "signs", "pl": "signs"})
        self.assertEqual(set(build.TOWN_SIGNS), {"de", "at", "pl"})
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "countries.json"), encoding="utf-8") as f:
            countries = {c["id"]: c for c in json.load(f)["countries"]}
        for cc in build.BUILDING_COUNTRIES:
            self.assertTrue(countries[cc].get("limits"), cc)  # buildings only change the default limits


class TownSignTest(unittest.TestCase):
    """F-0618: in DE, AT and PL a village without landuse is known by its buildings, but only at a town sign."""

    def tearDown(self):
        build.CITY_LIMITS.clear()

    def cells(self, cc, sign=None, houses=4, at=(16.0005, 48.0005), landuse=False, also=None):
        """Built-up cells of a row of 6 touching cells with `houses` buildings each, a sign west of it."""
        import shutil
        import tempfile
        work = tempfile.mkdtemp()
        build.CITY_LIMITS.clear()
        try:
            lines = []
            for i in range(6):
                for k in range(houses):
                    x = round(16.0019 + 0.0013 * i + k * 0.0001, 6)
                    lines.append(f"w{i * 100 + k + 1} v1 Tbuilding=yes Nn1x{x}y48.0005,n2x{x}y48.0006,n1x{x}y48.0005\n")
            with open(os.path.join(work, f"buildings-{cc}.json"), "w", encoding="utf-8") as f:
                json.dump(sorted(build._dense_cells(lines)), f)
            if also:  # the same buildings in the file of another country
                shutil.copy(os.path.join(work, f"buildings-{cc}.json"), os.path.join(work, f"buildings-{also}.json"))
            if landuse:
                ring = [[16.0, 48.0], [16.02, 48.0], [16.02, 48.002], [16.0, 48.002], [16.0, 48.0]]
                with open(os.path.join(work, f"urban-{cc}.geojsonseq"), "w", encoding="utf-8") as f:
                    f.write(json.dumps({"geometry": {"type": "Polygon", "coordinates": [ring]}}) + "\n")
            with open(os.path.join(work, f"signs-{cc}.opl"), "w", encoding="utf-8") as f:
                if sign:
                    f.write(f"n1 v1 Ttraffic_sign={sign} x{at[0]} y{at[1]}\n")
            build.load_city_limits(work)
            return build.build_urban_cells(work)
        finally:
            shutil.rmtree(work)

    def test_first_known_corner(self):
        lines = [f"w{k} v1 Tbuilding=yes,name=N%20%Nn5 Nn1,n2x16.0019y48.0005,n3x17.0y49.0\n" for k in range(1, 5)]
        self.assertEqual(build._dense_cells(lines), {(12309, 53333)})
        self.assertEqual(build._dense_cells(["w1 v1 Tbuilding=yes Nn1,n2\n"] * 4), set())  # no position at all

    def test_buildings_need_a_sign(self):
        for cc, codes in (("de", ("city_limit", "DE:310", "DE:311", "DE:310-40")), ("at", ("AT:53.17a", "AT:53.17a;AT:52.10a[30]")),
                          ("pl", ("PL:D-42", "PL:B-33[40];PL:D-42", "PL:D-43"))):
            for code in codes:
                self.assertEqual(len(self.cells(cc, code)), 6, (cc, code))  # the whole village, not only at the sign
            self.assertEqual(self.cells(cc), set())                       # scattered houses, no sign
            self.assertEqual(self.cells(cc, codes[0], houses=3), set())   # a sign alone is no village
            self.assertEqual(self.cells(cc, codes[0], at=(15.99, 48.0005)), set())  # the sign is ~800 m away
        for cc in ("cz", "hu"):
            self.assertEqual(len(self.cells(cc)), 6, cc)  # as before: no sign needed

    def test_codes(self):
        for values, cc, known in (("DE:310", "de", True), ("DE:310", "pl", False), ("DE:3101", "de", False), ("DE:274", "de", False),
                                  ("AT:53.17a", "at", True), ("AT:53.17", "at", False), ("AT:53x17a", "at", False),
                                  ("PL:D-42", "pl", True), ("PL:D-4", "pl", False), ("PL:E-17a", "pl", False),
                                  ("city_limit", "fr", True), ("IS 12a", "cz", True), ("CZ:IS12b", "cz", True)):
            self.assertEqual(build.is_town_sign(values, cc), known, (values, cc))

    def test_limit_in_the_village(self):
        road = SignedTownSplitTest().road("highway=tertiary", [16.002, 16.004, 16.006, 16.04, 16.05]).replace("48.0001", "48.0005")
        with_sign = _build_roads_from([road], self.cells("at", "AT:53.17a"), "at")
        self.assertEqual([with_sign[i]["limit"] for i in sorted(with_sign)], [50, 100])
        without = _build_roads_from([road], self.cells("at") | {(0, 0)}, "at")
        self.assertEqual([r["limit"] for r in without.values()], [100])

    def test_not_on_roads_that_pass_villages(self):
        """A bypass next to the houses of a village known only from buildings keeps its limit; with landuse as before."""
        self.addCleanup(build.SIGN_VILLAGE_CELLS.clear)
        for landuse in (False, True):
            cells = self.cells("de", "DE:310", landuse=landuse)
            for tags, limit in (("highway=trunk,oneway=yes", 100), ("highway=trunk_link", 100), ("highway=primary,motorroad=yes", 100),
                                ("highway=trunk", 50), ("highway=trunk,junction=roundabout", 50), ("highway=primary,oneway=yes", 50)):
                road = SignedTownSplitTest().road(tags, [16.002, 16.004, 16.006]).replace("48.0001", "48.0005")
                limits = {r["limit"] for r in _build_roads_from([road], cells, "de").values()}
                self.assertEqual(limits, {50 if landuse else limit}, (tags, landuse))

    def test_cells_only_at_signs(self):
        self.addCleanup(build.SIGN_VILLAGE_CELLS.clear)
        self.assertEqual(self.cells("at", "AT:53.17a"), build.SIGN_VILLAGE_CELLS)
        self.cells("at", "AT:53.17a", landuse=True)
        self.assertEqual(build.SIGN_VILLAGE_CELLS, set())  # landuse knows them too
        self.cells("at", "AT:53.17a", also="cz")
        self.assertEqual(build.SIGN_VILLAGE_CELLS, set())  # and so does a country with the plain rule
        for cc in ("cz", "hu"):
            self.assertEqual(len(self.cells(cc)), 6)
            self.assertEqual(build.SIGN_VILLAGE_CELLS, set(), cc)


class TownFlagTest(unittest.TestCase):
    """F-0763: every piece of road says whether it is in a built-up area; works with any urban limit (Z4: a country
    with 40 in villages, like Albania, B2)."""

    def test_town(self):
        import shutil
        import tempfile
        import merge
        work = tempfile.mkdtemp()
        try:
            build.RULES.clear()
            build.RULES.update({"urban": 40, "rural": 80, "motorway": 130, "urban_motorway": 80})  # made-up country (AL-like)
            for x in range(12306, 12311):
                build.URBAN_CELLS.add((x, 53333))
            opl = os.path.join(work, "roads.opl")
            with open(opl, "w", encoding="utf-8") as f:
                f.write("w10 v1 Thighway=secondary Nn1x16.0y48.0001,n2x16.002y48.0001,n3x16.01y48.0001,n4x16.02y48.0001\n")
                f.write("w11 v1 Thighway=secondary,maxspeed=50 Nn5x16.0y48.05,n6x16.001y48.0505,n7x16.002y48.05\n")
                f.write("w12 v1 Thighway=tertiary,maxspeed=50 Nn8x16.0y48.0001,n9x16.001y48.0001,n10x16.002y48.0001\n")
                f.write("w13 v1 Thighway=residential Nn11x16.1y48.1,n12x16.101y48.1\n")
                f.write("w14 v1 Thighway=primary,maxspeed=90 Nn13x16.0y48.0001,n14x16.001y48.0001,n15x16.002y48.0001\n")
                f.write("w15 v1 Thighway=primary,motorroad=yes Nn16x16.0y48.0001,n17x16.001y48.0001,n18x16.002y48.0001\n")
                f.write("w16 v1 Thighway=motorway Nn19x16.0y48.0001,n20x16.001y48.0001,n21x16.002y48.0001\n")
            build.build_roads([opl], work)
            roads = {}
            for path in os.listdir(os.path.join(work, "roads")):
                roads.update({r["id"]: (r["limit"], r.get("town")) for r in merge.inflate(os.path.join(work, "roads", path))})
            self.assertEqual(roads[1000], (40, True))    # village part of w10
            self.assertEqual(roads[1001], (80, False))   # outside
            self.assertEqual(roads[11], (50, False))     # signed 50 outside a village (serpentine)
            self.assertEqual(roads[12], (50, True))      # signed 50 in the village
            self.assertEqual(roads[13], (40, True))      # residential street counts as town
            self.assertEqual(roads[14], (90, False))     # 90 through a built-up (retail) area: not a village street
            self.assertEqual(roads[15][1], False)       # motorroad in a town (urban_motorway 80): not a village street
            self.assertEqual(roads[16][1], False)       # motorway never
            for limit, town in roads.values():
                self.assertIsInstance(town, bool)        # JSON true/false (Swift Bool)
        finally:
            build.URBAN_CELLS.clear()
            build.set_country("cz")
            shutil.rmtree(work)


def _build_roads_from(lines, cells, cc="cz"):
    """Builds the roads of the OPL lines with the given built-up cells; returns {id: road}."""
    import shutil
    import tempfile
    import merge
    work = tempfile.mkdtemp()
    try:
        build.set_country(cc)
        build.URBAN_CELLS.update(cells)
        opl = os.path.join(work, "roads.opl")
        with open(opl, "w", encoding="utf-8") as f:
            f.write("".join(line + "\n" for line in lines))
        build.build_roads([opl], work)
        roads = {}
        for path in os.listdir(os.path.join(work, "roads")):
            roads.update({r["id"]: r for r in merge.inflate(os.path.join(work, "roads", path))})
        return roads
    finally:
        build.URBAN_CELLS.clear()
        build.set_country("cz")
        shutil.rmtree(work)


class OneSignTest(unittest.TestCase):
    """F-1316: with one town sign mapped, both ends of the village moved to it and the village was gone (90 not 50)."""
    STEP = 0.0005  # ~37 m; built-up around nodes 10–20 (~370 m) of a straight road

    def setUp(self):
        self.addCleanup(build.CITY_LIMITS.clear)

    def town(self, villages, signs, ways=((0, 40),), reverse=(), classes=None):
        """Nodes in town after the build, for a road of 41 nodes cut into ways at the given nodes."""
        build.CITY_LIMITS.clear()
        for i in signs:  # node, or metres from node 15 as text (12 m beside the road)
            x, y = (16 + i * self.STEP, 48.0001) if not isinstance(i, str) else \
                (16 + 15 * self.STEP + float(i) / (111320 * math.cos(math.radians(48.0001))), 48.0002)
            build.CITY_LIMITS[(math.floor(x / build.SIGN_CELL), math.floor(y / build.SIGN_CELL))].append((x, y))
        lines = []
        for w, (a, b) in enumerate(ways):
            order = range(b, a - 1, -1) if w in reverse else range(a, b + 1)
            nodes = ",".join(f"n{i + 1}x{16 + i * self.STEP:.4f}y48.0001" for i in order)
            lines.append(f"w{w + 1} v1 Thighway={(classes or {}).get(w, 'tertiary')} N{nodes}")
        raw = lambda cells, lon, lat: any(a <= round((lon - 16) / self.STEP) <= b for a, b in villages)
        with mock.patch.object(build, "is_urban", raw):
            roads = _build_roads_from(lines, {(0, 0)})
        parts = {tuple(sorted((a - 1, b - 1))) for r in roads.values() if r["limit"] == 50
                 for a, b in zip(r["nodes"], r["nodes"][1:])}
        self.assertEqual(parts, {tuple(sorted((a - 1, b - 1))) for r in roads.values() if r["town"]
                                 for a, b in zip(r["nodes"], r["nodes"][1:])})
        runs = []
        for a, b in sorted(parts):
            if runs and runs[-1][1] == a:
                runs[-1][1] = b
            else:
                runs.append([a, b])
        return [tuple(run) for run in runs]

    def test_no_sign(self):
        self.assertEqual(self.town([(10, 20)], []), [(10, 21)])

    def test_sign_at_the_entry(self):
        for sign in (8, 10, 12):
            (a, b), = self.town([(10, 20)], [sign])
            self.assertAlmostEqual(a, sign, delta=1, msg=sign)
            self.assertEqual(b, 21, sign)

    def test_sign_at_the_exit(self):
        for sign in (18, 21, 23):
            (a, b), = self.town([(10, 20)], [sign])
            self.assertEqual(a, 10, sign)
            self.assertAlmostEqual(b, sign, delta=1, msg=sign)

    def test_sign_in_the_middle_keeps_a_half(self):
        (a, b), = self.town([(10, 20)], [15])
        self.assertGreaterEqual(b - a, 5)

    def test_two_signs(self):
        (a, b), = self.town([(10, 20)], [8, 23])
        self.assertAlmostEqual(a, 8, delta=1)
        self.assertAlmostEqual(b, 23, delta=1)

    def test_two_villages_close_together(self):
        for sign in (14, 16, 18):
            # the 150 m between them stay town as before F-1316 (the lower limit), nothing of either village is lost
            self.assertEqual(self.town([(6, 14), (19, 28)], [sign]), [(6, 29)], sign)
        # each with its own signs
        first, second = self.town([(6, 14), (19, 28)], [5, 15, 18, 30])
        for got, sign in zip((*first, *second), (5, 15, 18, 30)):
            self.assertAlmostEqual(got, sign, delta=1)

    def test_gap_behind_the_sign_stays_filled(self):
        # houses drawn with a gap right behind the entry sign: town from the sign on, as before F-1316
        self.assertEqual(self.town([(10, 12), (15, 28)], [9]), [(9, 29)])

    def test_village_on_two_ways(self):
        for reverse in ((), (0,), (1,), (0, 1)):
            # cut at the entry sign: the first way is out of town, the village stays on the second one
            (a, b), = self.town([(10, 20)], [10], [(0, 10), (10, 40)], reverse)
            self.assertAlmostEqual(a, 10, delta=1, msg=reverse)
            self.assertAlmostEqual(b, 21, delta=1, msg=reverse)
            # cut inside the village, the sign near the entry
            (a, b), = self.town([(10, 20)], [11], [(0, 13), (13, 40)], reverse)
            self.assertAlmostEqual(a, 11, delta=1, msg=reverse)
            self.assertAlmostEqual(b, 21, delta=1, msg=reverse)
            # a short way in the middle: the road is followed over it
            (a, b), = self.town([(10, 20)], [12], [(0, 12), (12, 14), (14, 40)], reverse)
            self.assertAlmostEqual(a, 12, delta=1, msg=reverse)
            self.assertAlmostEqual(b, 21, delta=1, msg=reverse)

    def test_exit_sign_at_the_cut(self):
        # the village is before the cut, houses drawn 4 nodes behind its exit sign: 50 ends at the sign as before
        for reverse in ((), (0,), (1,), (0, 1)):
            (a, b), = self.town([(2, 20)], [16], [(0, 16), (16, 40)], reverse)
            self.assertAlmostEqual(b, 16, delta=1, msg=reverse)

    def test_crossroads_with_nodes_far_apart(self):
        """The Polish village of F-1316 (51.955, 23.382): D-42 and D-43 at a crossroads, 180 m of the village east of it
        and 380 m west, the last node before the village 250 m further."""
        x = lambda metres: 23.380771 + metres / (111320 * math.cos(math.radians(51.95483)))
        line = lambda *metres: ([x(m) for m in metres], [51.95483] * len(metres))
        build.CITY_LIMITS[(math.floor(x(0) / build.SIGN_CELL), math.floor(51.95483 / build.SIGN_CELL))].append((x(0), 51.95483))
        for turned in (False, True):
            ways = {1: (*line(900, 436, 181, 22, 0), [False, False, True, True, True], [11, 12, 13, 14, 10]),
                    2: (*line(0, -100, -250, -378, -900), [True, True, True, False, False], [10, 21, 22, 23, 24])}
            if turned:
                ways = {w: tuple(part[::-1] for part in way) for w, way in ways.items()}
            ends = build.defaultdict(list)
            for w, (lons, lats, flags, nodes) in ways.items():
                build.add_ends(ends, w, "unclassified", nodes, flags, lons, lats)
            left = 0
            for w, (lons, lats, flags, nodes) in ways.items():
                got = build.snap_to_signs(flags, lons, lats, before=build._beyond(ends, nodes[0], w, "unclassified", flags[0]),
                                          after=build._beyond(ends, nodes[-1], w, "unclassified", flags[-1]))
                along = build._along(lons, lats)
                left += sum(along[i + 1] - along[i] for i in range(len(got) - 1) if got[i] and got[i + 1])
            self.assertGreater(left, 150, turned)  # one side stays; before F-1316 22 m were left

    def test_sign_at_a_cut_in_the_middle(self):
        """Nodes 25 m apart: several are within 30 m of the sign, still only one of the two ways may take it."""
        x = lambda metres: 16 + metres / (111320 * math.cos(math.radians(48.0001)))
        build.CITY_LIMITS[(math.floor(16 / build.SIGN_CELL), math.floor(48.0001 / build.SIGN_CELL))].append((16, 48.0001))
        for west, east in ((200, 200), (200, 225), (225, 200), (200, 250), (300, 200)):
            for turned in (False, True):
                ways, ends, left = {}, build.defaultdict(list), 0
                for w, metres, edge in ((1, range(-500, 1, 25), -west), (2, range(0, 501, 25), east)):
                    way = [(i, x(m), abs(m) <= abs(edge)) for i, m in enumerate(metres, 1000 * w)]
                    way[-1 if w == 1 else 0] = (1, 16, True)
                    ways[w] = way[::-1] if turned and w == 2 else way
                for w, way in ways.items():
                    nodes, lons, flags = zip(*way)
                    build.add_ends(ends, w, "tertiary", nodes, flags, lons, [48.0001] * len(way))
                for w, way in ways.items():
                    nodes, lons, flags = zip(*way)
                    got = build.snap_to_signs(flags, lons, [48.0001] * len(way),
                                              before=build._beyond(ends, nodes[0], w, "tertiary", flags[0]),
                                              after=build._beyond(ends, nodes[-1], w, "tertiary", flags[-1]))
                    left += 25 * sum(a and b for a, b in zip(got, got[1:]))
                self.assertGreaterEqual(left, max(west, east) - 25, (west, east, turned))

    def test_side_road_at_the_cut(self):
        # a road of the same class goes on; a side road of another class ending there does not matter
        way = lambda classes: self.town([(10, 20)], [12], [(0, 12), (12, 40), (12, 13)], classes=classes)
        (a, b), = way({2: "unclassified"})
        self.assertAlmostEqual(a, 12, delta=1)
        self.assertAlmostEqual(b, 21, delta=1)

    def beyond(self, *ways, urban=True):
        ends = {}
        for node, *way in ways:
            ends.setdefault(node, []).append(tuple(way))
        return build._beyond(ends, "x", 1, "secondary", urban)

    def test_what_is_behind_the_end(self):
        self.assertEqual(self.beyond(), 0)
        self.assertIsNone(self.beyond(urban=False))
        # own way and another class are left out, the lowest of several wins in a village
        self.assertEqual(self.beyond(("x", 1, "secondary", 5, None, True), ("x", 2, "secondary", 90, None, True),
                                     ("x", 3, "secondary", 70, None, True), ("x", 4, "tertiary", 3, None, True)), 70)
        self.assertEqual(self.beyond(("x", 4, "tertiary", 3, None, True)), 3)
        self.assertEqual(self.beyond(("x", 2, "secondary", 90, None, False), ("x", 3, "secondary", 70, None, False), urban=False), 90)
        # a short way is followed, a ring of ways ends, a long way is enough
        self.assertEqual(self.beyond(("x", 2, "secondary", 30, "y", True), ("y", 2, "secondary", 30, "x", True),
                                     ("y", 3, "secondary", 50, None, True)), 80)
        self.assertEqual(self.beyond(("x", 2, "secondary", 30, "y", True), ("y", 3, "secondary", 40, "x", True)), 70)
        self.assertEqual(self.beyond(("x", 2, "secondary", 30, "x", True)), 30)
        self.assertEqual(self.beyond(("x", 2, "secondary", 900, "y", True)), 900)
        # the road behind does not count the village (passes_villages): the change is at the end itself
        self.assertEqual(self.beyond(("x", 2, "secondary", 900, "y", False)), 0)

    def test_the_road_behind_passes_the_village(self):
        # DE: a trunk road divides at the exit sign of a village known only from buildings
        flags = [i >= 10 for i in range(21)]
        lons, lats = [16 + i * self.STEP for i in range(21)], [48.0001] * 21
        build.CITY_LIMITS[(math.floor(lons[20] / build.SIGN_CELL), math.floor(lats[20] / build.SIGN_CELL))].append((lons[20], lats[20]))
        ends = build.defaultdict(list)
        build.add_ends(ends, 2, "trunk", [20, 21, 22], [False] * 3, [lons[20], 16.012, 16.03], [48.0001] * 3)
        self.assertEqual(build.snap_to_signs(flags, lons, lats, after=build._beyond(ends, 20, 1, "trunk", True)), flags)

    def test_road_starting_or_ending_in_the_village(self):
        self.assertEqual(self.town([(0, 8)], [0]), [(0, 9)])      # starts at a crossroads with the sign
        self.assertEqual(self.town([(32, 40)], [40]), [(32, 40)])  # ends at it
        (a, b), = self.town([(0, 8)], [7])                         # the exit sign still works
        self.assertEqual(a, 0)
        self.assertAlmostEqual(b, 7, delta=1)

    def test_never_less_town_than_before(self):
        import random
        rnd = random.Random(1316)
        for _ in range(300):
            flags, flag = [], rnd.random() < 0.5
            while len(flags) < 41:
                flags += [flag] * rnd.randint(1, 14)
                flag = not flag
            flags = flags[:41]
            lons, lats = [16 + i * self.STEP for i in range(41)], [48.0001] * 41
            build.CITY_LIMITS.clear()
            for i in rnd.sample(range(41), rnd.randint(1, 4)):
                build.CITY_LIMITS[(math.floor(lons[i] / build.SIGN_CELL), math.floor(lats[i] / build.SIGN_CELL))].append((lons[i], lats[i]))
            with mock.patch.object(build, "_own_signs", lambda f, *a: [False] * len(f)):
                before = build.snap_to_signs(flags, lons, lats)
            after = build.snap_to_signs(flags, lons, lats)
            self.assertTrue(all(b or not a for a, b in zip(before, after)))
            along = build._along(lons, lats)
            signs = [i for i in range(41) if build.near_city_limit(lons[i], lats[i])]
            own = build._own_signs(flags, along, signs, 400, rnd.randint(0, 900), rnd.randint(0, 900))
            runs = lambda f: 1 + sum(a != b for a, b in zip(f, f[1:]))
            self.assertEqual(len(own), 41)
            # Only the first or last part may go to its neighbour – to a sign standing at that very end.
            self.assertGreaterEqual(runs(own), runs(flags) - (0 in signs) - (40 in signs))


class NoLimitTest(unittest.TestCase):
    """Z-034: motorway without a number – no general limit, only variable signs, or not known."""

    def setUp(self):
        self.rules = dict(build.RULES)
        build.set_country("de")

    def tearDown(self):
        build.RULES.clear()
        build.RULES.update(self.rules)

    def test_reason(self):
        for tags, kind, reason in (
                ({"maxspeed": "none"}, "motorway", "none"),
                ({"maxspeed": "none"}, "motorway_link", "none"),
                ({"maxspeed": "none", "maxspeed:variable": "no"}, "motorway", "none"),
                ({"maxspeed": "none", "maxspeed:conditional": "130 @ (06:00-20:00); 80 @ wet"}, "motorway", "none"),
                ({"maxspeed": "none", "maxspeed:conditional": "60 @ (maxweight>7.5)"}, "motorway", "none"),
                # variable signs win over "none"
                ({"maxspeed": "none", "maxspeed:variable": "yes"}, "motorway", "variable"),
                ({"maxspeed": "none", "maxspeed:variable": "peak_traffic"}, "motorway", "variable"),
                ({"maxspeed": "none", "maxspeed:type": "signals"}, "motorway", "variable"),
                ({"maxspeed": "none", "maxspeed:variable:max": "120"}, "motorway", "variable"),
                ({"maxspeed": "signals"}, "motorway", "variable"),
                ({"maxspeed:variable": "weather"}, "motorway", "variable"),
                ({"maxspeed": "none", "source:maxspeed": "signals,DE:motorway"}, "motorway", "variable"),
                ({"maxspeed": "none", "maxspeed:lanes": "signals|signals"}, "motorway", "variable"),
                ({"maxspeed": "none", "maxspeed:conditional": "signals @ (06:00-20:00)"}, "motorway", "variable"),
                ({"maxspeed": "none", "source:maxspeed": "sign"}, "motorway", "none"),
                ({"maxspeed": "none", "maxspeed:advisory": "130", "maxspeed:hgv": "80"}, "motorway", "none"),
                ({"maxspeed": "none", "maxspeed:lanes": "none|none"}, "motorway", "none"),
                # not known, or another number for a direction, a lane or motorcycles
                ({"maxspeed": "none", "maxspeed:forward": "120"}, "motorway", None),
                ({"maxspeed": "none", "maxspeed:lanes": "none|none|120"}, "motorway", None),
                ({"maxspeed": "none", "maxspeed:motorcycle": "120"}, "motorway", None),
                ({"maxspeed": "none", "maxspeed:forward:conditional": "120 @ (22:00-06:00)"}, "motorway", None),
                ({"maxspeed": "none", "maxspeed:lanes:conditional": "none|120 @ (06:00-20:00)"}, "motorway", None),
                ({"maxspeed": "none", "maxspeed:hgv:conditional": "60 @ (22:00-06:00)"}, "motorway", "none"),
                ({"maxspeed": "none", "maxspeed:conditional": "120 @ (22:00-06:00; Oct-Mar)"}, "motorway", None),
                ({"maxspeed": "none", "maxspeed:conditional": "DE:urban @ (06:00-20:00)"}, "motorway", None),
                ({}, "motorway", None),
                ({"maxspeed:type": "DE:motorway"}, "motorway", None),
                ({"maxspeed": "none", "maxspeed:conditional": "100 @ (Mo-Fr 06:00-10:00)"}, "motorway", "none"),  # read
                ({"maxspeed": "none", "maxspeed:conditional": "100 @ (Oct-Mar)"}, "motorway", None),
                ({"maxspeed": "none"}, "trunk", None)):
            self.assertEqual(build.no_limit(tags, kind), reason, (tags, kind))
        build.set_country("at")  # the law gives 130 there: a mapped "none" is a mistake
        self.assertIsNone(build.no_limit({"maxspeed": "none"}, "motorway"))

    def test_in_tiles(self):
        def road(wid, tags):
            return f"w{wid} v1 Thighway={tags} Nn{wid}1x16.0y48.{wid},n{wid}2x16.01y48.{wid}"
        before = dict(build.NO_LIMIT_STATS)
        roads = _build_roads_from([road(1, "motorway,maxspeed=none"), road(2, "motorway,maxspeed=signals"),
                                   road(3, "motorway"), road(4, "motorway,maxspeed=100"),
                                   road(5, "motorway,maxspeed=100,maxspeed:variable=yes"),
                                   road(6, "trunk,maxspeed=none")], {(0, 0)}, "de")
        self.assertEqual({i: (r["limit"], r.get("noLimit")) for i, r in roads.items()},
                         {1: (None, "none"), 2: (None, "variable"), 3: (None, None), 4: (100, None), 5: (100, None),
                          6: (100, None)})  # the limits are the same as before
        self.assertNotIn("noLimit", roads[3])
        self.assertEqual({k: v - before[k] for k, v in build.NO_LIMIT_STATS.items()},
                         {"none": 1, "variable": 1, "unknown": 1})


class ConditionalLimitTest(unittest.TestCase):
    """F-0620: several times a day are read, days of the week and seasons are counted."""

    @staticmethod
    def times(value):
        return [(t["limit"], t["hours"]) for t in
                build.conditional_limits({"maxspeed:conditional": value}, 50).get("times", [])]

    def test_times(self):
        self.assertEqual(self.times("30 @ (22:00-06:00)"), [(30, "22:00-06:00")])  # as before, over midnight
        self.assertEqual(self.times("30 @ (00:00-06:00,22:00-24:00)"), [(30, "00:00-06:00"), (30, "22:00-24:00")])
        self.assertEqual(self.times("30 @ (06:00-10:00, 18:00-22:00)"), [(30, "06:00-10:00"), (30, "18:00-22:00")])
        self.assertEqual(self.times("30 @ (22:00 - 06:00)"), [(30, "22:00-06:00")])
        self.assertEqual(self.times("130 @ (06:00-20:00; PH off)"), [(130, "06:00-20:00")])  # as before
        self.assertEqual(self.times("30 @ (06:00-18:00; Su,PH off)"), [(30, "06:00-18:00")])  # as before: also on Sunday
        self.assertEqual(self.times("50 @ (22:00-06:00; Su; PH)"), [(50, "22:00-06:00")])
        self.assertEqual(self.times("30 @ (Mo-Fr 07:00-17:00)"), [])  # not here: older apps know no days
        self.assertEqual(self.times("30 @ (Mo-Su 07:00-17:00)"), [(30, "07:00-17:00")])
        self.assertEqual(self.times("30 @ (07:00-12:00 AND school_days)"), [])
        # a later part that can not be read: the hours before it stay, as before F-0620
        for later in ("Oct-Mar", "wet", "Dec 25 off"):
            self.assertEqual(self.times(f"30 @ (22:00-06:00; {later})"), [(30, "22:00-06:00")], later)
            self.assertEqual(len(build.unread_conditions({"maxspeed:conditional": f"30 @ (22:00-06:00; {later})"})), 1)

    def test_days(self):
        def days(value, limit=50):
            return [(t["limit"], t["days"], t["hours"]) for t in
                    build.conditional_limits({"maxspeed:conditional": value}, limit).get("timesDays", [])]
        school = [(30, "1111100", "07:00-17:00")]
        self.assertEqual(days("30 @ (Mo-Fr 07:00-17:00)"), school)
        self.assertEqual(days("30 @ (Mo-Fr 07:00-17:00; PH off; SH off)"), school)
        self.assertEqual(days("30 @ (Mo-Fr 07:00-17:00, PH off)"), [])  # not a form of the wiki: unread, not guessed
        self.assertEqual(days("30 @ Mo-Fr 07:00-17:00"), school)
        self.assertEqual(days("30 @ (Sa,Su)"), [(30, "0000011", "00:00-24:00")])
        self.assertEqual(days("30 @ (Fr-Mo 22:00-06:00)"), [(30, "1000111", "22:00-06:00")])
        self.assertEqual(days("30 @ (Mo-Fr 07:00-09:00,15:00-17:00)"),
                         [(30, "1111100", "07:00-09:00"), (30, "1111100", "15:00-17:00")])
        self.assertEqual(days("30 @ (Mo-Th 07:00-17:00, Fr 07:00-14:00)"),
                         [(30, "1111000", "07:00-17:00"), (30, "0000100", "07:00-14:00")])
        # the part after ";" inside the brackets belongs to the condition
        self.assertEqual(days("50 @ (Mo-Fr 00:00-07:00,19:00-24:00; Sa,Su,PH,SH 00:00-24:00)", 80),
                         [(50, "1111100", "00:00-07:00"), (50, "1111100", "19:00-24:00"), (50, "0000011", "00:00-24:00")])
        self.assertEqual(days("30 @ (Mo-Fr 07:00-17:00; Oct-Mar 08:00-16:00)"), [])  # never half of a condition
        self.assertEqual(days("30 @ PH"), [])
        self.assertEqual(days("100 @ (Mo-Fr 06:00-10:00)", None), [(100, "1111100", "06:00-10:00")])  # no general limit
        self.assertEqual(days("70 @ (Sa,Su)"), [])  # never higher than the usual limit
        for value, limit, higher in (("70 @ (Sa,Su)", 50, True), ("70 @ (Sa,Su)", None, False),
                                     ("30 @ (Sa,Su)", 50, False), ("70 @ (22:00-06:00)", 50, False)):
            self.assertEqual(build.higher_days({"maxspeed:conditional": value}, limit), higher, (value, limit))

    def test_unread(self):
        for value, kinds in (("30 @ (Mo-Fr 07:00-17:00; PH off)", []), ("50 @ SH", ["days"]),
                             ("80 @ (Mar - Oct)", ["season"]), ("100 @ (2025-08-04 - 2026-12-13)", ["season"]),
                             ("30 @ (07:00-15:00 AND school_days)", ["other"]),
                             ("80 @ wet; 80 @ snow", []), ("60 @ (maxweight>7.5)", []),
                             ("30 @ (22:00 - 06:00)", []), ("", [])):
            self.assertEqual(build.unread_conditions({"maxspeed:conditional": value}), kinds, value)

    def test_counted_once_per_way(self):
        before = dict(build.CONDITIONAL_UNREAD)
        road = SignedTownSplitTest().road("highway=secondary,maxspeed=60,maxspeed:conditional=30%20%@%20%(Mo-Fr%20%07:00-17:00%20%AND%20%school)",
                                          [16.0, 16.002, 16.01, 16.02])
        self.assertEqual(len(_build_roads_from([road], SignedTownSplitTest.VILLAGE)), 2)
        self.assertEqual({k: v - before[k] for k, v in build.CONDITIONAL_UNREAD.items()},
                         {"days": 1, "season": 0, "other": 0, "higher": 0})
        before = dict(build.CONDITIONAL_UNREAD)
        road = road.replace("30%20%@%20%(Mo-Fr%20%07:00-17:00%20%AND%20%school)", "70%20%@%20%(Sa%2c%Su)")
        self.assertEqual(len(_build_roads_from([road], SignedTownSplitTest.VILLAGE)), 2)
        self.assertEqual({k: v - before[k] for k, v in build.CONDITIONAL_UNREAD.items()},
                         {"days": 0, "season": 0, "other": 0, "higher": 1})


class ShortGapTest(unittest.TestCase):
    """F-1366: a short piece without houses inside a village got the rural limit (Plzeň, Bílá Hora: 50, 90 for 107 m, 50)."""
    STEP = OneSignTest.STEP  # ~37 m: 3 pieces between nodes ~112 m, 4 ~149 m, 5 ~186 m
    town = OneSignTest.town
    TWO = [(6, 14), (18, 28)]  # 112 m between them

    def setUp(self):
        self.addCleanup(build.CITY_LIMITS.clear)
        self.by_houses = build._houses_by
        patcher = mock.patch.object(build, "_houses_by", lambda lines: 2)  # the houses have their own tests below
        patcher.start()
        self.addCleanup(patcher.stop)

    def with_houses(self, houses, *args):
        """town() with the real buildings: [(metres along the road from node 15, metres aside)], read from a file."""
        kx = 111320 * math.cos(math.radians(48.0001))
        lines = [f"w{i} v1 Tbuilding=yes Nn1x{16 + 15 * self.STEP + m / kx:.7f}y{48.0001 + aside / 110540:.7f},n2x1y1\n"
                 for i, (m, aside) in enumerate(houses)]
        positions = array.array("i")
        build._dense_cells(lines, positions)
        with tempfile.TemporaryDirectory() as work, mock.patch.object(build, "_houses_by", self.by_houses):
            path = os.path.join(work, "houses-cz.bin")
            with open(path, "wb") as f:
                positions.tofile(f)
            with mock.patch.object(build, "HOUSE_FILES", [path]):
                try:
                    return self.town(*args)
                finally:
                    build.HOUSES.clear()

    def test_houses_by_the_gap(self):
        # the gap: nodes 15–18, 0–112 m
        for houses, filled in (([], False), ([(50, 30)], False), ([(50, 30), (60, -30)], True), ([(50, 30), (50, 30)], True),
                               ([(50, 59), (60, -59)], True), ([(50, 59), (60, -61)], False),
                               ([(-55, 0), (167, 0)], True), ([(-65, 0), (50, 10)], False), ([(177, 0), (50, 10)], False)):
            for ways in ([(0, 40)], [(0, 16), (16, 40)], [(0, 15), (15, 18), (18, 40)], [(0, 15), (15, 16), (16, 17), (17, 18), (18, 40)]):
                # drawn the other way round, the gap is one node further back: only the houses in its middle are the same
                for reverse in ((), tuple(range(len(ways))))[:2 if max((abs(m - 55) for m, _ in houses), default=0) < 10 else 1]:
                    with self.subTest(houses=houses, ways=ways, reverse=reverse):
                        got = self.with_houses(houses, self.TWO, [], ways, reverse)
                        self.assertEqual(len(got), 1 if filled else 2)

    def test_houses_after_a_moved_edge(self):
        # guessed 260 m apart; the sign at node 15 moves the second edge there, so the gap is 149 m and its houses are read
        both = [(6, 10), (18, 28)]
        with mock.patch.object(build, "GAP_SIGN", 0):
            for ways in ([(0, 40)], [(0, 13), (13, 40)]):
                self.assertEqual(self.with_houses([], both, ["0"], ways), [(6, 11), (15, 29)])
                self.assertEqual(self.with_houses([(-75, 30), (-65, -30)], both, ["0"], ways), [(6, 29)])

    def test_only_houses_by_gaps_are_kept(self):
        with mock.patch.object(build, "GAP_CELLS", {(math.floor(16 / build.CELL_LON), math.floor(48.0001 / build.CELL_LAT))}), \
                tempfile.TemporaryDirectory() as work:
            path = os.path.join(work, "houses-cz.bin")
            with open(path, "wb") as f:
                array.array("i", [16000000, 48000100, 16100000, 48000100]).tofile(f)
            with mock.patch.object(build, "HOUSE_FILES", [path]):
                build.load_gap_houses()
        self.addCleanup(build.HOUSES.clear)
        self.assertEqual(sum(build.HOUSES.values(), []), [(16.0, 48.0001)])

    def test_filled(self):
        for reverse in ((), (0,)):
            self.assertEqual(len(self.town(self.TWO, [], reverse=reverse)), 1, reverse)
        self.assertEqual(self.town(self.TWO, []), [(6, 29)])
        self.assertEqual(self.town([(6, 14), (19, 28)], []), [(6, 29)])        # 149 m
        self.assertEqual(self.town([(2, 9), (12, 20), (24, 33)], []), [(2, 34)])  # two gaps in a row

    def test_long_gap_stays(self):
        self.assertEqual(self.town([(6, 14), (20, 28)], []), [(6, 15), (20, 29)])  # 186 m

    def test_exact_length(self):
        x = lambda metres: 16 + metres / (111320 * math.cos(math.radians(48.0001)))
        for metres, filled in ((149, True), (151, False)):
            lons = [x(m) for m in (-200, -100, 0, metres, metres + 100)]
            got = build.fill_short_gaps([True, True, False, True, True], lons, [48.0001] * 5)
            self.assertEqual(got, [True, True, filled, True, True], metres)

    def test_over_more_ways(self):
        for reverse in ((), (0,), (1,), (2,), (0, 1, 2)):
            for ways in ([(0, 16), (16, 40)], [(0, 15), (15, 18), (18, 40)], [(0, 15), (15, 17), (17, 40)], [(0, 14), (14, 16), (16, 40)]):
                with self.subTest(reverse=reverse, ways=ways):
                    run, = self.town(self.TWO, [], ways, [w for w in reverse if w < len(ways)])
                    self.assertAlmostEqual(run[0], 6, delta=1)
                    self.assertAlmostEqual(run[1], 29, delta=1)
        self.assertEqual(len(self.town([(6, 14), (22, 28)], [], [(0, 18), (18, 40)])), 2)  # 260 m, each half under 150

    def test_sign_stays(self):
        self.assertEqual(len(self.town(self.TWO, [15, 18])), 2)
        for ways in (((0, 40),), ((0, 16), (16, 40)), ((0, 15), (15, 18), (18, 40)), ((0, 15), (15, 16), (16, 17), (17, 18), (18, 40))):
            for metres in ("55", "-40", "150"):  # in the gap between its nodes, 40 m before and behind it
                with mock.patch.object(build, "near_city_limit", lambda *a: False):  # does not move the edges
                    self.assertEqual(self.town(self.TWO, [metres], ways), [(6, 15), (18, 29)], (ways, metres))
            with mock.patch.object(build, "near_city_limit", lambda *a: False):
                self.assertEqual(len(self.town(self.TWO, ["-60"], ways)), 1, ways)

    def test_moved_edge_of_the_next_way(self):
        # the village on the second way starts at its sign 9 nodes further, so the gap is long: nothing is filled
        self.assertEqual(self.town([(2, 14), (17, 40)], [24], [(0, 16), (16, 40)])[0], (2, 15))

    def test_one_side_only(self):
        self.assertEqual(self.town([(6, 14)], []), [(6, 15)])
        self.assertEqual(self.town([(6, 37)], []), [(6, 38)])                       # the road ends 74 m behind
        self.assertEqual(self.town([(6, 14)], [], [(0, 17), (17, 40)]), [(6, 15)])
        # another class goes on in the village; two roads go on and only one of them is in a village
        self.assertEqual(self.town(self.TWO, [], [(0, 16), (16, 40)], classes={1: "secondary"}), [(6, 15), (18, 29)])
        lines = lambda third: ["w1 v1 Thighway=tertiary Nn1x16.0y48.0001,n2x16.001y48.0001,n3x16.0015y48.0001",
                               "w2 v1 Thighway=tertiary Nn3x16.0015y48.0001,n4x16.002y48.0001,n5x16.003y48.0001",
                               f"w3 v1 Thighway=tertiary Nn3x16.0015y48.0001,n6x16.0016y{third},n7x16.0017y{third}"]
        for third, limit in ((48.02, 90), (48.0005, 50)):
            raw = lambda cells, lon, lat: lat < 48.01 and lon not in (16.001, 16.0015)
            with mock.patch.object(build, "is_urban", raw):
                roads = _build_roads_from(lines(third), {(0, 0)})
            self.assertEqual({r["limit"] for i, r in roads.items() if i // 100 == 1 or i == 1}, {50, limit}, third)

    def test_next_way_with_a_posted_limit(self):
        # 70 along the houses is no village (as "town" says), 50 is; a posted 90 in the gap itself is never crossed
        raw = lambda cells, lon, lat: any(a <= round((lon - 16) / self.STEP) <= b for a, b in self.TWO)
        way = lambda w, a, b, tags="": f"w{w} v1 Thighway=tertiary{tags} N" + ",".join(
            f"n{i + 1}x{16 + i * self.STEP:.4f}y48.0001" for i in range(a, b + 1))
        for second, third, filled in (("", ",maxspeed=70", False), ("", ",maxspeed=50", True), (",maxspeed=90", "", False), ("", "", True)):
            with mock.patch.object(build, "is_urban", raw):
                roads = _build_roads_from([way(1, 0, 16), way(2, 16, 18, second), way(3, 18, 40, third)], {(0, 0)})
            got = {(r["nodes"][0] - 1, r["nodes"][-1] - 1): r["limit"] for r in roads.values()}
            self.assertEqual(got.get((15, 16), 50), 50 if filled else 90, (second, third))

    def test_other_roads_stay(self):
        for tags in ("highway=tertiary,maxspeed=50", "highway=tertiary,maxspeed=70", "highway=tertiary,maxspeed=90",
                     "highway=tertiary,maxspeed:type=CZ:rural", "highway=tertiary,maxspeed=none", "highway=motorway", "highway=primary_link",
                     "highway=primary,motorroad=yes", "highway=trunk,oneway=yes", "highway=tertiary,maxspeed=signals"):
            nodes = ",".join(f"n{i + 1}x{16 + i * self.STEP:.4f}y48.0001" for i in range(41))
            raw = lambda cells, lon, lat: any(a <= round((lon - 16) / self.STEP) <= b for a, b in self.TWO)
            with mock.patch.object(build, "is_urban", raw):
                got = _build_roads_from([f"w1 v1 T{tags} N{nodes}"], {(0, 0)})
                with mock.patch.object(build, "SHORT_GAP", -1):
                    before = _build_roads_from([f"w1 v1 T{tags} N{nodes}"], {(0, 0)})
            self.assertEqual(got, before, tags)

    def test_never_less_town(self):
        import random
        rnd = random.Random(1366)
        for _ in range(300):
            flags = [rnd.random() < 0.5 for _ in range(41)]
            lons, lats = [16 + i * self.STEP for i in range(41)], [48.0001] * 41
            got = build.fill_short_gaps(flags, lons, lats)
            self.assertTrue(all(b or not a for a, b in zip(flags, got)))

    def test_no_limit_goes_up(self):
        """Every piece of the road on random villages, ways and a border of regions: the same limit as before or lower."""
        import random
        rnd = random.Random(150)
        regions = lambda lat, lon: {**build.RULES, "urban": 50 if lon < 16.0075 else 30}
        filled = 0
        for _ in range(150):
            town = [rnd.random() < 0.6 for _ in range(41)]
            cuts = sorted({0, 40, *rnd.sample(range(1, 40), rnd.randint(0, 5))})
            lines = [f"w{w + 1} v1 Thighway=tertiary N" + ",".join(
                f"n{i + 1}x{16 + i * self.STEP:.4f}y48.0001" for i in range(a, b + 1)) for w, (a, b) in enumerate(zip(cuts, cuts[1:]))]
            got = []
            for longest in (-1, 150):
                with mock.patch.object(build, "is_urban", lambda cells, lon, lat: town[round((lon - 16) / self.STEP)]), \
                        mock.patch.object(build, "region_rules", regions), mock.patch.object(build, "SHORT_GAP", longest):
                    roads = _build_roads_from(lines, {(0, 0)})
                got.append({n: r["limit"] for r in roads.values() for n in r["nodes"][:-1]})
            self.assertTrue(all(got[1][n] <= got[0][n] for n in got[0]), (town, cuts))
            filled += got[0] != got[1]
        self.assertGreater(filled, 100)

    def test_border_of_regions(self):
        with mock.patch.object(build, "region_rules", lambda lat, lon: {**build.RULES, "urban": 50 if lon < 16.0075 else 30}):
            nodes = ",".join(f"n{i + 1}x{16 + i * self.STEP:.4f}y48.0001" for i in range(41))
            with mock.patch.object(build, "is_urban", lambda c, lon, lat: any(a <= round((lon - 16) / self.STEP) <= b for a, b in self.TWO)):
                roads = _build_roads_from([f"w1 v1 Thighway=tertiary N{nodes}"], {(0, 0)})
        self.assertEqual(next(r["limit"] for r in roads.values() if 21 in r["nodes"][:-1]), 30)

    def test_road_goes_on_in_more_ways(self):
        behind = lambda *ways: build._gap_behind({"x": list(ways), "y": [(2, "tertiary", (30, False, "x", ())), (5, "tertiary", (40, True, None, ()))]},
                                                 "x", 1, "tertiary", 400)
        near, far = (3, "tertiary", (0, False, None, ())), (4, "tertiary", (200, False, None, ()))
        self.assertEqual(behind(near, far)[0], 200)  # the farthest village counts
        self.assertEqual(behind(far, near)[0], 200)
        self.assertIsNone(behind(near, (4, "tertiary", None)))
        self.assertIsNone(behind(near, (4, "tertiary", (401, False, None, ()))))
        self.assertEqual(behind(near, (4, "secondary", None))[0], 0)
        self.assertEqual(behind((2, "tertiary", (30, False, "y", ())))[:2], (70, True))
        self.assertIsNone(behind((2, "tertiary", (30, False, "x", ()))))  # a ring
        self.assertIsNone(behind())

    def test_counted_once(self):
        count = lambda *args: (build.TOWN_GAPS.clear(), self.town(*args), dict(build.TOWN_GAPS))[2]
        self.addCleanup(build.TOWN_GAPS.clear)
        self.assertEqual(count(self.TWO, []), {"150": 1, "filled": 1})
        self.assertEqual(count([(6, 14), (20, 28)], []), {"200": 1})
        for reverse in ((), (0,), (1,), (0, 1, 2)):
            self.assertEqual(count(self.TWO, [], [(0, 15), (15, 17), (17, 40)], reverse), {"150 ways": 1, "filled": 1}, reverse)
        self.assertEqual(count(self.TWO, [15, 18]), {"150 sign": 1})
        self.assertEqual(count([(6, 14)], []), {})


class SignedTownSplitTest(unittest.TestCase):
    """F-0848: a road with a posted limit up to 60 is split at the village edge like a road without a tag."""
    VILLAGE = {(x, 53333) for x in range(12306, 12311)}  # around lon 16.0–16.002, lat 48.0001

    def road(self, tags, xs, wid=20):
        nodes = ",".join(f"n{wid * 1000 + i}x{x}y48.0001" for i, x in enumerate(xs))
        return f"w{wid} v1 T{tags} N{nodes}"

    def test_signed_60_leaving_the_village(self):
        roads = _build_roads_from([self.road("highway=secondary,maxspeed=60", [16.0, 16.002, 16.01, 16.02])],
                                  self.VILLAGE)
        self.assertEqual(sorted(roads), [2000, 2001])
        inside, outside = roads[2000], roads[2001]
        self.assertEqual((inside["limit"], inside["town"], inside.get("signed")), (60, True, True))
        self.assertEqual((outside["limit"], outside["town"], outside.get("signed")), (60, False, True))
        self.assertEqual(inside["nodes"][-1], outside["nodes"][0])  # shared node: the network stays connected

    def test_signed_50_leaving_the_village(self):
        roads = _build_roads_from([self.road("highway=tertiary,maxspeed=50", [16.0, 16.002, 16.01, 16.02])],
                                  self.VILLAGE)
        self.assertEqual((roads[2000]["limit"], roads[2000]["town"]), (50, True))
        self.assertEqual((roads[2001]["limit"], roads[2001]["town"]), (50, False))  # a limit alone is no village

    def test_not_split(self):
        roads = _build_roads_from([
            self.road("highway=secondary,maxspeed=70", [16.0, 16.002, 16.01, 16.02], wid=21),  # over 60
            self.road("highway=secondary,maxspeed=60", [16.0, 16.001, 16.002], wid=22),       # all in the village
            self.road("highway=secondary,maxspeed=60", [16.01, 16.02, 16.03], wid=23),        # all outside
            self.road("highway=motorway", [16.0, 16.002, 16.01, 16.02], wid=24),              # class limit 130
        ], self.VILLAGE)
        self.assertEqual(sorted(roads), [21, 22, 23, 24])  # ids unchanged
        self.assertEqual(roads[21]["town"], False)
        self.assertEqual(roads[22]["town"], True)
        self.assertEqual(roads[23]["town"], False)
        self.assertEqual(roads[24]["town"], False)

    def test_more_than_100_pieces_stay_whole(self):
        # Built-up cells every 6th cell, the road zigzags in and out ~120 times (ids would collide).
        cells = {(12306 + 6 * j, 53333) for j in range(60)}
        xs = []
        for j in range(60):
            xs += [round((12306 + 6 * j + 0.5) * 0.0013, 6), round((12306 + 6 * j + 3.5) * 0.0013, 6)]
        for limit, town in ((60, False), (50, False)):
            roads = _build_roads_from([self.road(f"highway=secondary,maxspeed={limit}", xs)], cells)
            self.assertEqual(sorted(roads), [20])
            self.assertEqual((roads[20]["limit"], roads[20]["town"]), (limit, town))  # half the points: no majority
        roads = _build_roads_from([self.road("highway=secondary,maxspeed=50", xs + [xs[0]])], cells)
        self.assertEqual(roads[20]["town"], True)  # one point more in the village: majority, 50
        # The limit: 101 alternating points = 100 pieces are still split, 102 points = 101 pieces stay whole.
        roads = _build_roads_from([self.road("highway=secondary,maxspeed=60", xs[:101])], cells)
        self.assertEqual(len(roads), 100)
        self.assertEqual(max(roads), 2099)
        self.assertTrue(all(r["limit"] == 60 for r in roads.values()))
        roads = _build_roads_from([self.road("highway=secondary,maxspeed=60", xs[:102])], cells)
        self.assertEqual(sorted(roads), [20])
        self.assertEqual(roads[20]["limit"], 60)

    def test_unsigned_over_100_pieces_keeps_the_next_road(self):
        """F-0865: a road without a tag is cut into 119 pieces; the pieces from the 101st took the ids of way 21."""
        cells = {(12306 + 6 * j, 53333) for j in range(60)}
        xs = []
        for j in range(60):
            xs += [round((12306 + 6 * j + 0.5) * 0.0013, 6), round((12306 + 6 * j + 3.5) * 0.0013, 6)]
        long_road, next_road = self.road("highway=secondary", xs), self.road("highway=secondary", xs[:4], wid=21)
        for lines in ([long_road, next_road], [next_road, long_road]):
            roads = _build_roads_from(lines, cells)
            self.assertEqual(len(roads), 119 + 3)
            of_long = {i: r for i, r in roads.items() if r["nodes"][0] < 21000}
            self.assertEqual(sorted(of_long), list(range(2000, 2100)) + [10**15 + 200000 + k for k in range(100, 119)])
            self.assertEqual(sorted(set(roads) - set(of_long)), [2100, 2101, 2102])
            # The whole road in order, the village limit and the rural one still take turns.
            pieces = [of_long[i] for i in sorted(of_long)]
            self.assertEqual([p["limit"] for p in pieces], [50, 90] * 59 + [50])
            self.assertTrue(all(a["nodes"][-1] == b["nodes"][0] for a, b in zip(pieces, pieces[1:])))
        # Exactly 100 pieces: the ids stay as they were.
        roads = _build_roads_from([self.road("highway=secondary", xs[:101])], cells)
        self.assertEqual(sorted(roads), list(range(2000, 2100)))

    def test_piece_ids_fit_the_apps(self):
        """Int64 / Long in the apps, and exact in any JSON reader that keeps numbers as doubles."""
        self.assertEqual(build.piece_id(20, 0, 1), 20)
        self.assertLess(build.piece_id(10**11, 1999, 2000), 2**53)
        self.assertGreater(build.piece_id(1, 100, 101), 10**11 * 100)  # above every wid * 100 + k


class StreetTownTest(unittest.TestCase):
    """F-0849: a residential street counts as town, but not with a limit over 60."""

    def test_streets(self):
        far = "y48.5001"  # no built-up cells there
        roads = _build_roads_from([
            f"w30 v1 Thighway=living_street,maxspeed=80 Nn1x16.0{far},n2x16.001{far}",
            f"w31 v1 Thighway=living_street Nn3x16.0{far},n4x16.001{far}",
            f"w32 v1 Thighway=residential,maxspeed=70 Nn5x16.0{far},n6x16.001{far}",
            f"w33 v1 Thighway=residential,maxspeed=50 Nn7x16.0{far},n8x16.001{far}",
            f"w34 v1 Thighway=residential Nn9x16.0{far},n10x16.001{far}",
        ], SignedTownSplitTest.VILLAGE)
        self.assertEqual((roads[30]["limit"], roads[30]["town"]), (80, False))
        self.assertEqual((roads[31]["limit"], roads[31]["town"]), (20, True))
        self.assertEqual((roads[32]["limit"], roads[32]["town"]), (70, False))
        self.assertEqual((roads[33]["limit"], roads[33]["town"]), (50, True))
        self.assertEqual((roads[34]["limit"], roads[34]["town"]), (50, True))  # implied urban limit, as before


class CountriesTest(unittest.TestCase):
    """Z-013: every country of the data has a valid box; the apps read v1/countries.json."""

    def test_boxes(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "countries.json"), encoding="utf-8") as f:
            countries = json.load(f)["countries"]
        for c in countries:
            s, w, n, e = c["bbox"]
            self.assertTrue(-90 <= s < n <= 90 and -180 <= w < e <= 180, c["id"])

    def test_published(self):
        import shutil
        import tempfile
        import merge
        out = tempfile.mkdtemp()
        try:
            merge.publish_countries(out)
            with open(os.path.join(out, "countries.json"), encoding="utf-8") as f:
                published = json.load(f)["countries"]
            cz = next(c for c in published if c["id"] == "cz")
            self.assertEqual(set(cz), {"id", "name", "bbox", "limits"})
            self.assertEqual(cz["bbox"], [48.5, 12.0, 51.1, 18.9])
        finally:
            shutil.rmtree(out)


if __name__ == "__main__":
    unittest.main()
