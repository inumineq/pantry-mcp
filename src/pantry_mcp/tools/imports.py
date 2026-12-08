"""Import, baseline og indkøbsforslag (WP3). Tynde: oversæt argumenter, kald services, pak med `ok`."""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from pantry_mcp.domain import Source, ok
from pantry_mcp.services import baseline, imports, shopping
from pantry_mcp.tools import Context, PositiveQuantity, Quantity, guarded


class ImportLine(BaseModel):
    name: str = Field(description='Varens navn som i kilden, fx "Letmælk 1,5% øko.".')
    quantity: PositiveQuantity = Field(description="Antal (typisk antal pakker).")
    product_ref: str | None = Field(None, description="Kildens produkt-id. Bruges til at genkende varen næste gang.")
    ean: str | None = Field(None, description="Stregkode (EAN), hvis kendt.")
    unit: str | None = Field(None, description='Enhed. Standard: varens kendte enhed, ellers "pakke".')
    category: str | None = Field(None, description='Kategori, fx "Mejeri", "Frost", "Kolonial". Styrer zoneforslaget.')
    best_before: str | None = Field(None, description="Holdbarhedsdato ÅÅÅÅ-MM-DD, hvis kendt.")
    skip: bool = Field(False, description="true for linjer, der ikke skal på lager (fx tandpasta, rengøring).")
    product_id: int | None = Field(
        None, description="Pantry-produktets id. Sæt det for at afgøre en tvetydig linje (vælg blandt kandidaterne)."
    )


def register(server: MCPServer, ctx: Context) -> None:
    conn = ctx.conn

    @server.tool()
    @guarded
    def import_items(
        source: str,
        external_ref: str,
        lines: list[ImportLine],
        location_overrides: dict[str, str] | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Læg en hel indkøbsordre eller kvittering på lager i ét hug.

        Typisk flow: hent ordrens linjer fra en anden kilde (fx en butiks-MCP, en kvittering eller
        brugerens liste), og kald import_items med dry_run=true (standard). Vis brugeren forslaget:
        hvilke varer der genkendes, hvilke der er nye, og hvilken zone hver vare foreslås lagt i.
        Kald igen med dry_run=false, når brugeren har bekræftet. Intet gemmes ved dry_run.

        - `source`: neutral kildestreng, fx "butik:navn", "kvittering" eller "manuel".
        - `external_ref`: ordrens eller kvitteringens id. Samme source+external_ref kan kun importeres én gang.
        - Sæt `skip=true` på linjer, der ikke hører til lageret (tandpasta, rengøring). De gemmes i
          importens historik, men lægges ikke på lager.
        - Linjer med status "ambiguous" passer på flere kendte varer. Spørg brugeren, og sæt
          `product_id` fra kandidaterne på linjen. Uden det afvises importen ved dry_run=false.
        - `location_overrides`: flyt forslag, fx {"3": "fryser"}. Nøglen er linjenummer, product_ref
          eller navn; værdien er en zone.
        Kategori og pakkestørrelse er valgfrie, men giver bedre zoneforslag."""
        payload = [line.model_dump(exclude_none=True) for line in lines]
        try:
            return ok(**imports.import_items(conn, source, external_ref, payload,
                                             location_overrides=location_overrides, dry_run=dry_run))
        except imports.NeedsResolution as e:
            return {"status": "ambiguous", "message": str(e), "unresolved": e.lines}

    @server.tool()
    @guarded
    def manage_baseline(
        action: Literal["add", "update", "remove", "list"],
        baseline_id: int | None = None,
        name: str | None = None,
        category: str | None = None,
        min_quantity: Quantity | None = None,
        unit: str | None = None,
        preferred_store: str | None = None,
        search_term: str | None = None,
        note: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Styr husstandens baseline: det, der altid skal være på lager, fx "mindst 2 l letmælk".

        - add: `name` for én vare (oprettes, hvis den er ukendt) eller kun `category` for en hel
          kategori (fx "Pasta": alle pastavarer tæller sammen), plus `min_quantity` og `unit`.
        - update: find linjen med `baseline_id` eller `name`/`category`, og angiv de felter, der ændres.
        - remove: fjern linjen (`baseline_id` eller `name`/`category`).
        - list: vis alle linjer.
        `search_term` er søgeordet til butikkens søgning, og `preferred_store` den foretrukne butik.
        Indkøbsforslag hentes med get_shopping_suggestions."""
        return ok(**baseline.manage_baseline(
            conn, action, baseline_id=baseline_id, name=name, category=category, min_quantity=min_quantity, unit=unit,
            preferred_store=preferred_store, search_term=search_term, note=note, dry_run=dry_run,
        ))

    @server.tool()
    @guarded
    def get_shopping_suggestions() -> dict[str, Any]:
        """Hvad mangler for at nå baselinen? Brug den til "hvad skal vi købe?" og før en indkøbsliste.

        Indeholder afkrydsninger og frie linjer i `free_lines`. Forslag regnes ud fra det
        tilgængelige lager (minus det, der er reserveret til planlagte retter).
        Hvert forslag har `missing` i baselinens enhed, `search_term` og `preferred_store`, som kan
        bruges til at søge varen frem i en butik, hvis en sådan kilde er tilgængelig.
        `uncertain=true` betyder, at der ligger noget i en anden enhed, som ikke er regnet med:
        spørg brugeren, før varen købes. `unconfirmed` viser lagerposter, der stadig tæller med,
        men bør tjekkes først; brug `stock_item_id` med `adjust_stock` for at bekræfte eller rette mængden."""
        return ok(**shopping.get_list(conn))

    @server.tool()
    @guarded
    def add_to_shopping_list(
        lines: Annotated[list[Annotated[str, Field(min_length=1, max_length=shopping.TEXT_MAX)]],
                         Field(min_length=1, max_length=50)],
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Skriv frie linjer på husstandens indkøbsliste, fx "bagepapir" eller "2 mælk".
        Samme tekst tilføjes kun én gang, mens linjen står åben. Ved dry_run gemmes intet.
        """
        return ok(**shopping.add_lines(conn, lines, source=Source.MCP, dry_run=dry_run))
