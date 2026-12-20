#!/usr/bin/env python3
"""Two rounds of the country builds (F-0867), see .github/workflows/data.yml.

A country that was not downloaded gets a second try in a new job (another GitHub machine) after the first round ends.

    python3 scripts/rounds.py check            the test outage (env VYPADEK) is valid and only in a test run
    python3 scripts/rounds.py crash <cc>       ends with an error when the test outage says so
    python3 scripts/rounds.py second <states>  JSON list of countries for the second round
    python3 scripts/rounds.py join <parts>     part-<cc> and part2-<cc> → <cc>, the second round wins

State of a country (region.py writes stav/<cc>.txt, artifact stav-<cc>): hotovo, nestazeno, spatna-data. No state =
the job crashed or ran out of time.
"""
import json
import os
import shutil
import sys

DONE, NOT_DOWNLOADED, BAD_DATA = "hotovo", "nestazeno", "spatna-data"
NOTHING = "neodevzdala"  # not a state: the country handed over nothing and backup.py filled it in
CRASH = "pad"


def countries():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "config", "countries.json"), encoding="utf-8") as f:
        return json.load(f)["countries"]


def parse_outages(text, known):
    """"hr=1 li=2 ad=pad" → {"hr": "1", …}: 1 = the first round can not connect, 2 = neither round, pad = the job of
    the first round crashes. ValueError for anything else."""
    result = {}
    for item in (text or "").split():
        cc, _, kind = item.partition("=")
        if cc not in known or kind not in ("1", "2", CRASH):
            raise ValueError(f"Zkušební výpadek: nerozumím „{item}“ (správně třeba hr=1 li=2 ad=pad)")
        result[cc] = kind
    return result


def planned(cc):
    """The test outage of the country, only ever in a test run."""
    if os.environ.get("ZKOUSKA") != "true":
        return None
    return parse_outages(os.environ.get("VYPADEK"), [c["id"] for c in countries()]).get(cc)


def outage(cc):
    """True when the download of this round is to fail on purpose."""
    return planned(cc) == "2" or (planned(cc) == "1" and os.environ.get("KOLO") != "2")


def write_state(cc, state, folder="stav"):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{cc}.txt"), "w", encoding="utf-8") as f:
        f.write(state)


def second_round(folder, known):
    """Not downloaded or without a state. Bad data not: the same file would end the same way."""
    again = []
    for c in known:
        try:
            with open(os.path.join(folder, f"{c['id']}.txt"), encoding="utf-8") as f:
                state = f.read().strip()
        except OSError:
            state = None
        if state not in (DONE, BAD_DATA):
            again.append({"id": c["id"], "geofabrik": c["geofabrik"]})
    return again


def kept(folder):
    """True when the country handed over its previous build (or nothing readable)."""
    try:
        with open(os.path.join(folder, "stats.json"), encoding="utf-8") as f:
            return bool(json.load(f).get("kept"))
    except (OSError, ValueError):
        return True


def join(parts):
    """The second round wins, except its previous build over a fresh one of the first round (the first round was fine,
    only its state did not get through)."""
    os.makedirs(parts, exist_ok=True)
    for prefix in ("part-", "part2-"):
        for name in sorted(os.listdir(parts)):
            if name.startswith(prefix):
                source, target = os.path.join(parts, name), os.path.join(parts, name[len(prefix):])
                if os.path.isdir(target) and kept(source) and not kept(target):
                    shutil.rmtree(source)
                    continue
                shutil.rmtree(target, ignore_errors=True)
                os.rename(source, target)


def main(command, *args):
    if command == "check":
        if os.environ.get("VYPADEK", "").strip() and os.environ.get("ZKOUSKA") != "true":
            sys.exit("Zkušební výpadek jde jen se zaškrtnutou volbou „Jen zkouška“.")
        try:
            print("Zkušební výpadek:", parse_outages(os.environ.get("VYPADEK"), [c["id"] for c in countries()]) or "žádný")
        except ValueError as error:
            sys.exit(str(error))
    elif command == "crash":
        if planned(args[0]) == CRASH and os.environ.get("KOLO") != "2":
            sys.exit(f"{args[0]}: ZKUŠEBNÍ VÝPADEK – úloha schválně končí chybou.")
    elif command == "second":
        print(json.dumps(second_round(args[0], countries())))
    elif command == "join":
        join(args[0])
    else:
        sys.exit(f"Neznámý příkaz {command}")


if __name__ == "__main__":
    main(*sys.argv[1:])
