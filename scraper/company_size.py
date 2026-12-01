"""Company size for the Remote US feed (Startup / Mid-size / Large).

Ashby publishes no headcount, so sizes come from People Data Labs (PDL), in
this order of precedence for each company's website domain:

  1. ``seeds/company_size_overrides.json``: your manual corrections,
     e.g. {"perplexity.ai": "1001-5000"}. Always wins.
  2. PDL's Company Enrichment API, only if ``PDL_API_KEY`` is set (local
     .env / repo secret). Fresher, but needs a PDL account. Results are cached
     in data/remote/sizes.json (180 days for matches, 60 for misses), lookups
     are paced to 10/minute and capped per month
     (``remote_feed.size_lookups_per_month``).
  3. PDL's free company dataset (CC BY 4.0, ~37M companies, updated
     quarterly), imported locally with ``remote.py --import-sizes <file>``.
     Only the sizes of Ashby companies are kept, in the committed
     ``seeds/company_sizes.json``, so CI needs no key or download. Sizes of
     fast-growing startups can lag behind reality; use overrides for those.

A company with none of these shows as "Size unknown".
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import os
import zipfile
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

SEEDS_DIR = Path(__file__).resolve().parent.parent / "seeds"
DATASET_FILE = SEEDS_DIR / "company_sizes.json"
OVERRIDES_FILE = SEEDS_DIR / "company_size_overrides.json"
# PDL's canonical size ranges. Anything else in the dataset's size column is a
# misparsed row and is ignored.
SIZES = ["1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000",
         "5001-10000", "10001+"]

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
    if not key:  # the API is optional; the dataset and overrides still apply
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


# ---- free dataset import -------------------------------------------------------

def normalize_domain(website: str) -> str:
    """"https://www.Acme.com/careers" -> "acme.com"."""
    host = (website or "").strip().lower().split("://")[-1]
    return host.split("/")[0].split("?")[0].split(":")[0].removeprefix("www.")


_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}


def domain_candidates(domain: str) -> list[str]:
    """The domain, then its parent: boards often list a careers subdomain
    ("careers.quora.com") while the dataset has the company's root domain.
    Keeps three labels for country suffixes like "acme.co.uk"."""
    labels = domain.split(".")
    keep = 3 if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL and len(labels[-1]) == 2 else 2
    parent = ".".join(labels[-keep:])
    return [domain] if parent == domain or len(labels) <= keep else [domain, parent]


def _open_text(path: Path):
    """Open the dataset whatever its packaging. PDL serves a gzip file named
    .csv.zip, so sniff the magic bytes instead of trusting the extension."""
    with open(path, "rb") as f:
        magic = f.read(4)
    if magic[:2] == b"\x1f\x8b":
        return gzip.open(path, "rt", encoding="utf-8", newline="")
    if magic == b"PK\x03\x04":
        z = zipfile.ZipFile(path)
        member = next(n for n in z.namelist() if not n.endswith("/"))
        return io.TextIOWrapper(z.open(member), encoding="utf-8", newline="")
    return open(path, encoding="utf-8", newline="")


def import_dataset(path: Path, domains: set[str]) -> dict:
    """Stream PDL's free company CSV once and keep the size of every domain we
    care about. Writes seeds/company_sizes.json and returns import stats."""
    wanted = {c for d in domains if d for c in domain_candidates(d)}
    best: dict[str, dict] = {}
    rows = bad = 0
    started = time.time()
    with _open_text(path) as f:
        # The file escapes quotes with backslashes (\"), not by doubling them.
        reader = csv.DictReader(f, escapechar="\\")
        for row in reader:
            rows += 1
            if rows % 5_000_000 == 0:
                print(f"[import] {rows:,} rows…")
            domain = normalize_domain(row.get("website") or "")
            if domain not in wanted:
                continue
            size = (row.get("size") or "").strip()
            if size not in SIZES:
                bad += 1
                continue
            # Several rows can share a domain (old pages, subsidiaries); keep
            # the largest, which is almost always the company itself.
            if domain not in best or SIZES.index(size) > SIZES.index(best[domain]["size"]):
                founded = (row.get("founded") or "").strip()
                best[domain] = {"size": size,
                                "founded": int(founded) if founded.isdigit() else None}
    data = {
        "_source": "People Data Labs Free Company Dataset, CC BY 4.0 "
                   "(https://docs.peopledatalabs.com/docs/free-company-dataset)",
        "_regenerate": "python3 remote.py --import-sizes <free_company_dataset file>",
        "imported": date.today().isoformat(),
        "searched": len(wanted),
        "sizes": dict(sorted(best.items())),
        # Domains looked for but absent, so newer domains read as "not checked".
        "not_found": sorted(d for d in domains if d and not any(
            c in best for c in domain_candidates(d))),
    }
    SEEDS_DIR.mkdir(parents=True, exist_ok=True)
    DATASET_FILE.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n",
                            encoding="utf-8")
    return {"rows": rows, "matched": len(best), "searched": len(wanted),
            "skipped_bad_size": bad, "seconds": round(time.time() - started)}


# ---- resolving a domain to a size -------------------------------------------------

def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def sources(data_dir: Path) -> dict:
    dataset = _read(DATASET_FILE)
    return {
        "overrides": {normalize_domain(k): v for k, v in _read(OVERRIDES_FILE).items()
                      if not k.startswith("_") and v in SIZES},
        "api": load(data_dir)["companies"],
        "dataset": dataset.get("sizes", {}),
        "dataset_missing": set(dataset.get("not_found", [])),
        "dataset_imported": dataset.get("imported", ""),
    }


def resolve(domain: str, src: dict) -> dict | None:
    """The size entry for a domain from the highest-precedence source, or None
    if no source has a size for it."""
    if domain in src["overrides"]:
        return {"status": "ok", "size": src["overrides"][domain], "source": "override"}
    api = src["api"].get(domain)
    if api and api.get("status") == "ok" and headcount(api) is not None:
        return {**api, "source": "pdl-api"}
    for candidate in domain_candidates(domain):
        if candidate in src["dataset"]:
            return {"status": "ok", **src["dataset"][candidate], "source": "pdl-dataset"}
    return None


def summary(data_dir: Path, domains: list[str]) -> dict:
    """Coverage for the given domains: counts per bucket, ``unknown`` (checked,
    no size anywhere) and ``unchecked`` (newer than the last dataset import and
    not looked up through the API either)."""
    src = sources(data_dir)
    out = {"startup": 0, "mid": 0, "large": 0, "unknown": 0, "unchecked": 0}
    for d in domains:
        entry = resolve(d, src)
        if entry:
            out[bucket_for(headcount(entry))] += 1
        elif d in src["dataset_missing"] or d in src["api"]:
            out["unknown"] += 1
        else:
            out["unchecked"] += 1
    out["imported"] = src["dataset_imported"]
    return out


SOURCE_NOTE = {"override": "your override",
               "pdl-api": "People Data Labs API",
               "pdl-dataset": "People Data Labs free dataset"}


def describe(entry: dict | None) -> tuple[str, str, str]:
    """(bucket, label, source) for the UI, e.g.
    ("startup", "51-200 employees", "People Data Labs free dataset")."""
    if not entry or entry.get("status") != "ok":
        return "unknown", "", ""
    n = headcount(entry)
    label = (f"{entry['size']} employees" if entry.get("size")
             else f"~{n:,} employees" if n is not None else "")
    return bucket_for(n), label, SOURCE_NOTE.get(entry.get("source", ""), "")
