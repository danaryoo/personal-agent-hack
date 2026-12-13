"""Turn spoken or model-formatted values into what the booking forms accept. Returns None when unreadable."""
from __future__ import annotations
import re
import unicodedata
from datetime import date

_MONTHS = [("jan", "ene", "ਜਨ"), ("feb", "ਫ਼ਰ", "ਫਰ"), ("mar", "ਮਾਰ"), ("apr", "abr", "ਅਪ੍ਰੈ", "ਅਪਰੈ"), ("may", "ਮਈ"),
           ("jun", "ਜੂਨ"), ("jul", "ਜੁਲਾ"), ("aug", "ago", "ਅਗ"), ("sep", "set", "ਸਤੰ"), ("oct", "ਅਕਤੂ"),
           ("nov", "ਨਵੰ"), ("dec", "dic", "ਦਸੰ")]


def dob(value) -> str | None:
    """MM/DD/YYYY from ISO, numeric (month first unless it cannot be) or a month name in EN, ES or PA."""
    s = unicodedata.normalize("NFC", str(value or "")).strip().lower()
    nums = [int(n) for n in re.findall(r"\d+", s)]
    y = m = d = None
    iso = re.match(r"^(\d{4})\D+(\d{1,2})\D+(\d{1,2})$", s)
    if iso:
        y, m, d = map(int, iso.groups())
    elif len(nums) == 3:
        m, d, y = nums
        if m > 12:
            m, d = d, m
    elif len(nums) == 2:
        words = re.findall(r"[\u0a00-\u0a7f]+|[^\W\d_]+", s)
        for i, names in enumerate(_MONTHS, 1):
            if any(w.startswith(unicodedata.normalize("NFC", n)) for w in words for n in names):
                m, (d, y) = i, nums
                break
    if m is None:
        return None
    if y < 100:
        y += 2000 if y <= date.today().year % 100 else 1900
    try:
        born = date(y, m, d)
    except ValueError:
        return None
    return born.strftime("%m/%d/%Y") if date(1900, 1, 1) <= born <= date.today() else None


def sex(value) -> str | None:
    s = str(value or "").strip().lower()
    if re.search(r"female|femenin|mujer|woman|\baurat\b|\bkudi\b|ਔਰਤ|ਕੁੜੀ|ਮਹਿਲਾ|^f$", s):
        return "female"
    if re.search(r"\bmale\b|masculin|hombre|\bman\b|\bmard\b|\bmunda\b|ਮਰਦ|ਆਦਮੀ|ਮੁੰਡਾ|ਪੁਰਸ਼|^m$", s):
        return "male"
    return None


# digits spoken as Korean words come through as words ("3이 3" is 3 2 3)
_KO_DIGITS = str.maketrans({"영": "0", "공": "0", "일": "1", "이": "2", "삼": "3", "사": "4", "오": "5", "육": "6", "륙": "6",
                            "칠": "7", "팔": "8", "구": "9"})


def latin(value) -> bool:
    """True when every letter is Latin (accents included). The booking form rejects other scripts."""
    return all("LATIN" in unicodedata.name(c, "") for c in str(value or "") if c.isalpha())


def phone(value) -> str | None:
    said = re.sub(r"(입니다|이에요|예요|이요|요)(?=\W*$)", "", str(value or "").strip())
    digits = re.sub(r"\D", "", said.translate(_KO_DIGITS))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


FORM_FIELDS = {"dob": dob, "sex": sex, "phone": phone}


# ZIP codes and phone numbers are often heard as words: "nueve cuatro uno uno siete"
_WORDS = {"zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "cero": 0, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
          "ਸਿਫ਼ਰ": 0, "ਜ਼ੀਰੋ": 0, "ਇੱਕ": 1, "ਦੋ": 2, "ਤਿੰਨ": 3, "ਚਾਰ": 4, "ਪੰਜ": 5, "ਛੇ": 6, "ਸੱਤ": 7, "ਅੱਠ": 8, "ਨੌਂ": 9, "ਨੌ": 9,
          "영": 0, "공": 0, "일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
_WORDS = {unicodedata.normalize("NFC", k): v for k, v in _WORDS.items()}
_ONE = "(?:" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r"|\d+)"
_END = r"(?![^\s,.\-!?।])"                               # a whole word, not the start of a longer one
_RUN = re.compile(rf"(?<![^\s,.\-¿¡]){_ONE}{_END}(?:[\s,.\-]+{_ONE}{_END}){{2,}}", re.I)


def spoken_digits(text: str) -> str:
    """Join three or more digit words (or digits) in a row into one number; leave everything else alone."""
    def join(m):
        parts = re.findall(r"[^\s,.\-]+", m.group(0))
        return "".join(p if p.isdigit() else str(_WORDS[p.lower()]) for p in parts)
    return _RUN.sub(join, unicodedata.normalize("NFC", str(text or "")))
