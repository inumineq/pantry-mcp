-- Hvad husstanden vil holde styr på (fokus). Én række; ingen række betyder, at intet er valgt.
-- Fokus afgør, hvilke zonetyper startpakken tilbyder, og hvilke zoner oversigten viser først.

CREATE TABLE household_focus (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    focus      TEXT NOT NULL CHECK (focus IN ('freezer', 'staples', 'everything')),
    chosen_at  TEXT NOT NULL
);
