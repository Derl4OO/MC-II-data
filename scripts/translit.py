"""Search key of a name (F-0713): lower case, accents removed, letters from config/translit.json (ł, ß, đ, ø, æ,
Cyrillic, Greek → Latin), everything outside a–z and 0–9 a space. The apps do the same with their copy of the table."""
import json
import os
import re
import unicodedata

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "translit.json")
with open(_PATH, encoding="utf-8") as _f:
    LETTERS = json.load(_f)["letters"]


def normalize(text):
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))
    plain = "".join(LETTERS.get(ch, ch) for ch in plain)
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()
