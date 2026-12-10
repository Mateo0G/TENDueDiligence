"""Number and text normalization for matching key values in Python:
"$256.5K" == "$256,500" ~= "about $256,500"; "$1.97 million" == "$1,970,000";
"Oct. 27, 2026" == "October 27, 2026"."""
import re

_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mm": 1e6, "mn": 1e6, "million": 1e6,
          "b": 1e9, "bn": 1e9, "billion": 1e9}
_NUM = re.compile(r"(?<![\w.])(\$)?\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?(k|thousand|mm|mn|m|million|bn|b|billion)?"
                  r"(?![\w])(\s?%|x)?", re.I)
_MONTHS = {m[:3]: m for m in ["january", "february", "march", "april", "may", "june", "july", "august",
                              "september", "october", "november", "december"]}


def numbers(text: str) -> list[tuple[float, str]]:
    """(value, unit) for every number in `text`; unit is '%', 'x', '$' or ''."""
    out = []
    for m in _NUM.finditer(text):
        dollar, whole, frac, scale, suffix = m.groups()
        try:
            v = float(whole.replace(",", "") + (frac or ""))
        except ValueError:
            continue
        if scale:
            v *= _SCALE[scale.lower()]
        unit = (suffix or "").strip().lower() or ("$" if dollar else "")
        out.append((v, unit))
    return out


def norm_text(s: str) -> str:
    s = s.lower().replace("’", "'").replace("–", "-").replace("—", "-").replace(" ", " ")
    s = re.sub(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?(?=\s+\d)",
               lambda m: _MONTHS[m.group(1)[:3]], s)
    return re.sub(r"\s+", " ", s)


def _close(a: float, b: float) -> bool:
    return a == b or (a and abs(a - b) / abs(a) <= 0.005)


def key_value_present(key: str, text: str, text_numbers: list[tuple[float, str]] | None = None) -> bool:
    """Is this key value in `text`? String match after normalization, or --
    for numeric key values -- every number in the key appears in the text
    (same unit class, within 0.5%). A key ending in a partial number
    ("$256,5") is a prefix match on the digits."""
    nk, nt = norm_text(key), norm_text(text)
    if nk in nt:
        return True
    if re.search(r"[\d],\d{1,2}$", key):  # truncated figure: prefix match on digits
        digits = re.sub(r"\D", "", key)
        return any(digits and re.sub(r"\D", "", m.group(0)).startswith(digits)
                   for m in re.finditer(r"\$?\d[\d,]*(?:\.\d+)?", text))
    knums = numbers(key)
    if not knums:
        return False
    tnums = text_numbers if text_numbers is not None else numbers(text)
    words = [w for w in re.findall(r"[a-z]{3,}", nk) if w not in _SCALE and w not in ("about", "and", "the")]
    for kv, ku in knums:
        if not any(_close(kv, tv) and (ku == tu or {ku, tu} <= {"", "$"}) for tv, tu in tnums):
            return False
    return all(w in nt for w in words[:2]) if words and not re.match(r"^\$?[\d.,]+\s?(million|billion|k)?$", nk) else True
