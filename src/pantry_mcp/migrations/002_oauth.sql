-- OAuth 2.1 til /mcp (én bruger). Koder og tokens gemmes kun som SHA-256 af værdien.
-- Udløb (expires_at) er Unix-sekunder, som SDK'et sammenligner med.
-- Tabellerne udelades af /api/v1/export.

CREATE TABLE oauth_clients (
    client_id   TEXT PRIMARY KEY,
    info_json   TEXT NOT NULL,                   -- OAuthClientInformationFull fra dynamisk registrering
    created_at  TEXT NOT NULL
);

-- Engangskoder fra /authorize. Slettes, når de veksles til tokens.
CREATE TABLE oauth_codes (
    code_hash                         TEXT PRIMARY KEY,
    client_id                         TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    redirect_uri                      TEXT NOT NULL,
    redirect_uri_provided_explicitly  INTEGER NOT NULL,
    code_challenge                    TEXT NOT NULL,
    scopes                            TEXT NOT NULL,   -- mellemrumsadskilt
    resource                          TEXT,
    expires_at                        REAL NOT NULL
);

-- Adgangs- og refresh-tokens. Et login giver ét grant_id; rotation og tilbagekaldelse sker pr. grant.
CREATE TABLE oauth_tokens (
    token_hash  TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('access', 'refresh')),
    client_id   TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    grant_id    TEXT NOT NULL,
    scopes      TEXT NOT NULL,
    resource    TEXT,
    expires_at  INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX oauth_tokens_grant ON oauth_tokens(grant_id);
CREATE INDEX oauth_tokens_client ON oauth_tokens(client_id);
