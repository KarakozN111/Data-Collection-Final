# MUBI films pipeline

## Website
MUBI (https://mubi.com/en/films) is a JavaScript-rendered film catalogue.
Posters load while scrolling and the list is paginated, so Playwright is used.

## Run scraping without Airflow
    pip install -r requirements.txt
    playwright install chromium
    python -c "from src.scraper import scrape; print(scrape())"

## Film list scraping 
`src/list_scraper.py` opens the catalogue, goes through the pages and saves
title, director, country, year, link and poster of every film to `data/film_list.csv`.

    python -m src.list_scraper                   # about 260 films
    python -m src.list_scraper --target 300      # more films

## Film details scraping 
`src/details_scraper.py` opens the page of every film from `data/film_list.csv` and reads the data
from the page JSON (`__NEXT_DATA__`, fallback JSON-LD): year, duration, genres, directors, countries,
rating (0-10 and 0-5), number of ratings, critic rating, popularity, age rating and more.
A page that does not load is tried 3 times; after that the film is skipped and written to the log
and to `data/failed_films.csv`.

`src/scraper.py` has `scrape()`: list scraping + details scraping -> `data/raw_films.csv`
(raw values, 37 columns, `details_status` = ok / failed). It returns the path of this file.

    python -m src.details_scraper --limit 10     # quick test on 10 films
    python -m src.scraper --use-existing-list    # details for data/film_list.csv -> data/raw_films.csv
    python -m src.scraper                        # list + details, the same as the Airflow task

## Cleaning and loading
`src/cleaner.py` has `clean()`: `data/raw_films.csv` -> `data/clean_films.csv`.
It removes duplicates by slug, fills missing fields from the catalog card, turns critic rating 0
into NULL (no critic reviews), puts genres and countries in one format ("Drama, Romance"),
and converts year, duration and counts to int and ratings to float.

`src/loader.py` has `load()`: creates the table from `sql/create_table.sql` and writes the films
to `data/output.db` with `INSERT ... ON CONFLICT(slug) DO UPDATE`, so a re-run updates
films instead of adding copies.

    python -m src.cleaner     # data/raw_films.csv -> data/clean_films.csv
    python -m src.loader      # data/clean_films.csv -> data/output.db, table films
    
## Run Airflow
    docker compose build
    docker compose up

Open http://localhost:8080, find the DAG mubi_films_pipeline,
unpause it and press Trigger. Task logs show record counts.

## Expected output
- data/film_list.csv: film list from the catalogue
- data/raw_films.csv: raw records (list + film pages)
- data/failed_films.csv: film pages that could not be loaded
- cleaned csv with at least 200 records
- data/output.db with table films (PRIMARY KEY slug), no duplicates on re-run
- DAG run with three successful tasks: scrape, clean, load