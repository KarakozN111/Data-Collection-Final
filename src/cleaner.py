import argparse
import logging
import re
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RAW_PATH = DATA_DIR / "raw_films.csv"
CLEAN_PATH = DATA_DIR / "clean_films.csv"

CLEAN_COLUMNS = [
    "slug", "mubi_id", "content_type", "title", "original_title", "year", "duration_min",
    "directors", "countries", "main_country", "genres", "main_genre",
    "rating_10", "rating_5", "number_of_ratings", "critic_rating", "popularity", "popularity_rank",
    "content_rating", "cast_count", "awards_and_festivals", "comments_count", "mubi_release",
    "synopsis", "film_url", "poster_url", "scraped_at",
]

INT_COLUMNS = ["mubi_id", "year", "duration_min", "number_of_ratings", "popularity", "popularity_rank",
               "cast_count", "awards_and_festivals", "comments_count", "mubi_release"]
FLOAT_COLUMNS = ["rating_10", "rating_5", "critic_rating"]

GENRE_SPECIAL = {"lgbtq+": "LGBTQ+", "sci-fi": "Sci-Fi", "tv series": "TV Series",
                 "tv mini-series": "TV Mini-series", "film noir": "Film Noir", "avant-garde": "Avant-Garde"}
COUNTRY_ALIASES = {"USA": "United States", "United States of America": "United States",
                   "UK": "United Kingdom", "Great Britain": "United Kingdom"}


def normalize_space(value):
    """'  In  the Mood\n for Love ' -> 'In the Mood for Love'. Empty text -> None."""
    if pd.isna(value):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


def normalize_slug(value):
    """slug in lower case without spaces and slashes, it is the key of the table."""
    text = normalize_space(value)
    return text.lower().strip("/") if text else None


def normalize_url(value):
    """Remove spaces, query (?page=..) and the last '/' so the same link is written the same way."""
    text = normalize_space(value)
    if not text:
        return None
    return text.split("?")[0].split("#")[0].rstrip("/")


def normalize_genre(genre):
    key = genre.lower()
    return GENRE_SPECIAL.get(key, genre.title())


def normalize_list(value, kind):
    """'Drama,  romance ,Drama' -> 'Drama, Romance'.

    One separator ', ', no empty items, no repeats, same case.
    The order is kept: on MUBI the first genre/country is the main one.
    """
    text = normalize_space(value)
    if not text:
        return None
    items = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        if kind == "genre":
            item = normalize_genre(item)
        elif kind == "country":
            item = COUNTRY_ALIASES.get(item, item)
        if item not in items:
            items.append(item)
    return ", ".join(items) or None


def first_item(value):
    return value.split(", ")[0] if isinstance(value, str) else None


def parse_duration(value):
    """Duration in minutes. Accepts 125, 125.0, '125 min' and ISO 8601 from JSON-LD 'PT2H5M' / 'PT125M'."""
    if pd.isna(value):
        return None
    text = str(value).strip().upper()
    iso = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?", text)
    if iso and (iso.group(1) or iso.group(2)):
        return int(iso.group(1) or 0) * 60 + int(iso.group(2) or 0)
    number = re.search(r"\d+(\.\d+)?", text)
    return round(float(number.group())) if number else None


def parse_bool(value):
    if pd.isna(value):
        return None
    return 1 if str(value).strip().lower() in ("true", "1", "yes") else 0


def clean_dataframe(raw):
    df = raw.copy()
    n_start = len(df)

    #  1. duplicates 
    df["slug"] = df["slug"].map(normalize_slug)
    df["film_url"] = df["film_url"].map(normalize_url)
    df = df.dropna(subset=["slug", "film_url"])
    # if a film is twice in the list, keep the row with the best (smallest) catalog position
    df = df.sort_values("popularity_rank")
    df = df.drop_duplicates(subset="slug", keep="first")
    df = df.drop_duplicates(subset="film_url", keep="first")
    logger.info("CLEAN: removed %d duplicate or empty rows", n_start - len(df))

    # 2. one column for each field: film page first, catalog card as fallback
    df["title"] = df["page_title"].map(normalize_space).fillna(df["title"].map(normalize_space))
    df["original_title"] = df["original_title"].map(normalize_space)
    df["year"] = df["page_year"].fillna(df["year"])
    df["directors"] = df["directors"].fillna(df["director"])
    df["countries"] = df["countries"].fillna(df["country"])
    df["duration_min"] = df["duration"].map(parse_duration)
    df["rating_10"] = df["rating_out_of_10"]
    df["rating_5"] = df["rating_out_of_5"]
    df["scraped_at"] = df["detail_scraped_at"].fillna(df["scraped_at"])

    # 3. normalize text 
    df["content_type"] = df["content_type"].map(normalize_space).str.lower()
    df["directors"] = df["directors"].map(lambda v: normalize_list(v, "person"))
    df["countries"] = df["countries"].map(lambda v: normalize_list(v, "country"))
    df["genres"] = df["genres"].map(lambda v: normalize_list(v, "genre"))
    df["main_country"] = df["countries"].map(first_item)
    df["main_genre"] = df["genres"].map(first_item)
    df["content_rating"] = df["content_rating"].map(normalize_space).str.upper()
    df["synopsis"] = df["synopsis"].map(normalize_space)
    df["poster_url"] = df["poster_url"].map(normalize_url)
    df["mubi_release"] = df["mubi_release"].map(parse_bool)

    # 4. types 
    for col in INT_COLUMNS:
        df[col] = pd.to_numeric(df[col], errors="coerce").round().astype("Int64")
    for col in FLOAT_COLUMNS:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)

    # 5. missing and impossible values
    n_zero = int((df["critic_rating"] == 0).sum())
    df.loc[df["critic_rating"] == 0, "critic_rating"] = None
    logger.info("CLEAN: critic_rating 0 -> NULL for %d films", n_zero)

    # values out of range become NULL instead of breaking the CHECK in the database
    df.loc[~df["rating_10"].between(0, 10), "rating_10"] = None
    df.loc[~df["rating_5"].between(0, 5), "rating_5"] = None
    df.loc[~df["year"].between(1880, 2100).fillna(True), "year"] = pd.NA
    df.loc[df["duration_min"].le(0).fillna(False), "duration_min"] = pd.NA

    # a new film can have no ratings yet: number of ratings = 0, the rating itself stays NULL
    df["number_of_ratings"] = df["number_of_ratings"].fillna(0)
    df.loc[df["number_of_ratings"] == 0, ["rating_10", "rating_5"]] = None

    df["critic_rating"] = df["critic_rating"].round(2)
    df["rating_5"] = df["rating_5"].round(1)

    # rows without a title or genre are not useful for analysis
    before = len(df)
    df["genres"] = df["genres"].fillna("Unknown")
    df["main_genre"] = df["main_genre"].fillna("Unknown")
    df = df.dropna(subset=["title"])
    logger.info("CLEAN: dropped %d rows without title", before - len(df))

    missing = df[CLEAN_COLUMNS].isna().sum()
    logger.info("CLEAN: missing values left (NULL in the database): %s",
                missing[missing > 0].to_dict())
    return df[CLEAN_COLUMNS].sort_values("popularity_rank").reset_index(drop=True)


def clean(raw_path=RAW_PATH, output_path=CLEAN_PATH):
    """Clean the raw CSV and return the path of the clean CSV (str)."""
    raw = pd.read_csv(raw_path)
    logger.info("CLEAN: read %d raw rows from %s", len(raw), raw_path)
    df = clean_dataframe(raw)

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_path, index=False)
    logger.info("CLEAN: saved %d clean rows (%d films, %d series) -> %s", len(df),
                (df["content_type"] == "film").sum(), (df["content_type"] == "series").sum(), output_path)
    if len(df) < 200:
        logger.warning("CLEAN: less than 200 clean records")
    return str(output_path)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="data/raw_films.csv -> data/clean_films.csv")
    parser.add_argument("--input", default=str(RAW_PATH))
    parser.add_argument("--output", default=str(CLEAN_PATH))
    args = parser.parse_args()
    print(clean(args.input, args.output))


if __name__ == "__main__":
    main()
