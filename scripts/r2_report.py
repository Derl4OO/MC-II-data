#!/usr/bin/env python3
"""What rclone really uploaded and deleted (F-0825), from its output. Run only after rclone ended without an error.

    python3 scripts/r2_report.py r2.log

R2 gives every uploaded file a version. rclone 1.60 then asks for that version and R2 answers 501 (Not Implemented),
so an uploaded file is logged as "Failed to copy", not "Copied". The next attempt of rclone compares the checksums and
has nothing to transfer. rclone ends without an error only when its last attempt succeeded, so by then every file it
once failed to copy is on R2 and counts as uploaded. Each file counts once, however many attempts it took.
"""
import re
import sys

LINE = re.compile(r"(?:INFO|ERROR)\s*: (.+?): (Copied \(|Deleted$|Failed to copy: )")


def count(lines):
    """(uploaded, of that confirmed only by another attempt, deleted)"""
    copied, retried, deleted = set(), set(), set()
    for line in lines:
        m = LINE.search(line.rstrip())
        if m:
            {"C": copied, "D": deleted, "F": retried}[m.group(2)[0]].add(m.group(1))
    return len(copied | retried), len(retried - copied), len(deleted)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8", errors="replace") as f:
        uploaded, retried, deleted = count(f)
    print(f"nahráno {uploaded} změněných souborů ({retried} potvrdil až další průchod), smazáno {deleted}")
