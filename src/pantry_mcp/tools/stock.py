"""Lagerets MCP-tools (WP1). Tynde: oversæt argumenter, kald `services.stock`, pak med `ok`."""

from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from pantry_mcp.domain import Source, ok
from pantry_mcp.services import stock
from pantry_mcp.tools import Context, PositiveQuantity, Quantity, guarded


class NewStockItem(BaseModel):
    name: str = Field(description='Varens navn, fx "Letmælk 1,5% øko." eller "Bolognese".')
    quantity: PositiveQuantity = Field(description="Mængde i enheden, fx 6 (portioner) eller 1 (stk).")
    location: str = Field(description='Zone: navn eller præfiks, fx "Fryser", "køl", "skab".')
    unit: str | None = Field(None, description='Enhed, fx "stk", "portion", "g", "l". Standard: varens enhed.')
    best_before: str | None = Field(None, description="Holdbarhedsdato ÅÅÅÅ-MM-DD, hvis den er kendt.")
    category: str | None = Field(None, description='Kategori, fx "Mejeri", "Frost", "Kolonial".')
    label: bool = Field(False, description="Giv varen en label-kode som F-001 (fx hjemmelavede fryserportioner).")
    note: str | None = Field(None, description="Fri note.")
    product_ref: str | None = Field(None, description="Butikkens produkt-id, hvis varen kommer fra en ordre.")
    ean: str | None = Field(None, description="Stregkode (EAN), hvis kendt.")


def register(server: MCPServer, ctx: Context) -> None:
    conn = ctx.conn

    @server.tool()
    @guarded
    def list_locations() -> dict[str, Any]:
        """Vis lagerets zoner (køleskab, fryser, skabe, lager osv.) med antal varer i hver.

        Brug den, når du skal vide, hvilke zoner der findes, før du lægger noget på lager eller
        flytter det."""
        return ok(locations=stock.list_locations(conn))

    @server.tool()
    @guarded
    def list_stock(location: str | None = None, category: str | None = None) -> dict[str, Any]:
        """Vis hvad der er på lager, evt. kun i én zone eller én kategori.

        Brug den til spørgsmål som "hvad har vi i fryseren?" (location="fryser") eller "hvad er
        der i køleskabet?". Varerne er sorteret efter zone og kortest holdbarhed. Mængder er
        estimater; `unconfirmed=true` betyder, at varen ikke er set længe."""
        return ok(items=stock.list_stock(conn, location=location, category=category))

    @server.tool()
    @guarded
    def search_stock(query: str, location: str | None = None) -> dict[str, Any]:
        """Søg efter en vare på lager ud fra navn, fx "har vi kokosmælk?" eller "hvor er smørret?".

        Matcher dele af ord, så "mælk" finder både letmælk og kokosmælk. Et tomt resultat betyder,
        at varen ikke er på lager."""
        return ok(items=stock.search_stock(conn, query, location=location))

    @server.tool()
    @guarded
    def get_expiring(days: int = 3, location: str | None = None) -> dict[str, Any]:
        """Vis varer, hvis holdbarhed udløber inden for `days` dage (standard 3), inkl. overskredne.

        Brug den til "hvad skal vi bruge snart?", madplanlægning og for at undgå madspild.
        `best_before_estimated=true` betyder, at datoen er et skøn."""
        return ok(items=stock.get_expiring(conn, days=days, location=location))

    @server.tool()
    @guarded
    def set_best_before(item_id: int, best_before: str, dry_run: bool = False) -> dict[str, Any]:
        """Ret en vares holdbarhedsdato, fx når et estimat skal erstattes med datoen på pakken.

        Datoen angives som ÅÅÅÅ-MM-DD; en tom værdi fjerner datoen. `dry_run=true` viser ændringen uden at gemme den."""
        return ok(**stock.set_best_before(conn, item_id, best_before, dry_run=dry_run))

    @server.tool()
    @guarded
    def add_stock(items: list[NewStockItem], dry_run: bool = False) -> dict[str, Any]:
        """Læg en eller flere varer på lager, fx "6 portioner bolognese i fryseren" eller indkøb.

        Ukendte varer oprettes automatisk. Sæt `label=true` for hjemmelavede portioner, så de får en
        kode (F-001), der kan skrives på bøtten. Svarer med status "ambiguous", hvis navnet passer
        på flere kendte varer: spørg så brugeren, hvilken der menes. Brug dry_run=true for at se
        resultatet uden at gemme."""
        payload = [i.model_dump(exclude_none=True) for i in items]
        return ok(**stock.add_stock(conn, payload, source=Source.MCP, dry_run=dry_run))

    @server.tool()
    @guarded
    def consume_stock(
        ref: str | int, amount: Quantity | str, location: str | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        """Registrér at noget er brugt eller spist, fx "vi har brugt 2 portioner bolognese".

        `ref` er varens navn, id eller label-kode (F-001). `amount` er et tal i varens enhed eller
        "halvt"/"half" eller "tomt"/"all"/"brugt". Ved flere varer af samme slags bruges den med
        kortest holdbarhed først. Ligger varen i flere zoner, svarer tool'et "ambiguous": angiv
        så `location`. `shortfall` > 0 betyder, at lageret havde mindre end angivet. Svaret indeholder
        en dansk `message`, hvis forbruget giver underskud eller bruger mængde reserveret til madplan."""
        return ok(**stock.consume_stock(conn, ref, amount, location=location, dry_run=dry_run))

    @server.tool()
    @guarded
    def adjust_stock(
        ref: str | int, quantity: Quantity, location: str | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        """Ret mængden efter en optælling, eller bekræft at varen stadig er der (send samme mængde).

        Brug den, når brugeren siger "der er kun 1 tilbage" eller "ja, den er der stadig". 0 betyder
        brugt op. `ref` er navn, id eller label-kode og skal pege på præcis én vare."""
        return ok(**stock.adjust_stock(conn, ref, quantity, location=location, dry_run=dry_run))

    @server.tool()
    @guarded
    def move_stock(
        ref: str | int,
        to_location: str,
        quantity: Quantity | None = None,
        location: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Flyt en vare til en anden zone, fx "tag 2 portioner bolognese op af fryseren".

        Med `quantity` flyttes kun en del, og varen deles i to. Holdbarheden justeres: nedfrosset
        holder ca. 90 dage, optøet ca. 2 dage. `location` er zonen, varen ligger i nu, hvis navnet
        findes flere steder."""
        return ok(**stock.move_stock(conn, ref, to_location, quantity=quantity, location=location, dry_run=dry_run))

    @server.tool()
    @guarded
    def discard_stock(
        ref: str | int,
        reason: str,
        amount: Quantity | str | None = None,
        location: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Kassér en vare, der er smidt ud (madspild), med en kort årsag, fx "mugnet" eller "for gammel".

        Uden `amount` kasseres hele varen. Brug consume_stock i stedet, hvis varen er spist eller
        brugt i madlavning."""
        return ok(**stock.discard_stock(conn, ref, reason=reason, amount=amount, location=location, dry_run=dry_run))
