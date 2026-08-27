"""
company_parser.py
-----------------
Extracts company metadata from Trustpilot's __NEXT_DATA__ JSON.

Field mapping confirmed from real eBay page HTML (July 2026):
  props.pageProps.businessUnit  → all company fields
  props.pageProps.filters       → pagination + star distribution
  JSON-LD @graph LocalBusiness  → aggregateRating fallback
"""

from __future__ import annotations
from typing import Any, Optional
from bs4 import BeautifulSoup
import json

from logging_utils import get_logger
from structured_data import extract_next_data, extract_json_ld
from utils import clean_text, extract_domain, now_iso, safe_float, safe_int

logger = get_logger()


def parse_company(soup: BeautifulSoup, company_url: str, company_id: str) -> dict:
    """Parse all company metadata. Returns a flat dict for CSV/JSON export."""

    record = _blank_record(company_id, company_url)

    # ── Priority 1: __NEXT_DATA__ (most complete) ─────────────────────────────
    next_data = extract_next_data(soup)
    if next_data:
        props = next_data.get("props", {}).get("pageProps", {})
        bu   = props.get("businessUnit", {})
        filt = props.get("filters", {})
        if bu:
            _fill_from_business_unit(record, bu)
        if filt:
            _fill_from_filters(record, filt)

    # ── Priority 2: JSON-LD LocalBusiness (fallback) ──────────────────────────
    if not record["company_name"] or not record["trust_score"]:
        ld_blocks = extract_json_ld(soup)
        _fill_from_json_ld(record, ld_blocks)

    record["scrape_date"] = now_iso()
    return record


# ── Field fillers ─────────────────────────────────────────────────────────────

def _fill_from_business_unit(rec: dict, bu: dict) -> None:
    """
    Map businessUnit fields — exact keys confirmed from real page:
      id, displayName, identifyingName, numberOfReviews,
      numberOfReviewsLast12Months, trustScore, stars, websiteUrl,
      profileImageUrl, customHeaderUrl, categories, isClaimed,
      verification, countryCode, contactInfo, activity
    """
    rec["trustpilot_business_id"] = bu.get("id")
    rec["company_name"]           = clean_text(bu.get("displayName"))
    rec["domain"]                 = bu.get("identifyingName") or rec["domain"]
    rec["website"]                = bu.get("websiteUrl")
    rec["total_reviews"]          = safe_int(bu.get("numberOfReviews"))
    rec["reviews_last_12_months"] = safe_int(bu.get("numberOfReviewsLast12Months"))
    rec["trust_score"]            = safe_float(bu.get("trustScore"))
    rec["overall_rating"]         = safe_float(bu.get("stars"))
    rec["logo"]                   = bu.get("profileImageUrl")
    rec["cover_image"]            = bu.get("customHeaderUrl") or None
    rec["claimed"]                = bu.get("isClaimed")
    rec["country"]                = bu.get("countryCode")

    # Operating status (confirmed keys: isClosed, isTemporarilyClosed)
    if bu.get("isClosed"):
        rec["operating_status"] = "Closed"
    elif bu.get("isTemporarilyClosed"):
        rec["operating_status"] = "Temporarily Closed"
    else:
        rec["operating_status"] = "Active"

    # Categories
    cats = bu.get("categories") or []
    if cats:
        primary = next((c for c in cats if c.get("isPrimary")), cats[0])
        rec["category"] = primary.get("name")
        rec["industry"] = primary.get("name")
        rec["category_id"] = primary.get("id")

    # Verification
    verif = bu.get("verification") or {}
    rec["verified"]            = verif.get("verifiedPaymentMethod") or verif.get("verifiedByGoogle")
    rec["verification_badge"]  = any([
        verif.get("verifiedByGoogle"),
        verif.get("verifiedPaymentMethod"),
        verif.get("verifiedUserIdentity"),
    ])

    # Contact info  (confirmed keys: email, address, city, country, phone, zipCode)
    contact = bu.get("contactInfo") or {}
    rec["street_address"] = clean_text(contact.get("address")) or None
    rec["city"]           = clean_text(contact.get("city")) or None
    rec["postal_code"]    = clean_text(contact.get("zipCode")) or None
    rec["phone"]          = clean_text(contact.get("phone")) or None
    rec["email"]          = clean_text(contact.get("email")) or None
    if contact.get("country"):
        rec["country"] = contact["country"]

    # Activity / reply behaviour  (confirmed keys: replyBehavior, claimedDate, hasSubscription)
    activity = bu.get("activity") or {}
    reply_beh = activity.get("replyBehavior") or {}
    rec["response_rate"]          = safe_float(reply_beh.get("replyPercentage"))
    rec["avg_days_to_reply"]      = safe_float(reply_beh.get("averageDaysToReply"))
    rec["negative_reviews_replied"]= safe_int(reply_beh.get("negativeReviewsWithRepliesCount"))
    rec["claimed_date"]           = reply_beh.get("claimedDate") or activity.get("claimedDate")


def _fill_from_filters(rec: dict, filt: dict) -> None:
    """
    Map filters fields — exact keys confirmed from real page:
      totalNumberOfReviews, totalNumberOfFilteredReviews,
      pagination.{currentPage, perPage, totalCount, totalPages},
      reviewStatistics.ratings.{total, one, two, three, four, five}
    """
    rec["total_reviews_all_langs"] = safe_int(filt.get("totalNumberOfReviews"))
    rec["total_reviews_filtered"]  = safe_int(filt.get("totalNumberOfFilteredReviews"))

    # Pagination
    pag = filt.get("pagination") or {}
    rec["total_pages"] = safe_int(pag.get("totalPages"))

    # Star distribution  (confirmed key: reviewStatistics.ratings)
    ratings = (filt.get("reviewStatistics") or {}).get("ratings") or {}
    total = safe_int(ratings.get("total")) or 1  # avoid /0
    for star_word, star_num in [("five","five"),("four","four"),("three","three"),("two","two"),("one","one")]:
        count = safe_int(ratings.get(star_num))
        rec[f"{star_word}_star"]     = count
        rec[f"{star_word}_star_pct"] = round(count / total * 100, 2) if count else None


def _fill_from_json_ld(rec: dict, ld_blocks: list) -> None:
    """Fall back to JSON-LD LocalBusiness for basic fields."""
    for block in ld_blocks:
        for item in block.get("@graph", [block]):
            if not isinstance(item, dict):
                continue
            if item.get("@type") == "LocalBusiness":
                if not rec["company_name"]:
                    rec["company_name"] = clean_text(item.get("name"))
                if not rec["website"]:
                    rec["website"] = item.get("sameAs")
                agg = item.get("aggregateRating") or {}
                if not rec["trust_score"]:
                    rec["trust_score"] = safe_float(agg.get("ratingValue"))
                if not rec["total_reviews"]:
                    rec["total_reviews"] = safe_int(agg.get("reviewCount"))
                addr = item.get("address") or {}
                if not rec["country"]:
                    rec["country"] = addr.get("addressCountry")


# ── Blank record ──────────────────────────────────────────────────────────────

def _blank_record(company_id: str, company_url: str) -> dict:
    return {
        "company_id":               company_id,
        "company_name":             None,
        "company_url":              company_url,
        "website":                  None,
        "domain":                   extract_domain(company_url),
        "industry":                 None,
        "category":                 None,
        "category_id":              None,
        "trust_score":              None,
        "overall_rating":           None,
        "max_rating":               5,
        "total_reviews":            None,
        "total_reviews_all_langs":  None,
        "total_reviews_filtered":   None,
        "reviews_last_12_months":   None,
        "total_pages":              None,
        "five_star":                None,
        "four_star":                None,
        "three_star":               None,
        "two_star":                 None,
        "one_star":                 None,
        "five_star_pct":            None,
        "four_star_pct":            None,
        "three_star_pct":           None,
        "two_star_pct":             None,
        "one_star_pct":             None,
        "claimed":                  None,
        "claimed_date":             None,
        "operating_status":         None,
        "verified":                 None,
        "verification_badge":       None,
        "response_rate":            None,
        "avg_days_to_reply":        None,
        "negative_reviews_replied": None,
        "logo":                     None,
        "cover_image":              None,
        "street_address":           None,
        "country":                  None,
        "city":                     None,
        "postal_code":              None,
        "phone":                    None,
        "email":                    None,
        "scrape_date":              None,
    }