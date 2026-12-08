# Konfiguration

Pantry læses kun fra env-variabler. Der er ingen konfigurationsfil. Alt om din husstand (zoner,
varer, baseline) er data i databasen og ændres gennem Claude eller Pantry-appen.

## Pantry

| Variabel | Standard | Betydning |
| --- | --- | --- |
| `PANTRY_DB` | `$XDG_DATA_HOME/pantry-mcp/pantry.db`, ellers `~/.local/share/pantry-mcp/pantry.db`. I Docker: `/data/pantry.db` | Stien til SQLite-databasen. Mappen oprettes, og skemaet migreres ved start. |
| `PANTRY_TOKEN` | laves ved første start | Bearer-token til `/mcp` og `/api/v1`. Klienter sender `Authorization: Bearer <token>`. `/healthz` er altid åben. Bruges ikke over stdio. Er hverken `PANTRY_TOKEN` eller `PANTRY_OAUTH_PASSWORD` sat, laver serveren selv et token og gemmer det i databasen. `pantry-mcp token` viser det. |
| `PANTRY_HOST` | `0.0.0.0` | Adressen, `pantry-mcp serve` lytter på. |
| `PANTRY_PORT` | `8000` | Porten, `pantry-mcp serve` lytter på. |
| `PANTRY_TZ` | `TZ`, ellers `Europe/Copenhagen` | Tidszonen til datoer, holdbarhed og madplanens "i går". IANA-navn, fx `Europe/Oslo`. Et ukendt navn giver en advarsel i loggen, og Pantry bruger `Europe/Copenhagen`. |
| `PANTRY_PUBLIC_URL` | ingen | Serverens offentlige adresse, kun scheme og host, fx `https://pantry.example.com`. Skal være `https`. Bruges i OAuth-metadata. |
| `PANTRY_OAUTH_PASSWORD` | vælges ved opsætningen | Adgangskoden i Pantry-appens login på `/app/login` og på OAuth-login-siden. Gemmes kun som hash i hukommelsen. Uden den og uden `PANTRY_TOKEN` vælger du adgangskoden på opsætningssiden ([app.md](app.md#første-gang)). Sat her vinder den altid over den valgte. |
| `PANTRY_APP_AUTH` | `token` | Adgang til Pantry-appen på `/app/`. `token`: login med adgangskoden, en invitation fra en anden enhed eller bearer med tokenet eller et OAuth-adgangstoken. `none`: ingen login; serveren starter kun med `none`, når `PANTRY_HOST` er `127.0.0.1`, og `PANTRY_PUBLIC_URL` ikke er sat. Se [app.md](app.md). |
| `PANTRY_ALLOWED_HOSTS` | ingen | Kun med `PANTRY_APP_AUTH=none`: værter, appen svarer på ud over `localhost`, fx `pantry.<dit-tailnet>.ts.net`. Adskil flere med mellemrum eller komma. Andre værter afvises (beskyttelse mod DNS rebinding). |
| `OFF_LOOKUP` | `true` | Opslag af stregkoder i [Open Food Facts](https://world.openfoodfacts.org). `false`, `0` eller `no` slår det fra, så Pantry ikke kontakter internettet. |
| `XDG_DATA_HOME` | `~/.local/share` | Bruges kun til standardstien for `PANTRY_DB`. |

**OAuth** slås til, når `PANTRY_PUBLIC_URL` er sat, og der er en adgangskode: fra
`PANTRY_OAUTH_PASSWORD` eller fra opsætningen. Med OAuth kan claude.ai og Claude Desktop forbinde
som custom connector til `<PANTRY_PUBLIC_URL>/mcp` ([claude-ai.md](claude-ai.md)). Tokenet virker
stadig som bearer ved siden af.

Serveren nægter at starte, hvis:

- `PANTRY_PUBLIC_URL` er sat sammen med `PANTRY_TOKEN`, men uden `PANTRY_OAUTH_PASSWORD`,
- `PANTRY_OAUTH_PASSWORD` er sat uden både `PANTRY_TOKEN` og `PANTRY_PUBLIC_URL`,
- `PANTRY_TOKEN` er kortere end 16 tegn, eller `PANTRY_OAUTH_PASSWORD` er kortere end 16 tegn, og
  andre end maskinen selv kan nå serveren. Det gælder, når `PANTRY_HOST` ikke er `127.0.0.1`, eller
  når `PANTRY_PUBLIC_URL` er sat til andet end `localhost`.

`pantry-mcp serve --host … --port …` overskriver `PANTRY_HOST` og `PANTRY_PORT`.

Kommandoer, der bruger `PANTRY_DB` (i Docker: `docker compose exec pantry pantry-mcp …`):

- `pantry-mcp revoke-all` logger alle ud: den sletter OAuth-tokens og -koder, appens enheder og
  invitationer og skifter nøglen bag ældre cookies ([app.md](app.md#log-alle-ud)).
- `pantry-mcp invite --name … --url …` laver en invitation til én telefon og viser QR-koden
  ([app.md](app.md#tilføj-en-telefon)).
- `pantry-mcp token` viser tokenet: `PANTRY_TOKEN` eller det, serveren selv har lavet.

## Docker Compose (`deploy/.env`)

Disse læses kun af compose-filerne, ikke af Pantry selv.

| Variabel | Standard | Fil | Betydning |
| --- | --- | --- | --- |
| `PANTRY_VERSION` | `0.2.0` | begge | Tag på `ghcr.io/inumineq/pantry-mcp`, fx `0.2.0` eller `latest`. |
| `PANTRY_BIND` | `127.0.0.1` | `compose.yaml` | Adressen på værten, porten udgives på. |
| `PANTRY_PUBLISH_PORT` | `8000` | `compose.yaml` | Porten på værten. |
| `TS_AUTHKEY` | kræves | `compose.tailscale.yaml` | Auth-nøgle fra Tailscale-admin. |
| `TS_HOSTNAME` | `pantry` | `compose.tailscale.yaml` | Maskinens navn på tailnettet. Adressen bliver `https://<TS_HOSTNAME>.<dit-tailnet>.ts.net`. |
| `TS_SERVE_FILE` | `serve.json` | `compose.tailscale.yaml` | `serve.json`: kun dit tailnet. `serve.funnel.json`: offentligt via Tailscale Funnel (kræver OAuth). Se [tailscale.md](tailscale.md). |
| `PANTRY_BACKUP_PATH` | `./backups` (`deploy/backups` fra repoets rod) | begge, backup-profil | Mappe på værten; opret den og giv uid 10001 skriveret. Backup indeholder adgangshemmeligheder og skal krypteres før ekstern lagring. |
| `PANTRY_BACKUP_INTERVAL` | `86400` | begge, backup-profil | Sekunder mellem backupkopier. |
| `PANTRY_BACKUP_RETENTION` | `7` | begge, backup-profil | Antal generationer, der beholdes. |

`PANTRY_TOKEN`, `OFF_LOOKUP`, `PANTRY_TZ`, `PANTRY_APP_AUTH`, `PANTRY_PUBLIC_URL` og
`PANTRY_OAUTH_PASSWORD` sendes videre til Pantry i begge compose-filer, `PANTRY_ALLOWED_HOSTS` kun i
`compose.tailscale.yaml`. Tomme værdier betyder "ikke sat", så begge filer kan startes uden
`.env`, bortset fra `TS_AUTHKEY`. `compose.tailscale.yaml` sætter selv `PANTRY_HOST=127.0.0.1`.

## Home Assistant ingress

Home Assistant-appen sætter selv `PANTRY_HOME_ASSISTANT_INGRESS=true`. I den tilstand åbner
Pantry brugerfladen for Home Assistant Supervisor, og Home Assistant håndterer login. REST og MCP
bruges via en selvstændig installation af Pantry.
