"""
nlp_processor.py
----------------
Post-processing NLP pipeline applied to review text after scraping:

  1. Sentiment analysis      — VADER (primary), TextBlob (fallback)
  2. Language detection      — langdetect  → ISO 639-1 code
  3. Keyword extraction      — TF-IDF unigrams, bigrams, trigrams
  4. Keyword export          — writes keyword JSON to output/

All functions accept lists of review dicts and return them enriched in place.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from typing import Any, Optional

import config
from logging_utils import get_logger

logger = get_logger()

# ── Lazy imports to allow graceful degradation ────────────────────────────────

def _load_vader():
    try:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
        return SentimentIntensityAnalyzer()
    except ImportError:
        logger.warning("vaderSentiment not installed; sentiment analysis disabled")
        return None


def _load_textblob():
    try:
        from textblob import TextBlob
        return TextBlob
    except ImportError:
        return None


def _load_langdetect():
    try:
        import langdetect
        return langdetect
    except ImportError:
        logger.warning("langdetect not installed; language detection disabled")
        return None


def _load_sklearn():
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        return TfidfVectorizer
    except ImportError:
        logger.warning("scikit-learn not installed; keyword extraction disabled")
        return None


# ── Public API ────────────────────────────────────────────────────────────────

def enrich_reviews(reviews: list[dict]) -> list[dict]:
    """
    Run the full NLP pipeline on a list of review dicts.
    Modifies reviews in place and returns them.

    Adds fields:
      sentiment_positive, sentiment_neutral, sentiment_negative,
      sentiment_compound, detected_language
    """
    vader = _load_vader()
    textblob = _load_textblob()
    langdetect = _load_langdetect()

    for review in reviews:
        text = review.get("review_text") or ""

        # Sentiment
        if vader:
            _apply_vader(review, text, vader)
        elif textblob:
            _apply_textblob(review, text, textblob)

        # Language detection
        if langdetect and text:
            review["detected_language"] = _detect_language(text, langdetect)

    return reviews


def run_keyword_extraction(reviews: list[dict]) -> dict:
    """
    Run TF-IDF keyword extraction over all review texts.

    Returns a dict:
        {
            "top_keywords":  [{"term": ..., "score": ...}, ...],
            "top_bigrams":   [...],
            "top_trigrams":  [...],
        }
    and writes them to output/keywords.json.
    """
    TfidfVectorizer = _load_sklearn()
    if not TfidfVectorizer:
        return {}

    corpus = [
        r.get("review_text") or ""
        for r in reviews
        if r.get("review_text")
    ]
    if len(corpus) < 5:
        logger.info("Keyword extraction skipped: too few reviews (%d)", len(corpus))
        return {}

    results = {}
    for ngram_range, key in [((1, 1), "top_keywords"), ((2, 2), "top_bigrams"), ((3, 3), "top_trigrams")]:
        try:
            vec = TfidfVectorizer(
                ngram_range=ngram_range,
                stop_words="english",
                max_features=500,
                min_df=2,
            )
            matrix = vec.fit_transform(corpus)
            scores = matrix.sum(axis=0).A1
            feature_names = vec.get_feature_names_out()
            top_n = config.TOP_KEYWORDS_N if ngram_range == (1, 1) else config.TOP_NGRAM_N
            top_indices = scores.argsort()[::-1][:top_n]
            results[key] = [
                {"term": feature_names[i], "score": round(float(scores[i]), 4)}
                for i in top_indices
            ]
        except Exception as exc:
            logger.error("Keyword extraction failed (%s): %s", key, exc)
            results[key] = []

    # Write to file
    out_path = os.path.join(config.OUTPUT_DIR, "keywords.json")
    try:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
        logger.info("Keywords written → %s", out_path)
    except OSError as exc:
        logger.error("Failed to write keywords.json: %s", exc)

    return results


# ── Sentiment helpers ─────────────────────────────────────────────────────────

def _apply_vader(review: dict, text: str, analyzer: Any) -> None:
    if not text:
        return
    scores = analyzer.polarity_scores(text)
    review["sentiment_positive"] = round(scores["pos"], 4)
    review["sentiment_neutral"] = round(scores["neu"], 4)
    review["sentiment_negative"] = round(scores["neg"], 4)
    review["sentiment_compound"] = round(scores["compound"], 4)


def _apply_textblob(review: dict, text: str, TextBlob: Any) -> None:
    if not text:
        return
    try:
        blob = TextBlob(text)
        polarity = blob.sentiment.polarity  # -1..+1
        review["sentiment_compound"] = round(polarity, 4)
        if polarity >= config.SENTIMENT_POS_THRESHOLD:
            review["sentiment_positive"] = 1.0
            review["sentiment_neutral"] = 0.0
            review["sentiment_negative"] = 0.0
        elif polarity <= config.SENTIMENT_NEG_THRESHOLD:
            review["sentiment_positive"] = 0.0
            review["sentiment_neutral"] = 0.0
            review["sentiment_negative"] = 1.0
        else:
            review["sentiment_positive"] = 0.0
            review["sentiment_neutral"] = 1.0
            review["sentiment_negative"] = 0.0
    except Exception:
        pass


# ── Language detection ─────────────────────────────────────────────────────────

def _detect_language(text: str, langdetect: Any) -> Optional[str]:
    if not text or len(text.strip()) < 10:
        return None
    try:
        return langdetect.detect(text)
    except Exception:
        return None
