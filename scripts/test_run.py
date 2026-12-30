#!/usr/bin/env python3
"""D5: reliable data run – download, second round, backups, what is uploaded and reported."""
import contextlib
import functools
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backup  # noqa: E402
import download  # noqa: E402
import merge  # noqa: E402
import r2_report  # noqa: E402
import region  # noqa: E402
import rounds  # noqa: E402


class InFolder(unittest.TestCase):
    """Each test in its own empty folder, without the output of the scripts."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)
        self.out = io.StringIO()
        quiet = contextlib.redirect_stdout(self.out)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def env(self, **values):
        patch = mock.patch.dict(os.environ, values)
        patch.start()
        self.addCleanup(patch.stop)


DATA = bytes(range(256)) * 400  # 102 400 B


class Source(http.server.BaseHTTPRequestHandler):
    """A small Geofabrik: -latest redirects to the dated file, which can be cut or have a wrong checksum."""
    protocol_version = "HTTP/1.1"

    def __init__(self, state, *args):
        self.state = state
        super().__init__(*args)

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.reply(False)

    def do_GET(self):
        self.reply(True)

    def reply(self, body):
        s = self.state
        if self.path == "/x-latest.osm.pbf":
            self.send_response(307)
            self.send_header("Location", "/x-261214.osm.pbf")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.endswith(".md5"):
            data = s.get("md5", (hashlib.md5(DATA).hexdigest() + "  x-261214.osm.pbf\n").encode())
            self.send_response(200 if data else 404)
            self.send_header("Content-Length", str(len(data or b"")))
            self.end_headers()
            self.wfile.write(data or b"")
            return
        start = int((self.headers.get("Range") or "bytes=0-")[6:].split("-")[0])
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(DATA) - 1}/{len(DATA)}")
        self.send_header("Content-Length", str(len(DATA) - start))
        self.end_headers()
        if body:
            s["starts"].append(start)
            cut = s["cuts"].pop(0) if s.get("cuts") else None
            self.wfile.write(DATA[start:cut])
            if cut:
                self.close_connection = True


class DownloadTest(InFolder):
    """F-0867: only a whole and right file gets its name."""

    def get(self, retries=2, limit=60, **state):
        state["starts"] = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Source, state))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/x-latest.osm.pbf"
            return download.download("x.osm.pbf", url, limit=limit, retries=retries, pause=0), state["starts"]
        finally:
            server.shutdown()
            server.server_close()

    def whole(self):
        with open("x.osm.pbf", "rb") as f:
            self.assertEqual(f.read(), DATA)
        self.assertEqual(os.listdir("."), ["x.osm.pbf"])

    def test_whole(self):
        self.assertEqual(self.get(), (None, [0]))
        self.whole()

    def test_interrupted_continues(self):
        reason, starts = self.get(cuts=[50000])
        self.assertIsNone(reason)
        self.assertEqual(starts, [0, 50000])
        self.whole()

    def test_many_interruptions_with_progress(self):
        reason, _ = self.get(retries=1, cuts=[20000, 40000, 60000, 80000])
        self.assertIsNone(reason)  # each attempt brought something, so they do not count
        self.whole()

    def test_wrong_checksum(self):
        reason, starts = self.get(retries=9, md5=b"0" * 32)
        self.assertIn("kontrolní součet", reason)
        self.assertEqual(starts, [0] * download.BAD_SUMS)  # each time from the beginning
        self.assertEqual(os.listdir("."), [])

    def test_no_checksum_published(self):
        self.assertIsNone(self.get(md5=None)[0])
        self.whole()
        self.assertIn("ověřena jen velikost", self.out.getvalue())

    def test_refused(self):
        with open("x.osm.pbf", "wb") as f:
            f.write(b"old")
        reason = download.download("x.osm.pbf", download.CLOSED + "/x-latest.osm.pbf", retries=1, pause=0)
        self.assertIn("curl 7", reason)
        self.assertEqual(os.listdir("."), [])

    def test_out_of_time(self):
        self.assertIn("nestihlo", self.get(limit=0)[0])
        self.assertEqual(os.listdir("."), [])

    def test_test_outage(self):
        self.env(ZKOUSKA="true", VYPADEK="hr=1", KOLO="1")
        with mock.patch.object(download, "download", return_value="x") as call, self.assertRaises(SystemExit):
            download.main("hr", "europe/croatia")
        self.assertTrue(call.call_args[0][1].startswith(download.CLOSED))
        self.env(KOLO="2")
        with mock.patch.object(download, "download", return_value="x") as call, self.assertRaises(SystemExit):
            download.main("hr", "europe/croatia")
        self.assertEqual(call.call_args[0][1], "https://download.geofabrik.de/europe/croatia-latest.osm.pbf")


class RoundsTest(InFolder):
    KNOWN = [{"id": c, "geofabrik": "europe/" + c, "name": c} for c in ("cz", "sk", "de", "hr")]

    def again(self):
        return [c["id"] for c in rounds.second_round("stav", self.KNOWN)]

    def test_second_round(self):
        rounds.write_state("cz", rounds.DONE)
        rounds.write_state("sk", rounds.NOT_DOWNLOADED)
        rounds.write_state("de", rounds.BAD_DATA)
        self.assertEqual(self.again(), ["sk", "hr"])  # hr: the job crashed, no state
        self.assertEqual(rounds.second_round("stav", self.KNOWN)[0], {"id": "sk", "geofabrik": "europe/sk"})

    def test_nothing_to_repeat(self):
        for c in self.KNOWN:
            rounds.write_state(c["id"], rounds.DONE)
        self.assertEqual(self.again(), [])

    def test_no_states_at_all(self):
        self.assertEqual(self.again(), ["cz", "sk", "de", "hr"])

    def test_join_second_round_wins(self):
        for name, text in (("part-cz", "1"), ("part-sk", "1"), ("part2-sk", "2"), ("part2-hr", "2")):
            os.makedirs(os.path.join("parts", name))
            with open(os.path.join("parts", name, "f"), "w") as f:
                f.write(text)
        rounds.join("parts")
        self.assertEqual(sorted(os.listdir("parts")), ["cz", "hr", "sk"])
        for cc, text in (("cz", "1"), ("sk", "2"), ("hr", "2")):
            with open(os.path.join("parts", cc, "f")) as f:
                self.assertEqual(f.read(), text)

    def test_join_fresh_is_not_replaced_by_previous(self):
        for name, stats in (("part-cz", {"n": 1}), ("part2-cz", {"n": 2, "kept": True}),
                            ("part-sk", {"n": 1, "kept": True}), ("part2-sk", {"n": 2, "kept": True}),
                            ("part-hr", {"n": 1, "kept": True}), ("part2-hr", {"n": 2})):
            os.makedirs(os.path.join("parts", name))
            with open(os.path.join("parts", name, "stats.json"), "w") as f:
                json.dump(stats, f)
        rounds.join("parts")
        got = {}
        for cc in os.listdir("parts"):
            with open(os.path.join("parts", cc, "stats.json")) as f:
                got[cc] = json.load(f)["n"]
        self.assertEqual(got, {"cz": 1, "sk": 2, "hr": 2})

    def test_outage_text(self):
        self.assertEqual(rounds.parse_outages(" cz=1  sk=pad ", ["cz", "sk"]), {"cz": "1", "sk": "pad"})
        self.assertEqual(rounds.parse_outages("", ["cz"]), {})
        for wrong in ("cz", "cz=3", "xx=1"):
            with self.assertRaises(ValueError):
                rounds.parse_outages(wrong, ["cz"])

    def test_outage_only_in_a_test_run(self):
        self.env(VYPADEK="hr=1 li=2 ad=pad", KOLO="1", ZKOUSKA="false")
        self.assertFalse(any(rounds.outage(c) for c in ("hr", "li", "ad")))
        rounds.main("crash", "ad")
        with self.assertRaises(SystemExit):
            rounds.main("check")
        self.env(ZKOUSKA="true")
        rounds.main("check")
        self.assertEqual([rounds.outage(c) for c in ("hr", "li", "ad", "cz")], [True, True, False, False])
        with self.assertRaises(SystemExit):
            rounds.main("crash", "ad")
        self.env(KOLO="2")
        self.assertEqual([rounds.outage(c) for c in ("hr", "li", "ad", "cz")], [False, True, False, False])
        rounds.main("crash", "ad")


class RegionStateTest(InFolder):
    """What the country hands over and what is said about it."""

    def previous(self):
        os.makedirs("accepted/hr")
        for name, text in (("stats.json", '{"country": "hr", "fuel": 900}'), ("ACCEPTED", "ok"), ("fuel.json", "old")):
            with open("accepted/hr/" + name, "w") as f:
                f.write(text)

    def build(self, stats=None, error=None):
        with mock.patch.object(region, "run", side_effect=error, return_value=stats) as run:
            region.main("hr", "work", "out/hr", "accepted/hr")
        return run.called

    def state(self):
        with open("stav/hr.txt") as f:
            return f.read()

    def stats(self):
        with open("out/hr/stats.json") as f:
            return json.load(f)

    def downloaded(self):
        with open("hr.osm.pbf", "w") as f:
            f.write("x")

    def test_not_downloaded(self):
        self.previous()
        self.assertFalse(self.build())  # osmium is not even started
        self.assertEqual(self.state(), rounds.NOT_DOWNLOADED)
        self.assertEqual((self.stats()["kept"], self.stats()["reason"], self.stats()["fuel"]), (True, "nestazeno", 900))
        self.assertFalse(os.path.exists("out/hr/ACCEPTED"))
        self.assertNotIn("vypadají špatně", self.out.getvalue())

    def test_not_downloaded_without_previous(self):
        self.build()
        self.assertEqual(self.state(), rounds.NOT_DOWNLOADED)
        self.assertFalse(os.path.exists("out/hr"))
        self.env(KOLO="2")
        with self.assertRaises(SystemExit):
            self.build()

    def test_bad_data(self):
        self.previous()
        self.downloaded()
        self.build({"country": "hr", "fuel": 10})
        self.assertEqual((self.state(), self.stats()["reason"]), (rounds.BAD_DATA, rounds.BAD_DATA))

    def test_build_error_without_previous(self):
        self.downloaded()
        with self.assertRaises(SystemExit):
            self.build(error=RuntimeError("osmium"))
        self.assertEqual(self.state(), rounds.BAD_DATA)

    def test_done(self):
        self.previous()
        self.downloaded()
        os.makedirs("out/hr")
        self.build({"country": "hr", "fuel": 950})
        self.assertEqual(self.state(), rounds.DONE)
        self.assertNotIn("kept", self.stats())
        self.assertTrue(os.path.exists("out/hr/ACCEPTED"))


class OsmTimestampTest(InFolder):
    """F-0716: the date from the header of the downloaded file; without it the country is still built."""

    def read(self, output=None, error=None):
        done = subprocess.CompletedProcess([], 0, stdout=output)
        with mock.patch.object(region.subprocess, "run", side_effect=error, return_value=done) as run:
            result = region.osm_timestamp("hr.osm.pbf")
        self.assertEqual(run.call_args.args[0], ["osmium", "fileinfo", "-g",
                                                 "header.option.osmosis_replication_timestamp", "hr.osm.pbf"])
        return result

    def test_read(self):
        self.assertEqual(self.read("2026-12-20T21:20:55Z\n"), "2026-12-20T21:20:55Z")
        self.assertEqual(self.out.getvalue(), "")

    def test_not_read(self):
        for case in ({"output": "\n"}, {"output": "yesterday\n"}, {"error": OSError("no osmium")},
                     {"error": subprocess.CalledProcessError(1, "osmium")}):
            self.assertIsNone(self.read(**case))
        self.assertEqual(self.out.getvalue().count("::warning::"), 4)

    def test_country_hands_it_over(self):
        """region.run writes the date to the stats of the country, or no key at all."""
        fake = mock.Mock()
        fake.build_points.return_value = fake.build_sights.return_value = 1
        fake.poi_rows.return_value = []
        for date in ("2026-12-20T21:20:55Z", None):
            with mock.patch.object(region, "build", fake), mock.patch.object(region, "osmium"), \
                    mock.patch.object(region, "country", return_value={"id": "cz"}), \
                    mock.patch.object(region.moto_tiles, "read_curves", return_value=[]), \
                    mock.patch.object(region, "osm_timestamp", return_value=date) as read:
                stats = region.run("cz", "work", "out")
            read.assert_called_once_with("cz.osm.pbf")
            self.assertEqual(stats.get("osmTimestamp", "no key"), date or "no key")

    def test_signs_before_the_built_up_area(self):
        """F-0618: buildings count only at a town sign in some countries, so the signs are loaded first."""
        fake = mock.Mock()
        fake.build_points.return_value = fake.build_sights.return_value = 1
        fake.poi_rows.return_value, fake.build_roads.return_value = [], (5, 1)
        fake.RULES, fake.URBAN_CELLS = {}, set()
        fake.load_city_limits.return_value, fake.build_urban_cells.return_value = 7, {(1, 1)}
        fake.LIMIT_STATS = {"signed": 90, "implied": 5, "none": 5}
        fake.NO_LIMIT_STATS = {"none": 3, "variable": 1, "unknown": 1}
        fake.CONDITIONAL_UNREAD = {"days": 40, "season": 0, "other": 0}
        fake.TOWN_GAPS = {"150": 2, "100": 3}
        with mock.patch.object(region, "build", fake), mock.patch.object(region, "osmium"), \
                mock.patch.object(region, "country", return_value={"id": "cz", "limits": True}), \
                mock.patch.object(region.moto_tiles, "read_curves", return_value=[]), \
                mock.patch.object(region, "osm_timestamp", return_value=None):
            stats = region.run("cz", "work", "out")
        order = [c[0] for c in fake.mock_calls]
        self.assertLess(order.index("load_city_limits"), order.index("build_urban_cells"))
        self.assertEqual((stats["citySigns"], stats["noLimit"]["variable"], stats["conditionalUnread"]["days"], stats["townGaps"]["150"]), (7, 1, 40, 2))
        self.assertAlmostEqual(region.none_share(stats), 0.05)  # the new counts stay out of the check
        fake.load_city_limits.return_value, fake.BUILDING_COUNTRIES = 0, {"cz": "signs"}
        with mock.patch.object(region, "build", fake), mock.patch.object(region, "osmium"), \
                mock.patch.object(region, "country", return_value={"id": "cz", "limits": True}), \
                mock.patch.object(region, "osm_timestamp", return_value=None), self.assertRaises(RuntimeError):
            region.run("cz", "work", "out")

    def test_kept_country_keeps_its_date(self):
        os.makedirs("accepted/hr")
        with open("accepted/hr/stats.json", "w") as f:
            json.dump({"country": "hr", "osmTimestamp": "2026-12-13T21:20:55Z"}, f)
        region.keep_previous("accepted/hr", "out/hr", rounds.NOT_DOWNLOADED, [])
        with open("out/hr/stats.json") as f:
            self.assertEqual(json.load(f)["osmTimestamp"], "2026-12-13T21:20:55Z")


def artifact(number, created, branch="main", expired=False, fork=False, name="minula-hr"):
    return {"id": number, "name": name, "expired": expired, "created_at": created,
            "workflow_run": {"head_branch": branch, "repository_id": 1, "head_repository_id": 2 if fork else 1}}


class BackupTest(InFolder):
    """F-0509: the last accepted build survives more than the 7 days of the cache."""

    def github(self, artifacts, files=(("stats.json", '{"country": "hr", "fuel": 900}'), ("ACCEPTED", "ok"))):
        def api(path, output):
            if path.startswith("?name="):
                wanted = path[6:].split("&")[0]
                output.write(json.dumps({"artifacts": [a for a in artifacts if a["name"] == wanted]}).encode())
            else:
                self.assertEqual(path, "/7/zip")
                with zipfile.ZipFile(output, "w") as z:
                    for name, text in files:
                        z.writestr(name, text)
        patch = mock.patch.object(backup, "api", side_effect=api)
        self.addCleanup(patch.stop)
        return patch.start()

    def test_choose(self):
        listed = [artifact(1, "2026-12-07T01:00:00Z"), artifact(7, "2026-12-14T01:00:00Z"),
                  artifact(2, "2026-12-21T01:00:00Z", expired=True), artifact(3, "2026-12-21T01:00:00Z", branch="fix/x"),
                  artifact(4, "2026-12-21T01:00:00Z", fork=True), artifact(5, "2026-12-21T01:00:00Z", name="minula-cz")]
        self.assertEqual(backup.choose(listed, "minula-hr")["id"], 7)
        self.assertIsNone(backup.choose(listed[2:], "minula-hr"))
        self.assertIsNone(backup.choose([], "minula-hr"))

    def test_restore(self):
        self.github([artifact(7, "2026-12-14T01:00:00Z")])
        backup.main("restore", "hr", "accepted/hr")
        self.assertEqual(sorted(os.listdir("accepted/hr")), ["ACCEPTED", "stats.json"])
        self.assertEqual(os.listdir("."), ["accepted"])

    def test_cache_first(self):
        call = self.github([artifact(7, "2026-12-14T01:00:00Z")])
        os.makedirs("accepted/hr")
        with open("accepted/hr/stats.json", "w") as f:
            f.write("{}")
        backup.main("restore", "hr", "accepted/hr")
        call.assert_not_called()

    def test_none_or_broken(self):
        self.github([])
        backup.main("restore", "hr", "accepted/hr")
        self.github([artifact(7, "2026-12-14T01:00:00Z")], files=(("other", "x"),))
        backup.main("restore", "hr", "accepted/hr")
        with mock.patch.object(backup, "api", side_effect=OSError("gh")):
            backup.main("restore", "hr", "accepted/hr")
        self.assertEqual(os.listdir("."), [])

    def test_fill(self):
        self.github([artifact(7, "2026-12-14T01:00:00Z")])
        for c in rounds.countries():
            if c["id"] not in ("hr", "li"):
                os.makedirs(os.path.join("parts", c["id"]))
        backup.main("fill", "parts")
        self.assertFalse(os.path.exists("parts/li"))  # no backup: still missing, merge.py decides
        self.assertEqual(os.listdir("parts/cz"), [])  # handed over: untouched
        with open("parts/hr/stats.json") as f:
            stats = json.load(f)
        self.assertEqual((stats["kept"], stats["reason"], stats["fuel"]), (True, rounds.NOTHING, 900))


class VanishTest(InFolder):
    """D5-N1 / R3: what stops the deploy when a country has neither new data nor a backup."""

    def test_rule(self):
        wanted, live = ["de", "fr", "gr"], {"de", "fr"}
        self.assertEqual(merge.would_vanish(wanted, ["de", "fr", "gr"], live), [])
        self.assertEqual(merge.would_vanish(wanted, ["de", "gr"], live), ["fr"])  # on the server: stop
        self.assertEqual(merge.would_vanish(wanted, ["de", "fr"], live), [])  # new country: others go on
        self.assertEqual(merge.would_vanish(wanted, ["de", "fr"], None), ["gr"])  # unknown server: stop

    def merge(self, missing, live):
        for c in rounds.countries():
            if c["id"] not in missing:
                os.makedirs(os.path.join("parts", c["id"]))
                with open(os.path.join("parts", c["id"], "stats.json"), "w") as f:
                    json.dump({"country": c["id"], "roads": 5, "fuel": 5, "cams": 5,
                               "osmTimestamp": f"2026-12-{13 if c['id'] == 'sk' else 20}T21:20:55Z"}, f)
                with open(os.path.join("parts", c["id"], "radars.json"), "w") as f:
                    json.dump({"elements": [{"type": "node", "id": 1, "lat": 50, "lon": 15, "tags": {}}]}, f)
        modules = {"map_style": mock.Mock(main=lambda out: (os.makedirs(out + "/style"), open(out + "/style/day.json", "w").close())),
                   "closures": mock.Mock(), "ruian": mock.Mock(build_addresses=lambda work, out: (1, 1, 1))}
        with mock.patch.dict(sys.modules, modules), mock.patch.object(merge, "live_countries", return_value=live) as asked:
            try:
                merge.main("parts", "work", "site")
                return "ok", asked.called
            except SystemExit as error:
                return str(error), asked.called

    def test_complete(self):
        self.assertEqual(self.merge([], {"fr"}), ("ok", False))
        self.assertFalse(os.path.exists("problems.md"))

    def test_radars_say_how_old_they_are(self):
        """F-0716: the published files; the cameras stay as they were, the other files are not touched."""
        self.merge([], {"fr"})
        for name, day, cams in (("radars/cz.json", 20, 1), ("radars/sk.json", 13, 1), ("radars.json", 13, 2)):
            with open("site/v1/" + name, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(len(data["elements"]), cams, name)
            self.assertEqual(data["osmTimestamp"], f"2026-12-{day}T21:20:55Z", name)
            self.assertEqual(data["license"], merge.LICENSE, name)
        with open("site/v1/fuel.json") as f:
            self.assertEqual(list(json.load(f)), ["elements"])

    def test_lost_country_stops(self):
        self.assertIn("FR", self.merge(["fr"], {"cz", "fr"})[0])
        with open("problems.md", encoding="utf-8") as f:
            self.assertIn("**fr**: nová data nejsou a minulá verze také ne", f.read())

    def test_new_country_does_not_stop(self):
        self.assertEqual(self.merge(["li"], {"cz", "fr"})[0], "ok")
        with open("problems.md", encoding="utf-8") as f:
            self.assertIn("**li**", f.read())

    def test_home_country_always_stops(self):
        self.assertIn("SK", self.merge(["sk"], {"fr"})[0])  # F-0688


class ReportTest(InFolder):
    def report(self, changed):
        names = [c["id"] for c in rounds.countries()]
        stats = {cc: {"country": cc} for cc in names}
        stats.update(changed)
        merge.report_problems(stats, [cc for cc in names if stats[cc] is not None], 0)
        if not os.path.exists("problems.md"):
            return ""
        with open("problems.md", encoding="utf-8") as f:
            return f.read()

    def test_all_fine(self):
        self.assertEqual(self.report({}), "")

    def test_reasons(self):
        text = self.report({
            "si": {"kept": True, "reason": "nestazeno", "problems": ["ani na druhý pokus"]},
            "ad": {"kept": True, "reason": rounds.NOTHING, "problems": ["záloha z minulých běhů"]},
            "hu": {"kept": True, "reason": "spatna-data", "problems": ["fuel: 10 (minule 900)"]},
        })
        self.assertIn("**si**: nestáhla se ze zdroje (ani na druhý pokus), zůstává minulá verze", text)
        self.assertIn("**ad**: úloha země nedoběhla (záloha z minulých běhů), zůstává minulá verze", text)
        self.assertIn("**hu**: data vypadala špatně (fuel: 10 (minule 900)), zůstává minulá verze", text)


class ToolsTest(InFolder):
    """F-0867: a package source we do not need must not end the job."""

    def install(self, update, install):
        with open("sudo", "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\necho "$2" >> calls\n[ "$2" = update ] && exit {update}\nexit {install}\n')
        os.chmod("sudo", 0o755)
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools.sh")
        env = dict(os.environ, PATH=f"{self.folder}:{os.environ['PATH']}", TOOLS_WAIT="0")
        code = subprocess.run(["bash", script, "rclone"], env=env, capture_output=True).returncode
        with open("calls", encoding="utf-8") as f:
            return code, f.read().split()

    def test_source_down(self):
        self.assertEqual(self.install(100, 0), (0, ["update", "install"]))

    def test_install_fails(self):
        self.assertEqual(self.install(0, 100), (1, ["update", "install"] * 3))


class R2ReportTest(unittest.TestCase):
    """F-0825, lines taken from real outputs of rclone 1.60.1."""

    def count(self, text):
        return r2_report.count(text.strip().splitlines(keepends=True))

    def test_folder_to_folder(self):  # trial 49636355524
        self.assertEqual(self.count("""
<5>NOTICE: Config file "/home/runner/.config/rclone/rclone.conf" not found - using defaults
<6>INFO  : roads/10.bin: Copied (new)
<6>INFO  : roads/12.bin: Copied (new)
<5>NOTICE:     2.153 MiB / 2.153 MiB, 100%, 0 B/s, ETA -
<6>INFO  : roads/10.bin: Copied (replaced existing)
<6>INFO  : roads/286.bin: Deleted
"""), (2, 0, 1))

    def test_upload_to_r2(self):  # live run 49478012632, reported as 0 uploaded
        self.assertEqual(self.count("""
<3>ERROR : roads/99_875.bin: Failed to copy: NotImplemented: Not Implemented
\tstatus code: 501, request id: , host id: 
<3>ERROR : roads/9_847.bin: Failed to copy: NotImplemented: Not Implemented
\tstatus code: 501, request id: , host id: 
<3>ERROR : Attempt 1/5 failed with 50160 errors and: NotImplemented: Not Implemented
\tstatus code: 501, request id: , host id: 
<6>INFO  : There was nothing to transfer
<3>ERROR : Attempt 2/5 succeeded
<3>ERROR : meta.json: Failed to copy: NotImplemented: Not Implemented
<3>ERROR : S3 bucket *** path v1: not deleting files as there were IO errors
<6>INFO  : roads/1_1.bin: Deleted
"""), (3, 3, 1))

    def test_copied_on_the_second_attempt_counts_once(self):
        self.assertEqual(self.count("""
<3>ERROR : a.bin: Failed to copy: connection reset
<6>INFO  : a.bin: Copied (new)
"""), (1, 0, 0))


if __name__ == "__main__":
    unittest.main()
