"""Member 2: film details scraping.

For every link from data/film_list.csv (Member 1) the scraper opens the film page with Playwright
and collects the fields that are not shown in the catalog: genres, duration, ratings, number of
ratings, countries, popularity and others.

Where the data is taken from (in this order):
  1. __NEXT_DATA__ - the JSON that the Next.js page uses to render itself (all fields);
  2. JSON-LD (schema.org/Movie or TVSeries) - fallback for title, genres, duration, rating;
  3. the <h1> heading - fallback for the title.

Only the HTML document of every page is loaded (the data is already inside it as JSON), so one film
costs one request. A page that does not load is tried again (MAX_RETRIES times with a growing pause).
If it still fails, the film is skipped and written to the log and to data/failed_films.csv.
If the site limits the number of requests (HTTP 405 / 429), the scraper waits 60, 120, 240 s,
tries the same film again and makes the pauses between films longer.
With --resume the films already saved in data/film_details.csv are not scraped again.
The values are saved raw, as they are on the page; cleaning is done by Member 3.
"""
import argparse
import csv
import logging
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from src.list_scraper import DATA_DIR, FILM_LIST_PATH, USER_AGENT, BlockedError, is_challenge

logger = logging.getLogger(__name__)

DETAILS_PATH = DATA_DIR / "film_details.csv"
FAILED_PATH = DATA_DIR / "failed_films.csv"

PAGE_TIMEOUT_MS = 45_000          # opening one film page
DATA_TIMEOUT_MS = 15_000          # waiting for the film data on the page
MAX_RETRIES = 3                   # attempts for one film page
RETRY_PAUSE_S = 5                 # pause before the 2nd attempt; 10 s before the 3rd
DELAY_BETWEEN_FILMS_S = (1.5, 3.0)   # start pause; it grows after a rate limit
MAX_DELAY_S = 10.0
RATE_LIMIT_CODES = (405, 429)     # MUBI answers 405 or 429 when there are too many requests
RATE_LIMIT_WAITS_S = (60, 120, 240)
LIMIT = int(os.getenv("DETAILS_LIMIT", "0"))   # 0 = all films (a small number is useful for tests)

DETAIL_FIELDS = [
    "slug", "detail_url", "mubi_id", "page_title", "original_title", "page_year", "duration",
    "genres", "directors", "countries", "rating_out_of_10", "rating_out_of_5", "number_of_ratings",
    "critic_rating", "popularity", "content_rating", "cast_count", "awards_and_festivals",
    "comments_count", "mubi_release", "synopsis", "data_source", "attempts", "detail_scraped_at",
]

# runs inside the film page and returns one dictionary with the raw values
EXTRACT_DETAILS_JS = r"""
(slug) => {
  const out = {source: null};
  let film = null;
  const nd = document.getElementById('__NEXT_DATA__');
  if (nd) {
    try {
      const pp = (JSON.parse(nd.textContent).props || {}).pageProps || {};
      film = pp.initFilm || pp.film || pp.series || null;
      if (!film) {                                   // search the object with the same slug
        const stack = [pp]; let n = 0;
        while (stack.length && n < 5000) {
          const o = stack.pop(); n++;
          if (o && typeof o === 'object') {
            if (o.slug === slug && (o.title || o.name)) { film = o; break; }
            for (const k in o) if (o[k] && typeof o[k] === 'object') stack.push(o[k]);
          }
        }
      }
    } catch (e) { film = null; }
  }
  if (film) {
    out.source = 'next_data';
    Object.assign(out, {
      mubi_id: film.id ?? null,
      page_title: film.title ?? null,
      original_title: film.original_title ?? null,
      page_year: film.year ?? null,
      duration: film.duration ?? null,
      genres: Array.isArray(film.genres) ? film.genres.join(', ') : (film.genres ?? null),
      directors: Array.isArray(film.directors) ? film.directors.map(d => d.name).join(', ') : null,
      countries: Array.isArray(film.historic_countries) ? film.historic_countries.join(', ') : null,
      rating_out_of_10: film.average_rating_out_of_ten ?? null,
      rating_out_of_5: film.average_rating ?? null,
      number_of_ratings: film.number_of_ratings ?? null,
      critic_rating: film.critic_review_rating ?? null,
      popularity: film.popularity ?? null,
      content_rating: film.content_rating ? (film.content_rating.rating_code || film.content_rating.label || null) : null,
      cast_count: film.cast_members_count ?? null,
      awards_and_festivals: film.industry_events_count ?? null,
      comments_count: film.comments_count ?? null,
      mubi_release: film.mubi_release ?? null,
      synopsis: film.short_synopsis ?? null,
    });
  }
  let movie = null;
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      const j = JSON.parse(s.textContent);
      const items = j['@graph'] || [j];
      movie = items.find(x => ['Movie', 'TVSeries', 'CreativeWork'].includes(x['@type'])) || movie;
    } catch (e) {}
  }
  if (movie) {
    if (!out.source) out.source = 'json_ld';
    const ag = movie.aggregateRating || {};
    const dirs = [].concat(movie.director || []).map(d => d && d.name).filter(Boolean).join(', ');
    const genres = [].concat(movie.genre || []).join(', ');
    out.page_title ??= movie.name ?? null;
    out.genres ??= genres || null;
    out.duration ??= movie.duration ?? null;           // ISO text like "PT125M"
    out.directors ??= dirs || null;
    out.rating_out_of_10 ??= ag.ratingValue ?? null;
    out.number_of_ratings ??= ag.ratingCount ?? null;
    out.content_rating ??= movie.contentRating ?? null;
  }
  const h1 = document.querySelector('h1');
  if (!out.page_title && h1) { out.page_title = h1.textContent.trim(); out.source ??= 'html'; }
  return out;
}
"""

HAS_DATA_JS = """() => !!document.getElementById('__NEXT_DATA__')
    || !!document.querySelector('script[type="application/ld+json"]')"""


class PageLoadError(Exception):
    """One film page could not be opened or has no film data."""


class RateLimitError(Exception):
    """The site answered 405 / 429: too many requests, wait and try again."""


def read_film_list(path=FILM_LIST_PATH):
    """Read the links collected by Member 1 (slug + film_url)."""
    with open(path, encoding="utf-8") as file:
        rows = [row for row in csv.DictReader(file) if row.get("film_url")]
    logger.info("Film list: %d links from %s", len(rows), path)
    return rows


def open_film_page(page, url):
    """Open one page and wait until the film data is in the HTML."""
    response = page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
    if response is not None and response.status in RATE_LIMIT_CODES:
        raise RateLimitError(f"HTTP {response.status} for {url}")
    if response is not None and response.status == 403:
        raise BlockedError(f"HTTP 403 for {url}")
    if is_challenge(page):
        page.wait_for_timeout(5000)                     # a bot check sometimes passes by itself
        if is_challenge(page):
            raise BlockedError(f"Bot check on {url}")
    if response is not None and response.status == 404:
        raise PageLoadError(f"HTTP 404: the film page does not exist ({url})")
    if response is not None and response.status >= 400:
        raise PageLoadError(f"HTTP {response.status} for {url}")
    try:
        page.wait_for_function(HAS_DATA_JS, timeout=DATA_TIMEOUT_MS)
    except PlaywrightTimeout as error:
        raise PageLoadError(f"No film data on the page after {DATA_TIMEOUT_MS // 1000} s") from error


def scrape_one(page, film):
    """Collect the details of one film with retries. Returns (record, error_text)."""
    url, slug = film["film_url"], film.get("slug")
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            open_film_page(page, url)
            raw = page.evaluate(EXTRACT_DETAILS_JS, slug)
            if not raw or not raw.get("source"):
                raise PageLoadError("The page has no film data (__NEXT_DATA__ / JSON-LD / h1)")
            raw["data_source"] = raw.pop("source")
            raw.update(slug=slug, detail_url=url, attempts=attempt,
                       detail_scraped_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            return {field: raw.get(field) for field in DETAIL_FIELDS}, None
        except (BlockedError, RateLimitError):
            raise
        except (PlaywrightTimeout, PlaywrightError, PageLoadError) as error:
            last_error = f"{type(error).__name__}: {str(error).splitlines()[0][:200]}"
            logger.warning("%s: attempt %d/%d failed - %s", slug, attempt, MAX_RETRIES, last_error)
            if "404" in last_error:
                break                                   # a missing page will not appear on retry
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_PAUSE_S * attempt)
    return None, last_error


def save_rows(rows, fields, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def read_saved_details(path=DETAILS_PATH):
    """Details saved by an earlier run (for --resume)."""
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8") as file:
        return [row for row in csv.DictReader(file) if row.get("slug")]


def scrape_details(films=None, headless=True, output_path=DETAILS_PATH, limit=LIMIT, resume=False):
    """Open the page of every film and return (details, failed)."""
    films = films if films is not None else read_film_list()
    if limit:
        films = films[:limit]
    details = read_saved_details(output_path) if resume else []
    done = {d["slug"] for d in details}
    todo = [f for f in films if f.get("slug") not in done]
    if resume:
        logger.info("Resume: %d films already saved, %d to scrape", len(done), len(todo))
    failed = []
    delay = list(DELAY_BETWEEN_FILMS_S)
    started = time.time()

    def save():
        save_rows(details, DETAIL_FIELDS, output_path)
        save_rows(failed, ["slug", "film_url", "error"], FAILED_PATH)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        context = browser.new_context(user_agent=USER_AGENT, locale="en-US",
                                      viewport={"width": 1366, "height": 900})
        # the film data is inside the HTML document, so scripts, styles, pictures and
        # requests to other services are not loaded: one film = one request to the site
        context.route("**/*", lambda route: route.continue_()
                      if route.request.resource_type == "document" else route.abort())
        page = context.new_page()
        try:
            for number, film in enumerate(todo, start=1):
                waits = list(RATE_LIMIT_WAITS_S)
                while True:
                    try:
                        record, error = scrape_one(page, film)
                        break
                    except RateLimitError as limit_error:
                        if not waits:
                            record, error = None, f"RateLimitError: {limit_error}"
                            break
                        wait = waits.pop(0)
                        delay = [min(delay[0] * 1.5, MAX_DELAY_S), min(delay[1] * 1.5, MAX_DELAY_S)]
                        logger.warning("%s: %s - too many requests, wait %d s and try again "
                                       "(pause between films now %.1f-%.1f s)",
                                       film.get("slug"), limit_error, wait, *delay)
                        time.sleep(wait)
                    except BlockedError as blocked:
                        record, error = None, f"BlockedError: {blocked}"
                        break
                if record:
                    details.append(record)
                else:
                    failed.append({"slug": film.get("slug"), "film_url": film["film_url"], "error": error})
                    logger.error("SKIPPED %s (%s): %s", film.get("slug"), film["film_url"], error)
                    if error.startswith(("RateLimitError", "BlockedError")):
                        logger.error("The site still refuses requests: stop now, run again later with --resume")
                        break
                if number % 25 == 0 or number == len(todo):
                    logger.info("Details: %d/%d pages, %d ok in total, %d failed, %.0f s",
                                number, len(todo), len(details), len(failed), time.time() - started)
                    save()                                   # keep the progress if the run stops
                time.sleep(random.uniform(*delay))           # be polite to the site
        finally:
            context.close()
            browser.close()
            save()

    logger.info("Details saved: %d films to %s; failed: %d (see %s)",
                len(details), output_path, len(failed), FAILED_PATH)
    return details, failed


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Collect film details from MUBI film pages")
    parser.add_argument("--limit", type=int, default=LIMIT, help="only the first N films (0 = all)")
    parser.add_argument("--headful", action="store_true", help="show the browser window")
    parser.add_argument("--resume", action="store_true", help="keep data/film_details.csv, scrape only missing films")
    args = parser.parse_args()
    details, failed = scrape_details(headless=not args.headful, limit=args.limit, resume=args.resume)
    print(f"Details collected: {len(details)}, failed: {len(failed)}")


if __name__ == "__main__":
    main()
