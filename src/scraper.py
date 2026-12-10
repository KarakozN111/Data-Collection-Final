"""Entry point of the scraping stage, used by the Airflow task scrape_films.

scrape() = list scraping (Member 1) + film page scraping (Member 2).
The result is saved raw, before any cleaning, to data/raw_films.csv and the path is returned.
"""
import argparse
import csv
import logging
import os

from src.details_scraper import DETAIL_FIELDS, read_film_list, scrape_details
from src.list_scraper import DATA_DIR, DEFAULT_TARGET, FIELDS as LIST_FIELDS, scrape_film_list

logger = logging.getLogger(__name__)

RAW_PATH = DATA_DIR / "raw_films.csv"

# columns of the raw file: everything from the catalog card + everything from the film page
RAW_FIELDS = LIST_FIELDS + [f for f in DETAIL_FIELDS if f != "slug"] + ["details_status"]


def merge(list_records, details):
    """Join the catalog cards and the film pages by slug. Films without details stay in the file."""
    by_slug = {d["slug"]: d for d in details}
    rows = []
    for card in list_records:
        detail = by_slug.get(card.get("slug"))
        row = {field: card.get(field) for field in LIST_FIELDS}
        for field in DETAIL_FIELDS:
            if field != "slug":
                row[field] = detail.get(field) if detail else None
        row["details_status"] = "ok" if detail else "failed"
        rows.append(row)
    return rows


def scrape(target=None, headless=True, output_path=RAW_PATH, use_existing_list=False, resume=False):
    """Run the full scraping and return the path of the raw CSV file (str).

    use_existing_list=True skips the list scraping and reads data/film_list.csv (useful for tests).
    """
    if use_existing_list:
        list_records = read_film_list()
    else:
        target = target or int(os.getenv("LIST_TARGET", DEFAULT_TARGET))
        list_records = scrape_film_list(target=target, headless=headless)
    details, failed = scrape_details(films=list_records, headless=headless, resume=resume)

    rows = merge(list_records, details)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=RAW_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    logger.info("SCRAPE: %d films in the list, %d with details, %d failed -> %s",
                len(list_records), len(details), len(failed), output_path)
    if len(details) < 200:
        logger.warning("Less than 200 films have details")
    return str(output_path)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="List + details scraping of MUBI -> data/raw_films.csv")
    parser.add_argument("--target", type=int, default=None, help="how many films to take from the list")
    parser.add_argument("--headful", action="store_true", help="show the browser window")
    parser.add_argument("--use-existing-list", action="store_true",
                        help="do not scrape the list again, read data/film_list.csv")
    parser.add_argument("--resume", action="store_true", help="keep data/film_details.csv, scrape only missing films")
    args = parser.parse_args()
    print(scrape(target=args.target, headless=not args.headful, use_existing_list=args.use_existing_list,
                 resume=args.resume))


if __name__ == "__main__":
    main()
