"""Search key of a name (F-0713): lower case, accents removed, letters from config/translit.json (ł, ß, đ, ø, æ,
Cyrillic, Greek → Latin), everything outside a–z and 0–9 a space. The apps do the same with their copy of the table.

official(): Latin spelling as on road signs (Z-028) – Serbian, Macedonian, Bulgarian, Greek norms from the "official"
part of the same file. Same steps in the apps (navigation texts); see "_official" in the file."""
import json
import os
import re
import unicodedata

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "translit.json")
with open(_PATH, encoding="utf-8") as _f:
    _TABLE = json.load(_f)
LETTERS = _TABLE["letters"]
OFFICIAL = _TABLE.get("official", {})

DIAERESIS = "̈"


def normalize(text):
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))
    plain = "".join(LETTERS.get(ch, ch) for ch in plain)
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def legacy_normalize(text):
    """The key as data built it before B1b („Łódź“ → „odz“). Files are also written under it, for apps older than
    iOS 0.8.39 / Android 0.5.40 (they search only with it)."""
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def is_latin(text):
    """True when every letter of the text is Latin (or there is no letter)."""
    return all("LATIN" in unicodedata.name(ch, "") for ch in text if ch.isalpha())


def _base(ch):
    """(letter for the table, has Greek diaeresis): whole lower-case letter if the table knows it (й, ѓ), else without marks."""
    low = ch.lower()
    decomposed = unicodedata.normalize("NFD", low)
    return decomposed[0], DIAERESIS in decomposed[1:]


def _word(word, rules):
    letters = rules.get("letters", {})
    groups, start, end = rules.get("groups", {}), rules.get("start", {}), rules.get("end", {})
    after_u = rules.get("afterU")
    keys, marks = [], []
    for ch in word:
        low = ch.lower()
        base, mark = (low, False) if low in letters else _base(ch)
        keys.append(base if base in letters else low)
        marks.append(mark)
    out, i, n = [], 0, len(word)
    while i < n:
        pair = "".join(keys[i:i + 2]) if i + 1 < n and not marks[i + 1] else None
        rest = "".join(keys[i:])
        if rest in end and (i > 0):
            out.append(end[rest]); break
        if after_u and pair and keys[i] in after_u["vowels"] and keys[i + 1] == "υ":
            nxt = keys[i + 2] if i + 2 < n else None
            consonant = after_u["voiceless"] if nxt is None or nxt in after_u["voicelessNext"] else after_u["voiced"]
            out.append(after_u["vowels"][keys[i]] + consonant); i += 2; continue
        if pair and i == 0 and pair in start:
            out.append(start[pair]); i += 2; continue
        if pair and pair in groups:
            out.append(groups[pair]); i += 2; continue
        out.append(letters[keys[i]] if keys[i] in letters else word[i])
        i += 1
    result = "".join(out)
    if len(word) > 1 and word.isupper():
        return result.upper()
    if word[:1].isupper():
        return result[:1].upper() + result[1:]
    return result


def official(text, lang):
    """Latin as on road signs for a language of config/countries.json "translit" (sr, mk, bg, el); text unchanged
    when the language has no rules."""
    rules = OFFICIAL.get(lang or "")
    if not rules or not text:
        return text
    text = unicodedata.normalize("NFC", text)
    return re.sub(r"[^\W\d_]+", lambda m: _word(m.group(0), rules), text)
