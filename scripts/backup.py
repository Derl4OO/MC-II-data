#!/usr/bin/env python3
"""Last accepted build of a country from earlier runs (F-0509). The Actions cache disappears after 7 days without use
and the run is weekly, so each run on main also leaves the artifact minula-<cc> for 30 days.

    python3 scripts/backup.py restore <cc> <folder>   into <folder>, unless the cache already filled it
    python3 scripts/backup.py fill <parts>            countries that handed over nothing (the job crashed)

Needs gh with GH_TOKEN (actions: read) and GITHUB_REPOSITORY. A failure never stops the run: the country is then
missing and merge.py decides.
"""
import json
import os
import shutil
import subprocess
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import region  # noqa: E402
import rounds  # noqa: E402


def choose(artifacts, name):
    """The newest one that still exists, from main of this repository only (not from a test branch or a fork)."""
    good = [a for a in artifacts if a.get("name") == name and not a.get("expired")
            and (a.get("workflow_run") or {}).get("head_branch") == "main"
            and a["workflow_run"].get("head_repository_id") == a["workflow_run"].get("repository_id")]
    return max(good, key=lambda a: a["created_at"], default=None)


def api(path, output):
    subprocess.run(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts{path}"], stdout=output, check=True)


def fetch(cc, folder):
    """True when the backup is in <folder>."""
    name, packed, unpacked = f"minula-{cc}", f"minula-{cc}.zip", f"minula-{cc}.tmp"
    try:
        with open(packed, "w+b") as f:
            api(f"?name={name}&per_page=100", f)
            f.seek(0)
            found = choose(json.load(f)["artifacts"], name)
        if found is None:
            print(f"::warning::{cc}: záloha z minulých běhů není.")
            return False
        with open(packed, "wb") as f:
            api(f"/{found['id']}/zip", f)
        shutil.rmtree(unpacked, ignore_errors=True)
        with zipfile.ZipFile(packed) as z:
            z.extractall(unpacked)
        with open(os.path.join(unpacked, "stats.json"), encoding="utf-8") as f:
            json.load(f)
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(os.path.dirname(folder) or ".", exist_ok=True)
        shutil.move(unpacked, folder)
        print(f"{cc}: záloha z {found['created_at']}")
        return True
    except Exception as error:  # noqa: BLE001 - without a backup the run goes on
        print(f"::warning::{cc}: zálohu z minulých běhů se nepodařilo převzít ({error}).")
        return False
    finally:
        shutil.rmtree(unpacked, ignore_errors=True)
        if os.path.exists(packed):
            os.remove(packed)


def fill(parts):
    """The whole Europe is joined into common files (places/, tiles on borders, moto/), so a missing country would
    disappear from them even when nothing is deleted on the server."""
    for c in rounds.countries():
        cc = c["id"]
        if os.path.isdir(os.path.join(parts, cc)):
            continue
        previous = os.path.join("accepted", cc)
        if fetch(cc, previous):
            region.keep_previous(previous, os.path.join(parts, cc), rounds.NOTHING, ["záloha z minulých běhů"])
            shutil.rmtree(previous)


def main(command, *args):
    if command == "restore":
        cc, folder = args
        if not os.path.exists(os.path.join(folder, "stats.json")):
            fetch(cc, folder)
    elif command == "fill":
        fill(args[0])
    else:
        sys.exit(f"Neznámý příkaz {command}")


if __name__ == "__main__":
    main(*sys.argv[1:])
