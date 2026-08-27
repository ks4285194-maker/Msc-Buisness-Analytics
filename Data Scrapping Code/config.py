"""
config.py
---------
Central configuration for the Trustpilot scraper.
All tunable parameters live here; nothing else should contain magic numbers or hardcoded strings.
"""

from __future__ import annotations
import os

# ── Base URLs ──────────────────────────────────────────────────────────────────
BASE_URL: str = "https://uk.trustpilot.com"
REVIEW_BASE: str = f"{BASE_URL}/review"
CATEGORIES_URL: str = f"{BASE_URL}/categories"
SITEMAP_INDEX: str = f"{BASE_URL}/sitemap.xml"

# ── Request behaviour ──────────────────────────────────────────────────────────
REQUEST_TIMEOUT: int = 30          # seconds
MAX_RETRIES: int = 3               # attempts per URL before marking failed
RETRY_BACKOFF_BASE: float = 2.0    # exponential-backoff multiplier (seconds)
RETRY_JITTER: float = 1.5          # max extra random seconds added to backoff

# Polite random delay range between requests (seconds)
DELAY_MIN: float = 2.5
DELAY_MAX: float = 6.0

# Delay between companies (additional buffer)
COMPANY_DELAY_MIN: float = 4.0
COMPANY_DELAY_MAX: float = 9.0

# ── Concurrency (keep low and polite) ─────────────────────────────────────────
MAX_WORKERS: int = 1               # 1 = fully sequential (safest / most polite)
                                   # Increase to 2-3 only for large batches

# ── Pagination ─────────────────────────────────────────────────────────────────
MAX_PAGES_PER_COMPANY: int = 500   # hard ceiling; set None for unlimited
REVIEWS_PER_PAGE: int = 20         # Trustpilot default
MAX_REVIEWS_PER_COMPANY: int = 100 # stop paginating once this many reviews are collected; None for unlimited

# ── Output paths ──────────────────────────────────────────────────────────────
OUTPUT_DIR: str = os.path.join(os.path.dirname(__file__), "output")
LOG_DIR: str = os.path.join(os.path.dirname(__file__), "output", "logs")

COMPANY_CSV: str = os.path.join(OUTPUT_DIR, "company_metadata.csv")
REVIEWS_SUMMARY_CSV: str = os.path.join(OUTPUT_DIR, "reviews_summary.csv")
COMPANY_JSON: str = os.path.join(OUTPUT_DIR, "company_metadata.json")
REVIEWS_CSV: str = os.path.join(OUTPUT_DIR, "reviews.csv")
REVIEWS_JSON: str = os.path.join(OUTPUT_DIR, "reviews.json")
STATS_JSON: str = os.path.join(OUTPUT_DIR, "statistics.json")
RATING_DIST_CSV: str = os.path.join(OUTPUT_DIR, "rating_distribution.csv")
FAILED_CSV: str = os.path.join(OUTPUT_DIR, "failed_companies.csv")
CHECKPOINT_FILE: str = os.path.join(OUTPUT_DIR, "checkpoint.json")
LOG_FILE: str = os.path.join(LOG_DIR, "scraper.log")

# ── HTTP headers ───────────────────────────────────────────────────────────────
DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "DNT": "1",
    "Upgrade-Insecure-Requests": "1",
}

# ── Sentiment thresholds (VADER compound score) ───────────────────────────────
SENTIMENT_POS_THRESHOLD: float = 0.05
SENTIMENT_NEG_THRESHOLD: float = -0.05

# ── NLP ───────────────────────────────────────────────────────────────────────
TOP_KEYWORDS_N: int = 30
TOP_NGRAM_N: int = 20

# ── Discovery limits ──────────────────────────────────────────────────────────
MAX_COMPANIES_FROM_DISCOVERY: int = 500
DISCOVERY_CATEGORIES_LIMIT: int = 30  # how many category pages to crawl

# ── Null sentinel ──────────────────────────────────────────────────────────────
NULL: None = None

# ── Browser settings ──────────────────────────────────────────────────────────
BROWSER_TIMEOUT_MS: int = 30000        # ms to wait for page load
BROWSER_HEADLESS: bool = True          # set False to watch browser (debug only)
BROWSER_SLOW_MO: int = 0              # ms between browser actions (0 = fastest)