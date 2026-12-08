# Selvhosting

Pantry er et program, du selv kører. Der er ingen fælles tjeneste og ingen konto. Dine data ligger
i én SQLite-fil hos dig.

Vælg først, hvem der skal kunne nå Pantry. Alle veje bruger din egen database; du kan senere
ændre adgangsvejen uden at flytte data.

| Vej | Adgang | Privatlivsgrænse |
| --- | --- | --- |
| [A. Lokalt over stdio](#a-lokalt-over-stdio) | Claude Desktop/Code på samme computer | Ingen netværksadgang; data bliver på computeren. |
| [B. Docker Compose](#b-docker-compose-på-en-hjemmeserver) | Samme maskine (`127.0.0.1`); grundlag for C og D | Porten er kun lokal som standard. |
| [C. Med Tailscale](#c-med-tailscale) | Telefoner og computere på dit tailnet | Kun tailnet-enheder kan nå serveren; ingen åbne internetporte. |
| [D. Bag egen reverse proxy](#d-bag-egen-reverse-proxy-med-https) | Internet og claude.ai | Serveren er offentligt tilgængelig; brug login og HTTPS. |

Vil du bruge Pantry fra claude.ai eller Claude-mobilappen, så kombinér B med offentlig HTTPS via
Funnel eller D, og følg [claude-ai.md](claude-ai.md). Funnel er valgfrit. Pantry-appen til
telefonen er beskrevet i [app.md](app.md).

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
```

Start og tjek:

```bash
docker compose up -d
curl http://127.0.0.1:8000/healthz     # {"status":"ok","schema_version":...}
```

Du skal ikke lave en `.env`. Ved første start laver Pantry selv et langt token og en adgangskode og
gemmer dem i databasen. Loggen viser en engangskode til opsætningen:

```bash
docker compose logs pantry | grep engangskoden
```

Åbn `http://127.0.0.1:8000/app/opsaetning`, skriv koden, og vælg adgangskoden. Derefter er siden
lukket for altid. Se [Første gang i app.md](app.md#første-gang).

MCP-endpointet er `http://127.0.0.1:8000/mcp` og kræver headeren `Authorization: Bearer <token>`.
`docker compose exec pantry pantry-mcp token` viser tokenet. Fra Claude Code på samme maskine:

```bash
claude mcp add --scope user --transport http pantry http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer $(docker compose exec -T pantry pantry-mcp token)"
```

Vil du selv bestemme token, adgangskode eller andre indstillinger, så hent `.env.example` som `.env`,
og udfyld det, du har brug for. Værdier i `.env` vinder altid over dem, Pantry har lavet:

```bash
curl -fsSL https://raw.githubusercontent.com/inumineq/pantry-mcp/master/deploy/.env.example -o .env
```

Porten lytter kun på `127.0.0.1`. Til andre enheder: brug C eller D. Sæt ikke bare
`PANTRY_BIND=0.0.0.0`: så sendes token og adgangskode ukrypteret over netværket.

Har du klonet repoet, så kør i stedet `docker compose -f deploy/compose.yaml up -d` fra roden, evt.
med `deploy/.env`.

Databasen ligger i volumet `pantry-data`. Vil du hellere have den i en mappe på værten
(`./data:/data` i stedet for `pantry-data:/data`), så skal mappen ejes af uid 10001, som Pantry
kører som i containeren:

```bash
mkdir data && sudo chown 10001 data
```

Ellers stopper Pantry med en besked om, at den ikke kan skrive i `/data`.

## C. Med Tailscale

[Tailscale](https://tailscale.com) giver dine egne enheder adgang via HTTPS uden at åbne porte i
routeren. Pantry kører med en Tailscale-sidecar (`compose.tailscale.yaml`) eller bag Tailscale på
værten, og får adressen `https://pantry.<dit-tailnet>.ts.net`.

Hele vejledningen, med auth-nøgle, tags, policy, telefonen og Claude-klienterne, står i
[tailscale.md](tailscale.md).

## D. Bag egen reverse proxy med HTTPS

Kør B, og lad din proxy terminere HTTPS og sende videre til `127.0.0.1:8000`. Behold
`PANTRY_BIND=127.0.0.1`, når proxyen kører på samme maskine. Tokenet kræves stadig. Sætter proxyen
`Host` uden port på en anden port end 443, så send porten med, fx `proxy_set_header Host $http_host;`
i nginx, ellers afviser appen formularer med "Afvist". Fra Claude
Code og Claude Desktop forbinder du som i [tailscale.md](tailscale.md#claude-desktop-og-claude-code-via-tailnettet),
blot med din egen adresse.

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

## claude.ai og mobilappen (OAuth)

Connectors i claude.ai, Claude Desktop og mobilappen logger ind med OAuth og forbinder fra
Anthropics servere. Serveren skal derfor kunne nås fra internettet (C med Funnel eller D).
Opsætning, afvejningen om privatliv, fejlfinding og tilbagekaldelse står i
[claude-ai.md](claude-ai.md).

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

(I Tailscale-varianten bruges `-f deploy/compose.tailscale.yaml` i stedet for `-f deploy/compose.yaml`.)

Gendan en manuel backup ved at stoppe Pantry, lægge backupfilen ind som `pantry.db`, slette evt.
`pantry.db-wal` og `pantry.db-shm` og starte Pantry igen.

### Valgfri automatisk backup i Docker

Compose kan tage en SQLite-backup dagligt og beholde syv generationer. Backupfilerne ligger i
`./deploy/backups` ved siden af Compose-projektet, ikke i datavolumet. Backupmodulet er endnu ikke med i
udgivelsen `0.2.0`, så backup-sidecaren bygger imaget fra Dockerfile i en lokal klon af repoet.
Kør kommandoerne fra repoets rod. Opret også backupmappen og giv containerens uid 10001 skriveret:

```bash
mkdir -p deploy/backups && sudo chown 10001 deploy/backups
```

Start backup-sidecaren sådan:

```bash
docker compose -f deploy/compose.yaml --profile backup up -d
```

I Tailscale-varianten bruges `-f deploy/compose.tailscale.yaml` i stedet for `-f deploy/compose.yaml`. Sæt eventuelt
`PANTRY_BACKUP_PATH` til en mappe på en anden disk, `PANTRY_BACKUP_RETENTION` til antal generationer
eller `PANTRY_BACKUP_INTERVAL` til sekunder mellem kopier. Sørg for, at backupmappen findes på en
anden fysisk placering, eller kopier den videre til en anden maskine/cloudtjeneste; en mappe på
samme disk beskytter ikke mod diskfejl. Backupfilen indeholder bearer-token og login-nøgle i klartekst.
Kryptér den, før den lægges i skyen. Hvis en kopi slipper ud, kør `pantry-mcp revoke-all` og skift
eventuelle adgangskoder. Test gendannelse jævnligt.

Gendan en generation med Compose ved at stoppe Pantry og erstatte databasen. Tilpas filnavnet til
den ønskede generation:

```bash
docker compose -f deploy/compose.yaml stop pantry
docker compose -f deploy/compose.yaml run --rm --no-deps \
  -v "${PANTRY_BACKUP_PATH:-./deploy/backups}:/backups:ro" --entrypoint python pantry \
  -c "import pathlib, shutil; db=pathlib.Path('/data/pantry.db'); shutil.copy2('/backups/pantry-2026-12-08T00-00-00Z.db', db); [p.unlink(missing_ok=True) for p in (db.with_name(db.name+'-wal'), db.with_name(db.name+'-shm'))]"
docker compose -f deploy/compose.yaml up -d pantry
```

Brug `-f deploy/compose.tailscale.yaml` i stedet for `-f deploy/compose.yaml` i hver kommando,
hvis du bruger Tailscale.


## Opdatering

Tag backup først. Nye versioner opgraderer databasen automatisk ved start.

- **uvx:** `uvx` genbruger en version, den allerede har hentet. Hent den nyeste med
  `uv cache clean pantry-mcp`, og genstart Claude. Vil du altid starte nyeste version, så skriv
  `"args": ["pantry-mcp@latest"]` i konfigurationen.
- **Docker:** Sæt `PANTRY_VERSION` til den nye version i `deploy/.env` (eller hent den nye compose-fil),
  og kør derefter `docker compose pull && docker compose up -d`. Vil du følge flydende opdateringer, så sæt
  `PANTRY_VERSION=latest`; en fast version kan også vælges med `PANTRY_VERSION`.

## Eksport

Serveren eksporterer alle tabeller som JSON eller som en zip med én CSV pr. tabel:

```bash
curl -H "Authorization: Bearer <token>" -o pantry.json "http://127.0.0.1:8000/api/v1/export"
curl -H "Authorization: Bearer <token>" -o pantry.zip  "http://127.0.0.1:8000/api/v1/export?format=csv"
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
