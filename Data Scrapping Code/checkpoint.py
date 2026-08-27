"""
checkpoint.py
-------------
Persist and restore crawl progress so interrupted runs can resume
from exactly where they left off — without re-scraping completed companies.

Checkpoint schema
-----------------
{
  "completed": ["https://uk.trustpilot.com/review/company1.com", ...],
  "failed":    ["https://uk.trustpilot.com/review/bad.com", ...],
  "in_progress": {
      "url":  "https://uk.trustpilot.com/review/current.com",
      "page": 3
  },
  "last_updated": "2024-05-01T12:00:00"
}
"""

from __future__ import annotations

import json
import os
import time
from typing import Optional

import config
from logging_utils import get_logger

logger = get_logger()


class CheckpointManager:
    """Thread-safe (single-process) checkpoint manager."""

    def __init__(self, path: str = config.CHECKPOINT_FILE) -> None:
        self.path = path
        self._data: dict = self._load()

    # ── Persistence ────────────────────────────────────────────────────────────

    def _load(self) -> dict:
        """Load existing checkpoint or return a fresh one."""
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                    logger.info(
                        "Checkpoint loaded: %d completed, %d failed",
                        len(data.get("completed", [])),
                        len(data.get("failed", [])),
                    )
                    return data
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning("Could not read checkpoint (%s); starting fresh.", exc)
        return {"completed": [], "failed": [], "in_progress": None, "last_updated": None}

    def save(self) -> None:
        """Atomically write checkpoint to disk."""
        import config as _cfg  # local import to avoid circular
        from utils import now_iso

        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._data["last_updated"] = now_iso()
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path)
            logger.debug("Checkpoint saved → %s", self.path)
        except OSError as exc:
            logger.error("Failed to save checkpoint: %s", exc)

    # ── State accessors ────────────────────────────────────────────────────────

    def is_completed(self, url: str) -> bool:
        return url in self._data.get("completed", [])

    def mark_completed(self, url: str) -> None:
        completed = self._data.setdefault("completed", [])
        if url not in completed:
            completed.append(url)
        self._data["in_progress"] = None
        self.save()
        logger.info("✓ Completed: %s", url)

    def mark_failed(self, url: str, reason: str = "") -> None:
        failed = self._data.setdefault("failed", [])
        entry = {"url": url, "reason": reason}
        if entry not in failed:
            failed.append(entry)
        self._data["in_progress"] = None
        self.save()
        logger.warning("✗ Failed: %s (%s)", url, reason)

    def set_in_progress(self, url: str, page: int) -> None:
        self._data["in_progress"] = {"url": url, "page": page}

    def get_in_progress(self) -> Optional[dict]:
        return self._data.get("in_progress")

    @property
    def completed(self) -> list[str]:
        return self._data.get("completed", [])

    @property
    def failed(self) -> list:
        return self._data.get("failed", [])

    def pending(self, all_urls: list[str]) -> list[str]:
        """Return URLs not yet completed (preserving order)."""
        done = set(self.completed)
        return [u for u in all_urls if u not in done]

    def summary(self) -> dict:
        return {
            "completed": len(self.completed),
            "failed": len(self.failed),
            "last_updated": self._data.get("last_updated"),
        }
