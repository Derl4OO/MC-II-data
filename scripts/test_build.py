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


if __name__ == "__main__":
    unittest.main()
