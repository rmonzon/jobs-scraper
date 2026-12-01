"""Remote-US feed: remote, US-based roles from *every* company on Ashby.

Ashby's public API is per company (``/posting-api/job-board/<slug>``) and has
no cross-company search, so this works in three steps:

  1. **Discover** board slugs. Common Crawl's URL index lists every
     ``jobs.ashbyhq.com/<slug>/...`` page it crawled; the first path segment is
     the slug. Refreshed weekly and merged with the committed seed list
     (``seeds/ashby_slugs.txt``) so a flaky or slow index never leaves the feed
     empty.
  2. **Scan** every board concurrently and keep listed roles that are
     ``workplaceType == "Remote"``, located in the US, and whose title matches
     the configured keywords.
  3. **Diff** against the previous scan: a role is new the first day it shows
     up on a board we had already scanned, so newly-discovered boards (and the
     very first run) seed silently instead of flooding the page.

Everything lives under ``data/remote/``, separate from the tracked-companies
state, and the page data is written to ``dashboard/remote-data.js``.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from scraper import adapters, company_size, salary
from scraper.dashboard import _relative
from scraper.filters import is_us, make_filter, work_arrangement

REMOTE_DIRNAME = "remote"
SEEDS_FILE = Path(__file__).resolve().parent.parent / "seeds" / "ashby_slugs.txt"

# includeCompensation adds each posting's structured pay ranges.
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true"
ASHBY_BOARD = "https://jobs.ashbyhq.com/{}"

CC_COLLINFO = "https://index.commoncrawl.org/collinfo.json"
CC_INDEXES = 4                 # most recent crawls to harvest (~monthly each)
CC_ATTEMPTS = 3                # the index server 502/504s regularly; retry with backoff
# Older indexes often 504 on every page; cap the whole harvest so a bad day
# costs minutes, not the CI job. Whatever was found by then is kept.
DISCOVERY_BUDGET_S = 8 * 60
CC_MAX_PAGE_FAILURES = 2       # consecutive failed pages before skipping an index
DISCOVERY_MAX_AGE_DAYS = 7     # re-harvest Common Crawl weekly
MISSING_RECHECK_DAYS = 7       # boards that 404'd are skipped for a week
WORKERS = 6                    # concurrent board fetches (stay polite)

# Board slugs as they appear in URLs: letters, digits, dot, dash, underscore,
# and the occasional space ("abode money"). Lowercased; Ashby is
# case-insensitive. Rejects asset paths and obvious junk.
_SLUG_OK = re.compile(r"^[a-z0-9][a-z0-9._\- ]{0,80}$")
_NOT_SLUGS = {"api", "embed", "static", "assets", "favicon.ico", "robots.txt",
              "sitemap.xml", "jobs", "careers"}
# "Latin America" etc. would otherwise match the "america" US signal.
_NON_US_AMERICA = re.compile(r"\b(?:latin|south|central)\s+america", re.I)
# Some boards stamp their US HQ address on every posting, so a "Remote" role
# titled "Frontend Engineer, Europe" looks US-based. A non-US region in the
# title overrides the address.
_NON_US_TITLE = re.compile(
    r"\b(?:europe|european|emea|apac|apj|latam|anz|uk|united kingdom|ireland|"
    r"canada|mexico|brazil|india|germany|france|spain|poland|portugal|"
    r"netherlands|australia|japan|singapore)\b", re.I)


# ---- small file helpers -------------------------------------------------------

def _dir(data_dir: Path) -> Path:
    return data_dir / REMOTE_DIRNAME


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)  # atomic


def _get_text(url: str, timeout: int = 60) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": adapters.USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


# ---- 1. discovery ------------------------------------------------------------

def slug_from_url(url: str) -> str | None:
    """``https://jobs.ashbyhq.com/Acme/123`` -> ``acme`` (None if not a board)."""
    parts = urllib.parse.urlsplit(url)
    if parts.hostname != "jobs.ashbyhq.com":
        return None
    first = parts.path.strip("/").split("/", 1)[0]
    slug = urllib.parse.unquote(first).strip().lower()
    if not _SLUG_OK.match(slug) or slug in _NOT_SLUGS:
        return None
    return slug


def _cc_get(url: str) -> str | None:
    """GET from the Common Crawl index, retrying its frequent 5xx/timeouts.
    Returns None on a 4xx (e.g. asking for a page past the end)."""
    for attempt in range(CC_ATTEMPTS):
        try:
            return _get_text(url, timeout=60)
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                return None
            err = exc
        except (urllib.error.URLError, TimeoutError) as exc:
            err = exc
        if attempt < CC_ATTEMPTS - 1:
            time.sleep(5 * 2 ** attempt)
    print(f"[discover] giving up on {url}: {err}")
    return None


def discover_slugs(n_indexes: int = CC_INDEXES) -> set[str]:
    """Harvest Ashby board slugs from the most recent Common Crawl indexes.
    Best effort: a failing index or page is skipped, never fatal."""
    deadline = time.monotonic() + DISCOVERY_BUDGET_S
    raw = _cc_get(CC_COLLINFO)
    if not raw:
        return set()
    slugs: set[str] = set()
    for coll in json.loads(raw)[:n_indexes]:
        if time.monotonic() > deadline:
            print("[discover] time budget spent; stopping early")
            break
        base = (f"{coll['cdx-api']}?url=jobs.ashbyhq.com/*"
                "&output=json&fl=url")
        meta = _cc_get(base + "&showNumPages=true")
        try:
            pages = int(json.loads(meta)["pages"]) if meta else 0
        except (ValueError, KeyError, TypeError):
            pages = 0
        before = len(slugs)
        failures = 0
        for page in range(pages):
            if time.monotonic() > deadline or failures >= CC_MAX_PAGE_FAILURES:
                print(f"[discover] {coll['id']}: skipping remaining pages")
                break
            text = _cc_get(f"{base}&page={page}")
            failures = 0 if text else failures + 1
            for line in (text or "").splitlines():
                try:
                    slug = slug_from_url(json.loads(line)["url"])
                except (ValueError, KeyError, TypeError):
                    continue
                if slug:
                    slugs.add(slug)
            time.sleep(1)
        print(f"[discover] {coll['id']}: {pages} pages, "
              f"+{len(slugs) - before} boards")
    return slugs


def load_seeds(path: Path = SEEDS_FILE) -> set[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return set()
    return {s.strip().lower() for s in lines
            if s.strip() and not s.startswith("#")}


def save_seeds(slugs: set[str], path: Path = SEEDS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = ("# Ashby job-board slugs scanned by the Remote US feed (remote.py).\n"
              "# Regenerate with: python3 remote.py --discover --update-seeds\n")
    path.write_text(header + "\n".join(sorted(slugs)) + "\n", encoding="utf-8")


def board_slugs(data_dir: Path, force_discover: bool = False,
                allow_discover: bool = True) -> set[str]:
    """Seed list ∪ discovered boards, re-harvesting Common Crawl when the
    cached discovery is older than a week (or when forced). With
    ``allow_discover=False`` it only reads what's already known."""
    path = _dir(data_dir) / "discovered.json"
    cached = _read_json(path, {})
    known = set(cached.get("slugs", []))
    updated = cached.get("updated", "")
    stale = (not updated or
             date.fromisoformat(updated) < date.today()
             - timedelta(days=DISCOVERY_MAX_AGE_DAYS))
    if force_discover or (stale and allow_discover):
        print("[discover] harvesting board slugs from Common Crawl…")
        found = discover_slugs()
        if found:
            # Union, never shrink: crawls sample the web, so a board missing
            # from this month's crawl is not evidence it's gone (404s are).
            known |= found
            _write_json(path, {"updated": date.today().isoformat(),
                               "slugs": sorted(known)})
            print(f"[discover] {len(found)} boards found, {len(known)} known")
        else:
            print("[discover] Common Crawl unavailable; using cached + seed list")
    return known | load_seeds()


# ---- 2. scanning ---------------------------------------------------------------

def _place_is_us(location: str, address: dict | None) -> bool:
    postal = (address or {}).get("postalAddress") or {}
    country = (postal.get("addressCountry") or "").strip()
    if country:  # structured country beats the free-text location
        return is_us(country)
    loc = location or ""
    return bool(loc) and not _NON_US_AMERICA.search(loc) and is_us(loc)


def is_remote_us(job: dict) -> bool:
    """Ashby role that is remote and open in the US.

    ``workplaceType`` is the signal; ``isRemote`` is not (Ashby sets it on
    hybrid roles too). Without a workplaceType, fall back to the location text.
    A role counts as US if its primary or any secondary location is US.
    """
    if job.get("isListed") is False:
        return False
    if _NON_US_TITLE.search(job.get("title") or ""):
        return False
    secondary = job.get("secondaryLocations") or []
    places = [(job.get("location"), job.get("address"))] + [
        (s.get("location"), s.get("address")) for s in secondary]
    wt = job.get("workplaceType")
    if wt:
        if work_arrangement("", "", wt) != "remote":
            return False
    elif not any(work_arrangement(loc or "") == "remote" for loc, _ in places):
        return False
    return any(_place_is_us(loc, addr) for loc, addr in places)


def _feed_job(j: dict) -> dict:
    secondary = [s.get("location") for s in j.get("secondaryLocations") or []
                 if s.get("location")]
    return {
        "id": str(j.get("id", "")),
        "title": (j.get("title") or "").strip(),
        "department": (j.get("department") or j.get("team") or "").strip(),
        "employment": j.get("employmentType") or "",
        "location": (j.get("location") or "").strip(),
        "other_locations": secondary,
        "url": j.get("jobUrl") or "",
        "published": j.get("publishedAt") or "",
        "salary": salary.parse(j),
    }


def fetch_board(slug: str) -> list[dict] | None:
    """Raw Ashby postings for a board; None if the board doesn't exist (404).
    Other failures raise FetchError."""
    url = ASHBY_API.format(urllib.parse.quote(slug))
    try:
        data = adapters._get_json(url)
    except adapters.FetchError as exc:
        if getattr(exc.__cause__, "code", None) == 404:
            return None
        raise
    return data.get("jobs", []) if isinstance(data, dict) else []


def fetch_org(slug: str) -> dict | None:
    """Company display name and domain from the board's hosted page (the API
    doesn't return them). None if the page can't be read."""
    try:
        page = _get_text(ASHBY_BOARD.format(urllib.parse.quote(slug)), timeout=30)
        start = page.index("{", page.index("window.__appData"))
        data, _ = json.JSONDecoder().raw_decode(page, start)
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None
    org = (data or {}).get("organization") or {}
    if not org.get("name"):
        return None
    host = urllib.parse.urlsplit(org.get("publicWebsite") or "").hostname or ""
    return {"name": org["name"].strip(),
            "domain": host.removeprefix("www.")}


def scan(slugs: list[str], keep_title, workers: int = WORKERS):
    """Fetch every board concurrently.

    Returns (matches, missing, failed): matches maps every successfully
    scanned slug to its matching roles (possibly empty), missing is the set
    of 404'd slugs, failed maps slug -> error message.
    """
    matches: dict[str, list[dict]] = {}
    missing: set[str] = set()
    failed: dict[str, str] = {}

    def one(slug):
        try:
            return slug, fetch_board(slug), None
        except adapters.FetchError as exc:
            return slug, None, str(exc)

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for slug, jobs, err in pool.map(one, slugs):
            done += 1
            if err:
                failed[slug] = err
            elif jobs is None:
                missing.add(slug)
            else:
                matches[slug] = [_feed_job(j) for j in jobs
                                 if is_remote_us(j) and keep_title(j)]
            if done % 250 == 0:
                print(f"[scan] {done}/{len(slugs)} boards")
    return matches, missing, failed


# ---- 3. diff + persist -----------------------------------------------------------

def merge_state(previous: dict | None, matches: dict, failed: dict,
                today: str, missing: set | frozenset = frozenset(),
                partial: bool = False) -> dict:
    """New state: scanned boards take their fresh roles (each keeping its
    first-seen date), failed boards keep last run's roles, 404'd boards drop.

    A full run rebuilds the state from what it scanned. A ``partial`` run
    (retrying failed boards, ``--only``, ``--limit``) starts from the previous
    state and only replaces the boards it touched.

    ``first_seen`` is "" for roles seeded silently: everything on the very
    first run, and everything on a board scanned for the first time.
    """
    prev_cos = (previous or {}).get("companies", {})
    companies = dict(prev_cos) if partial else {}
    for slug, jobs in matches.items():
        before = prev_cos.get(slug)
        old = (before or {}).get("jobs", {})
        seeding = previous is None or before is None
        out = {}
        for j in jobs:
            first = old[j["id"]]["first_seen"] if j["id"] in old else (
                "" if seeding else today)
            out[j["id"]] = {**j, "first_seen": first}
        companies[slug] = {"jobs": out}
    for slug in failed:
        if slug in prev_cos:
            companies[slug] = prev_cos[slug]
    for slug in missing:
        companies.pop(slug, None)
    return {"run_date": today, "companies": companies}


# ---- board ledger: the latest outcome for every board ---------------------------
#
# data/remote/boards.json: {slug: {"status": "ok" | "not_found" | "failed",
#                                  "checked": "YYYY-MM-DD", "roles": n, "error": str}}

def load_ledger(data_dir: Path) -> dict:
    rdir = _dir(data_dir)
    ledger = _read_json(rdir / "boards.json", None)
    if ledger is None:
        # Older runs kept 404s in orgs.json; carry them over once.
        ledger = {s: {"status": "not_found", "checked": d} for s, d in
                  _read_json(rdir / "orgs.json", {}).get("missing", {}).items()}
    return ledger


def _short_error(err: str) -> str:
    # FetchError reads "<url>: <reason>"; the URL is implied by the slug.
    return err.split(": ", 1)[1] if err.startswith("http") and ": " in err else err


def board_summary(data_dir: Path) -> dict:
    """How every known board fared on its latest check."""
    rdir = _dir(data_dir)
    ledger = load_ledger(data_dir)
    orgs = _read_json(rdir / "orgs.json", {}).get("orgs", {})
    state = _read_json(rdir / "state.json", {}) or {}
    known = board_slugs(data_dir, allow_discover=False) | set(ledger)
    by_status: dict[str, list[str]] = {"ok": [], "not_found": [], "failed": []}
    for slug, entry in ledger.items():
        by_status.setdefault(entry.get("status", ""), []).append(slug)
    with_roles = sorted(s for s, c in state.get("companies", {}).items()
                        if c.get("jobs"))
    return {
        "known": len(known),
        "loaded": len(by_status["ok"]),
        "with_roles": len(with_roles),
        "not_found": sorted(by_status["not_found"]),
        "failed": {s: {"error": ledger[s].get("error", ""),
                       "checked": ledger[s].get("checked", "")}
                   for s in sorted(by_status["failed"])},
        "unchecked": len(known - set(ledger)),
        # Boards with roles whose company name lookup failed (shown under a
        # name guessed from the slug; retried on every run).
        "unnamed": [s for s in with_roles if s not in orgs],
    }


def collect(data_dir: Path, config: dict) -> dict:
    """Everything remote.html needs, from data/remote/."""
    rdir = _dir(data_dir)
    state = _read_json(rdir / "state.json", None)
    orgs = _read_json(rdir / "orgs.json", {}).get("orgs", {})
    status = _read_json(rdir / "run_status.json", {})
    today = date.today()
    today_str = today.isoformat()

    sizes = company_size.load(data_dir)
    size_src = company_size.sources(data_dir)
    companies = []
    total = new_total = 0
    for slug, entry in ((state or {}).get("companies") or {}).items():
        jobs = list(entry.get("jobs", {}).values())
        if not jobs:
            continue
        org = orgs.get(slug) or {}
        rows = []
        for j in jobs:
            is_new = j.get("first_seen") == today_str
            new_total += is_new
            rows.append({**j, "isNew": is_new,
                         "updated": _relative(j.get("published", ""), today)})
        # New first, then most recently published (sorts are stable).
        rows.sort(key=lambda r: r.get("published", ""), reverse=True)
        rows.sort(key=lambda r: not r["isNew"])
        total += len(rows)
        bucket, size_label, size_source = company_size.describe(
            company_size.resolve(org.get("domain", ""), size_src))
        companies.append({
            "slug": slug,
            "name": org.get("name") or slug.replace("-", " ").title(),
            "domain": org.get("domain", ""),
            "board_url": ASHBY_BOARD.format(urllib.parse.quote(slug)),
            "size": bucket,
            "size_label": size_label,
            "size_source": size_source,
            "jobs": rows,
        })
    companies.sort(key=lambda c: (-len(c["jobs"]), c["name"].lower()))

    filters = config.get("filters", {})
    remote_cfg = config.get("remote_feed", {})
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "missing": state is None,
        "update_ok": status.get("ok", True),
        "update_errors": status.get("errors", []),
        "board_stats": board_summary(data_dir),
        "size_stats": {
            **company_size.summary(data_dir, [c["domain"] for c in companies]),
            "error": (sizes.get("last_run") or {}).get("error", ""),
        },
        "logo_token": os.environ.get("LOGO_DEV_TOKEN")
        or config.get("logo_dev", {}).get("publishable_token", ""),
        "keywords": remote_cfg.get("keywords", filters.get("keywords", [])),
        "companies": companies,
        "total_jobs": total,
        "new_count": new_total,
    }


def build_page_data(data_dir: Path, out_dir: Path, config: dict) -> Path:
    data = collect(data_dir, config)
    out = out_dir / "remote-data.js"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".js.tmp")
    tmp.write_text("window.__JT_REMOTE = "
                   + json.dumps(data, ensure_ascii=False) + ";\n",
                   encoding="utf-8")
    tmp.replace(out)
    return out


def run(config: dict, data_dir: Path, out_dir: Path, *,
        force_discover: bool = False, limit: int | None = None,
        only: set[str] | None = None) -> int:
    """Scan boards and regenerate the page.

    By default scans every known board except recent 404s. ``only`` scans
    just those slugs (used to retry failed or not-found boards) and, like
    ``limit``, merges into the existing results instead of replacing them.
    """
    rdir = _dir(data_dir)
    today = date.today()
    remote_cfg = config.get("remote_feed", {})
    keywords = remote_cfg.get("keywords",
                              config.get("filters", {}).get("keywords", []))
    keep = make_filter({"keywords": keywords})
    orgs = _read_json(rdir / "orgs.json", {}).get("orgs", {})
    ledger = load_ledger(data_dir)

    if only is not None:
        slugs = sorted(only)
        partial = True
        print(f"[scan] retrying {len(slugs)} Ashby boards")
    else:
        all_slugs = board_slugs(data_dir, force_discover)
        recheck_after = (today - timedelta(days=MISSING_RECHECK_DAYS)).isoformat()
        slugs = sorted(
            s for s in all_slugs
            if not (ledger.get(s, {}).get("status") == "not_found"
                    and ledger[s].get("checked", "") >= recheck_after))
        partial = bool(limit)
        if limit:
            slugs = slugs[:limit]
        print(f"[scan] {len(slugs)} Ashby boards "
              f"({len(all_slugs) - len(slugs)} skipped)")

    started = time.time()
    matches, missing, failed = scan(slugs, keep,
                                    int(remote_cfg.get("workers", WORKERS)))
    hits = sum(len(v) for v in matches.values())
    print(f"[scan] {len(matches)} ok, {len(missing)} not found, "
          f"{len(failed)} failed in {time.time() - started:.0f}s; "
          f"{hits} matching roles at "
          f"{sum(1 for v in matches.values() if v)} companies")
    for slug, err in sorted(failed.items()):
        print(f"[failed] {slug}: {_short_error(err)}")

    previous = _read_json(rdir / "state.json", None)
    state = merge_state(previous, matches, failed, today.isoformat(),
                        missing=missing, partial=partial)
    new = sum(1 for c in state["companies"].values()
              for j in c["jobs"].values() if j["first_seen"] == today.isoformat())
    print(f"[diff] {'seeded' if previous is None else f'+{new} new'}")

    # Names/domains only for boards that have something to show. Failed
    # lookups aren't cached, so they retry on every run (including retries).
    need = [s for s, c in state["companies"].items()
            if c["jobs"] and s not in orgs]
    if need:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for slug, org in zip(need, pool.map(fetch_org, need)):
                if org:
                    orgs[slug] = org
        named = sum(1 for s in need if s in orgs)
        print(f"[orgs] looked up {len(need)} company names "
              f"({len(need) - named} failed)")

    _write_json(rdir / "orgs.json", {"orgs": orgs})
    enrich_sizes(config, data_dir, state, orgs)

    checked = today.isoformat()
    for slug, jobs in matches.items():
        ledger[slug] = {"status": "ok", "checked": checked, "roles": len(jobs)}
    for slug in missing:
        ledger[slug] = {"status": "not_found", "checked": checked}
    for slug, err in failed.items():
        ledger[slug] = {"status": "failed", "checked": checked,
                        "error": _short_error(err)[:300]}

    _write_json(rdir / "state.json", state)
    _write_json(rdir / "boards.json", ledger)

    # Individual board failures are normal at this scale; only when most
    # boards are failing does the page flag the update as unsuccessful.
    stats = board_summary(data_dir)
    n_failed = len(stats["failed"])
    ok = n_failed < max(1, stats["loaded"] + n_failed) / 2
    errors = [f"{n_failed} Ashby boards failed to load"] if n_failed else []
    _write_json(rdir / "run_status.json", {
        "ok": ok, "errors": errors, "mode": "partial" if partial else "full",
        "scanned": len(slugs),
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })

    out = build_page_data(data_dir, out_dir, config)
    print(f"[dashboard] {out}")
    return 0 if ok else 1


def _listed_domains(state: dict, orgs: dict) -> list[str]:
    """Domains of companies that currently have roles on the page."""
    return sorted({(orgs.get(s) or {}).get("domain", "")
                   for s, c in (state or {}).get("companies", {}).items()
                   if c.get("jobs")} - {""})


def enrich_sizes(config: dict, data_dir: Path, state: dict, orgs: dict) -> dict:
    """Look up company sizes for listed companies (see scraper/company_size.py).
    Never fails the run: problems are reported on the page and in --status."""
    report = company_size.enrich(data_dir, _listed_domains(state, orgs), config)
    if report["looked_up"] or report["error"]:
        print(f"[sizes] {report['looked_up']} looked up, {report['pending']} pending"
              + (f"; {report['error']}" if report["error"] else ""))
    return report


def fetch_all_orgs(data_dir: Path) -> dict:
    """Name + domain for every board that loaded, not just those with roles,
    so a company already has a size when it first lists a matching role.
    Cached in orgs.json; failures retry next time."""
    rdir = _dir(data_dir)
    orgs = _read_json(rdir / "orgs.json", {}).get("orgs", {})
    need = sorted(s for s, e in load_ledger(data_dir).items()
                  if e.get("status") == "ok" and s not in orgs)
    if need:
        print(f"[orgs] looking up {len(need)} company names/domains…")
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for slug, org in zip(need, pool.map(fetch_org, need)):
                if org:
                    orgs[slug] = org
        _write_json(rdir / "orgs.json", {"orgs": orgs})
        print(f"[orgs] {sum(1 for s in need if s in orgs)} of {len(need)} found")
    return orgs


def import_sizes(config: dict, data_dir: Path, out_dir: Path, dataset: Path) -> int:
    """Pull company sizes for every known Ashby company out of PDL's free
    dataset into seeds/company_sizes.json, then rebuild the page."""
    if not dataset.is_file():
        print(f"not a file: {dataset}")
        return 1
    orgs = fetch_all_orgs(data_dir)
    domains = {o.get("domain", "") for o in orgs.values()} - {""}
    print(f"[import] reading {dataset.name} for {len(domains)} company domains "
          "(a couple of minutes)…")
    stats = company_size.import_dataset(dataset, domains)
    print(f"[import] {stats['rows']:,} rows in {stats['seconds']}s: "
          f"{stats['matched']} of {stats['searched']} companies have a size "
          f"→ {company_size.DATASET_FILE}")
    print(f"[dashboard] {build_page_data(data_dir, out_dir, config)}")
    return 0


def run_sizes_only(config: dict, data_dir: Path, out_dir: Path) -> int:
    """Fill in company sizes and rebuild the page without re-scanning boards."""
    rdir = _dir(data_dir)
    state = _read_json(rdir / "state.json", None)
    if state is None:
        print("no scan yet: run python3 remote.py first")
        return 1
    enrich_sizes(config, data_dir, state,
                 _read_json(rdir / "orgs.json", {}).get("orgs", {}))
    print(f"[dashboard] {build_page_data(data_dir, out_dir, config)}")
    return 0


def print_summary(data_dir: Path, verbose: bool = False) -> None:
    """Human-readable board health for ``remote.py --status``."""
    st = board_summary(data_dir)
    status = _read_json(_dir(data_dir) / "run_status.json", {})
    print(f"Ashby boards known:   {st['known']}")
    print(f"  loaded:             {st['loaded']}"
          f"  ({st['with_roles']} with matching remote US roles)")
    print(f"  not found (404):    {len(st['not_found'])}")
    print(f"  failed to load:     {len(st['failed'])}")
    print(f"  never checked:      {st['unchecked']}")
    if st["unnamed"]:
        print(f"  name lookup failed: {len(st['unnamed'])} "
              f"({', '.join(st['unnamed'][:10])})")
    rdir = _dir(data_dir)
    domains = _listed_domains(_read_json(rdir / "state.json", {}) or {},
                              _read_json(rdir / "orgs.json", {}).get("orgs", {}))
    sz = company_size.summary(data_dir, domains)
    size_err = (company_size.load(data_dir).get("last_run") or {}).get("error", "")
    print(f"Company sizes ({len(domains)} companies with roles): "
          f"{sz['startup']} startup, {sz['mid']} mid-size, {sz['large']} large, "
          f"{sz['unknown']} unknown, {sz['unchecked']} not checked yet"
          + (f"; dataset imported {sz['imported']}" if sz["imported"]
             else "; no dataset imported (python3 remote.py --import-sizes <file>)")
          + (f"  [{size_err}]" if size_err else ""))
    if status.get("finished_at"):
        print(f"last run: {status['finished_at']} ({status.get('mode', 'full')}, "
              f"{status.get('scanned', '?')} boards)")
    if st["failed"]:
        print("\nFailed boards (retry: python3 remote.py --retry-failed):")
        for slug, info in st["failed"].items():
            print(f"  {slug:<32} {info['checked']}  {info['error']}")
    if st["not_found"]:
        print(f"\nNot found: these slugs return 404, usually a renamed or closed "
              f"board (recheck: python3 remote.py --recheck-missing)")
        shown = st["not_found"] if verbose else st["not_found"][:20]
        print("  " + ", ".join(shown)
              + ("" if verbose or len(st["not_found"]) <= 20
                 else f", … (+{len(st['not_found']) - 20}; -v for all)"))
