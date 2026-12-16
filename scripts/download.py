#!/usr/bin/env python3
"""Downloads one country from Geofabrik (F-0867), see .github/actions/zeme/action.yml.

    python3 scripts/download.py <cc> <geofabrik path>

Writes <cc>.osm.pbf only when the whole file is here and its MD5 is right; until then it is <cc>.osm.pbf.part. So
region.py sees a complete file or none, never a cut one. Exit code 1 = not downloaded.

The dated file (…-261214.osm.pbf) is downloaded, not "-latest": an interrupted download continues where it stopped and
two days can not mix. A test outage (env VYPADEK, only with ZKOUSKA=true) is in rounds.py.
"""
import hashlib
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rounds  # noqa: E402

SOURCE = "https://download.geofabrik.de"
CLOSED = "http://127.0.0.1:9"  # nothing listens here: curl ends with 7 as when Geofabrik refuses the machine
LIMIT = 4 * 3600  # s for the whole download; France took 106–165 min. With the build (33 min) it fits the job limit, 330
RETRIES = 15  # in a row without a single new byte
PAUSE = 60  # s between attempts
BAD_SUMS = 3  # whole files with a wrong MD5


def curl(args, left):
    """(exit code, output). A stuck transfer (below 10 kB/s for 2 min) is given up and tried again."""
    done = subprocess.run(["curl", "-sSfL", "--connect-timeout", "30", "--speed-limit", "10000", "--speed-time", "120",
                           "--max-time", str(max(1, int(left))), *args], stdout=subprocess.PIPE, text=True, check=False)
    return done.returncode, done.stdout


def size_of(path):
    return os.path.getsize(path) if os.path.exists(path) else 0


def remove(path):
    if os.path.exists(path):
        os.remove(path)


def md5_of(path):
    digest = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(target, latest, limit=LIMIT, retries=RETRIES, pause=PAUSE):
    """None when <target> is complete, otherwise the reason it is not."""
    part = target + ".part"
    remove(target)
    remove(part)
    end = time.monotonic() + limit
    dated, failures, bad_sums, reason = None, 0, 0, ""
    while True:
        left = end - time.monotonic()
        if left <= 0:
            reason = f"nestihlo se za {limit / 60:.0f} min ({reason or 'pomalé stahování'})"
            break
        before = size_of(part)
        # Where "-latest" points now and how long the file is.
        code, out = curl(["-I", "-o", os.devnull, "-w", "%{url_effective}\n%header{content-length}", latest], min(left, 120))
        if code == 0:
            url, _, length = out.partition("\n")
            length = int(length) if length.strip().isdigit() else None
            if url != dated:  # a new day came out in the meantime: start again
                dated, before = url, 0
                remove(part)
            if length is None or size_of(part) != length:
                if length is not None and size_of(part) > length:
                    remove(part)
                    before = 0
                code, _ = curl(["-C", "-", "-o", part, dated], end - time.monotonic())
        if code == 0 and length is not None and size_of(part) != length:
            code = 18  # curl: partial file
        if code == 0:
            sum_code, text = curl([dated + ".md5"], 60)
            wanted = re.match(r"[0-9a-fA-F]{32}\b", text) if sum_code == 0 else None
            if wanted is None:
                print(f"::warning::{target}: kontrolní součet se nepodařilo stáhnout, ověřena jen velikost.")
            if wanted is None or md5_of(part) == wanted.group(0).lower():
                os.replace(part, target)
                return None
            remove(part)
            bad_sums += 1
            reason = "nesouhlasí kontrolní součet"
            if bad_sums >= BAD_SUMS:
                break
        else:
            if code == 33:  # the server can not continue a file: from the beginning next time
                remove(part)
            reason = "nepodařilo se připojit (curl 7)" if code == 7 else f"curl {code}"
        failures = 0 if size_of(part) > before else failures + 1
        if failures > retries:
            break
        print(f"{target}: {reason}, staženo {size_of(part) / 1e6:.0f} MB, další pokus za {pause} s", flush=True)
        time.sleep(min(pause, max(0, end - time.monotonic())))
    remove(part)
    return reason


def main(cc, path):
    how = {}
    source = SOURCE
    if rounds.outage(cc):
        print(f"::warning::{cc}: ZKUŠEBNÍ VÝPADEK – zdroj se schválně nepřipojí.")
        source, how = CLOSED, {"retries": 2, "pause": 5}
    start = time.monotonic()
    reason = download(f"{cc}.osm.pbf", f"{source}/{path}-latest.osm.pbf", **how)
    minutes = (time.monotonic() - start) / 60
    if reason:
        print(f"::warning::{cc}: nestaženo – {reason}, {minutes:.0f} min.")
        sys.exit(1)
    print(f"{cc}: staženo {size_of(f'{cc}.osm.pbf') / 1e6:.0f} MB za {minutes:.0f} min")


if __name__ == "__main__":
    main(*sys.argv[1:3])
