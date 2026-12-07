# Claude Code-plugin

Repoet er også en plugin-marketplace til Claude Code. Den har ét plugin, `pantry`, med:

- MCP-serveren `pantry`, som pluginet starter lokalt med `uvx pantry-mcp`. Den bruger en database
  på din egen maskine.
- Skillen `pantry-flow`: de faste arbejdsgange for lager, bekræftelser, madplan og ugentlig
  optælling. Er HandleMCP eller BankMCP installeret, bruger den også dem.
- Skillen `pantry-from-orders`: fylder lageret fra husstandens seneste netordrer via HandleMCP.
  Den viser ordrerne som en import med `dry_run`, spørger, hvad der er tilbage, og importerer kun
  det, du bekræfter.

Claude henter selv de to skills, når samtalen handler om lager, madplan eller ordrer. Du kan også
kalde dem som `/pantry:pantry-flow` og `/pantry:pantry-from-orders`.

## Installér

Den lokale server kræver [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
claude plugin install pantry --marketplace inumineq/pantry-mcp
```

I en Claude Code-session hedder kommandoen `/plugin install pantry --marketplace inumineq/pantry-mcp`.
Det kræver Claude Code 2.1.275 eller nyere. I ældre versioner er det to trin:
`claude plugin marketplace add inumineq/pantry-mcp` og derefter `claude plugin install pantry@pantry-mcp`.

Nye versioner henter du med `claude plugin marketplace update pantry-mcp`.

## Med husstandens egen server

Pluginets server er lokal og har sit eget, tomme lager. Kører husstanden en fælles Pantry-server,
så forbind Claude Code til den som beskrevet i
[self-hosting.md, B](self-hosting.md#b-docker-compose-på-en-hjemmeserver), og slå pluginets
server `plugin:pantry:pantry` fra i `/mcp`. De to skills virker med begge forbindelser.
