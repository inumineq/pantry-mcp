-- Indkøbslisten (B4): frie linjer og krydser, som alle telefoner og assistenten deler.
--
-- Baselinens forslag gemmes ikke. De regnes live af services.baseline, og nøglen er b:<baseline_id>.
-- Her ligger kun det, der ikke kan udledes: de frie linjer og krydset på et forslag.
--
-- Et kryds er et LWW-register: ændringen med det seneste tryk vinder. `checked_ms` er telefonens
-- tid for trykket i millisekunder, højst serverens nu, og `check_op` er ændringens nøgle. Samme
-- tid afgøres af `check_op`, og samme ændring to gange gør intet.
-- Ejes af services/shopping.py. Ingen andre moduler skriver i tabellerne.

CREATE TABLE shopping_lines (
    id             TEXT PRIMARY KEY CHECK (length(id) BETWEEN 8 AND 64),  -- valgt af den, der opretter linjen
    text           TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 200),   -- som skrevet, fx "2 mælk"
    added_ms       INTEGER NOT NULL,                                       -- trykket, højst serverens nu
    added_by       TEXT NOT NULL CHECK (added_by IN ('app', 'mcp')),
    checked        INTEGER NOT NULL DEFAULT 0 CHECK (checked IN (0, 1)),
    checked_ms     INTEGER,
    check_op       TEXT,
    -- Gravsten: en linje slettes aldrig, og et id bruges aldrig igen. Ellers kunne en "tilføj",
    -- der sendes igen fra en offline-kø, vække en linje, som en anden har fjernet.
    removed_at     TEXT,
    stock_item_id  INTEGER REFERENCES stock_items(id),                     -- varen, linjen blev til (B5)
    CHECK ((checked_ms IS NULL) = (check_op IS NULL)),
    CHECK (stock_item_id IS NULL OR removed_at IS NOT NULL)
);
CREATE INDEX shopping_lines_open ON shopping_lines(removed_at, added_ms);

-- Krydset på et forslag. Det gælder den mangel, telefonen viste: `seen_event` er det højeste
-- stock_events.id i den liste, telefonen så, da der blev trykket. Har forslagets vare eller
-- kategori fået nyt lager med et højere id, tæller krydset ikke længere. Det udledes ved læsning,
-- så intet skal ryddes op.
-- CASCADE, fordi manage_baseline(remove) sletter baseline-rækken, og et genbrugt id ellers ville
-- arve et gammelt kryds.
CREATE TABLE shopping_checks (
    baseline_id  INTEGER PRIMARY KEY REFERENCES baseline(id) ON DELETE CASCADE,
    checked      INTEGER NOT NULL CHECK (checked IN (0, 1)),
    checked_ms   INTEGER NOT NULL,
    check_op     TEXT NOT NULL,
    seen_event   INTEGER NOT NULL
);

CREATE TABLE shopping_operations (
    id TEXT PRIMARY KEY NOT NULL
);
