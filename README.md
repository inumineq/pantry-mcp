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

Lokalt over stdio til Claude Desktop eller Claude Code:

```bash
uvx pantry-mcp
```

Som server med dashboard: se `deploy/` (Docker Compose med Tailscale).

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
