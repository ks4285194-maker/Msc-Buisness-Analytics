"""
structured_data.py
------------------
Extract machine-readable data embedded in Trustpilot pages before
falling back to HTML parsing.  Priority order:

  1. __NEXT_DATA__ / window.__INITIAL_STATE__ (JSON in <script> tags)
  2. application/ld+json  (JSON-LD structured data)
  3. meta / og / twitter tags
  4. itemprop / itemscope microdata

All functions accept a BeautifulSoup object and return plain dicts.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from bs4 import BeautifulSoup

from logging_utils import get_logger

logger = get_logger()


# ── 1. Hidden Next.js / React state ───────────────────────────────────────────

def extract_next_data(soup: BeautifulSoup) -> Optional[dict]:
    """
    Extract the __NEXT_DATA__ blob injected by Next.js.
    Returns None if not found or unparseable.
    """
    tag = soup.find("script", id="__NEXT_DATA__")
    if tag and tag.string:
        try:
            return json.loads(tag.string)
        except json.JSONDecodeError as exc:
            logger.debug("__NEXT_DATA__ parse error: %s", exc)
    return None


def extract_initial_state(soup: BeautifulSoup) -> Optional[dict]:
    """
    Look for window.__INITIAL_STATE__ / PRELOADED_STATE patterns
    in inline script tags.
    """
    patterns = [
        r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});",
        r"window\.__PRELOADED_STATE__\s*=\s*(\{.*?\});",
        r"INITIAL_STATE\s*=\s*(\{.*?\});",
    ]
    for script in soup.find_all("script"):
        src = script.string or ""
        for pat in patterns:
            m = re.search(pat, src, re.DOTALL)
            if m:
                try:
                    return json.loads(m.group(1))
                except json.JSONDecodeError:
                    pass
    return None


# ── 2. JSON-LD ─────────────────────────────────────────────────────────────────

def extract_json_ld(soup: BeautifulSoup) -> list[dict]:
    """
    Collect and parse all application/ld+json blocks on the page.
    Returns a list of parsed objects (some pages have multiple blocks).
    """
    results: list[dict] = []
    for tag in soup.find_all("script", type="application/ld+json"):
        raw = tag.string or ""
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
            results.append(obj)
        except json.JSONDecodeError as exc:
            logger.debug("JSON-LD parse error: %s", exc)
    return results


def find_json_ld_type(blocks: list[dict], type_name: str) -> Optional[dict]:
    """Return the first JSON-LD block matching a given @type."""
    for block in blocks:
        # Handle @graph arrays
        if isinstance(block.get("@graph"), list):
            for item in block["@graph"]:
                if _matches_type(item, type_name):
                    return item
        if _matches_type(block, type_name):
            return block
    return None


def _matches_type(obj: Any, type_name: str) -> bool:
    t = obj.get("@type", "") if isinstance(obj, dict) else ""
    if isinstance(t, list):
        return type_name in t
    return t == type_name


# ── 3. Meta / OpenGraph tags ──────────────────────────────────────────────────

def extract_meta_tags(soup: BeautifulSoup) -> dict[str, str]:
    """
    Collect all useful <meta> tags into a flat dict.
    Keys are lowercased property/name values.
    """
    meta: dict[str, str] = {}

    for tag in soup.find_all("meta"):
        key = (
            tag.get("property")
            or tag.get("name")
            or tag.get("itemprop")
            or ""
        ).lower().strip()
        val = (tag.get("content") or "").strip()
        if key and val:
            meta[key] = val

    return meta


# ── 4. Microdata (itemprop) ───────────────────────────────────────────────────

def extract_microdata(soup: BeautifulSoup) -> dict[str, Any]:
    """
    Walk itemprop attributes and collect values.
    Handles simple text, datetime, and content attributes.
    """
    data: dict[str, Any] = {}
    for el in soup.find_all(itemprop=True):
        key = el["itemprop"]
        # Prefer datetime > content > text
        val = el.get("datetime") or el.get("content") or el.get_text(strip=True)
        if val:
            existing = data.get(key)
            if existing is None:
                data[key] = val
            elif isinstance(existing, list):
                existing.append(val)
            else:
                data[key] = [existing, val]
    return data


# ── 5. Aggregate rating helper ────────────────────────────────────────────────

def parse_aggregate_rating(json_ld_blocks: list[dict]) -> dict:
    """
    Pull ratingValue, reviewCount, bestRating from AggregateRating
    in JSON-LD.  Falls back to LocalBusiness.aggregateRating.
    """
    agg = find_json_ld_type(json_ld_blocks, "AggregateRating")
    if agg is None:
        # Sometimes nested inside LocalBusiness or Organization
        for block in json_ld_blocks:
            nested = block.get("aggregateRating", {})
            if nested:
                agg = nested
                break

    if not agg:
        return {}

    return {
        "trust_score": agg.get("ratingValue"),
        "overall_rating": agg.get("ratingValue"),
        "total_reviews": agg.get("reviewCount"),
        "max_rating": agg.get("bestRating", 5),
    }


# ── 6. High-level page data reader ───────────────────────────────────────────

def get_page_structured_data(soup: BeautifulSoup) -> dict:
    """
    Convenience function that runs all extractors and returns a merged dict.
    Callers can use this as a base, then overlay HTML-parsed values.
    """
    result: dict = {}

    # JSON-LD (highest trust)
    ld_blocks = extract_json_ld(soup)
    result["_json_ld"] = ld_blocks

    # Aggregate rating
    result.update(parse_aggregate_rating(ld_blocks))

    # Organization / LocalBusiness
    org = (
        find_json_ld_type(ld_blocks, "LocalBusiness")
        or find_json_ld_type(ld_blocks, "Organization")
    )
    if org:
        result["company_name"] = org.get("name")
        result["website"] = org.get("url")
        result["description"] = org.get("description")
        result["logo"] = (
            org.get("logo", {}).get("url")
            if isinstance(org.get("logo"), dict)
            else org.get("logo")
        )
        addr = org.get("address", {})
        if isinstance(addr, dict):
            result["street_address"] = addr.get("streetAddress")
            result["city"] = addr.get("addressLocality")
            result["region"] = addr.get("addressRegion")
            result["postal_code"] = addr.get("postalCode")
            result["country"] = addr.get("addressCountry")
        result["telephone"] = org.get("telephone")
        result["same_as"] = org.get("sameAs")  # list of social links

    # Meta tags (supplementary)
    meta = extract_meta_tags(soup)
    result["_meta"] = meta

    # Next.js hidden data
    next_data = extract_next_data(soup)
    result["_next_data"] = next_data

    return result
