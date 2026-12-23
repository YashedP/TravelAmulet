-- +goose Up
-- What the Python AI service keeps between requests: how much of each daily
-- allowance is used, and what its two tools fetched. docs/model-interface.md and
-- docs/tools.md explain them.

-- One counter per allowance and UTC day, such as the money spent on the model.
-- Every copy of the service counts in the same row.
CREATE TABLE daily_usage (
    day DATE NOT NULL,
    meter TEXT NOT NULL,
    amount BIGINT NOT NULL CHECK (amount >= 0),
    PRIMARY KEY (day, meter)
);

-- A place's typical year. The numbers were read at the spot: the place itself, or
-- the town that stands for a region or a country.
CREATE TABLE place_climates (
    place_id TEXT PRIMARY KEY REFERENCES places(id) ON DELETE CASCADE,
    spot_place_id TEXT NOT NULL REFERENCES places(id) ON DELETE CASCADE,
    latitude DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL,
    first_year INTEGER NOT NULL,
    last_year INTEGER NOT NULL,
    months JSONB NOT NULL,              -- twelve of {high_c, low_c, wet_days}, January first
    fetched_at TIMESTAMPTZ(0) NOT NULL
);

CREATE INDEX idx_place_climates_spot ON place_climates(spot_place_id);

-- The US State Department's current advisory per country.
CREATE TABLE travel_advisories (
    country TEXT PRIMARY KEY,           -- as in places.country, or an area such as "West Bank"
    feed_title TEXT NOT NULL,
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 4),
    reason TEXT NULL,                   -- "crime and terrorism", when the text says it
    summary TEXT NOT NULL,              -- plain text
    url TEXT NOT NULL,
    issued_at TIMESTAMPTZ(0) NOT NULL,
    checked_at TIMESTAMPTZ(0) NOT NULL  -- when the feed last contained it
);

-- +goose Down
DROP TABLE travel_advisories;
DROP TABLE place_climates;
DROP TABLE daily_usage;
