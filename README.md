# Pantry MCP

En lokal, selvhostet MCP-server, der holder styr på husstandens lager: køleskab, fryser,
skabe og lager. Claude, Pantry-appen og andre MCP-servere læser og skriver de samme data.

> Status: tidlig version (0.x). Lageret, MCP-værktøjerne, Pantry-appen og REST-API'et virker.
> Værktøjer og formater kan stadig ændre sig mellem 0.x-versioner.

## Principper

- **Lokal først.** Data ligger i én SQLite-fil på din egen maskine. Ingen cloud, ingen telemetri.
- **Mængder er estimater.** Forbrug registreres groft ("brugt", "halvt"), og gamle data markeres som ubekræftede.
- **Tynde værktøjer.** Hvert tool gør én ting; Claude kombinerer dem.
- **Ingen hemmeligheder.** Pantry kalder hverken butikker eller banker. Claude orkestrerer på tværs.

## Installation

Pantry er et program, du selv installerer og kører. Der er ingen fælles tjeneste og ingen konto.
Vælg den vej, der passer dig. Ingen af dem er påkrævet, og de kan kombineres.

| Vej | Hvad du får | Vejledning |
| --- | --- | --- |
| Lokalt over stdio | Claude Code eller Claude Desktop på én computer. Intet netværk. | [self-hosting.md, A](docs/self-hosting.md#a-lokalt-over-stdio) |
| Docker Compose | Én server til husstanden på en maskine, der altid er tændt. | [self-hosting.md, B](docs/self-hosting.md#b-docker-compose-på-en-hjemmeserver) |
| Tailscale | Telefoner og computere når serveren over HTTPS, kun på dit tailnet. | [tailscale.md](docs/tailscale.md) |
| claude.ai | Pantry som connector i claude.ai på web og i mobilappen. Serveren skal være offentlig. | [claude-ai.md](docs/claude-ai.md) |

Lokalt over stdio kræver [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
claude mcp add --scope user pantry -- uvx pantry-mcp
```

Med Docker Compose:

```bash
docker compose -f deploy/compose.yaml up -d    # Pantry på 127.0.0.1:8000
docker compose -f deploy/compose.yaml logs pantry   # engangskoden til opsætningen
```

Du skal ikke redigere en `.env`. Pantry laver selv token og adgangskode ved første start, og du
vælger adgangskoden på `http://127.0.0.1:8000/app/opsaetning` med engangskoden fra loggen.

Backup, opdatering, eksport, afinstallation og egen reverse proxy står i
[docs/self-hosting.md](docs/self-hosting.md). Env-variablerne står i
[docs/configuration.md](docs/configuration.md).

Standardzonerne er Køleskab, Fryser, Skab og Lager. Bed Claude om at omdøbe eller tilføje zoner,
så de passer til dit hjem.

## Pantry-appen

Serveren leverer også Pantry-appen: en webapp på `/app/`, som du kan lægge på telefonens
hjemmeskærm (ingen App Store). Med den registrerer du varer, scanner stregkoder, tæller op, ser
indkøbslisten og svarer på madplanens spørgsmål uden at åbne jeres AI-assistent. Andre i husstanden får adgang
med en QR-kode fra en telefon, der allerede er logget ind. Se [docs/app.md](docs/app.md).

## Claude Code-plugin

Repoet er også en plugin-marketplace. Pluginet giver Claude Code MCP-serveren og to skills: de
faste arbejdsgange og en, der fylder lageret fra jeres seneste netordrer. Se
[docs/plugin.md](docs/plugin.md).

```
/plugin install pantry --marketplace inumineq/pantry-mcp
```

## Virker alene. Bedre sammen.

Pantry virker fuldt ud alene. To uafhængige projekter kan gøre det bedre. De er valgfrie, og
Pantry er ikke tilknyttet dem.

| Niveau | Installeret | Hvad du får |
| --- | --- | --- |
| 0 · Alene | Pantry | Lager, holdbarhed, baseline, madplan, Pantry-appen |
| 1 · Med [HandleMCP](https://handlemcp.dk) | Pantry + HandleMCP | Automatisk import af nemlig- og BilkaToGo-ordrer, indkøbsforslag i kurven |
| 2 · Med [BankMCP](https://bankmcp.dk) | Pantry + BankMCP | Køb i fysiske butikker følges, madspild i kroner |

## Udvikling

```bash
uv sync
uv run pytest
```

## Licens

MIT
