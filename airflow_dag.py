import logging
import os
import sqlite3
from datetime import datetime, timedelta

import pandas as pd
from airflow.sdk import dag, task

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "data", "output.db")
log = logging.getLogger(__name__)


@dag(
    dag_id="mubi_films_pipeline",
    start_date=datetime(2026, 12, 1),
    schedule="@daily",
    catchup=False,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
)
def mubi_films_pipeline():

    @task
    def scrape_films():
        from src.scraper import scrape
        raw_path = scrape()
        n = len(pd.read_csv(raw_path))
        log.info("SCRAPE: %d raw records saved to %s", n, raw_path)
        if n == 0:
            raise ValueError("Scraper returned no records")
        return raw_path

    @task
    def clean_films(raw_path):
        from src.cleaner import clean
        n_raw = len(pd.read_csv(raw_path))
        clean_path = clean(raw_path)
        n_clean = len(pd.read_csv(clean_path))
        log.info("CLEAN: %d raw -> %d clean records (%d removed)",
                 n_raw, n_clean, n_raw - n_clean)
        return clean_path

    @task
    def load_films(clean_path):
        from src.loader import load
        n_in = len(pd.read_csv(clean_path))
        load(clean_path, DB_PATH)
        with sqlite3.connect(DB_PATH) as con:
            total = con.execute("SELECT COUNT(*) FROM films").fetchone()[0]
        log.info("LOAD: %d records processed, table films has %d rows", n_in, total)

    load_films(clean_films(scrape_films()))


mubi_films_pipeline()