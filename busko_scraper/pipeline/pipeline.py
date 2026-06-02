"""
Pipeline
--------
Orchestrates the full scraping pipeline:
  1. Scrape list pages (discovery)
  2. Scrape detail pages (enrichment)
  3. Normalize data
  4. Store in PostgreSQL (Spanish, as Yapo serves it)

Translation and embedding are both separate steps so you can ingest fast and
decide later:
  - `pipeline.translator` → Spanish → English translation (run anytime)
  - `pipeline.embedder`   → build vectors (swap model/template freely)

Scraping can opt *in* to inline translation via `--translate`, useful when you
want the ingest to finish with English-ready rows in one pass.

Usage:
  python -m pipeline.pipeline --source yapo --pages 100
  python -m pipeline.pipeline --source yapo --pages 100 --translate   # inline es→en
  python -m pipeline.pipeline --source yapo --pages all
"""

import argparse
import logging
import random
import time
from typing import Optional

from psycopg2 import OperationalError, InterfaceError

from scrapers.yapo_scraper import YapoScraper
from scrapers.chileautos_scraper import ChileAutosScraper
from pipeline.normalizer import normalize
from pipeline.storage import Storage
from pipeline.translator import Translator

MAX_CONSECUTIVE_DB_FAILURES = 3

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("Pipeline")


class ScrapingPipeline:

    def __init__(
        self,
        source: str = "yapo",
        skip_details: bool = False,
        translate: bool = False,
    ):
        self.source = source
        self.skip_details = skip_details
        self.storage = Storage()
        self.translator = Translator() if translate else None

        if source == "yapo":
            self.scraper = YapoScraper()
        elif source == "chileautos":
            raise ValueError(
                "Use ChileAutosPipeline for chileautos — it needs a browser session.\n"
                "Example: ChileAutosPipeline(max_pages=10).run()"
            )
        else:
            raise ValueError(f"Unsupported source: {source}")

    def run(self, max_pages: Optional[int] = None, start_page: int = 1):
        """
        Interleaved ingest: per list page, scrape list → upsert → for each
        listing, scrape detail → normalize → translate (if enabled) → upsert.

        `start_page` lets a killed run resume by skipping pages already
        finished. Every listing on scraped pages is still re-upserted (so
        row-level data stays fresh via ON CONFLICT update); we just don't
        re-fetch pages we've already fully processed.
        """
        logger.info(
            f"Starting pipeline — source: {self.source}, "
            f"start_page: {start_page}, max_pages: {max_pages or 'all'}"
        )

        total_pages = self.scraper.get_total_pages()
        # `--pages N` means "N pages from start_page" (not "stop at page N")
        if max_pages:
            last_page = min(total_pages, start_page + max_pages - 1)
        else:
            last_page = total_pages
        logger.info(
            f"Total pages available: {total_pages}. "
            f"Will scrape pages {start_page}..{last_page}"
        )

        failed_pages = []
        totals = {"seen": 0, "enriched": 0}
        consecutive_db_failures = 0

        for page in range(start_page, last_page + 1):
            try:
                raw_listings = self.scraper.scrape_listing_page(page)
                if not raw_listings:
                    logger.warning(f"Page {page} returned no listings")
                    failed_pages.append(page)
                    continue

                # Upsert basic list-page fields first so even if detail fetch
                # later fails, the row exists with freshness stamps bumped.
                self._process_and_store(raw_listings, stage=f"page_{page}_list")

                # Always scrape details — upsert in storage handles dedup and
                # updates last_seen_at on every pass.
                if not self.skip_details:
                    for raw in raw_listings:
                        totals["seen"] += 1
                        url = raw.get("listing_url")
                        if not url:
                            continue
                        if self._enrich_one(url):
                            totals["enriched"] += 1

                consecutive_db_failures = 0
                logger.info(
                    f"Page {page}/{last_page} done | "
                    f"seen={totals['seen']} enriched={totals['enriched']}"
                )

            except (OperationalError, InterfaceError) as e:
                consecutive_db_failures += 1
                logger.error(
                    f"Page {page} failed with DB error "
                    f"(consecutive={consecutive_db_failures}): {e}"
                )
                failed_pages.append(page)
                if consecutive_db_failures >= MAX_CONSECUTIVE_DB_FAILURES:
                    logger.error(
                        f"Aborting: {MAX_CONSECUTIVE_DB_FAILURES} consecutive DB "
                        f"failures even after retries. Resume with "
                        f"--start-page {page} once Postgres is healthy."
                    )
                    break

            except Exception as e:
                logger.error(f"Error on page {page}: {e}")
                failed_pages.append(page)

        logger.info(f"Pipeline complete. Failed pages: {failed_pages} | totals={totals}")

    def _enrich_one(self, url: str) -> bool:
        """Scrape + normalize + translate + update one listing. Returns True on success."""
        try:
            detail = self.scraper.scrape_detail_page(url)
            if not detail:
                return False
            norm = normalize(detail)
            if not norm:
                return False
            if self.translator:
                self.translator.translate_listing(norm)
            # Use upsert — source_id already exists from the list-page step,
            # so this becomes an in-place update.
            self.storage.upsert_many([norm])
            return True
        except Exception as e:
            logger.error(f"Error enriching {url}: {e}")
            return False

    def _process_and_store(self, raw_listings: list[dict], stage: str = ""):
        normalized = []
        for raw in raw_listings:
            try:
                norm = normalize(raw)
                if norm:
                    normalized.append(norm)
            except Exception as e:
                logger.error(f"Normalization error for {raw.get('listing_url')}: {e}")

        logger.info(f"[{stage}] Normalized {len(normalized)}/{len(raw_listings)} listings")

        if normalized:
            saved, skipped = self.storage.upsert_many(normalized)
            logger.info(f"[{stage}] Saved: {saved}, Skipped (duplicates): {skipped}")

    def _enrich_with_details(self):
        logger.info("Starting detail page enrichment...")
        urls = self.storage.get_listings_without_description(limit=5000)
        logger.info(f"Found {len(urls)} listings to enrich")

        for i, (listing_id, url) in enumerate(urls):
            try:
                detail = self.scraper.scrape_detail_page(url)
                if detail:
                    norm = normalize(detail)
                    if norm:
                        if self.translator:
                            self.translator.translate_listing(norm)
                        self.storage.update_listing(listing_id, norm)

                if (i + 1) % 20 == 0:
                    logger.info(f"Enriched {i + 1}/{len(urls)} listings")

            except Exception as e:
                logger.error(f"Error enriching {url}: {e}")


# ==========================================================================
# Chileautos pipeline — browser-based, two-phase
# ==========================================================================
class ChileAutosPipeline:
    """
    Full pipeline for chileautos.cl:
      Phase 1 — collect listing URLs from search pages (via Selenium)
      Phase 2 — scrape each detail page → normalize → upsert to Postgres

    Saves after every listing so a crash loses at most one record.

    Usage:
        ChileAutosPipeline(max_pages=5).run()
        ChileAutosPipeline(search_url="...?q=toyota", translate=True).run()
    """

    def __init__(
        self,
        search_url: str = "",
        max_pages: Optional[int] = None,
        start_page: int = 0,
        translate: bool = False,
        chrome_profile: str = "chrome_profile",
    ):
        self.max_pages    = max_pages
        self.start_page   = start_page
        self.storage      = Storage()
        self.translator   = Translator() if translate else None
        self.scraper      = ChileAutosScraper(
            search_url=search_url,
            chrome_profile=chrome_profile,
        )

    def run(self):
        logger.info(
            f"ChileAutosPipeline starting | "
            f"max_pages={self.max_pages or 'all'} | "
            f"start_page={self.start_page} | "
            f"translate={self.translator is not None}"
        )

        self.scraper.start_session()
        totals = {"seen": 0, "saved": 0, "failed": 0}

        try:
            # --- Phase 1: collect listing stubs from list pages ---
            stubs = self.scraper.collect_listing_urls(max_pages=self.max_pages, start_page=self.start_page)
            logger.info(f"Collected {len(stubs)} listing URLs.")

            # Upsert minimal stub rows immediately — every URL is in the DB even
            # if detail scraping crashes halfway through.
            if stubs:
                stub_saved, _ = self.storage.upsert_many(stubs)
                logger.info(f"Upserted {stub_saved} stub rows from list pages.")

            # --- Phase 2: scrape detail pages and enrich existing stub rows ---
            for i, stub in enumerate(stubs, 1):
                url = stub["listing_url"]
                totals["seen"] += 1
                try:
                    raw  = self.scraper.scrape_detail_page(url)

                    # Skip listings that errored (blocked, window closed, etc.)
                    if raw.get("error"):
                        logger.warning(f"[{i}/{len(stubs)}] Skipping error listing: {url}")
                        totals["failed"] += 1
                        continue

                    norm = normalize(raw)
                    if not norm:
                        logger.warning(f"[{i}/{len(stubs)}] Normalization returned None: {url}")
                        totals["failed"] += 1
                        continue

                    if self.translator:
                        self.translator.translate_listing(norm)

                    # Upsert enriches the stub row created in Phase 1
                    saved, _ = self.storage.upsert_many([norm])
                    totals["saved"] += saved

                    if i % 10 == 0 or i == len(stubs):
                        logger.info(
                            f"[{i}/{len(stubs)}] seen={totals['seen']} "
                            f"saved={totals['saved']} failed={totals['failed']}"
                        )

                    # Human-like delay between detail pages
                    time.sleep(random.uniform(
                        self.scraper.detail_delay_min,
                        self.scraper.detail_delay_max,
                    ))

                except Exception as e:
                    err_str = str(e)
                    if "no such window" in err_str or "web view not found" in err_str:
                        logger.error(
                            f"[{i}/{len(stubs)}] Browser window closed — "
                            f"stopping detail scrape. ({totals['saved']} saved so far)"
                        )
                        break
                    logger.error(f"[{i}/{len(stubs)}] Failed: {url} — {e}")
                    totals["failed"] += 1

        finally:
            self.scraper.quit()
            self.storage.close()

        logger.info(f"ChileAutosPipeline done. {totals}")
        return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="BUSKO Car Listing Scraper Pipeline")
    parser.add_argument("--source", default="yapo", choices=["yapo", "chileautos"])
    parser.add_argument("--pages", default="50", help="Number of pages to scrape or 'all'")
    parser.add_argument("--start-page", type=int, default=1,
                        help="Page number to start from (use this to resume after a "
                             "crash). For yapo: page number; for chileautos: page index "
                             "starting from 0 (offset = start_page * 12).")
    parser.add_argument("--skip-details", action="store_true", help="Skip detail page enrichment")
    parser.add_argument("--translate", action="store_true",
                        help="Translate title/description to English inline during "
                             "enrichment. Default: off — run `python -m pipeline.translator` "
                             "afterwards if/when you want English.")
    args = parser.parse_args()

    max_pages = None if args.pages == "all" else int(args.pages)

    if args.source == "chileautos":
        ChileAutosPipeline(
            max_pages=max_pages,
            start_page=args.start_page,
            translate=args.translate,
        ).run()
    else:
        ScrapingPipeline(
            source=args.source,
            skip_details=args.skip_details,
            translate=args.translate,
        ).run(max_pages=max_pages, start_page=args.start_page)