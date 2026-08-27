"""
discovery.py
------------
Automatically discover Trustpilot company review URLs when no input
file is provided.

Discovery sources (tried in order):
  1. Trustpilot category pages  (most reliable)
  2. Sitemap XML index           (broadest coverage)
  3. Alphabetical listings       (fallback)

Returns a deduplicated list of company review URLs, up to
config.MAX_COMPANIES_FROM_DISCOVERY.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import config
from logging_utils import get_logger
from utils import make_session, polite_delay

logger = get_logger()

# Regex that matches any Trustpilot review path
_REVIEW_RE = re.compile(r"https?://[a-z.]*trustpilot\.com/review/[^/\s\"'<>]+", re.I)


def discover_companies(session: Optional[requests.Session] = None,
                       limit: int = config.MAX_COMPANIES_FROM_DISCOVERY) -> list[str]:
    """
    Discover company review URLs via category pages and sitemap.

    Args:
        session: Shared requests session (created if not provided).
        limit:   Maximum number of URLs to return.

    Returns:
        Deduplicated list of Trustpilot review URLs.
    """
    if session is None:
        session = make_session()

    seen: set[str] = set()
    urls: list[str] = []

    def _add(u: str) -> None:
        u = u.rstrip("/")
        if u not in seen and len(urls) < limit:
            seen.add(u)
            urls.append(u)

    # ── Source 1: Category pages ──────────────────────────────────────────────
    logger.info("Discovery: crawling category pages…")
    category_urls = _get_category_urls(session)
    for cat_url in category_urls[:config.DISCOVERY_CATEGORIES_LIMIT]:
        page = 1
        while len(urls) < limit:
            cat_page_url = cat_url if page == 1 else f"{cat_url}?page={page}"
            found = _scrape_listing_page(session, cat_page_url)
            if not found:
                break
            for u in found:
                _add(u)
            page += 1
            polite_delay(1.5, 3.0)
        if len(urls) >= limit:
            break

    # ── Source 2: Sitemap ─────────────────────────────────────────────────────
    if len(urls) < limit:
        logger.info("Discovery: crawling sitemap (have %d so far)…", len(urls))
        sitemap_urls = _scrape_sitemap(session)
        for u in sitemap_urls:
            _add(u)

    logger.info("Discovery complete: %d unique companies found", len(urls))
    return urls[:limit]


# ── Category pages ────────────────────────────────────────────────────────────

def _get_category_urls(session: requests.Session) -> list[str]:
    """Return all category listing URLs from the categories index page."""
    try:
        resp = session.get(config.CATEGORIES_URL, timeout=config.REQUEST_TIMEOUT)
        if resp.status_code != 200:
            logger.warning("Categories page returned %d", resp.status_code)
            return []
        soup = BeautifulSoup(resp.text, "lxml")
        links = soup.find_all("a", href=re.compile(r"/categories/"))
        urls = list(dict.fromkeys(
            urljoin(config.BASE_URL, a["href"].split("?")[0])
            for a in links if a.get("href")
        ))
        logger.info("Found %d category pages", len(urls))
        return urls
    except Exception as exc:
        logger.error("Category discovery error: %s", exc)
        return []


def _scrape_listing_page(session: requests.Session, url: str) -> list[str]:
    """
    Extract company review URLs from one category listing page.
    Handles both HTML links and JSON-embedded URLs.
    """
    found: list[str] = []
    try:
        resp = session.get(url, timeout=config.REQUEST_TIMEOUT)
        if resp.status_code in (404, 410):
            return []
        if resp.status_code != 200:
            logger.debug("Listing page %s returned %d", url, resp.status_code)
            return []

        # Regex scan over raw HTML (catches both <a href> and JSON strings)
        for match in _REVIEW_RE.finditer(resp.text):
            candidate = match.group(0).split("?")[0].rstrip("/")
            if "/review/" in candidate:
                found.append(candidate)

        # Also parse <a> links
        soup = BeautifulSoup(resp.text, "lxml")
        for a in soup.find_all("a", href=re.compile(r"/review/")):
            href = a["href"]
            full = urljoin(config.BASE_URL, href).split("?")[0].rstrip("/")
            if "trustpilot.com/review/" in full:
                found.append(full)

        found = list(dict.fromkeys(found))  # deduplicate, preserve order
    except Exception as exc:
        logger.debug("Error scraping listing page %s: %s", url, exc)

    return found


# ── Sitemap ───────────────────────────────────────────────────────────────────

def _scrape_sitemap(session: requests.Session) -> list[str]:
    """
    Walk the Trustpilot sitemap XML to find company review URLs.
    Handles sitemap index → individual sitemaps.
    """
    found: list[str] = []
    try:
        resp = session.get(config.SITEMAP_INDEX, timeout=config.REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return []

        root = ET.fromstring(resp.text)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

        # Sitemap index: contains links to child sitemaps
        child_sitemaps = [
            loc.text.strip()
            for loc in root.findall(".//sm:loc", ns)
            if loc.text and "review" in loc.text.lower()
        ]

        for child_url in child_sitemaps[:20]:  # reasonable cap
            polite_delay(1.0, 2.5)
            child_found = _parse_child_sitemap(session, child_url, ns)
            found.extend(child_found)
            if len(found) >= config.MAX_COMPANIES_FROM_DISCOVERY:
                break

        # Direct URLs in index
        direct = [
            loc.text.strip()
            for loc in root.findall(".//sm:loc", ns)
            if loc.text and "/review/" in loc.text
        ]
        found.extend(direct)

    except Exception as exc:
        logger.error("Sitemap error: %s", exc)

    return list(dict.fromkeys(found))


def _parse_child_sitemap(session: requests.Session, url: str,
                         ns: dict) -> list[str]:
    try:
        resp = session.get(url, timeout=config.REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.text)
        return [
            loc.text.strip()
            for loc in root.findall(".//sm:loc", ns)
            if loc.text and "/review/" in loc.text
        ]
    except Exception as exc:
        logger.debug("Child sitemap %s error: %s", url, exc)
        return []


# ── Input file loaders ────────────────────────────────────────────────────────

def load_urls_from_csv(path: str) -> list[str]:
    """Load company URLs from a CSV file with a 'company_url' column."""
    import csv
    urls = []
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                url = (
                    row.get("company_url")
                    or row.get("url")
                    or row.get("URL")
                    or list(row.values())[0]
                )
                if url and "trustpilot.com" in url:
                    urls.append(url.strip())
    except (OSError, StopIteration) as exc:
        logger.error("Failed to read CSV %s: %s", path, exc)
    logger.info("Loaded %d URLs from CSV: %s", len(urls), path)
    return urls


def load_urls_from_txt(path: str) -> list[str]:
    """Load one URL per line from a plain text file."""
    urls = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                url = line.strip()
                if url and "trustpilot.com" in url and not url.startswith("#"):
                    urls.append(url)
    except OSError as exc:
        logger.error("Failed to read TXT %s: %s", path, exc)
    logger.info("Loaded %d URLs from TXT: %s", len(urls), path)
    return urls


def load_urls_from_json(path: str) -> list[str]:
    """
    Load URLs from a JSON file. Accepts:
      - ["url1", "url2", ...]
      - [{"company_url": "..."}, ...]
      - {"companies": ["url1", ...]}
    """
    import json
    urls = []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, str):
                    urls.append(item)
                elif isinstance(item, dict):
                    url = item.get("company_url") or item.get("url")
                    if url:
                        urls.append(url)
        elif isinstance(data, dict):
            items = data.get("companies") or data.get("urls") or list(data.values())
            for item in items:
                if isinstance(item, str):
                    urls.append(item)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Failed to read JSON %s: %s", path, exc)
    logger.info("Loaded %d URLs from JSON: %s", len(urls), path)
    return [u for u in urls if "trustpilot.com" in u]
