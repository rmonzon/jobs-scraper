"""Company size for the Remote US feed, from People Data Labs (PDL).

Neither Ashby nor any free keyless source carries headcount, so companies are
looked up by website domain in PDL's Company Enrichment API:

    GET https://api.peopledatalabs.com/v5/company/enrich?website=<domain>
    header X-Api-Key: $PDL_API_KEY      (local: .env; CI: repo secret)

PDL bills per match (a 404 "no match" is free), and the free plan is small
and rate-limited to 10 requests/minute, so this module is deliberately
stingy:

  * every domain is looked up once and cached in data/remote/sizes.json
    (matches for 180 days, "not found" for 60);
  * lookups are paced to the rate limit and capped per calendar month
    (``remote_feed.size_lookups_per_month``, default 90);
  * an auth, quota or rate-limit error stops lookups for the rest of the run.

Without a key nothing is looked up and every company shows as "Unknown".
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from scraper import adapters

PDL_URL = "https://api.peopledatalabs.com/v5/company/enrich"
KEY_ENV = "PDL_API_KEY"
MIN_LIKELIHOOD = 6          # PDL's recommended floor for accurate matches
MATCH_TTL_DAYS = 180        # headcount moves slowly
MISS_TTL_DAYS = 60          # small companies get added to PDL over time
REQUEST_GAP_S = 6.5         # free plan: 10 requests / minute
DEFAULT_MONTHLY_CAP = 90

# Buckets shown in the UI, by employee count (inclusive upper bounds).
BUCKETS = [("startup", 200), ("mid", 1000), ("large", None)]


def bucket_for(employees: int | None) -> str:
    if employees is None:
        return "unknown"
    for name, upper in BUCKETS:
        if upper is None or employees <= upper:
            return name
    return "unknown"


def _range_low(size: str) -> int | None:
    """PDL's ``size`` enum ("11-50", "10001+") -> its lower bound."""
    digits = (size or "").replace(",", "").split("-")[0].rstrip("+").strip()
    return int(digits) if digits.isdigit() else None


def headcount(entry: dict) -> int | None:
    """Best single employee number for bucketing. Prefers PDL's self-reported
    ``size`` range (its lower bound) over ``employee_count``, which counts
    only the profiles PDL has and so runs low."""
    low = _range_low(entry.get("size") or "")
    if low is not None:
        return low
    count = entry.get("employee_count")
    return count if isinstance(count, int) else None


def _path(data_dir: Path) -> Path:
    return data_dir / "remote" / "sizes.json"


def load(data_dir: Path) -> dict:
    try:
        cache = json.loads(_path(data_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        cache = {}
    cache.setdefault("companies", {})
    cache.setdefault("usage", {})
    return cache


def _save(data_dir: Path, cache: dict) -> None:
    path = _path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _due(entry: dict | None, today: date) -> bool:
    if not entry:
        return True
    ttl = MATCH_TTL_DAYS if entry.get("status") == "ok" else MISS_TTL_DAYS
    try:
        checked = date.fromisoformat(entry.get("checked", ""))
    except ValueError:
        return True
    return checked + timedelta(days=ttl) <= today


class StopLookups(RuntimeError):
    """Auth, quota or rate-limit problem: no point trying more this run."""


def lookup(domain: str, key: str) -> dict:
    """One enrichment call. Returns a cache entry; raises StopLookups for
    errors that will hit every following request too."""
    qs = urllib.parse.urlencode({"website": domain,
                                 "min_likelihood": MIN_LIKELIHOOD})
    req = urllib.request.Request(f"{PDL_URL}?{qs}", headers={
        "X-Api-Key": key, "User-Agent": adapters.USER_AGENT,
        "Accept": "application/json"})
    today = date.today().isoformat()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"status": "not_found", "checked": today}
        if exc.code in (401, 402, 403, 429):
            reason = {401: "invalid PDL_API_KEY", 402: "PDL credits used up",
                      403: "PDL key not allowed to use company enrichment",
                      429: "PDL rate limit hit"}[exc.code]
            raise StopLookups(f"{reason} (HTTP {exc.code})") from exc
        raise
    return {
        "status": "ok",
        "checked": today,
        "name": data.get("display_name") or data.get("name") or "",
        "size": data.get("size") or "",
        "employee_count": data.get("employee_count"),
        "founded": data.get("founded"),
        "stage": data.get("latest_funding_stage") or "",
        "likelihood": data.get("likelihood"),
    }


def enrich(data_dir: Path, domains: list[str], config: dict) -> dict:
    """Look up the domains that are new or stale, within the monthly cap.
    Returns a small report for logging and the board status."""
    key = os.environ.get(KEY_ENV, "").strip()
    cache = load(data_dir)
    today = date.today()
    pending = sorted({d for d in domains
                      if d and _due(cache["companies"].get(d), today)})
    report = {"looked_up": 0, "pending": len(pending), "error": ""}

    def done():
        cache["last_run"] = {**report, "at": today.isoformat()}
        _save(data_dir, cache)
        return report

    if not pending:
        return done()
    if not key:
        report["error"] = f"{KEY_ENV} not set"
        return done()

    month = today.strftime("%Y-%m")
    cap = int(config.get("remote_feed", {}).get(
        "size_lookups_per_month", DEFAULT_MONTHLY_CAP))
    used = cache["usage"].get(month, 0)
    budget = max(0, cap - used)
    if not budget:
        report["error"] = f"monthly lookup cap reached ({cap})"
        return done()

    print(f"[sizes] looking up {min(budget, len(pending))} of "
          f"{len(pending)} companies (≈{REQUEST_GAP_S:.0f}s each)")
    for i, domain in enumerate(pending[:budget]):
        if i:
            time.sleep(REQUEST_GAP_S)
        try:
            entry = lookup(domain, key)
        except StopLookups as exc:
            report["error"] = str(exc)
            print(f"[sizes] stopping: {exc}")
            break
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            print(f"[sizes] {domain}: {exc}")   # transient; retried next run
            continue
        finally:
            # Count every request against the cap: misses are free per the
            # docs, but over-counting is the safe side of a quota.
            cache["usage"][month] = cache["usage"].get(month, 0) + 1
        cache["companies"][domain] = entry
        report["looked_up"] += 1
        _save(data_dir, cache)  # keep progress if the run dies midway
    report["pending"] = len(pending) - report["looked_up"]
    return done()


def summary(data_dir: Path, domains: list[str]) -> dict:
    """Coverage for the given domains: counts per bucket, ``unknown`` (PDL has
    no match or no size for it) and ``unchecked`` (not looked up yet)."""
    cache = load(data_dir)["companies"]
    out = {"startup": 0, "mid": 0, "large": 0, "unknown": 0, "unchecked": 0}
    for d in domains:
        entry = cache.get(d)
        if not entry:
            out["unchecked"] += 1
        else:
            out[bucket_for(headcount(entry)) if entry.get("status") == "ok"
                else "unknown"] += 1
    return out


def describe(entry: dict | None) -> tuple[str, str]:
    """(bucket, label) for the UI, e.g. ("startup", "51-200 employees")."""
    if not entry or entry.get("status") != "ok":
        return "unknown", ""
    n = headcount(entry)
    label = (f"{entry['size']} employees" if entry.get("size")
             else f"~{n:,} employees" if n is not None else "")
    return bucket_for(n), label
