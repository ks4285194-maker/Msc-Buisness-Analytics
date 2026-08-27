"""
crawler.py
----------
Main orchestrator for the Trustpilot scraper.

Uses the real installed Chrome/Edge (via Playwright's `channel=` option,
falling back to bundled Chromium) to bypass Trustpilot's AWS WAF bot
detection. Falls back to requests for pages that don't need JS rendering.

Usage
-----
  python crawler.py --input companies.csv
  python crawler.py --input companies.txt
  python crawler.py --input companies.json
  python crawler.py --discover --limit 300
  python crawler.py --urls "url1,url2"
  python crawler.py --fresh --input companies.csv   # ignore checkpoint
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import time
from typing import Optional

from bs4 import BeautifulSoup

import config
from browser_fetch import BrowserSession
from checkpoint import CheckpointManager
from company_parser import parse_company
from discovery import (
    discover_companies,
    load_urls_from_csv,
    load_urls_from_json,
    load_urls_from_txt,
)
from export_merged import build_reviews_summary
from logging_utils import get_logger
from nlp_processor import enrich_reviews, run_keyword_extraction
from output_writer import OutputWriter
from pagination import build_page_url, is_last_page
from review_parser import parse_reviews
from utils import (
    company_delay,
    is_valid_trustpilot_review_url,
    normalise_url,
    now_iso,
    polite_delay,
)

logger = get_logger()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_company_id(url: str) -> str:
    return hashlib.md5(url.encode()).hexdigest()[:12]


def _inject_next_data(soup: BeautifulSoup, next_data: Optional[dict]) -> BeautifulSoup:
    """
    If the browser extracted __NEXT_DATA__ via JS evaluation, inject it
    into the soup so the existing parsers can use it without any changes.
    """
    if not next_data:
        return soup
    tag = soup.find("script", id="__NEXT_DATA__")
    if tag:
        tag.string = json.dumps(next_data)
    else:
        from bs4 import Tag
        new_tag = soup.new_tag("script", id="__NEXT_DATA__", type="application/json")
        new_tag.string = json.dumps(next_data)
        head = soup.find("head") or soup
        head.append(new_tag)
    return soup


# ── Single company scraper ────────────────────────────────────────────────────

def scrape_company(
    browser: BrowserSession,
    company_url: str,
    writer: OutputWriter,
    checkpoint: CheckpointManager,
) -> bool:
    """
    Scrape all pages for one company using the browser session.
    Returns True on success, False on failure.
    """
    company_id = _make_company_id(company_url)
    company_name = "unknown"

    logger.info("━━ Starting: %s", company_url)

    # ── Resume: determine start page ──────────────────────────────────────────
    start_page = 1
    in_progress = checkpoint.get_in_progress()
    if in_progress and in_progress.get("url") == company_url:
        start_page = in_progress.get("page", 1)
        logger.info("  Resuming from page %d", start_page)

    # ── Fetch page 1 ─────────────────────────────────────────────────────────
    page1_url = build_page_url(company_url, 1)
    result = browser.fetch(page1_url)

    if result is None:
        writer.append_failed(company_url, "browser_fetch_failed")
        checkpoint.mark_failed(company_url, "browser_fetch_failed")
        return False

    soup1 = BeautifulSoup(result["html"], "lxml")
    soup1 = _inject_next_data(soup1, result.get("next_data"))

    # NOTE: no separate "captcha/access-denied" keyword scan here. browser.fetch()
    # already requires positive confirmation of real content (__NEXT_DATA__ or
    # review-card/business-title elements) before ever returning a non-None
    # result, so a naive keyword re-scan here is redundant — and it was actively
    # wrong: Trustpilot's own real page footer says "This site is protected by
    # reCAPTCHA", so a substring check for "captcha" matched every genuine page
    # and discarded it as "access_denied".

    # ── Parse company metadata ────────────────────────────────────────────────
    company_record = parse_company(soup1, company_url, company_id)
    company_name = company_record.get("company_name") or company_url
    writer.append_company(company_record)
    logger.info(
        "  Metadata: %s | TrustScore=%s | Reviews=%s",
        company_name,
        company_record.get("trust_score"),
        company_record.get("total_reviews"),
    )

    # ── Paginate and collect reviews ──────────────────────────────────────────
    all_reviews: list[dict] = []
    page = start_page

    while True:
        if page > 1:
            current_url = build_page_url(company_url, page)
            polite_delay()                          # wait between pages
            result = browser.fetch(current_url)
            if result is None:
                logger.warning("  Page %d fetch failed — stopping pagination", page)
                break
            soup = BeautifulSoup(result["html"], "lxml")
            soup = _inject_next_data(soup, result.get("next_data"))
        else:
            soup = soup1
            current_url = page1_url

        page_reviews = parse_reviews(soup, company_id, company_name, page)
        logger.info("  Page %d → %d reviews", page, len(page_reviews))

        if not page_reviews:
            logger.info("  No reviews on page %d — ending pagination", page)
            break

        all_reviews.extend(page_reviews)
        checkpoint.set_in_progress(company_url, page)

        if config.MAX_REVIEWS_PER_COMPANY and len(all_reviews) >= config.MAX_REVIEWS_PER_COMPANY:
            all_reviews = all_reviews[:config.MAX_REVIEWS_PER_COMPANY]
            logger.info("  Review cap (%d) reached — stopping pagination", config.MAX_REVIEWS_PER_COMPANY)
            break

        if is_last_page(soup, current_url, len(page_reviews)):
            logger.info("  Last page reached: %d", page)
            break

        page += 1
        if config.MAX_PAGES_PER_COMPANY and page > config.MAX_PAGES_PER_COMPANY:
            logger.info("  Page cap (%d) reached", config.MAX_PAGES_PER_COMPANY)
            break

    # ── NLP enrichment + save ─────────────────────────────────────────────────
    if all_reviews:
        all_reviews = enrich_reviews(all_reviews)
        writer.append_reviews(all_reviews)
        logger.info("  Saved %d reviews for %s", len(all_reviews), company_name)
    else:
        logger.info("  No reviews collected for %s", company_name)

    checkpoint.mark_completed(company_url)
    return True


def _build_summary_csv() -> None:
    """Regenerate the requested company_id/name + review + aggregate CSV
    (one row per review) from whatever's in company_metadata.csv /
    reviews.csv so far. Safe to call even with zero rows collected."""
    if not (os.path.exists(config.COMPANY_CSV) and os.path.exists(config.REVIEWS_CSV)):
        return
    try:
        df = build_reviews_summary(config.REVIEWS_SUMMARY_CSV)
        logger.info("Summary CSV: %d rows → %s", len(df), config.REVIEWS_SUMMARY_CSV)
    except Exception as exc:
        logger.warning("Could not build summary CSV: %s", exc)


# ── Main crawler loop ─────────────────────────────────────────────────────────

def run_crawler(urls: list[str], resume: bool = True) -> None:
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    os.makedirs(config.LOG_DIR, exist_ok=True)

    checkpoint = CheckpointManager()
    writer = OutputWriter()

    if resume:
        writer.load_existing()
        pending = checkpoint.pending(urls)
        logger.info(
            "Companies: %d total | %d completed | %d pending",
            len(urls), len(checkpoint.completed), len(pending),
        )
    else:
        pending = urls
        logger.info("Fresh crawl of %d companies", len(pending))

    if not pending:
        logger.info("All companies already scraped.")
        writer.finalise()
        _build_summary_csv()
        return

    total = len(pending)
    success_count = fail_count = 0

    # ── Single shared browser session for the whole crawl ─────────────────────
    with BrowserSession(headless=True) as browser:
        for idx, company_url in enumerate(pending, start=1):
            company_url = normalise_url(company_url)
            logger.info("[%d/%d] %s", idx, total, company_url)

            if not is_valid_trustpilot_review_url(company_url):
                logger.warning("Skipping invalid URL: %s", company_url)
                writer.append_failed(company_url, "invalid_url")
                fail_count += 1
                continue

            success = scrape_company(browser, company_url, writer, checkpoint)

            if success:
                success_count += 1
            else:
                fail_count += 1
                writer.append_failed(company_url, "scrape_failed")

            if idx < total:
                company_delay()   # polite pause between companies

    # ── Post-crawl analytics ──────────────────────────────────────────────────
    logger.info("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    logger.info("Crawl complete! Success=%d  Failed=%d  Total=%d",
                success_count, fail_count, total)

    if writer._reviews:
        run_keyword_extraction(writer._reviews)

    writer.finalise()
    _build_summary_csv()

    logger.info("Outputs:")
    for path in [config.COMPANY_CSV, config.REVIEWS_CSV, config.STATS_JSON,
                 config.RATING_DIST_CSV, config.FAILED_CSV, config.REVIEWS_SUMMARY_CSV]:
        if os.path.exists(path):
            size = os.path.getsize(path)
            logger.info("  %-40s  %s", os.path.basename(path),
                        f"{size/1024:.1f} KB" if size < 1_048_576 else f"{size/1_048_576:.1f} MB")


# ── CLI ───────────────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Trustpilot scraper — headless browser edition",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python crawler.py --input companies.csv
  python crawler.py --input companies.txt
  python crawler.py --input companies.json
  python crawler.py --discover --limit 300
  python crawler.py --urls "https://uk.trustpilot.com/review/amazon.co.uk"
  python crawler.py --fresh --input companies.csv
        """,
    )
    p.add_argument("--input", "-i", help="Path to companies CSV / TXT / JSON")
    p.add_argument("--discover", action="store_true", help="Auto-discover from categories")
    p.add_argument("--limit", type=int, default=config.MAX_COMPANIES_FROM_DISCOVERY)
    p.add_argument("--urls", help="Comma-separated Trustpilot review URLs")
    p.add_argument("--fresh", action="store_true", help="Ignore checkpoint, restart crawl")
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    urls: list[str] = []

    if args.urls:
        urls = [u.strip() for u in args.urls.split(",") if u.strip()]
        logger.info("Inline URLs: %d", len(urls))

    elif args.input:
        if not os.path.exists(args.input):
            logger.error("Input file not found: %s", args.input)
            sys.exit(1)
        ext = os.path.splitext(args.input)[1].lower()
        if ext == ".csv":
            urls = load_urls_from_csv(args.input)
        elif ext == ".txt":
            urls = load_urls_from_txt(args.input)
        elif ext == ".json":
            urls = load_urls_from_json(args.input)
        else:
            urls = load_urls_from_csv(args.input)

    elif args.discover:
        from utils import make_session
        urls = discover_companies(session=make_session(), limit=args.limit)

    else:
        p = _parse_args()
        p.print_help()
        sys.exit(1)

    if not urls:
        logger.error("No valid URLs found. Exiting.")
        sys.exit(1)

    logger.info("Starting crawl of %d companies", len(urls))
    run_crawler(urls, resume=not args.fresh)


if __name__ == "__main__":
    main()