"""
review_parser.py
----------------
Extracts reviews from Trustpilot's __NEXT_DATA__ JSON.

Field mapping confirmed from real eBay page HTML (July 2026):
  props.pageProps.reviews[]  — each review object contains:

  id, text, rating, title, likes, source, language,
  filtered, isPending, hasUnhandledReports,
  dates.{publishedDate, experiencedDate, updatedDate, submittedDate},
  labels.verification.{isVerified, verificationLevel, reviewSourceName},
  consumer.{id, displayName, imageUrl, numberOfReviews, countryCode,
            hasImage, isVerified},
  reply.{message, publishedDate, author} or null,
  location (null or dict)
"""

from __future__ import annotations
from typing import Any, Optional
from bs4 import BeautifulSoup

from logging_utils import get_logger
from structured_data import extract_next_data
from utils import clean_text, now_iso, parse_date, review_sha256, safe_int, text_metrics

logger = get_logger()

# Review URL template (confirmed from JSON-LD @id pattern)
_REVIEW_URL_TMPL = "https://uk.trustpilot.com/reviews/{review_id}"


def parse_reviews(soup: BeautifulSoup,
                  company_id: str,
                  company_name: str,
                  page_number: int) -> list[dict]:
    """
    Extract all reviews from one Trustpilot review page.
    Uses __NEXT_DATA__ props.pageProps.reviews[] exclusively
    (confirmed as the canonical data source from real HTML).
    """
    next_data = extract_next_data(soup)
    if not next_data:
        logger.debug("No __NEXT_DATA__ on page %d — trying HTML fallback", page_number)
        return _parse_html_fallback(soup, company_id, company_name, page_number)

    props   = next_data.get("props", {}).get("pageProps", {})
    raw_reviews = props.get("reviews", [])

    if not raw_reviews:
        logger.debug("Empty reviews[] in __NEXT_DATA__ on page %d", page_number)
        return []

    records = []
    for pos, rv in enumerate(raw_reviews, start=1):
        if not isinstance(rv, dict):
            continue
        rec = _parse_one_review(rv, company_id, company_name, page_number, pos)
        records.append(rec)

    return records


# ── Single review mapper ──────────────────────────────────────────────────────

def _parse_one_review(rv: dict,
                      company_id: str,
                      company_name: str,
                      page_number: int,
                      position: int) -> dict:
    """Map one raw review dict → flat output record."""

    review_id = rv.get("id", "")

    # Dates  (confirmed keys: publishedDate, experiencedDate, updatedDate)
    dates = rv.get("dates") or {}
    published   = parse_date(dates.get("publishedDate"))
    experienced = parse_date(dates.get("experiencedDate"))
    updated     = parse_date(dates.get("updatedDate"))
    submitted   = parse_date(dates.get("submittedDate"))

    # Verification labels  (confirmed: labels.verification.*)
    labels = rv.get("labels") or {}
    verif  = labels.get("verification") or {}
    is_verified       = verif.get("isVerified", False)
    verif_level       = verif.get("verificationLevel")
    verif_source      = verif.get("reviewSourceName") or rv.get("source")

    # Consumer  (confirmed keys: id, displayName, imageUrl, numberOfReviews,
    #            countryCode, hasImage, isVerified)
    consumer = rv.get("consumer") or {}
    reviewer_id           = consumer.get("id")
    reviewer_name         = clean_text(consumer.get("displayName"))
    reviewer_avatar       = consumer.get("imageUrl")
    reviewer_total        = safe_int(consumer.get("numberOfReviews"))
    reviewer_country      = consumer.get("countryCode")
    reviewer_verified     = consumer.get("isVerified", False)

    # Reply  (confirmed: reply.{message, publishedDate, author} or null)
    reply = rv.get("reply") or {}
    reply_text   = clean_text(reply.get("message")) if reply else None
    reply_date   = parse_date(reply.get("publishedDate")) if reply else None
    reply_author = clean_text(reply.get("author")) if reply else None
    reply_len    = len(reply_text) if reply_text else None

    # Review text
    review_text  = clean_text(rv.get("text") or "")
    review_title = clean_text(rv.get("title") or "")
    metrics      = text_metrics(review_text)

    # Fingerprint if no id
    if not review_id:
        review_id = review_sha256(
            reviewer_name or "",
            review_title or "",
            published or "",
            review_text or "",
        )

    return {
        # ── Identity ─────────────────────────────────────────────────────
        "company_id":           company_id,
        "company_name":         company_name,
        "review_id":            review_id,
        "review_url":           _REVIEW_URL_TMPL.format(review_id=review_id),

        # ── Content ──────────────────────────────────────────────────────
        "review_title":         review_title,
        "review_text":          review_text,
        "rating":               safe_int(rv.get("rating")),
        "max_rating":           5,

        # ── Dates ────────────────────────────────────────────────────────
        "review_date":          published,
        "experience_date":      experienced,
        "updated_date":         updated,
        "submitted_date":       submitted,

        # ── Language / source ─────────────────────────────────────────────
        "language":             rv.get("language"),
        "source":               verif_source,
        "is_verified_review":   is_verified,
        "verification_level":   verif_level,

        # ── Engagement ───────────────────────────────────────────────────
        "helpful_votes":        safe_int(rv.get("likes")),
        "filtered":             rv.get("filtered", False),
        "is_pending":           rv.get("isPending", False),

        # ── Position ─────────────────────────────────────────────────────
        "review_position":      position,
        "page_number":          page_number,

        # ── Text metrics ──────────────────────────────────────────────────
        "review_length":        metrics["review_length"],
        "word_count":           metrics["word_count"],
        "char_count":           metrics["char_count"],
        "sentence_count":       metrics["sentence_count"],

        # ── Media ────────────────────────────────────────────────────────
        "contains_image":       False,
        "contains_video":       False,

        # ── Reviewer ─────────────────────────────────────────────────────
        "reviewer_id":              reviewer_id,
        "reviewer_name":            reviewer_name,
        "reviewer_profile_url":     f"https://uk.trustpilot.com/users/{reviewer_id}" if reviewer_id else None,
        "reviewer_avatar":          reviewer_avatar,
        "reviewer_country":         reviewer_country,
        "reviewer_total_reviews":   reviewer_total,
        "reviewer_verified":        reviewer_verified,

        # ── Company reply ─────────────────────────────────────────────────
        "reply":                reply_text,
        "reply_date":           reply_date,
        "reply_author":         reply_author,
        "reply_length":         reply_len,

        # ── NLP (filled later) ────────────────────────────────────────────
        "sentiment_positive":   None,
        "sentiment_neutral":    None,
        "sentiment_negative":   None,
        "sentiment_compound":   None,
        "detected_language":    None,

        # ── Meta ──────────────────────────────────────────────────────────
        "scrape_timestamp":     now_iso(),
    }


# ── HTML fallback (when __NEXT_DATA__ is absent) ──────────────────────────────

def _parse_html_fallback(soup: BeautifulSoup,
                         company_id: str,
                         company_name: str,
                         page_number: int) -> list[dict]:
    """
    Parse review cards from HTML using data-testid='service-review-card-v2'
    (confirmed testid from real page).
    """
    cards = soup.find_all(attrs={"data-testid": "service-review-card-v2"})
    if not cards:
        # Broader fallback
        cards = (soup.find_all(attrs={"data-testid": "review-card"}) or
                 soup.find_all("article"))

    records = []
    for pos, card in enumerate(cards, start=1):
        rec = _blank_review(company_id, company_name, page_number, pos)

        # Rating via aria-label  e.g. "Rated 1 out of 5 stars"
        star_el = card.find(attrs={"aria-label": True})
        if star_el:
            import re
            m = re.search(r'rated\s+(\d+)', star_el.get('aria-label',''), re.I)
            if m:
                rec["rating"] = int(m.group(1))

        # Title
        title_el = card.find(attrs={"data-testid": "title"}) or card.find(["h2","h3"])
        if title_el:
            rec["review_title"] = clean_text(title_el.get_text())

        # Body
        body_el = card.find(attrs={"data-testid": "review-content"})
        if not body_el:
            body_el = card.find("p")
        if body_el:
            rec["review_text"] = clean_text(body_el.get_text())
            rec.update(text_metrics(rec["review_text"]))

        # Date
        time_el = card.find("time")
        if time_el:
            rec["review_date"] = parse_date(time_el.get("datetime") or time_el.get_text())

        # Reviewer name
        name_el = card.find(attrs={"data-testid": "consumer-name"})
        if name_el:
            rec["reviewer_name"] = clean_text(name_el.get_text())

        # Generate fingerprint
        rec["review_id"] = review_sha256(
            rec.get("reviewer_name") or "",
            rec.get("review_title") or "",
            rec.get("review_date") or "",
            rec.get("review_text") or "",
        )
        records.append(rec)

    return records


def _blank_review(company_id, company_name, page_number, position) -> dict:
    return {
        "company_id": company_id, "company_name": company_name,
        "review_id": None, "review_url": None,
        "review_title": None, "review_text": None,
        "rating": None, "max_rating": 5,
        "review_date": None, "experience_date": None,
        "updated_date": None, "submitted_date": None,
        "language": None, "source": None,
        "is_verified_review": None, "verification_level": None,
        "helpful_votes": None, "filtered": None, "is_pending": None,
        "review_position": position, "page_number": page_number,
        "review_length": None, "word_count": None,
        "char_count": None, "sentence_count": None,
        "contains_image": False, "contains_video": False,
        "reviewer_id": None, "reviewer_name": None,
        "reviewer_profile_url": None, "reviewer_avatar": None,
        "reviewer_country": None, "reviewer_total_reviews": None,
        "reviewer_verified": None,
        "reply": None, "reply_date": None,
        "reply_author": None, "reply_length": None,
        "sentiment_positive": None, "sentiment_neutral": None,
        "sentiment_negative": None, "sentiment_compound": None,
        "detected_language": None,
        "scrape_timestamp": now_iso(),
    }