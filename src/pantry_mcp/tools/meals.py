"""Opskrift- og madplan-tools (WP4). Tynde: kald `services.recipes` og `services.meals`, pak med `ok`.

Hvert tool kører først `materialize_assumptions`, så lageret har trukket passerede retter fra, før
der svares. Det er bogføring af noget, der allerede er sket, og gemmes også ved `dry_run`.
"""

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from pantry_mcp.domain import MAX_QUESTIONS, ok
from pantry_mcp.services import meals as meal_plan
from pantry_mcp.services import recipes
from pantry_mcp.tools import Context, PositiveQuantity, Quantity, guarded


class Ingredient(BaseModel):
    name: str = Field(description='Ingrediensen, fx "æg", "kokosmælk" eller "hakket oksekød".')
    quantity: PositiveQuantity | None = Field(None, description="Mængde, fx 6 eller 400. Udelad, hvis ukendt.")
    unit: str | None = Field(None, description='Enhed, fx "stk", "g", "kg", "ml", "dl", "l". Standard: stk.')


class PlannedMeal(BaseModel):
    date: str = Field(description="Dato ÅÅÅÅ-MM-DD.")
    name: str = Field(description='Rettens navn, fx "Shakshuka".')
    recipe_ref: str | None = Field(None, description="Valgfri henvisning til opskriften (URL eller id).")
    ingredients: list[Ingredient] = Field(default_factory=list, description="Ingredienserne med mængder.")


def _dump(items: list[BaseModel]) -> list[dict[str, Any]]:
    return [i.model_dump() for i in items]


def register(server: MCPServer, ctx: Context) -> None:
    conn = ctx.conn

    @server.tool()
    @guarded
    def check_recipe(ingredients: list[Ingredient]) -> dict[str, Any]:
        """Tjek en opskrift mod lageret: hvad har vi (`have`), hvad har vi for lidt af (`partial`, med
        `missing`), og hvad mangler helt (`missing`).

        Brug den, når brugeren spørger "kan vi lave X?", vælger mellem opskrifter eller laver
        indkøbsliste. Der regnes med ledig mængde (reservationer fra madplanen er trukket fra).
        g/kg og ml/dl/l omregnes; ellers sammenlignes antal, og `uncertain=true` markerer det.
        Salt, peber, olie og vand antages at være der."""
        meal_plan.materialize_assumptions(conn)
        return ok(**recipes.check_recipe(conn, _dump(ingredients)))

    @server.tool()
    @guarded
    def consume_recipe(ingredients: list[Ingredient], dry_run: bool = True) -> dict[str, Any]:
        """Træk en opskrifts ingredienser fra lageret, når brugeren har lavet mad uden for madplanen.

        Standard er dry_run=true: vis først, hvad der trækkes fra, og kald igen med dry_run=false,
        når brugeren har sagt ja. Salt, peber, olie og vand springes over. `shortfall` > 0 betyder,
        at lageret havde mindre end opskriften. Er retten på madplanen, så brug mark_meal i stedet."""
        meal_plan.materialize_assumptions(conn)
        return ok(**recipes.consume_recipe(conn, _dump(ingredients), dry_run=dry_run))

    @server.tool()
    @guarded
    def register_meal_plan(title: str, meals: list[PlannedMeal], dry_run: bool = False) -> dict[str, Any]:
        """Gem en madplan (fx ugens aftensmad) og reservér varerne på lager til retterne.

        Brug den, når I er blevet enige om en madplan i samtalen. Hver ret har dato, navn og
        ingredienser med mængder. Svaret viser pr. ret, hvad der mangler (`missing`): brug det til
        indkøbslisten. Når en ret er passeret, antager Pantry, at den blev lavet, trækker varerne fra
        og spørger bagefter via get_pending_confirmations. Et nyt kald med samme titel og datoer
        gemmer intet, men svarer med den gemte plan og `already_registered=true`."""
        meal_plan.materialize_assumptions(conn)
        return ok(**meal_plan.register_meal_plan(conn, title, _dump(meals), dry_run=dry_run))

    @server.tool()
    @guarded
    def get_pending_confirmations(limit: int = MAX_QUESTIONS) -> dict[str, Any]:
        """Hent de vigtigste spørgsmål om antaget forbrug fra madplanen (højst 3), hvert med en færdig
        formulering som "Du lavede shakshuka i tirsdags. Planen siger 6 æg. Hvor mange brugte du?".

        Tjek get_pending_confirmations, når samtalen handler om mad, madplan, indkøb eller lageret,
        og stil spørgsmålene kort og naturligt. Svar med confirm_consumption. Dyre og letfordærvelige
        varer kommer først; der spørges aldrig om salt, olie og lignende. Ubesvarede antagelser
        bekræftes automatisk 7 dage efter, at spørgsmålet først blev vist."""
        return ok(**meal_plan.get_pending_confirmations(conn, limit))

    @server.tool()
    @guarded
    def confirm_consumption(
        assumption_id: int | None = None,
        meal_id: int | None = None,
        actual_quantity: Quantity | None = None,
        remaining_quantity: Quantity | None = None,
        rejected: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Besvar et spørgsmål fra get_pending_confirmations.

        - Brugeren siger "ja" eller "det passer": send `meal_id`. Det bekræfter alle antagelser for retten.
        - "Jeg brugte 4": send spørgsmålets `assumption_id` og `actual_quantity=4` (spørgsmålets enhed).
        - "Der er 2 tilbage": send `assumption_id` og `remaining_quantity=2`.
        - "Det brugte vi ikke": send `assumption_id` og `rejected=true`; varen lægges tilbage.
        Blev hele retten ikke lavet, så brug mark_meal med status "skipped" i stedet."""
        meal_plan.materialize_assumptions(conn)
        return ok(**meal_plan.confirm_consumption(
            conn, assumption_id=assumption_id, meal_id=meal_id, actual_quantity=actual_quantity,
            remaining_quantity=remaining_quantity, rejected=rejected, dry_run=dry_run))

    @server.tool()
    @guarded
    def mark_meal(meal_id: int, status: Literal["planned", "cooked", "skipped"],
                  dry_run: bool = False) -> dict[str, Any]:
        """Sæt status på en ret fra madplanen.

        - "skipped": retten blev ikke lavet (fx "vi fik pizza i stedet"). Reservationen frigives, og
          det, der var antaget brugt, lægges tilbage på lageret.
        - "cooked": retten er lavet nu (fx tidligere end planlagt). Varerne trækkes fra som antagelser,
          der kan rettes bagefter.
        - "planned": tilbage på planen; varerne reserveres igen."""
        meal_plan.materialize_assumptions(conn)
        return ok(**meal_plan.mark_meal(conn, meal_id, status, dry_run=dry_run))
