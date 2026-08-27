"""
utils.py
--------
Shared utility functions used across all modules:
  - HTTP session creation with retry logic
  - Polite random delays
  - SHA-256 duplicate key generation
  - Text cleaning / normalisation
  - Date parsing / ISO conversion
  - HTML entity decoding
"""

from __future__ import annotations

import hashlib
import html
import random
import re
import time
import unicodedata
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from dateutil import parser as dateparser
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import config


# ── Session factory ────────────────────────────────────────────────────────────

def make_session(user_agent: Optional[str] = None) -> requests.Session:
    """
    Build a requests.Session with:
      - Connection pooling & HTTP keep-alive
      - Automatic retry on transient server errors (not 4xx)
      - Randomised User-Agent rotation
    """
    session = requests.Session()

    # Retry only on genuine server/network failures, never on 4xx
    retry = Retry(
        total=config.MAX_RETRIES,
        backoff_factor=config.RETRY_BACKOFF_BASE,
        status_forcelist=[500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=4,
        pool_maxsize=10,
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    # Rotate user-agent
    ua = user_agent or _random_user_agent()
    headers = dict(config.DEFAULT_HEADERS)
    headers["User-Agent"] = ua
    session.headers.update(headers)

    return session


def _random_user_agent() -> str:
    """Return one of several realistic desktop browser UA strings."""
    agents = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) "
        "Gecko/20100101 Firefox/125.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.4; rv:125.0) "
        "Gecko/20100101 Firefox/125.0",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    ]
    return random.choice(agents)


# ── Polite delays ──────────────────────────────────────────────────────────────

def polite_delay(min_s: float = config.DELAY_MIN,
                 max_s: float = config.DELAY_MAX) -> None:
    """Sleep for a random duration to avoid hammering the server."""
    time.sleep(random.uniform(min_s, max_s))


def company_delay() -> None:
    """Extra pause between companies."""
    polite_delay(config.COMPANY_DELAY_MIN, config.COMPANY_DELAY_MAX)


# ── Duplicate detection ────────────────────────────────────────────────────────

def review_sha256(reviewer: str, title: str, date: str, text: str) -> str:
    """
    Generate a SHA-256 fingerprint for deduplication when no native
    review ID is available.
    """
    raw = f"{reviewer}|{title}|{date}|{text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── Text cleaning ──────────────────────────────────────────────────────────────

def clean_text(text: Optional[str]) -> Optional[str]:
    """
    Normalise and clean a string:
      1. Decode HTML entities
      2. Normalise Unicode (NFC)
      3. Collapse whitespace / remove control chars
      4. Strip leading/trailing whitespace
    Preserves emojis and non-Latin characters.
    """
    if not text:
        return None
    # HTML entity decoding
    text = html.unescape(text)
    # Unicode normalisation
    text = unicodedata.normalize("NFC", text)
    # Replace non-breaking spaces and other invisible chars with regular space
    text = re.sub(r"[\u00a0\u200b\u200c\u200d\ufeff]", " ", text)
    # Collapse duplicate whitespace (but keep newlines between paragraphs)
    text = re.sub(r" {2,}", " ", text)
    # Remove unnecessary line breaks (>2 consecutive)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def safe_int(value: Optional[str]) -> Optional[int]:
    """Parse an integer from a string, returning None on failure."""
    if value is None:
        return None
    try:
        cleaned = re.sub(r"[^\d]", "", str(value))
        return int(cleaned) if cleaned else None
    except (ValueError, TypeError):
        return None


def safe_float(value: Optional[str]) -> Optional[float]:
    """Parse a float from a string, returning None on failure."""
    if value is None:
        return None
    try:
        cleaned = re.sub(r"[^\d.]", "", str(value))
        return float(cleaned) if cleaned else None
    except (ValueError, TypeError):
        return None


# ── Date handling ──────────────────────────────────────────────────────────────

def parse_date(raw: Optional[str]) -> Optional[str]:
    """
    Parse a date string into ISO-8601 format (YYYY-MM-DD).
    Returns None if parsing fails.
    """
    if not raw:
        return None
    try:
        dt = dateparser.parse(raw, fuzzy=True)
        return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None
    except (ValueError, OverflowError):
        return None


def now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")


# ── URL helpers ────────────────────────────────────────────────────────────────

def normalise_url(url: str) -> str:
    """Ensure URL has a scheme and strip trailing slashes."""
    url = url.strip()
    if not url.startswith("http"):
        url = "https://" + url
    return url.rstrip("/")


def is_valid_trustpilot_review_url(url: str) -> bool:
    """Return True if the URL looks like a Trustpilot review page."""
    try:
        parsed = urlparse(url)
        return (
            "trustpilot.com" in parsed.netloc
            and "/review/" in parsed.path
        )
    except Exception:
        return False


def extract_domain(url: str) -> Optional[str]:
    """Extract the bare domain from a review URL. e.g. 'www.example.com'"""
    try:
        # URL like https://uk.trustpilot.com/review/www.example.com
        path = urlparse(url).path
        parts = path.strip("/").split("/")
        if "review" in parts:
            idx = parts.index("review")
            if idx + 1 < len(parts):
                return parts[idx + 1]
    except Exception:
        pass
    return None


def build_page_url(base_company_url: str, page: int) -> str:
    """Append ?page=N to a company review URL."""
    url = base_company_url.rstrip("/")
    if page > 1:
        return f"{url}?page={page}"
    return url


# ── Review text metrics ────────────────────────────────────────────────────────

def text_metrics(text: Optional[str]) -> dict:
    """Return word, character, and sentence counts for a block of text."""
    if not text:
        return {"word_count": 0, "char_count": 0, "sentence_count": 0, "review_length": 0}
    word_count = len(text.split())
    char_count = len(text)
    # Rough sentence count using punctuation
    sentence_count = max(1, len(re.findall(r"[.!?]+", text)))
    return {
        "word_count": word_count,
        "char_count": char_count,
        "sentence_count": sentence_count,
        "review_length": char_count,
    }
