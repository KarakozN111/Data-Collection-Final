import argparse
import csv
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
FILM_LIST_PATH = DATA_DIR / "film_list.csv"

BASE_URL = os.getenv("MUBI_BASE_URL", "https://mubi.com").rstrip("/")
LIST_URL = BASE_URL + "/en/films"
DEFAULT_TARGET = int(os.getenv("LIST_TARGET", "260"))   # about 24 films per page

PAGE_TIMEOUT_MS = 60_000          # opening the page
CARDS_TIMEOUT_MS = 30_000         # waiting for the film cards
PAGE_CHANGE_TIMEOUT_MS = 20_000   # waiting for the list to change after a page button
DETAILS_TIMEOUT_MS = 10_000       # waiting for director names inside the cards
CHALLENGE_WAIT_S = 20             # waiting for a bot check to finish by itself
MAX_RETRIES = 3
MAX_PAGES = 30
DELAY_BETWEEN_PAGES_S = (1.0, 2.5)

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")

CARD_SELECTOR = 'li:has([data-testid="director-and-year"])'
COOKIE_BUTTONS = ".cky-btn-accept, #onetrust-accept-btn-handler, button:has-text('Accept All')"

FIELDS = ["popularity_rank", "page", "position_on_page", "content_type", "slug", "title", "title_caps",
          "director", "country", "year", "film_url", "poster_url", "scraped_at"]

EXTRACT_JS = """
(selector) => Array.from(document.querySelectorAll(selector)).map(card => {
    const link = card.querySelector('a[href*="/films/"], a[href*="/series/"]');
    const img = card.querySelector("img");
    const heading = card.querySelector("h3");
    const info = card.querySelector('[data-testid="director-and-year"]');
    const spans = info ? Array.from(info.querySelectorAll(":scope > span")) : [];
    const bold = info ? (info.querySelector('span[font-weight="700"]') || (spans.length >= 3 ? spans[0] : null)) : null;
    const others = spans.filter(s => s !== bold).map(s => s.textContent.trim()).filter(Boolean);
    return {
        href: link ? link.getAttribute("href") : null,
        title: img ? img.getAttribute("alt") : null,
        title_caps: heading ? heading.textContent.trim() : null,
        director: bold ? bold.textContent.trim() : null,
        info_parts: others,                       // usually [country, year]
        info_text: info ? info.textContent.trim() : null,
        poster_url: img ? (img.getAttribute("src") || img.getAttribute("data-src")) : null,
    };
})
"""


class BlockedError(Exception):
    """The site answered with a bot check or refused access."""


class ScrapeError(Exception):
    """The page was opened, but the film list could not be read."""


def is_challenge(page):
    title = (page.title() or "").lower()
    return any(word in title for word in ("just a moment", "attention required", "security check", "access denied"))


def save_debug(page, name):
    """Save a screenshot and the HTML of the page to data/debug/ to see what went wrong."""
    debug_dir = DATA_DIR / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(debug_dir / f"{name}.png"), full_page=True)
        (debug_dir / f"{name}.html").write_text(page.content(), encoding="utf-8")
        logger.info("Saved debug files to %s (page title: %r)", debug_dir, page.title())
    except PlaywrightError as error:
        logger.warning("Could not save debug files: %s", error)


def wait_for_challenge(page):
    """Give a bot check a few seconds to finish by itself, otherwise stop."""
    deadline = time.time() + CHALLENGE_WAIT_S
    while is_challenge(page) and time.time() < deadline:
        page.wait_for_timeout(1000)
    if is_challenge(page):
        save_debug(page, "bot_check")
        raise BlockedError(f"Bot check on {page.url}. The site blocks automated access right now.")


def accept_cookies(page):
    """Close the cookie banner if the site shows one (it can cover the page buttons)."""
    button = page.locator(COOKIE_BUTTONS).first
    try:
        if button.is_visible(timeout=3000):
            button.click()
            logger.info("Cookie banner closed")
    except (PlaywrightTimeout, PlaywrightError):
        pass


def open_list(page):
    """Open the film list and wait until the first cards are rendered."""
    logger.info("Opening %s", LIST_URL)
    response = page.goto(LIST_URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
    if response is not None and response.status in (403, 429):
        save_debug(page, f"http_{response.status}")
        raise BlockedError(f"HTTP {response.status} for {LIST_URL}: the site refuses automated access")
    wait_for_challenge(page)
    if response is not None and response.status >= 400:
        raise ScrapeError(f"HTTP {response.status} for {LIST_URL}")
    accept_cookies(page)
    try:
        page.wait_for_selector(CARD_SELECTOR, state="attached", timeout=CARDS_TIMEOUT_MS)
    except PlaywrightTimeout as error:
        save_debug(page, "no_cards")
        raise ScrapeError(f"No film cards appeared within {CARDS_TIMEOUT_MS // 1000} s") from error


def first_card_link(page):
    """Link of the first card: it changes when a new page of the list is shown."""
    return page.evaluate(
        "(s) => { const a = document.querySelector(s + ' a[href]'); return a ? a.getAttribute('href') : null; }",
        CARD_SELECTOR)


def wait_for_details(page):
    """Wait until most cards show the director name: JavaScript fills it in a bit later."""
    try:
        page.wait_for_function(
            """(s) => {
                const cards = Array.from(document.querySelectorAll(s));
                const filled = cards.filter(c => {
                    const b = c.querySelector('[data-testid="director-and-year"] span[font-weight="700"]');
                    return b && b.textContent.trim();
                });
                return cards.length > 0 && filled.length >= 0.9 * cards.length;
            }""",
            arg=CARD_SELECTOR, timeout=DETAILS_TIMEOUT_MS)
    except PlaywrightTimeout:
        logger.warning("Some cards have no director after %d s", DETAILS_TIMEOUT_MS // 1000)


def go_to_page(page, number):
    """Click the button of page `number` and wait until the list shows new films."""
    before = first_card_link(page)
    button = page.get_by_role("button", name=str(number), exact=True).first
    try:
        button.scroll_into_view_if_needed(timeout=5000)
        button.click(timeout=5000)
    except (PlaywrightTimeout, PlaywrightError):
        logger.info("Page button %d not found, opening %s?page=%d", number, LIST_URL, number)
        page.goto(f"{LIST_URL}?page={number}", wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
        wait_for_challenge(page)
        page.wait_for_selector(CARD_SELECTOR, state="attached", timeout=CARDS_TIMEOUT_MS)
        return
    page.wait_for_function(
        "([s, old]) => { const a = document.querySelector(s + ' a[href]');"
        " return a && a.getAttribute('href') !== old; }",
        arg=[CARD_SELECTOR, before], timeout=PAGE_CHANGE_TIMEOUT_MS)
    page.wait_for_timeout(500)           


def split_info(item):
    """Country and year from the "director, country, year" block."""
    parts = list(item.get("info_parts") or [])
    year = None
    if parts and re.fullmatch(r"\d{4}", parts[-1]):
        year = parts.pop()
    elif item.get("info_text"):
        match = re.search(r"(\d{4})\s*$", item["info_text"])
        year = match.group(1) if match else None
    country = ", ".join(parts) if parts else None
    return country, year


def slug_from_href(href):
    """'/en/kz/films/the-godfather' -> ('film', 'the-godfather'); series links give 'series'."""
    match = re.search(r"/(films|series)/([^/?#]+)", href or "")
    if not match:
        return None, None
    return ("film" if match.group(1) == "films" else "series"), match.group(2)


def to_records(raw_items, page_number, start_rank, scraped_at):
    """Turn raw card data into records. Values are kept as found on the page."""
    records = []
    for position, item in enumerate(raw_items, start=1):
        href = item.get("href")
        country, year = split_info(item)
        content_type, slug = slug_from_href(href)
        records.append({
            "popularity_rank": start_rank + position - 1,
            "page": page_number,
            "position_on_page": position,
            "content_type": content_type,
            "slug": slug,
            "title": item.get("title"),
            "title_caps": item.get("title_caps"),
            "director": item.get("director"),
            "country": country,
            "year": year,
            "film_url": BASE_URL + href if href and href.startswith("/") else href,
            "poster_url": item.get("poster_url"),
            "scraped_at": scraped_at,
        })
    return records


def save_csv(records, path=FILM_LIST_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(records)


def collect_once(target, headless, scraped_at):
    """One full attempt: open the list and go through the pages until `target` films."""
    records = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        context = browser.new_context(user_agent=USER_AGENT, locale="en-US",
                                      viewport={"width": 1366, "height": 900})
        page = context.new_page()
        try:
            open_list(page)
            for page_number in range(1, MAX_PAGES + 1):
                if page_number > 1:
                    time.sleep(random.uniform(*DELAY_BETWEEN_PAGES_S))   # be polite to the site
                    try:
                        go_to_page(page, page_number)
                    except PlaywrightTimeout:
                        logger.info("Page %d did not load: end of the list", page_number)
                        break
                wait_for_details(page)
                raw_items = page.evaluate(EXTRACT_JS, CARD_SELECTOR)
                if not raw_items:
                    break
                new_records = to_records(raw_items, page_number, len(records) + 1, scraped_at)
                records.extend(new_records)
                logger.info("Page %d: %d films (total %d)", page_number, len(new_records), len(records))
                if len(records) >= target:
                    break
        finally:
            context.close()
            browser.close()
    return records


def scrape_film_list(target=DEFAULT_TARGET, headless=True, output_path=FILM_LIST_PATH):
    """Collect about `target` films, save them to output_path and return them."""
    scraped_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            records = collect_once(target, headless, scraped_at)
            break
        except BlockedError:
            raise
        except (PlaywrightTimeout, PlaywrightError, ScrapeError) as error:
            logger.warning("Attempt %d/%d failed: %s", attempt, MAX_RETRIES, error)
            if attempt == MAX_RETRIES:
                raise ScrapeError(f"Film list failed after {MAX_RETRIES} attempts") from error
            time.sleep(10 * attempt)

    if not records:
        raise ScrapeError("No films were collected")

    save_csv(records, output_path)
    unique = len({r["slug"] for r in records if r["slug"]})
    logger.info("Collected %d films (%d unique), saved to %s", len(records), unique, output_path)
    if unique < 200:
        logger.warning("Less than 200 unique films: increase --target")
    return records


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Collect films from the MUBI film database")
    parser.add_argument("--target", type=int, default=DEFAULT_TARGET, help="how many films to collect")
    parser.add_argument("--headful", action="store_true", help="show the browser window")
    args = parser.parse_args()

    try:
        records = scrape_film_list(target=args.target, headless=not args.headful)
    except (BlockedError, ScrapeError) as error:
        logger.error("Scraping stopped: %s", error)
        raise SystemExit(1)
    print(f"Collected films: {len(records)}")


if __name__ == "__main__":
    main()
