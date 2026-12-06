-- Pantry MCP schema v1. Elleve domænetabeller + FTS5-indeks.
-- Tidsstempler: ISO-8601 med tidszone (TEXT). Datoer (best_before, meal date): YYYY-MM-DD.

CREATE TABLE locations (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL CHECK (kind IN ('fridge', 'freezer', 'pantry', 'storage')),
    sort_order  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE products (
    id                       INTEGER PRIMARY KEY,
    name                     TEXT NOT NULL,
    brand                    TEXT,
    ean                      TEXT UNIQUE,
    category                 TEXT,
    default_unit             TEXT NOT NULL DEFAULT 'stk',
    default_shelf_life_days  INTEGER,
    is_organic               INTEGER NOT NULL DEFAULT 0,
    created_at               TEXT NOT NULL
);

CREATE TABLE stock_items (
    id                     INTEGER PRIMARY KEY,
    product_id             INTEGER NOT NULL REFERENCES products(id),
    location_id            INTEGER NOT NULL REFERENCES locations(id),
    quantity               REAL NOT NULL CHECK (quantity >= 0),
    unit                   TEXT NOT NULL,
    best_before            TEXT,
    best_before_estimated  INTEGER NOT NULL DEFAULT 0,
    opened_at              TEXT,
    added_at               TEXT NOT NULL,
    last_confirmed_at      TEXT NOT NULL,
    label_code             TEXT UNIQUE,          -- fx F-042 til fryserportioner uden stregkode
    note                   TEXT,
    status                 TEXT NOT NULL DEFAULT 'active'
                           CHECK (status IN ('active', 'consumed', 'discarded'))
);
CREATE INDEX stock_items_active ON stock_items(status, location_id);
CREATE INDEX stock_items_product ON stock_items(product_id);

-- Append-only. Opdateres og slettes aldrig (håndhæves af triggers nederst).
CREATE TABLE stock_events (
    id             INTEGER PRIMARY KEY,
    stock_item_id  INTEGER NOT NULL REFERENCES stock_items(id),
    type           TEXT NOT NULL CHECK (type IN ('added', 'consumed', 'moved', 'adjusted', 'discarded')),
    delta          REAL NOT NULL DEFAULT 0,
    source         TEXT NOT NULL CHECK (source IN ('mcp', 'dashboard', 'import', 'scan', 'assumption')),
    actor          TEXT,
    reason         TEXT,
    meta_json      TEXT,                          -- fx {"from_location_id":1,"to_location_id":2}
    created_at     TEXT NOT NULL
);
CREATE INDEX stock_events_item ON stock_events(stock_item_id, created_at);

CREATE TABLE baseline (
    id               INTEGER PRIMARY KEY,
    product_id       INTEGER REFERENCES products(id),
    category         TEXT,
    min_quantity     REAL NOT NULL CHECK (min_quantity >= 0),
    unit             TEXT NOT NULL,
    preferred_store  TEXT,
    search_term      TEXT,                        -- søgeord til butikkens søgning, fx "letmælk øko"
    note             TEXT,
    CHECK ((product_id IS NULL) <> (category IS NULL))
);

CREATE TABLE imports (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL,                  -- neutral streng, fx "handle:nemlig", "receipt", "manual"
    external_ref  TEXT NOT NULL,
    imported_at   TEXT NOT NULL,
    raw_json      TEXT NOT NULL,
    UNIQUE (source, external_ref)
);

CREATE TABLE aliases (
    id          INTEGER PRIMARY KEY,
    product_id  INTEGER NOT NULL REFERENCES products(id),
    kind        TEXT NOT NULL CHECK (kind IN ('name', 'store_ref', 'ean')),
    value       TEXT NOT NULL,                    -- store_ref: "<source>:<product_ref>", fx "handle:nemlig:5012344"
    UNIQUE (kind, value)
);
CREATE INDEX aliases_product ON aliases(product_id);

-- Madplan --------------------------------------------------------------------

CREATE TABLE meal_plans (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    start_date  TEXT NOT NULL,
    end_date    TEXT NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('chat', 'dashboard')),
    created_at  TEXT NOT NULL
);

CREATE TABLE meals (
    id            INTEGER PRIMARY KEY,
    meal_plan_id  INTEGER NOT NULL REFERENCES meal_plans(id),
    date          TEXT NOT NULL,
    name          TEXT NOT NULL,
    recipe_ref    TEXT,
    status        TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'cooked', 'skipped'))
);
CREATE INDEX meals_date ON meals(date, status);

CREATE TABLE meal_ingredients (
    id                INTEGER PRIMARY KEY,
    meal_id           INTEGER NOT NULL REFERENCES meals(id),
    product_id        INTEGER REFERENCES products(id),  -- NULL når ingrediensen ikke matcher et produkt
    name              TEXT NOT NULL,                     -- ingrediensen som brugeren skrev den
    planned_quantity  REAL NOT NULL,
    unit              TEXT NOT NULL,
    stock_item_id     INTEGER REFERENCES stock_items(id) -- reservationen; NULL = intet på lager
);

CREATE TABLE consumption_assumptions (
    id              INTEGER PRIMARY KEY,
    meal_id         INTEGER NOT NULL REFERENCES meals(id),
    stock_item_id   INTEGER NOT NULL REFERENCES stock_items(id),
    assumed_delta   REAL NOT NULL,                 -- negativ: mængde trukket fra
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'confirmed', 'corrected', 'rejected')),
    created_at      TEXT NOT NULL,
    asked_at        TEXT,
    resolved_at     TEXT
);
CREATE INDEX assumptions_status ON consumption_assumptions(status);

-- Søgning ---------------------------------------------------------------------
-- Ét FTS5-indeks over produktnavne og navne-aliaser. Vedligeholdes af triggers.

CREATE VIRTUAL TABLE product_search USING fts5(
    product_id UNINDEXED,
    text,
    tokenize = 'unicode61 remove_diacritics 0'
);

CREATE TRIGGER products_ai AFTER INSERT ON products BEGIN
    INSERT INTO product_search(product_id, text) VALUES (new.id, new.name);
END;
CREATE TRIGGER products_au AFTER UPDATE OF name ON products BEGIN
    DELETE FROM product_search WHERE product_id = old.id AND text = old.name;
    INSERT INTO product_search(product_id, text) VALUES (new.id, new.name);
END;
CREATE TRIGGER aliases_ai AFTER INSERT ON aliases WHEN new.kind = 'name' BEGIN
    INSERT INTO product_search(product_id, text) VALUES (new.product_id, new.value);
END;
CREATE TRIGGER aliases_ad AFTER DELETE ON aliases WHEN old.kind = 'name' BEGIN
    DELETE FROM product_search WHERE product_id = old.product_id AND text = old.value;
END;

CREATE TRIGGER stock_events_no_update BEFORE UPDATE ON stock_events BEGIN
    SELECT RAISE(ABORT, 'stock_events er append-only');
END;
CREATE TRIGGER stock_events_no_delete BEFORE DELETE ON stock_events BEGIN
    SELECT RAISE(ABORT, 'stock_events er append-only');
END;

-- Seed ------------------------------------------------------------------------
-- Generiske standardzoner, én pr. zonetype. Omdøb, tilføj eller fjern med manage_locations.

INSERT INTO locations (name, kind, sort_order) VALUES
    ('Køleskab', 'fridge', 10),
    ('Fryser', 'freezer', 20),
    ('Skab', 'pantry', 30),
    ('Lager', 'storage', 40);
