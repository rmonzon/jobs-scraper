"""Per-ATS adapters. Each adapter fetches a company's open roles and returns a
list of normalized job dicts:

    {
        "id":         str,   # stable, provider-assigned id
        "title":      str,
        "location":   str,
        "url":        str,   # link a human can open and apply
        "updated_at": str,   # ISO-ish timestamp or "" if the provider omits it
        "work_type":  str,   # "remote" | "hybrid" | "onsite" | "unknown"
        "offices":    list,  # provider office/region tags (may be empty)
    }

Adapters use only the standard library so the scraper runs under cron with no
`pip install` step.
"""

from __future__ import annotations

import email.utils
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from scraper.filters import work_arrangement

USER_AGENT = "jobs-scraper/1.0 (+personal job-tracker)"
TIMEOUT = 30

# Transient HTTP statuses worth retrying (rate limiting and gateway hiccups).
RETRY_STATUSES = {429, 502, 503, 504}
# Eightfold (Netflix) throttles after ~10 quick page requests and sends no
# Retry-After, so the backoff has to outlast its window: 5, 10, 20, 40, 60s
# (~2 min worst case per page). A 2/4/8s schedule was too short to recover.
MAX_ATTEMPTS = 6
BACKOFF_BASE = 5      # seconds; doubles each retry, capped at MAX_RETRY_WAIT
MAX_RETRY_WAIT = 60   # cap on any single wait, including a server's Retry-After
# Pause between pages of a paginated provider so we don't trip rate limits.
PAGE_DELAY = 2.0


class FetchError(RuntimeError):
    """Raised when a provider can't be reached or returns unusable data."""


def _retry_delay(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Seconds to wait before retrying: the server's Retry-After if it sent one
    (either delta-seconds or an HTTP date), else exponential backoff."""
    retry_after = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
    delay = None
    if retry_after.isdigit():
        delay = int(retry_after)
    elif retry_after:
        try:
            when = email.utils.parsedate_to_datetime(retry_after)
            delay = when.timestamp() - time.time()
        except (TypeError, ValueError):
            pass
    if delay is None or delay < 0:
        delay = BACKOFF_BASE * 2 ** attempt
    return min(delay, MAX_RETRY_WAIT)


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(MAX_ATTEMPTS):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUSES or attempt == MAX_ATTEMPTS - 1:
                raise FetchError(f"{url}: {exc}") from exc
            delay = _retry_delay(exc, attempt)
            print(f"[retry] HTTP {exc.code} from {url}; "
                  f"retrying in {delay:.0f}s ({attempt + 1}/{MAX_ATTEMPTS - 1})")
            time.sleep(delay)
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as exc:
            raise FetchError(f"{url}: {exc}") from exc


def _norm(job_id, title, location, url, updated_at, offices=None, *,
          workplace="", description="") -> dict:
    location = (location or "").strip()
    return {
        "id": str(job_id),
        "title": (title or "").strip(),
        "location": location,
        "url": url or "",
        "updated_at": updated_at or "",
        # Classified here, while the description is in hand, so snapshots store
        # just the label instead of every posting's full HTML body.
        "work_type": work_arrangement(location, description, workplace),
        # Provider-supplied office/region groupings (e.g. Greenhouse's "US",
        # "Ireland Locations"). More reliable than the free-text location for
        # country filtering. Empty for providers that don't expose it.
        "offices": offices or [],
    }


def greenhouse(cfg: dict) -> list[dict]:
    """Greenhouse public Job Board API. No auth required.
    Covers the vast majority of tech companies."""
    slug = cfg["slug"]
    # content=true also returns each job's `offices` (country/region grouping),
    # which the bare listing omits and which the location filter relies on.
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    data = _get_json(url)
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        offices = [o.get("name", "") for o in j.get("offices", [])]
        out.append(_norm(j.get("id"), j.get("title"), loc,
                         j.get("absolute_url"), j.get("updated_at"), offices,
                         description=j.get("content", "")))
    return out


def lever(cfg: dict) -> list[dict]:
    """Lever public postings API. No auth required."""
    slug = cfg["slug"]
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    data = _get_json(url)
    out = []
    for j in data:
        cats = j.get("categories") or {}
        # Lever createdAt is epoch millis; keep as string for stable diffing.
        out.append(_norm(j.get("id"), j.get("text"), cats.get("location"),
                         j.get("hostedUrl"), str(j.get("createdAt", "")),
                         workplace=j.get("workplaceType", ""),
                         description=j.get("descriptionPlain", "")))
    return out


def eightfold(cfg: dict) -> list[dict]:
    """Eightfold AI careers API (e.g. Netflix). Paginated via start/num."""
    base = cfg.get("base_url", "").rstrip("/")
    domain = cfg["domain"]
    # Eightfold ignores `num` and returns a fixed page (~10), so we advance
    # `start` by however many we actually got rather than by a requested size.
    start = 0
    out = []
    while True:
        if start:
            time.sleep(PAGE_DELAY)
        qs = urllib.parse.urlencode(
            {"domain": domain, "start": start, "num": 50})
        data = _get_json(f"{base}/api/apply/v2/jobs?{qs}")
        positions = data.get("positions", [])
        if not positions:
            break
        for p in positions:
            url = p.get("canonicalPositionUrl") or p.get("positionUrl") or ""
            out.append(_norm(p.get("id"), p.get("name"), p.get("location"),
                             url, str(p.get("t_create", "")),
                             workplace=p.get("work_location_option", "")))
        start += len(positions)
        if start >= data.get("count", 0):
            break
    return out


def ashby(cfg: dict) -> list[dict]:
    """Ashby public Job Board API. No auth required."""
    org = cfg["slug"]
    url = f"https://api.ashbyhq.com/posting-api/job-board/{org}"
    data = _get_json(url)
    out = []
    for j in data.get("jobs", []):
        addr = (j.get("address") or {}).get("postalAddress") or {}
        # Country/region are more reliable than the free-text location for
        # country filtering, same role Greenhouse's `offices` plays.
        offices = [v for v in (addr.get("addressCountry"), addr.get("addressRegion")) if v]
        out.append(_norm(j.get("id"), j.get("title"), j.get("location"),
                         j.get("jobUrl"), j.get("publishedAt"), offices,
                         workplace=j.get("workplaceType", ""),
                         description=j.get("descriptionPlain", "")))
    return out


ADAPTERS = {
    "greenhouse": greenhouse,
    "lever": lever,
    "eightfold": eightfold,
    "ashby": ashby,
}


def fetch(cfg: dict) -> list[dict]:
    provider = cfg.get("provider")
    adapter = ADAPTERS.get(provider)
    if adapter is None:
        raise FetchError(f"unknown provider {provider!r} for {cfg.get('company')}")
    return adapter(cfg)
