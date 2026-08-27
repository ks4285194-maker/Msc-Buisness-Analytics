"""
browser_fetch.py
----------------
Real installed Chrome/Edge fetcher (via Playwright's `channel=` option)
with bot-challenge bypass.

Trustpilot is fronted by AWS WAF (see the "awsWafChallengeScriptUrl"
config and "waf-referrer-shim" script embedded in every page, which
load challenge.js from *.edge.sdk.awswaf.com) — not Cloudflare, despite
some of the naming below (kept for readability/history; the signal
lists cover both).

History: an earlier version drove Playwright's bundled headless
Chromium patched with `playwright-stealth`. That combination never
actually passed the WAF challenge (confirmed live). A follow-up
attempt switched to Camoufox (anti-detect Firefox), but its browser
binary crashed on launch on this machine ("Couldn't load XPCOM").
This version instead launches the genuine, already-installed Chrome
(falling back to Edge, then Playwright's bundled Chromium as a last
resort) via `channel=`. Playwright's bundled Chromium build carries
well-known automation tells that bot-management products fingerprint;
the real, regularly-updated Chrome/Edge binary doesn't have those,
so no JS-level stealth patching is layered on top here — it would
only risk introducing exactly the kind of inconsistency that gives
automation away.

Strategy
--------
1.  Real Chrome/Edge via `channel=` — no custom user_agent / Sec-CH-UA
    overrides; the real browser sends its own internally-consistent
    identity, which is the whole point of using it.
2.  Persistent cookie storage — the WAF clearance cookie is saved to
    disk and reused across pages, so the challenge is only solved once
    per session.
3.  Homepage warm-up — loads uk.trustpilot.com root first to receive
    clearance cookies before hitting review pages.
4.  Challenge wait loop — if a challenge/interstitial page is detected,
    re-navigates to the target URL every few seconds (a JS-solved token
    only takes effect on the *next* request) until real content
    (__NEXT_DATA__ or known page elements) is positively confirmed, up
    to 30 s.
5.  Human-like behaviour — random delays and scroll jitter.
6.  Cookie persistence across all pages in the same browser context.
7.  Content validation — a response with neither __NEXT_DATA__ nor
    review-card elements is treated as a failed attempt (still a
    challenge page) and retried, rather than silently returned as an
    empty "success".
"""

from __future__ import annotations

import json
import os
import random
import time
from typing import Optional

from playwright.sync_api import sync_playwright, Page, BrowserContext, Browser, Playwright

import config
from logging_utils import get_logger

logger = get_logger()

# Preferred real-browser channels, in order. Falls back to Playwright's
# bundled Chromium only if neither is installed on the machine.
_CHANNELS = ["chrome", "msedge"]

# ── Constants ─────────────────────────────────────────────────────────────────

COOKIES_FILE = os.path.join(config.OUTPUT_DIR, "browser_cookies.json")

# Challenge/interstitial indicators in page body.
# NOTE: Trustpilot is fronted by AWS WAF (see the page's own
# "awsWafChallengeScriptUrl" config and "waf-referrer-shim" script,
# both pointing at *.edge.sdk.awswaf.com/challenge.js) — NOT Cloudflare.
# We keep the Cloudflare phrases too in case a given deployment sits
# behind either, but the AWS WAF ones are what actually fires here.
_CF_SIGNALS = [
    "just a moment",
    "checking your browser",
    "cf-browser-verification",
    "challenge-platform",
    "cloudflare",
    "ray id",
    "enable javascript and cookies",
    "ddos protection by cloudflare",
    "awswaf",
    "aws waf",
    "waf-referrer-shim",
    "challenge.js",
    "pardon the interruption",
    "request unsuccessful",
    "verify you are human",
    "additional verification required",
]

# Genuine access-denied signals (not recoverable by waiting)
_DENIED_SIGNALS = [
    "access denied",
    "403 forbidden",
    "not in allowlist",
]

# Selectors that only exist on a genuinely-rendered Trustpilot page —
# used as the *positive* confirmation that a challenge has actually
# been passed (absence of a challenge phrase alone is not proof, since
# an AWS WAF block page never contained Cloudflare-branded phrases in
# the first place).
_REAL_CONTENT_JS = """
    () => !!(
        document.getElementById('__NEXT_DATA__') ||
        document.getElementById('business-unit-title') ||
        document.querySelector('[data-testid="service-review-card-v2"]')
    )
"""

_HAS_REVIEW_CARDS_JS = """
    () => !!document.querySelector('[data-testid="service-review-card-v2"]')
"""


# ── BrowserSession ─────────────────────────────────────────────────────────────

class BrowserSession:
    """
    Manages one persistent Camoufox (anti-detect Firefox) session for the
    entire crawl.

    Usage:
        with BrowserSession() as browser:
            result = browser.fetch("https://uk.trustpilot.com/review/company.com")
    """

    def __init__(self, headless: bool = True):
        os.makedirs(config.OUTPUT_DIR, exist_ok=True)

        self._pw: Playwright = sync_playwright().start()
        self._browser: Browser = self._launch_browser(headless)
        self._context: BrowserContext = self._make_context()
        self._warmed_up = False
        logger.info("Browser session started")

    # ── Browser launch (real Chrome/Edge, bundled Chromium as last resort) ────

    def _launch_browser(self, headless: bool) -> Browser:
        for channel in _CHANNELS:
            try:
                browser = self._pw.chromium.launch(
                    channel=channel,
                    headless=headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-features=TranslateUI",
                    ],
                )
                logger.info("Launched real browser via channel=%s", channel)
                return browser
            except Exception as exc:
                logger.warning("channel=%s unavailable (%s) — trying next", channel, exc)

        logger.warning("No installed Chrome/Edge found — falling back to bundled Chromium")
        return self._pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )

    # ── Context factory ───────────────────────────────────────────────────────

    def _make_context(self) -> BrowserContext:
        # Deliberately no custom user_agent / Sec-CH-UA overrides here: the
        # real Chrome/Edge binary already sends its own internally-consistent
        # identity. Forcing a hardcoded UA/client-hints pair onto it (as the
        # original code did) risks the pair drifting out of sync with the
        # browser's actual version — itself a fingerprint mismatch.
        ctx = self._browser.new_context(
            locale="en-GB",
            timezone_id="Europe/London",
            viewport={"width": 1920, "height": 1080},
        )
        # Restore saved cookies (includes WAF-clearance cookie from previous sessions)
        self._load_cookies(ctx)
        return ctx

    # ── Cookie persistence ────────────────────────────────────────────────────

    def _load_cookies(self, ctx: BrowserContext) -> None:
        if os.path.exists(COOKIES_FILE):
            try:
                with open(COOKIES_FILE, encoding="utf-8") as f:
                    cookies = json.load(f)
                if cookies:
                    ctx.add_cookies(cookies)
                    logger.debug("Loaded %d saved cookies", len(cookies))
            except Exception as exc:
                logger.debug("Cookie load error: %s", exc)

    def _save_cookies(self, ctx: BrowserContext) -> None:
        try:
            cookies = ctx.cookies()
            with open(COOKIES_FILE, "w", encoding="utf-8") as f:
                json.dump(cookies, f, indent=2)
            logger.debug("Saved %d cookies to disk", len(cookies))
        except Exception as exc:
            logger.debug("Cookie save error: %s", exc)

    # ── Homepage warm-up (gets CF clearance cookie) ───────────────────────────

    def _warm_up(self) -> None:
        if self._warmed_up:
            return
        logger.info("Warming up — loading Trustpilot homepage to acquire cookies…")
        page = self._new_page()
        try:
            resp = page.goto(
                "https://uk.trustpilot.com",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            status = resp.status if resp else 0
            logger.debug("Homepage status: %d", status)

            if status in (200, 301, 302):
                # Wait for any JS challenge to resolve
                self._wait_for_cf(page, "https://uk.trustpilot.com", max_wait=20)
                _human_pause(2, 4)
                # Scroll a bit to appear human
                _scroll_page(page)
                self._save_cookies(self._context)
                self._warmed_up = True
                logger.info("Warm-up complete")
            else:
                logger.warning("Warm-up got status %d — proceeding anyway", status)
                self._warmed_up = True
        except Exception as exc:
            logger.warning("Warm-up error: %s — proceeding anyway", exc)
            self._warmed_up = True
        finally:
            page.close()

    # ── Main fetch method ─────────────────────────────────────────────────────

    def fetch(self, url: str, timeout_ms: int = 35000) -> Optional[dict]:
        """
        Fetch a URL using the stealth browser.

        Returns dict with keys:
            html        - full rendered page HTML
            next_data   - __NEXT_DATA__ JSON object or None
            url         - final URL after redirects
            status      - HTTP status code
        Returns None on unrecoverable failure.
        """
        # Ensure we have CF cookies from the homepage
        self._warm_up()

        for attempt in range(1, 4):
            page = None
            try:
                page = self._new_page()
                _human_pause(0.5, 1.5)

                resp = page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=timeout_ms,
                )
                status = resp.status if resp else 0
                final_url = page.url

                logger.debug("  Fetch attempt %d: status=%d url=%s", attempt, status, final_url[:80])

                if status == 404:
                    page.close()
                    logger.warning("  404 Not Found: %s", url)
                    return None

                # Read body text for signal detection
                body_lower = ""
                try:
                    body_lower = page.evaluate("document.body.innerText || ''").lower()
                except Exception:
                    body_lower = page.content().lower()

                # ── Unrecoverable denial ─────────────────────────────────────
                if any(s in body_lower for s in _DENIED_SIGNALS):
                    # Only treat as denied if no CF signals — CF can return 403 transiently
                    if not any(s in body_lower for s in _CF_SIGNALS):
                        page.close()
                        logger.warning("  Access denied (non-CF): %s", url)
                        return None

                # ── Challenge / interstitial detected (AWS WAF or CF) ────────
                already_real = False
                try:
                    already_real = page.evaluate(_REAL_CONTENT_JS)
                except Exception:
                    pass

                if not already_real and (any(s in body_lower for s in _CF_SIGNALS) or status == 403):
                    logger.info("  Challenge/interstitial detected (attempt %d) — waiting…", attempt)
                    resolved = self._wait_for_cf(page, url, max_wait=30)
                    if resolved:
                        logger.info("  Challenge resolved — real content loaded")
                        self._save_cookies(self._context)
                        final_url = page.url
                    else:
                        logger.warning("  Challenge did NOT resolve — retry %d/3", attempt)
                        page.close()
                        _human_pause(10 * attempt, 15 * attempt)
                        continue

                # ── Wait for React hydration ─────────────────────────────────
                try:
                    page.wait_for_selector(
                        '[data-testid="service-review-card-v2"], '
                        '#business-unit-title, '
                        'script#__NEXT_DATA__',
                        state="attached",
                        timeout=12000,
                    )
                except Exception:
                    pass  # static content may still be usable

                _human_pause(1.0, 2.5)
                _scroll_page(page)

                html = page.content()

                # ── Extract __NEXT_DATA__ via JS context ─────────────────────
                next_data = None
                try:
                    next_data = page.evaluate("""
                        () => {
                            try {
                                const el = document.getElementById('__NEXT_DATA__');
                                return el ? JSON.parse(el.textContent) : null;
                            } catch(e) { return null; }
                        }
                    """)
                except Exception:
                    pass

                # ── Validate we actually got real content ────────────────────
                # A "success" response with no __NEXT_DATA__ and no review
                # cards is almost certainly still a WAF/challenge page — treat
                # it as a failed attempt so the retry loop can try again,
                # instead of silently reporting empty data as a completed scrape.
                has_review_cards = False
                try:
                    has_review_cards = page.evaluate(_HAS_REVIEW_CARDS_JS)
                except Exception:
                    pass

                if next_data is None and not has_review_cards:
                    logger.warning(
                        "  No usable content on %s (attempt %d) — treating as challenge failure",
                        url, attempt,
                    )
                    page.close()
                    backoff = (attempt ** 2) * 5 + random.uniform(2, 6)
                    time.sleep(backoff)
                    continue

                self._save_cookies(self._context)
                page.close()

                return {
                    "html": html,
                    "next_data": next_data,
                    "url": final_url,
                    "status": status,
                }

            except Exception as exc:
                logger.warning("  Browser error on %s attempt %d: %s", url, attempt, exc)
                if page:
                    try:
                        page.close()
                    except Exception:
                        pass
                backoff = (attempt ** 2) * 5 + random.uniform(2, 6)
                logger.info("  Backing off %.1f s before retry…", backoff)
                time.sleep(backoff)

        logger.error("  All 3 browser attempts failed for %s", url)
        return None

    # ── Cloudflare challenge resolver ─────────────────────────────────────────

    def _wait_for_cf(self, page: Page, url: str, max_wait: int = 30) -> bool:
        """
        Poll until real Trustpilot content has actually loaded, or
        max_wait seconds elapse.

        Absence of a canned Cloudflare phrase is NOT proof the challenge
        was passed — Trustpilot's actual protection is AWS WAF, whose
        interstitial never contains those phrases, so that check alone
        was a permanent false positive. Instead we require a *positive*
        signal (the __NEXT_DATA__ blob or real page elements), and we
        periodically reload the page: the WAF token/cookie is only
        picked up by the *next* navigation, not by continuing to look
        at the DOM of the already-blocked response.

        Returns True if real content is confirmed loaded, False if timed out.
        """
        deadline = time.time() + max_wait
        reload_every = 6  # seconds between reload attempts
        last_reload = time.time()

        while time.time() < deadline:
            time.sleep(2)
            try:
                if page.evaluate(_REAL_CONTENT_JS):
                    return True
            except Exception:
                pass

            # Force a fresh navigation periodically so any challenge
            # cookie/token acquired via challenge.js is actually sent
            # on the next request (a JS-solved token doesn't retroactively
            # change the already-rendered response).
            if time.time() - last_reload >= reload_every:
                last_reload = time.time()
                try:
                    # Re-navigate to the exact target URL (not just reload)
                    # in case the interstitial redirected the page elsewhere.
                    page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    if page.evaluate(_REAL_CONTENT_JS):
                        return True
                except Exception:
                    pass
        return False

    # ── Page factory ───────────────────────────────────────────────────────────

    def _new_page(self) -> Page:
        return self._context.new_page()

    # ── Cleanup ───────────────────────────────────────────────────────────────

    def close(self) -> None:
        try:
            self._save_cookies(self._context)
        except Exception:
            pass
        try:
            self._context.close()
            self._browser.close()
            self._pw.stop()
            logger.info("Browser session closed")
        except Exception as exc:
            logger.debug("Browser close error: %s", exc)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


# ── Human-behaviour helpers ───────────────────────────────────────────────────

def _human_pause(min_s: float = 1.0, max_s: float = 3.0) -> None:
    time.sleep(random.uniform(min_s, max_s))


def _scroll_page(page: Page, steps: int = 3) -> None:
    """Scroll down the page in a few random steps to appear human."""
    try:
        for _ in range(steps):
            scroll_by = random.randint(200, 600)
            page.evaluate(f"window.scrollBy(0, {scroll_by})")
            time.sleep(random.uniform(0.3, 0.8))
    except Exception:
        pass