# MUBI Film Data Pipeline

A data pipeline "from website to database": it scrapes films from the MUBI catalog with Playwright,
cleans the data with pandas, stores it in SQLite and runs every day with Apache Airflow.

## Website
MUBI (https://mubi.com/en/films) is a film streaming service with a catalog of art-house and classic films.
The catalog is rendered by JavaScript: without JavaScript the page shows no film cards, and the page
buttons change the list without reloading the page. Because of this a real browser is needed, so the
project uses Playwright with headless Chromium.

For every film we collect the title, director, country, year, duration, genres, rating, number of ratings,
critic rating, popularity, synopsis and links. One run gives 264 films.

## Project structure
    airflow_dag.py          Airflow DAG: scrape, clean, load (daily, with retries)
    Dockerfile              Airflow 3.0.2 image with Playwright and Chromium
    docker-compose.yml      starts Airflow in Docker
    requirements.txt        Python libraries
    src/list_scraper.py     scrapes the film list from the catalog
    src/details_scraper.py  scrapes the page of every film
    src/scraper.py          scrape(): list and details, saves data/raw_films.csv
    src/cleaner.py          clean(): saves data/clean_films.csv
    src/loader.py           load(): writes the films into data/output.db
    sql/create_table.sql    schema of the table films
    data/                   csv files and the database output.db

## How to run scraping
    pip install -r requirements.txt
    playwright install chromium
    python -m src.scraper          # film list and film pages, saves data/raw_films.csv
    python -m src.cleaner          # saves data/clean_films.csv
    python -m src.loader           # writes the films into data/output.db

Useful options:

    python -m src.list_scraper --target 300       # collect more films
    python -m src.details_scraper --limit 10      # quick test on 10 films

## How to run Airflow
Docker Desktop must be running.

    docker compose build      # first time 5 to 15 minutes, Chromium is downloaded
    docker compose up         # starts Airflow

Open http://localhost:8080 (no login is needed), find the DAG mubi_films_pipeline,
turn it on and press Trigger. Stop Airflow with `docker compose stop`.

The DAG runs three tasks in order: scrape_films, clean_films, load_films.
It runs once a day (@daily). A failed task is retried 2 times with a 5 minute pause.
Every task writes the number of records to its log.

## Database
The file data/output.db has the table films. The schema is in sql/create_table.sql:
slug is the PRIMARY KEY, and every column has a type and CHECK constraints.
A second run of the DAG updates the films that are already in the table, so it adds no duplicates.

    sqlite3 data/output.db "SELECT COUNT(*) FROM films;"

## Expected output
- data/film_list.csv: 264 films from the catalog
- data/raw_films.csv: raw data, 264 rows and 37 columns
- data/clean_films.csv: clean data, 264 rows and 27 columns
- data/output.db: table films with 264 rows, no duplicates
- a DAG run in Airflow with three successful tasks and the number of records in every log