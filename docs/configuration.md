# Konfiguration

Pantry læses kun fra env-variabler. Der er ingen konfigurationsfil. Alt om din husstand (zoner,
varer, baseline) er data i databasen og ændres gennem Claude eller Pantry-appen.

## Pantry

| Variabel | Standard | Betydning |
| --- | --- | --- |
| `PANTRY_DB` | `$XDG_DATA_HOME/pantry-mcp/pantry.db`, ellers `~/.local/share/pantry-mcp/pantry.db`. I Docker: `/data/pantry.db` | Stien til SQLite-databasen. Mappen oprettes, og skemaet migreres ved start. |
| `PANTRY_TOKEN` | ingen | Bearer-token til `/mcp` og `/api/v1`, og nøglen i Pantry-appens login-link. Klienter sender `Authorization: Bearer <token>`. `/healthz` er altid åben. Bruges ikke over stdio. |
| `PANTRY_HOST` | `0.0.0.0` | Adressen, `pantry-mcp serve` lytter på. Uden `PANTRY_TOKEN` og uden OAuth nægter serveren at starte, medmindre værdien er `127.0.0.1`. |
| `PANTRY_PORT` | `8000` | Porten, `pantry-mcp serve` lytter på. |
| `PANTRY_TZ` | `TZ`, ellers `Europe/Copenhagen` | Tidszonen til datoer, holdbarhed og madplanens "i går". IANA-navn, fx `Europe/Oslo`. Et ukendt navn giver en advarsel i loggen, og Pantry bruger `Europe/Copenhagen`. |
| `PANTRY_PUBLIC_URL` | ingen | Serverens offentlige adresse, kun scheme og host, fx `https://pantry.example.com`. Skal være `https`. Bruges i OAuth-metadata. |
| `PANTRY_OAUTH_PASSWORD` | ingen | Adgangskoden på OAuth-login-siden og i Pantry-appens login på `/app/login`. Gemmes kun som hash i hukommelsen. Brug en lang adgangskode. |
| `PANTRY_APP_AUTH` | `token` | Adgang til Pantry-appen på `/app/`. `token`: samme regler som API'et (bearer med `PANTRY_TOKEN` eller et OAuth-adgangstoken) eller cookien fra `/app/login`, enten via login-linket `/app/login?token=<PANTRY_TOKEN>` eller med OAuth-adgangskoden. `none`: ingen login; serveren starter kun med `none`, når `PANTRY_HOST` er `127.0.0.1`, og `PANTRY_PUBLIC_URL` ikke er sat. Se [app.md](app.md). |
| `OFF_LOOKUP` | `true` | Opslag af stregkoder i [Open Food Facts](https://world.openfoodfacts.org). `false`, `0` eller `no` slår det fra, så Pantry ikke kontakter internettet. |
| `XDG_DATA_HOME` | `~/.local/share` | Bruges kun til standardstien for `PANTRY_DB`. |

**OAuth** slås til, når både `PANTRY_PUBLIC_URL` og `PANTRY_OAUTH_PASSWORD` er sat. Er kun den
ene sat, nægter serveren at starte. Med OAuth kan claude.ai og Claude Desktop forbinde som custom
connector til `<PANTRY_PUBLIC_URL>/mcp` ([claude-ai.md](claude-ai.md)). `PANTRY_TOKEN` virker stadig
som bearer ved siden af.

`pantry-mcp serve --host … --port …` overskriver `PANTRY_HOST` og `PANTRY_PORT`.

`pantry-mcp revoke-all` logger alle ud: den sletter OAuth-tokens og -koder og skifter nøglen bag
appens cookies. Den bruger `PANTRY_DB` ([app.md](app.md#log-alle-ud)).

Uden token og på `127.0.0.1` afviser serveren også requests, hvis `Host`-headeren ikke er
`localhost` eller `127.0.0.1`. Det beskytter mod DNS rebinding. Bag en reverse proxy eller
Tailscale skal du derfor sætte `PANTRY_TOKEN` eller slå OAuth til.

## Docker Compose (`deploy/.env`)

Disse læses kun af compose-filerne, ikke af Pantry selv.

| Variabel | Standard | Fil | Betydning |
| --- | --- | --- | --- |
| `PANTRY_VERSION` | `latest` | begge | Tag på `ghcr.io/inumineq/pantry-mcp`, fx `0.1.0`. |
| `PANTRY_BIND` | `127.0.0.1` | `compose.yaml` | Adressen på værten, porten udgives på. |
| `PANTRY_PUBLISH_PORT` | `8000` | `compose.yaml` | Porten på værten. |
| `TS_AUTHKEY` | kræves | `compose.tailscale.yaml` | Auth-nøgle fra Tailscale-admin. |
| `TS_HOSTNAME` | `pantry` | `compose.tailscale.yaml` | Maskinens navn på tailnettet. Adressen bliver `https://<TS_HOSTNAME>.<dit-tailnet>.ts.net`. |
| `TS_SERVE_FILE` | `serve.json` | `compose.tailscale.yaml` | `serve.json`: kun dit tailnet. `serve.funnel.json`: offentligt via Tailscale Funnel (kræver OAuth). Se [tailscale.md](tailscale.md). |

`PANTRY_TOKEN` er påkrævet i begge compose-filer. `OFF_LOOKUP`, `PANTRY_TZ`, `PANTRY_APP_AUTH`,
`PANTRY_PUBLIC_URL` og `PANTRY_OAUTH_PASSWORD` sendes videre til Pantry; tomme værdier betyder
"ikke sat". `compose.tailscale.yaml` sætter selv `PANTRY_HOST=127.0.0.1`.
