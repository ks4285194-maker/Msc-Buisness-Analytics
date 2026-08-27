"""
output_writer.py — Incremental CSV/JSON writer + aggregate analytics.
Column definitions match the exact fields produced by company_parser.py
and review_parser.py (verified against real eBay HTML, July 2026).
"""

from __future__ import annotations
import csv, json, os, statistics
from collections import Counter
from typing import Any, Optional
import config
from logging_utils import get_logger

logger = get_logger()

COMPANY_COLUMNS = [
    "company_id","company_name","company_url","website","domain",
    "industry","category","category_id",
    "trust_score","overall_rating","max_rating",
    "total_reviews","total_reviews_all_langs","total_reviews_filtered",
    "reviews_last_12_months","total_pages",
    "five_star","four_star","three_star","two_star","one_star",
    "five_star_pct","four_star_pct","three_star_pct","two_star_pct","one_star_pct",
    "claimed","claimed_date","operating_status","verified","verification_badge",
    "response_rate","avg_days_to_reply","negative_reviews_replied",
    "logo","cover_image","street_address","country","city","postal_code",
    "phone","email","trustpilot_business_id","scrape_date",
]

REVIEW_COLUMNS = [
    "company_id","company_name",
    "review_id","review_url","review_title","review_text",
    "rating","max_rating",
    "review_date","experience_date","updated_date","submitted_date",
    "language","detected_language","source",
    "is_verified_review","verification_level",
    "helpful_votes","filtered","is_pending",
    "review_position","page_number",
    "review_length","word_count","char_count","sentence_count",
    "contains_image","contains_video",
    "reviewer_id","reviewer_name","reviewer_profile_url","reviewer_avatar",
    "reviewer_country","reviewer_total_reviews","reviewer_verified",
    "reply","reply_date","reply_author","reply_length",
    "sentiment_positive","sentiment_neutral","sentiment_negative","sentiment_compound",
    "scrape_timestamp",
]

FAILED_COLUMNS = ["url","reason","timestamp"]


class OutputWriter:
    def __init__(self):
        os.makedirs(config.OUTPUT_DIR, exist_ok=True)
        os.makedirs(config.LOG_DIR,    exist_ok=True)
        self._companies: list[dict] = []
        self._reviews:   list[dict] = []
        self._init_csv(config.COMPANY_CSV, COMPANY_COLUMNS)
        self._init_csv(config.REVIEWS_CSV, REVIEW_COLUMNS)
        self._init_csv(config.FAILED_CSV,  FAILED_COLUMNS)

    def _init_csv(self, path, cols):
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            with open(path,"w",newline="",encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=cols, extrasaction="ignore").writeheader()

    def append_company(self, rec: dict):
        self._write_csv_row(config.COMPANY_CSV, rec, COMPANY_COLUMNS)
        self._companies.append({k: rec.get(k) for k in COMPANY_COLUMNS})
        self._flush_json(config.COMPANY_JSON, self._companies)
        logger.info("Company saved: %s", rec.get("company_name","?"))

    def append_reviews(self, reviews: list[dict]):
        if not reviews: return
        with open(config.REVIEWS_CSV,"a",newline="",encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=REVIEW_COLUMNS, extrasaction="ignore")
            for r in reviews:
                w.writerow({k: r.get(k) for k in REVIEW_COLUMNS})
        self._reviews.extend([{k: r.get(k) for k in REVIEW_COLUMNS} for r in reviews])
        self._flush_json(config.REVIEWS_JSON, self._reviews)

    def append_failed(self, url: str, reason: str):
        from utils import now_iso
        self._write_csv_row(config.FAILED_CSV, {"url":url,"reason":reason,"timestamp":now_iso()}, FAILED_COLUMNS)

    def _write_csv_row(self, path, rec, cols):
        with open(path,"a",newline="",encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=cols, extrasaction="ignore").writerow(
                {k: rec.get(k) for k in cols})

    def _flush_json(self, path, records):
        tmp = path+".tmp"
        with open(tmp,"w",encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, path)

    def load_existing(self):
        for path, attr in [(config.COMPANY_JSON,"_companies"),(config.REVIEWS_JSON,"_reviews")]:
            if os.path.exists(path) and os.path.getsize(path)>0:
                try:
                    with open(path,encoding="utf-8") as f:
                        setattr(self, attr, json.load(f))
                    logger.info("Loaded %d existing records from %s", len(getattr(self,attr)), path)
                except Exception: pass

    def finalise(self):
        logger.info("Computing statistics…")
        stats = _compute_stats(self._companies, self._reviews)
        with open(config.STATS_JSON,"w",encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2, default=str)
        logger.info("Statistics → %s", config.STATS_JSON)


def _compute_stats(companies, reviews) -> dict:
    from datetime import datetime
    stats: dict[str,Any] = {
        "total_companies": len(companies),
        "total_reviews":   len(reviews),
        "generated_at":    datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    ratings = [r["rating"] for r in reviews if r.get("rating") is not None]
    if ratings:
        stats["rating_average"]  = round(sum(ratings)/len(ratings),4)
        stats["rating_median"]   = statistics.median(ratings)
        stats["rating_std_dev"]  = round(statistics.stdev(ratings),4) if len(ratings)>1 else 0
        stats["positive_reviews"]= sum(1 for r in ratings if r>=4)
        stats["neutral_reviews"] = sum(1 for r in ratings if r==3)
        stats["negative_reviews"]= sum(1 for r in ratings if r<=2)
    lengths = [r.get("review_length") for r in reviews if r.get("review_length")]
    if lengths: stats["avg_review_length"] = round(sum(lengths)/len(lengths),2)
    stats["country_distribution"]  = dict(Counter(r["reviewer_country"] for r in reviews if r.get("reviewer_country")).most_common(30))
    stats["language_distribution"] = dict(Counter(r.get("detected_language") or r.get("language") for r in reviews if r.get("detected_language") or r.get("language")).most_common(20))
    monthly: Counter = Counter()
    for r in reviews:
        d = r.get("review_date") or ""
        if len(d)>=7: monthly[d[:7]]+=1
    stats["monthly_review_count"] = dict(sorted(monthly.items()))
    stats["company_reply_rate"] = round(sum(1 for r in reviews if r.get("reply"))/len(reviews),4) if reviews else 0
    scores = [float(c["trust_score"]) for c in companies if c.get("trust_score")]
    if scores: stats["avg_trust_score"] = round(sum(scores)/len(scores),4)
    return stats