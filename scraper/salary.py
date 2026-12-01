"""Salary for Remote US roles, from Ashby postings.

Two sources, in order of trust:

  1. Ashby's structured compensation (``?includeCompensation=true``):
     min/max, currency and interval per component, plus equity/bonus flags
     and per-location tiers ("US Premium (NYC, SF, LA, Seattle)").
  2. A pay range written in the job description, which many companies add
     for US pay-transparency laws ("The base salary range for this role is
     $180,000 - $220,000"). Only two-number dollar ranges at plausible pay
     levels count, and a range near words like "salary" or "base" is
     preferred, so stipends ("$500 home office"), funding ("raised $43M") and
     revenue ("$0-30m") are ignored. These are marked as coming from the
     description because they're a best guess.

Result shape (or None):
    {"min": 142200, "max": 216500, "currency": "USD", "interval": "year",
     "equity": True, "bonus": False, "source": "ashby" | "description",
     "tiers": [{"title": "...", "summary": "..."}]}   # only if >1 tier
"""

from __future__ import annotations

import re

_INTERVALS = {"1 YEAR": "year", "1 MONTH": "month", "1 WEEK": "week",
              "1 DAY": "day", "1 HOUR": "hour"}
HOURS_PER_YEAR = 2080


def _structured(comp: dict) -> dict | None:
    components = comp.get("summaryComponents") or []
    salaries = [c for c in components
                if c.get("compensationType") == "Salary"
                and isinstance(c.get("minValue"), (int, float))]
    if not salaries:
        return None
    # A posting can list a USD and a CAD component; the feed is US roles.
    pick = next((c for c in salaries if c.get("currencyCode") == "USD"), salaries[0])
    lo = pick["minValue"]
    hi = pick.get("maxValue") if isinstance(pick.get("maxValue"), (int, float)) else lo
    types = {c.get("compensationType") for c in components}
    tiers = [{"title": (t.get("title") or "").strip(),
              "summary": (t.get("tierSummary") or "").strip()}
             for t in comp.get("compensationTiers") or [] if t.get("tierSummary")]
    out = {
        "min": int(lo), "max": int(max(lo, hi)),
        "currency": pick.get("currencyCode") or "USD",
        "interval": _INTERVALS.get(pick.get("interval") or "", "year"),
        "equity": bool(types & {"EquityPercentage", "EquityCashValue"}),
        "bonus": "Bonus" in types,
        "source": "ashby",
    }
    if len(tiers) > 1:
        out["tiers"] = tiers[:8]
    return out


# "$180,000", "$142.2K", "$150k", "$180,000/year" (the /year is skipped).
_AMOUNT = r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?([kK])?(?:\s?/\s?(?:year|yr|annum))?"
# The trailing context is a lookahead so it can't swallow the next range
# ("$125,320 - $142,783 CAD. For US: $150,000 - $170,000").
_RANGE = re.compile(_AMOUNT + r"\s*(?:-|–|—|to)\s*" + _AMOUNT
                    + r"(?=(?P<after>.{0,24}))", re.S)
_HOURLY_AFTER = re.compile(r"^\s*(?:/\s?h(?:ou)?r|per\s+hour|an\s+hour|hourly)", re.I)
_NON_USD_AFTER = re.compile(r"^\s*(?:CAD|CA\$|AUD|GBP|EUR|SGD|NZD|MXN)\b|^\s*\(?\s*CAD", re.I)
_MILLIONS_AFTER = re.compile(r"^\s*(?:m|mm|million|b|bn|billion)\b", re.I)
_PAY_WORDS = re.compile(r"salary|base|compensation|pay\b|pay range|ote|wage|hourly rate", re.I)


def _value(num: str, k: str | None) -> float:
    v = float(num.replace(",", ""))
    return v * 1000 if k else v


def from_description(text: str) -> dict | None:
    if not text or "$" not in text:
        return None
    candidates = []
    for m in _RANGE.finditer(text):
        after = m.group("after")
        if _NON_USD_AFTER.match(after) or _MILLIONS_AFTER.match(after):
            continue
        lo, hi = _value(m.group(1), m.group(2)), _value(m.group(3), m.group(4))
        # "$150-$200K": the K on the upper bound applies to both.
        if m.group(4) and not m.group(2) and lo < 1000:
            lo *= 1000
        if not 0 < lo <= hi or hi > 4 * lo:
            continue
        if _HOURLY_AFTER.match(after) and 10 <= lo and hi <= 500:
            interval = "hour"
        elif 20_000 <= lo and hi <= 2_000_000:
            interval = "year"
        else:
            continue
        before = text[max(0, m.start() - 140):m.start()]
        # Equity counts only when stated with the range ("... + equity").
        equity = "equity" in text[m.end():m.end() + 30].lower()
        candidates.append((not _PAY_WORDS.search(before), m.start(),
                           {"min": int(lo), "max": int(hi), "currency": "USD",
                            "interval": interval, "equity": equity}))
    if not candidates:
        return None
    best = min(candidates, key=lambda c: (c[0], c[1]))[2]
    return {**best, "bonus": False, "source": "description"}


def parse(job: dict) -> dict | None:
    """Salary for an Ashby posting (fetched with includeCompensation=true)."""
    return (_structured(job.get("compensation") or {})
            or from_description(job.get("descriptionPlain") or ""))


def annual_usd(salary: dict | None) -> tuple[int, int] | None:
    """(min, max) per year in USD, for filtering and sorting; None for
    non-USD or missing salaries (those are never converted)."""
    if not salary or salary.get("currency") != "USD":
        return None
    factor = {"year": 1, "month": 12, "week": 52, "day": 260,
              "hour": HOURS_PER_YEAR}.get(salary.get("interval"), 1)
    return salary["min"] * factor, salary["max"] * factor
