# Pantry MCP

Lokal MCP-server til husstandens lager. Python 3.12, MCP SDK 2.x (`MCPServer`), SQLite, FastAPI.

- Kontrakter og arbejdspakker: `docs/HANDOVER.md`. Læs den før du ændrer noget.
- HandleMCP's dataformat: `docs/handlemcp-format.md`.
- Kør: `uv sync`, `uv run pytest`, `uv run ruff check`.
- Offentligt repo: ingen private oplysninger (rigtige ordrer, navne, hostnavne, e-mails) i kode, tests eller docs.
- Skemaændringer: ny fil `src/pantry_mcp/migrations/NNN_navn.sql`. Ret aldrig en eksisterende migration.
- Tid: altid `pantry_mcp.clock`. Logik i `services/`, tynde tools i `tools/`.
