# Selvhosting

Pantry er et program, du selv kører. Der er ingen fælles tjeneste og ingen konto. Dine data ligger
i én SQLite-fil hos dig.

Vælg en af fire veje:

| Vej | Til hvem | Adgang fra |
| --- | --- | --- |
| [A. Lokalt over stdio](#a-lokalt-over-stdio) | Én person, én computer | Claude Desktop og Claude Code på samme maskine |
| [B. Docker Compose](#b-docker-compose-på-en-hjemmeserver) | Husstanden, en maskine der altid er tændt | Samme maskine, eller videre via C eller D |
| [C. Med Tailscale](#c-med-tailscale) | Adgang fra telefon og andre enheder uden åbne porte (anbefalet) | Enheder på dit tailnet |
| [D. Bag egen reverse proxy](#d-bag-egen-reverse-proxy-med-https) | Dig, der allerede har et domæne og en proxy | Internettet via HTTPS, også claude.ai med OAuth |

Alle env-variabler står i [configuration.md](configuration.md).

## A. Lokalt over stdio

Kræver [uv](https://docs.astral.sh/uv/getting-started/installation/). `uvx` henter Pantry fra PyPI
og starter den, når Claude beder om det. Databasen ligger i
`~/.local/share/pantry-mcp/pantry.db` (eller `$XDG_DATA_HOME/pantry-mcp/pantry.db`).

Tjek, at det virker:

```bash
uvx pantry-mcp --version
```

**Claude Code:**

```bash
claude mcp add --scope user pantry -- uvx pantry-mcp
```

**Claude Desktop:** åbn Settings → Developer → Edit Config, og tilføj:

```json
{
  "mcpServers": {
    "pantry": {
      "command": "uvx",
      "args": ["pantry-mcp"]
    }
  }
}
```

Filen ligger i `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) eller
`%APPDATA%\Claude\claude_desktop_config.json` (Windows). Genstart Claude Desktop bagefter.

Vil du have databasen et andet sted, så tilføj `"env": {"PANTRY_DB": "/sti/til/pantry.db"}`.

Spørg derefter Claude: "Hvilke zoner har Pantry?" Standardzonerne er Køleskab, Fryser, Skab og
Lager. Bed Claude om at omdøbe eller tilføje zoner, så de passer til dit hjem (tool
`manage_locations`).

## B. Docker Compose på en hjemmeserver

Kræver Docker med Compose. Imaget `ghcr.io/inumineq/pantry-mcp` findes til linux/amd64 og
linux/arm64 (fx Raspberry Pi 4/5).

```bash
mkdir pantry && cd pantry
curl -fsSLO https://raw.githubusercontent.com/inumineq/pantry-mcp/master/deploy/compose.yaml
curl -fsSL  https://raw.githubusercontent.com/inumineq/pantry-mcp/master/deploy/.env.example -o .env
```

Åbn `.env`, og sæt `PANTRY_TOKEN` til et langt, tilfældigt token:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Start og tjek:

```bash
docker compose up -d
curl http://127.0.0.1:8000/healthz     # {"status":"ok","schema_version":1}
```

MCP-endpointet er `http://127.0.0.1:8000/mcp` og kræver headeren
`Authorization: Bearer <PANTRY_TOKEN>`. Fra Claude Code på samme maskine:

```bash
claude mcp add --scope user --transport http pantry http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer <PANTRY_TOKEN>"
```

Porten lytter kun på `127.0.0.1`. Til andre enheder: brug C eller D. Sæt ikke bare
`PANTRY_BIND=0.0.0.0`: så sendes tokenet ukrypteret over netværket.

Har du klonet repoet, så kør i stedet `docker compose -f deploy/compose.yaml up -d` fra roden med
`deploy/.env`.

## C. Med Tailscale

[Tailscale](https://tailscale.com) giver dine egne enheder adgang via HTTPS uden at åbne porte i
routeren. Pantry kører med en Tailscale-sidecar og får adressen
`https://<TS_HOSTNAME>.<dit-tailnet>.ts.net`.

Forberedelse i Tailscale-admin:

1. Slå MagicDNS og HTTPS-certifikater til (DNS-siden).
2. Lav en auth-nøgle (Settings → Keys).

```bash
mkdir pantry && cd pantry
base=https://raw.githubusercontent.com/inumineq/pantry-mcp/master/deploy
curl -fsSLO $base/compose.tailscale.yaml
curl -fsSLO $base/serve.json
curl -fsSL  $base/.env.example -o .env
```

Sæt `PANTRY_TOKEN` og `TS_AUTHKEY` i `.env` (og evt. `TS_HOSTNAME`, standard `pantry`). Start:

```bash
docker compose -f compose.tailscale.yaml up -d
```

Fra en enhed på dit tailnet:

```bash
curl https://pantry.<dit-tailnet>.ts.net/healthz
claude mcp add --scope user --transport http pantry https://pantry.<dit-tailnet>.ts.net/mcp \
  --header "Authorization: Bearer <PANTRY_TOKEN>"
```

Telefonen skal have Tailscale-appen og være logget ind på samme tailnet; så når den dashboardet
i browseren. Claude-mobilappen forbinder via Anthropics servere og kræver derfor Funnel og OAuth
(se nedenfor). `serve.json` slår Funnel fra, så serveren ikke kan nås fra internettet.

**Offentligt via Funnel** (kun hvis du vil bruge claude.ai, se
[afvejningen](#claudeai-og-claude-desktop-oauth)): tillad Funnel i tailnettets policy, og sæt i
`.env`:

```bash
TS_SERVE_FILE=serve.funnel.json
PANTRY_PUBLIC_URL=https://pantry.<dit-tailnet>.ts.net
PANTRY_OAUTH_PASSWORD=<lang adgangskode>
```

Hent `serve.funnel.json` fra samme mappe i repoet, og kør
`docker compose -f compose.tailscale.yaml up -d` igen.

## D. Bag egen reverse proxy med HTTPS

Kør B, og lad din proxy terminere HTTPS og sende videre til `127.0.0.1:8000`. Behold
`PANTRY_BIND=127.0.0.1`, når proxyen kører på samme maskine. Tokenet kræves stadig.

**Caddy** (henter selv certifikat):

```caddyfile
pantry.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

**nginx:** MCP svarer med streams (Server-Sent Events), så buffering skal slås fra:

```nginx
server {
    listen 443 ssl;
    server_name pantry.example.com;
    # ssl_certificate og ssl_certificate_key her

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}
```

Erstat `pantry.example.com` med dit eget domæne.

## claude.ai og Claude Desktop (OAuth)

Claude Code kan sende `Authorization`-headeren direkte (se ovenfor). Connectors i claude.ai,
Claude Desktop og mobilappen kan ikke; de logger ind med OAuth. Slå det til i `.env`:

```bash
PANTRY_PUBLIC_URL=https://pantry.example.com     # din adresse, kun https://host
PANTRY_OAUTH_PASSWORD=<lang adgangskode>
```

Genstart med `docker compose up -d`. Tilføj derefter en custom connector i Claude med URL'en
`https://pantry.example.com/mcp`. Claude åbner Pantrys login-side, hvor du skriver adgangskoden.
`PANTRY_TOKEN` virker stadig til Claude Code og scripts.

**Afvejningen.** claude.ai forbinder fra Anthropics servere, ikke fra din telefon eller computer.
Serveren skal derfor kunne nås fra internettet: med Tailscale Funnel (C) eller bag din egen
reverse proxy (D). Det betyder:

- Login-siden og `/mcp` er synlige for alle, der kender adressen. Adgangskoden og tokens er det
  eneste, der beskytter dit lager. Brug en lang, unik adgangskode. Gentagne forkerte forsøg
  spærrer login midlertidigt.
- Indholdet af dit lager passerer Anthropics servere, når du bruger Pantry fra claude.ai. Det
  gør det også over stdio og Tailscale, når Claude læser svarene, men så er selve serveren ikke
  offentlig.
- Vil du holde serveren privat, så brug stdio (A) eller Tailscale Serve (C uden Funnel) med
  Claude Code, eller Claude Desktop gennem broen [mcp-remote](https://www.npmjs.com/package/mcp-remote)
  (kræver Node.js), som kører på din egen maskine:

```json
{
  "mcpServers": {
    "pantry": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://pantry.<dit-tailnet>.ts.net/mcp",
               "--header", "Authorization: Bearer <PANTRY_TOKEN>"]
    }
  }
}
```

## Backup

Databasen er én SQLite-fil. Tag backup med SQLites egen backup, mens Pantry kører. Kopiér ikke
filen direkte: der kan ligge ændringer i `-wal`-filen ved siden af.

Lokalt (A):

```bash
sqlite3 ~/.local/share/pantry-mcp/pantry.db ".backup 'pantry-$(date +%F).db'"
```

Docker (B, C, D). Imaget har ikke `sqlite3`-programmet, så Python gør det samme:

```bash
docker compose exec pantry python -c \
  "import sqlite3; sqlite3.connect('/data/pantry.db').backup(sqlite3.connect('/data/backup.db'))"
docker compose cp pantry:/data/backup.db ./pantry-$(date +%F).db
docker compose exec pantry rm /data/backup.db
```

(Tilføj `-f compose.tailscale.yaml` efter `docker compose` i Tailscale-varianten.)

Gendan: stop Pantry, læg backupfilen ind som `pantry.db`, slet evt. `pantry.db-wal` og
`pantry.db-shm`, og start igen.

## Opdatering

Tag backup først. Nye versioner opgraderer databasen automatisk ved start.

- **uvx:** `uvx` genbruger en version, den allerede har hentet. Hent den nyeste med
  `uv cache clean pantry-mcp`, og genstart Claude. Vil du altid starte nyeste version, så skriv
  `"args": ["pantry-mcp@latest"]` i konfigurationen.
- **Docker:** `docker compose pull && docker compose up -d`. Vil du styre opdateringer selv, så
  sæt `PANTRY_VERSION` i `.env` til en fast version, fx `0.1.0`.

## Eksport

Serveren eksporterer alle tabeller som JSON eller som en zip med én CSV pr. tabel:

```bash
curl -H "Authorization: Bearer <PANTRY_TOKEN>" -o pantry.json "http://127.0.0.1:8000/api/v1/export"
curl -H "Authorization: Bearer <PANTRY_TOKEN>" -o pantry.zip  "http://127.0.0.1:8000/api/v1/export?format=csv"
```

Alt ligger i SQLite, så ethvert SQLite-værktøj kan også læse det. Hele databasen som SQL:

```bash
sqlite3 pantry.db .dump > pantry.sql
```

Det aktuelle lager som CSV:

```bash
sqlite3 -header -csv pantry.db "
  SELECT p.name AS vare, s.quantity AS mængde, s.unit AS enhed, l.name AS zone, s.best_before AS holdbar_til
  FROM stock_items s JOIN products p ON p.id = s.product_id JOIN locations l ON l.id = s.location_id
  WHERE s.status = 'active' ORDER BY l.sort_order, s.best_before" > lager.csv
```

I Docker: tag først en backup som ovenfor, og kør kommandoerne på backupfilen.

## Afinstallation

- **Lokalt:** fjern `pantry` fra Claudes konfiguration (`claude mcp remove pantry`), kør
  `uv cache clean pantry-mcp`, og slet `~/.local/share/pantry-mcp/`, hvis data skal væk.
- **Docker:** `docker compose down` stopper og fjerner containeren, men beholder data.
  `docker compose down -v` sletter også databasen. Tag backup før.
- **Tailscale:** fjern maskinen fra Tailscale-admin bagefter.
