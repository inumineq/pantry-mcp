-- Nøglen bag Pantry-appens login-cookie. Én række; oprettes ved første brug.
-- `pantry-mcp revoke-all` skifter den, så alle cookies holder op med at virke.
-- Tabellen udelades af /api/v1/export.

CREATE TABLE app_secret (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    session_key TEXT NOT NULL,                   -- 32 tilfældige bytes som hex
    created_at  TEXT NOT NULL
);
