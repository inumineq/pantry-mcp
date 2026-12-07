-- Adgang uden .env og enheder med hver sin session. Tabellerne (access_*) udelades af /api/v1/export.

-- Token og adgangskode, som serveren selv laver ved første start, når hverken PANTRY_TOKEN eller
-- PANTRY_OAUTH_PASSWORD er sat. En værdi i miljøet vinder altid over den, der står her.
CREATE TABLE access_secrets (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    token            TEXT NOT NULL,              -- bearer-token til /mcp og /api/v1
    password_salt    TEXT NOT NULL,              -- scrypt-salt som hex
    password_digest  TEXT NOT NULL,              -- tilfældig adgangskode, indtil opsætningen sætter den rigtige
    setup_done_at    TEXT,                       -- NULL: opsætningssiden er åben for den, der har koden fra loggen
    created_at       TEXT NOT NULL
);

-- En enhed er en browser, der er logget ind i Pantry-appen. Navnet bliver actor i stock_events.
CREATE TABLE access_devices (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    session_hash  TEXT NOT NULL UNIQUE,          -- SHA-256 af cookien; selve cookien gemmes ikke
    created_at    TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL
);

-- Invitation til én enhed. Slettes, når den indløses, så den kun kan bruges én gang.
CREATE TABLE access_invites (
    code_hash   TEXT PRIMARY KEY,                -- SHA-256 af koden i linket
    name        TEXT NOT NULL,                   -- navnet, enheden får, medmindre den vælger et andet
    expires_at  REAL NOT NULL,                   -- Unix-sekunder fra clock.now()
    created_at  TEXT NOT NULL
);
