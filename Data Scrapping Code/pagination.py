"""
pagination.py
-------------
Detect and iterate Trustpilot review pages.

Strategy (in priority order):
  1. Parse ?page= query params from the "Next page" button/link.
  2. Detect total pages from structured data or meta information.
  3. Detect end-of-pagination signals (no next button, 404, empty list).
"""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup

import config
from logging_utils import get_logger

logger = get_logger()


def get_next_page_url(soup: BeautifulSoup, current_url: str) -> Optional[str]:
    """
    Return the URL of the next review page, or None if on the last page.

    Detection strategies (tried in order):
      a) <a> with data-pagination-button-next-link
      b) <a> with aria-label containing "next"
      c) <nav> pagination containing a link with rel="next"
      d) <link rel="next"> in <head>
      e) Increment ?page= by 1 if any of the above confirm there IS a next page
    """
    # Strategy a: data-testid / data attribute
    for attr in [
        {"data-button-name": "pagination-button-next"},
        {"data-testid": "pagination-button-next"},
    ]:
        tag = soup.find("a", attrs=attr)
        if tag and tag.get("href"):
            return _absolute(tag["href"], current_url)

    # Strategy b: aria-label="Next page"
    for tag in soup.find_all("a", attrs={"aria-label": True}):
        if "next" in tag["aria-label"].lower():
            href = tag.get("href", "")
            if href:
                return _absolute(href, current_url)

    # Strategy c: rel="next" on <link> in <head>
    link_next = soup.find("link", rel="next")
    if link_next and link_next.get("href"):
        return _absolute(link_next["href"], current_url)

    # Strategy d: nav pagination — look for disabled "next" signal
    nav = soup.find("nav", attrs={"aria-label": re.compile(r"pagination", re.I)})
    if nav:
        # If there's a disabled or missing next button, we are on the last page
        disabled = nav.find("button", attrs={"data-button-name": "pagination-button-next"})
        if disabled:
            return None  # button exists but is <button> not <a>  → last page

    return None


def get_total_pages(soup: BeautifulSoup, current_url: str) -> Optional[int]:
    """
    Try to determine the total number of pages from the page HTML.
    Returns None if indeterminate.
    """
    # Look for the last page link in pagination nav
    nav = soup.find("nav", attrs={"aria-label": re.compile(r"pagination", re.I)})
    if nav:
        page_links = nav.find_all("a", href=re.compile(r"\?page=\d+"))
        if page_links:
            nums = []
            for link in page_links:
                qs = parse_qs(urlparse(link["href"]).query)
                page_num = qs.get("page", [None])[0]
                if page_num and page_num.isdigit():
                    nums.append(int(page_num))
            if nums:
                return max(nums)

    return None


def is_last_page(soup: BeautifulSoup, current_url: str, reviews_found: int) -> bool:
    """
    Return True when we should stop paginating.

    Signals:
      - No reviews found on the current page
      - No next-page link is present
      - Current page number exceeds config.MAX_PAGES_PER_COMPANY
    """
    if reviews_found == 0:
        logger.debug("Last page detected: zero reviews found")
        return True

    if get_next_page_url(soup, current_url) is None:
        logger.debug("Last page detected: no next-page link")
        return True

    # Check page cap
    if config.MAX_PAGES_PER_COMPANY:
        current_page = _page_number(current_url)
        if current_page and current_page >= config.MAX_PAGES_PER_COMPANY:
            logger.info("Page cap reached: %d", config.MAX_PAGES_PER_COMPANY)
            return True

    return False


def _page_number(url: str) -> Optional[int]:
    """Extract ?page= number from a URL."""
    qs = parse_qs(urlparse(url).query)
    val = qs.get("page", [None])[0]
    try:
        return int(val) if val else 1
    except ValueError:
        return None


def _absolute(href: str, base: str) -> str:
    """Convert a relative href to an absolute URL using the base page URL."""
    if href.startswith("http"):
        return href
    parsed_base = urlparse(base)
    if href.startswith("/"):
        return f"{parsed_base.scheme}://{parsed_base.netloc}{href}"
    return f"{parsed_base.scheme}://{parsed_base.netloc}/{href.lstrip('/')}"


def build_page_url(company_url: str, page: int) -> str:
    """Build the URL for a specific page number."""
    base = company_url.split("?")[0].rstrip("/")
    if page <= 1:
        return base
    return f"{base}?page={page}"
