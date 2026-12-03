#!/usr/bin/env python3
"""Small tests of speed limit parsing (python3 -m unittest discover -s scripts -p 'test_*.py')."""
import os
import sys
import unittest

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

if __name__ == "__main__":
    unittest.main()
