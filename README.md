# Pantry MCP

En lokal, selvhostet MCP-server, der holder styr på husstandens lager: køleskab, fryser,
skabe og lager. Claude, et web-dashboard og andre MCP-servere læser og skriver de samme data.

> Status: under udvikling. Fase 1 (kerne og MCP) er i gang.

## Principper

- **Lokal først.** Data ligger i én SQLite-fil på din egen maskine. Ingen cloud, ingen telemetri.
- **Mængder er estimater.** Forbrug registreres groft ("brugt", "halvt"), og gamle data markeres som ubekræftede.
- **Tynde værktøjer.** Hvert tool gør én ting; Claude kombinerer dem.
- **Ingen hemmeligheder.** Pantry kalder hverken butikker eller banker. Claude orkestrerer på tværs.

## Installation

Pantry er et program, du selv installerer og kører. Der er ingen fælles tjeneste og ingen konto.

Hurtigst: lokalt over stdio med Claude Code eller Claude Desktop. Kræver
[uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
claude mcp add --scope user pantry -- uvx pantry-mcp
```

Til hele husstanden på en hjemmeserver:

```bash
cp deploy/.env.example deploy/.env             # sæt PANTRY_TOKEN
docker compose -f deploy/compose.yaml up -d    # Pantry på 127.0.0.1:8000
```

[docs/self-hosting.md](docs/self-hosting.md) beskriver alle fire veje (stdio, Docker Compose,
Tailscale og egen reverse proxy) samt backup, opdatering, eksport og afinstallation.
Env-variablerne står i [docs/configuration.md](docs/configuration.md).

Standardzonerne er Køleskab, Fryser, Skab og Lager. Bed Claude om at omdøbe eller tilføje zoner,
så de passer til dit hjem.

## Virker alene. Bedre sammen.

Pantry virker fuldt ud alene. To uafhængige projekter kan gøre det bedre. De er valgfrie, og
Pantry er ikke tilknyttet dem.

| Niveau | Installeret | Hvad du får |
| --- | --- | --- |
| 0 · Alene | Pantry | Lager, holdbarhed, baseline, madplan, dashboard |
| 1 · Med [HandleMCP](https://handlemcp.dk) | Pantry + HandleMCP | Automatisk import af nemlig- og BilkaToGo-ordrer, indkøbsforslag i kurven |
| 2 · Med [BankMCP](https://bankmcp.dk) | Pantry + BankMCP | Køb i fysiske butikker følges, madspild i kroner |

## Udvikling

```bash
uv sync
uv run pytest
```

## Licens

MIT
