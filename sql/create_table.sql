CREATE TABLE IF NOT EXISTS films (
    slug                 TEXT    PRIMARY KEY,             
    mubi_id              INTEGER UNIQUE,                    
    content_type         TEXT    NOT NULL CHECK (content_type IN ('film', 'series')),
    title                TEXT    NOT NULL,
    original_title       TEXT,
    year                 INTEGER CHECK (year BETWEEN 1880 AND 2100),  
    duration_min         INTEGER CHECK (duration_min > 0),            
    directors            TEXT,                            
    countries            TEXT,                          
    main_country         TEXT,                         
    genres               TEXT    NOT NULL,                
    main_genre           TEXT    NOT NULL,                  
    rating_10            REAL    CHECK (rating_10 BETWEEN 0 AND 10),
    rating_5             REAL    CHECK (rating_5 BETWEEN 0 AND 5),
    number_of_ratings    INTEGER NOT NULL DEFAULT 0 CHECK (number_of_ratings >= 0),
    critic_rating        REAL    CHECK (critic_rating BETWEEN 0 AND 5),  
    popularity           INTEGER CHECK (popularity >= 0),
    popularity_rank      INTEGER NOT NULL CHECK (popularity_rank > 0),   
    content_rating       TEXT,                               
    cast_count           INTEGER CHECK (cast_count >= 0),
    awards_and_festivals INTEGER CHECK (awards_and_festivals >= 0),
    comments_count       INTEGER CHECK (comments_count >= 0),
    mubi_release         INTEGER CHECK (mubi_release IN (0, 1)),        
    synopsis             TEXT,
    film_url             TEXT    NOT NULL UNIQUE,
    poster_url           TEXT,
    scraped_at           TEXT    NOT NULL,         
    loaded_at            TEXT    NOT NULL                  
);

CREATE INDEX IF NOT EXISTS idx_films_year       ON films (year);
CREATE INDEX IF NOT EXISTS idx_films_main_genre ON films (main_genre);
