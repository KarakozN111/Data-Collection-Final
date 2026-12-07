# MUBI films pipeline

## Website
MUBI (https://mubi.com/en/films) is a JavaScript-rendered film catalogue.
Posters load while scrolling and the list is paginated, so Playwright is used.

## Run scraping without Airflow
    pip install -r requirements.txt
    playwright install chromium
    python -c "from src.scraper import scrape; print(scrape())"

## Run Airflow
    docker compose build
    docker compose up

Open http://localhost:8080, find the DAG mubi_films_pipeline,
unpause it and press Trigger. Task logs show record counts.

## Expected output
- data/raw_films.csv: raw records
- cleaned csv with at least 200 records
- data/output.db with table films (PRIMARY KEY slug), no duplicates on re-run
- DAG run with three successful tasks: scrape, clean, load