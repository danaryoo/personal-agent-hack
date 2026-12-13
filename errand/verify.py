"""Verifier: read the live review screen back and compare it to what the engine thinks it booked."""
from __future__ import annotations
import re
from datetime import date

DATE_RE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (\d{4})")
TIME_RE = re.compile(r"\b(\d{1,2}:\d{2} [AP]M)\b")


def read_page(text: str) -> dict:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    d = DATE_RE.search(text)
    t = TIME_RE.search(text)
    loc = next((l for l in lines if l.startswith("Quest Diagnostics - ")), "")
    addr = ""
    if loc:
        i = lines.index(loc)
        j = next((k for k in range(i + 1, len(lines)) if DATE_RE.search(lines[k])), i + 3)   # address = every line up to the date line
        addr = ", ".join(l for l in lines[i + 1:j] if l != "Edit")
    return {"header": "Review and confirm" if "Review and confirm" in text else "",
            "date": d.group(0) if d else "", "time": t.group(1) if t else "", "location": loc, "address": addr}


def verify(page_text: str, chosen_slot: dict, review_details: dict) -> dict:
    page = read_page(page_text)
    mm = []
    if not page["header"]:
        mm.append({"field": "screen", "expected": "Review and confirm", "page": ""})
    try:
        d = date.fromisoformat(chosen_slot.get("date", ""))
        exp_date_s = d.strftime("%B ") + str(d.day) + d.strftime(", %Y")
    except ValueError:
        exp_date_s = chosen_slot.get("date", "")
    for field, exp in [("date", exp_date_s), ("time", chosen_slot.get("time", "")),
                       ("location", review_details.get("location", "")),
                       ("address", review_details.get("address", ""))]:
        if (exp or "").strip() != (page.get(field) or "").strip():
            mm.append({"field": field, "expected": exp, "page": page.get(field)})
    for f in ("date", "time"):
        if review_details.get(f) and review_details[f] != page[f]:
            mm.append({"field": "review_details." + f, "expected": review_details[f], "page": page[f]})
    return {"verified": not mm, "mismatches": mm, "page_values": page}
