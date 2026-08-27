"""
export_merged.py
----------------
Builds CSV exports that join company_metadata.csv + reviews.csv on
company_id (one row per review). Two shapes are available:

  build_reviews_summary()  — company_id, company_name, review_text,
                              review_rating, review_date, aggregate_score,
                              total_reviews. This is the one crawler.py
                              runs automatically at the end of every crawl
                              (written to config.REVIEWS_SUMMARY_CSV).

  build_merged_export()    — the above plus domain and Crunchbase-shaped
                              columns (founding_year, total_funding,
                              funding_rounds, operating_status). This
                              project has no Crunchbase data source (no
                              file, no API integration), so founding_year /
                              total_funding / funding_rounds are always
                              left blank — they are not derivable from
                              anything Trustpilot exposes. operating_status
                              *is* derived from Trustpilot data (isClosed /
                              isTemporarilyClosed), so it's populated.

Usage
-----
  python export_merged.py                       # reviews summary (default)
  python export_merged.py --shape merged         # Crunchbase-shaped export
  python export_merged.py --output custom_name.csv
"""

from __future__ import annotations

import argparse
import os
import pandas as pd

import config

SUMMARY_COLUMNS = [
    "company_id",
    "company_name",
    "review_text",
    "review_rating",
    "review_date",
    "aggregate_score",
    "total_reviews",
]

MERGED_COLUMNS = [
    "company_id",
    "company_name",
    "founding_year",     # Crunchbase-only field — no source in this project, left blank
    "total_funding",     # Crunchbase-only field — no source in this project, left blank
    "funding_rounds",    # Crunchbase-only field — no source in this project, left blank
    "operating_status",  # derived from Trustpilot's isClosed / isTemporarilyClosed
    "domain",
    "review_text",
    "review_rating",
    "review_date",
    "aggregate_score",
    "total_reviews",
]


def _load_joined() -> pd.DataFrame:
    companies = pd.read_csv(config.COMPANY_CSV, dtype=str)
    reviews = pd.read_csv(config.REVIEWS_CSV, dtype=str)

    companies = companies.rename(columns={"trust_score": "aggregate_score"})
    reviews = reviews.rename(columns={"rating": "review_rating"})

    company_cols = ["company_id", "company_name", "domain", "operating_status",
                     "aggregate_score", "total_reviews"]
    return reviews[["company_id", "review_text", "review_rating", "review_date"]].merge(
        companies[company_cols], on="company_id", how="left",
    )


def build_reviews_summary(output_path: str) -> pd.DataFrame:
    merged = _load_joined()[SUMMARY_COLUMNS]
    merged.to_csv(output_path, index=False)
    return merged


def build_merged_export(output_path: str) -> pd.DataFrame:
    merged = _load_joined()
    for col in ("founding_year", "total_funding", "funding_rounds"):
        merged[col] = None
    merged = merged[MERGED_COLUMNS]
    merged.to_csv(output_path, index=False)
    return merged


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Build a company+review export CSV")
    p.add_argument("--shape", choices=["summary", "merged"], default="summary",
                    help="'summary' (default): company_id/name + review fields + aggregate_score/total_reviews. "
                         "'merged': adds domain + Crunchbase-shaped columns (blank except operating_status).")
    p.add_argument("--output", "-o", default=None,
                    help="Output CSV filename (default depends on --shape), written to the output/ dir")
    args = p.parse_args()

    if args.shape == "summary":
        out_path = os.path.join(config.OUTPUT_DIR, args.output or "reviews_summary.csv")
        df = build_reviews_summary(out_path)
    else:
        out_path = os.path.join(config.OUTPUT_DIR, args.output or "merged_export.csv")
        df = build_merged_export(out_path)

    print(f"Wrote {len(df)} rows to {out_path}")
    print(f"Companies represented: {df['company_id'].nunique()}")
