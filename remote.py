#!/usr/bin/env python3
"""Remote US feed: remote, US-based roles from every company on Ashby.

Scans every known Ashby job board (seed list + boards discovered through
Common Crawl, re-harvested weekly), keeps remote US roles whose titles match
the configured keywords, and writes dashboard/remote-data.js for remote.html.

Usage:
    python3 remote.py                      # scan boards, diff, regenerate page
    python3 remote.py --discover           # force a Common Crawl re-harvest first
    python3 remote.py --discover --update-seeds   # also rewrite seeds/ashby_slugs.txt
    python3 remote.py --limit 50           # scan only the first 50 boards (testing)

    python3 remote.py --status             # how every board fared (add -v for all 404s)
    python3 remote.py --retry-failed       # re-scan only boards that failed to load
    python3 remote.py --recheck-missing    # re-check boards that returned 404
    python3 remote.py --only acme,globex   # re-scan specific boards
    python3 remote.py --import-sizes ~/Downloads/free_company_dataset.csv.zip
                                           # company sizes from PDL's free dataset
    python3 remote.py --sizes-only         # company sizes via the PDL API, no board scan
                                           # (optional; needs PDL_API_KEY in .env)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scraper import remote
from scraper.env import load_env

ROOT = Path(__file__).resolve().parent
load_env(ROOT / ".env")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=str(ROOT / "config.json"))
    parser.add_argument("--data-dir", default=str(ROOT / "data"))
    parser.add_argument("--discover", action="store_true",
                        help="re-harvest board slugs from Common Crawl now")
    parser.add_argument("--update-seeds", action="store_true",
                        help="write all known slugs to seeds/ashby_slugs.txt and exit")
    parser.add_argument("--limit", type=int, default=None,
                        help="scan only the first N boards")
    parser.add_argument("--status", action="store_true",
                        help="print how every board fared on its last check")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="with --status, list every not-found board")
    parser.add_argument("--retry-failed", action="store_true",
                        help="re-scan only the boards that failed to load")
    parser.add_argument("--recheck-missing", action="store_true",
                        help="re-check boards that returned 404")
    parser.add_argument("--only", default="",
                        help="comma-separated board slugs to re-scan")
    parser.add_argument("--sizes-only", action="store_true",
                        help="look up missing company sizes and rebuild the page, without scanning")
    parser.add_argument("--import-sizes", metavar="FILE",
                        help="import company sizes from PDL's free company dataset file")
    args = parser.parse_args()

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    data_dir = Path(args.data_dir)

    if args.update_seeds:
        slugs = remote.board_slugs(data_dir, force_discover=args.discover)
        # Leave out boards that 404'd on their last check; if one comes back,
        # discovery will find it again.
        dead = set(remote.board_summary(data_dir)["not_found"])
        remote.save_seeds(slugs - dead)
        print(f"wrote {len(slugs - dead)} slugs to {remote.SEEDS_FILE} "
              f"({len(dead & slugs)} dead boards left out)")
        return

    if args.status:
        remote.print_summary(data_dir, verbose=args.verbose)
        return

    if args.import_sizes:
        sys.exit(remote.import_sizes(config, data_dir, ROOT / "dashboard",
                                     Path(args.import_sizes).expanduser()))

    if args.sizes_only:
        sys.exit(remote.run_sizes_only(config, data_dir, ROOT / "dashboard"))

    only = None
    if args.retry_failed or args.recheck_missing or args.only:
        stats = remote.board_summary(data_dir)
        only = {s.strip().lower() for s in args.only.split(",") if s.strip()}
        if args.retry_failed:
            only |= set(stats["failed"])
        if args.recheck_missing:
            only |= set(stats["not_found"])
        if not only:
            print("nothing to retry: no boards match")
            return

    sys.exit(remote.run(config, data_dir, ROOT / "dashboard",
                        force_discover=args.discover, limit=args.limit,
                        only=only))


if __name__ == "__main__":
    main()
