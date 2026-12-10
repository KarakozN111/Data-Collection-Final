import argparse
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.cleaner import CLEAN_COLUMNS, CLEAN_PATH

logger = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_DIR / "data" / "output.db"
SCHEMA_PATH = PROJECT_DIR / "sql" / "create_table.sql"
TABLE = "films"

COLUMNS = CLEAN_COLUMNS + ["loaded_at"]


def build_upsert_sql():
    columns = ", ".join(COLUMNS)
    placeholders = ", ".join("?" for _ in COLUMNS)
    updates = ", ".join(f"{col} = excluded.{col}" for col in COLUMNS if col != "slug")
    return (f"INSERT INTO {TABLE} ({columns}) VALUES ({placeholders}) "
            f"ON CONFLICT(slug) DO UPDATE SET {updates}")


def create_table(con):
    con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))


def to_rows(df):
    """DataFrame -> list of tuples for sqlite3. pandas NaN / <NA> become None (NULL)."""
    df = df[COLUMNS].astype(object)
    df = df.where(df.notna(), None)
    rows = []
    for record in df.itertuples(index=False, name=None):
        rows.append(tuple(v.item() if hasattr(v, "item") else v for v in record))
    return rows


def load(clean_path=CLEAN_PATH, db_path=DB_PATH):
    """Load the clean CSV into SQLite. Returns the number of rows in the table after loading."""
    df = pd.read_csv(clean_path)
    df = df.drop_duplicates(subset="slug")      
    df["loaded_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = to_rows(df)

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    try:
        create_table(con)
        existing = {r[0] for r in con.execute(f"SELECT slug FROM {TABLE}")}
        n_new = sum(1 for slug in df["slug"] if slug not in existing)

        with con:                             
            con.executemany(build_upsert_sql(), rows)

        total = con.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
    finally:
        con.close()

    logger.info("LOAD: %d rows from %s -> %d inserted, %d updated; table %s has %d rows (%s)",
                len(rows), clean_path, n_new, len(rows) - n_new, TABLE, total, db_path)
    return total


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="data/clean_films.csv -> SQLite table films")
    parser.add_argument("--input", default=str(CLEAN_PATH))
    parser.add_argument("--db", default=str(DB_PATH))
    args = parser.parse_args()
    print(load(args.input, args.db))


if __name__ == "__main__":
    main()
