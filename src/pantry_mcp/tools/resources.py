"""Resources og prompts (WP5). Tynde: kald eksisterende services og form et kort svar.

Resources svarer med kompakt JSON. Det er samme form som tools' svar, så id'er og felter kan
bruges direkte i et efterfølgende tool-kald, og kun de felter, der er nyttige som kontekst, er med.
Alle resources kører `materialize_assumptions` først (direkte eller via
`get_pending_confirmations`), så passerede retter er trukket fra, før der svares.
"""

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from pantry_mcp.domain import LocationKind
from pantry_mcp.services import baseline, meals, stock
from pantry_mcp.tools import Context

EXPIRING_DAYS = 3   # "snart" i summary og expiring
EXPIRING_LIMIT = 20  # højst så mange varer i pantry://expiring
STOCKTAKE_LIMIT = 12  # højst så mange varer pr. zone i weekly_stocktake

# Zoner i optællingsrækkefølge: det letfordærvelige først.
_ZONE_ORDER = {LocationKind.FRIDGE: 0, LocationKind.FREEZER: 1, LocationKind.PANTRY: 2, LocationKind.STORAGE: 3}


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _item(v: dict[str, Any]) -> dict[str, Any]:
    """Kort visning af en vare til kontekst."""
    out = {"id": v["id"], "product": v["product"], "location": v["location"], "quantity": v["quantity"],
           "unit": v["unit"], "best_before": v["best_before"], "days_left": v["days_left"]}
    if v["best_before_estimated"]:
        out["estimated"] = True
    if v["unconfirmed"]:
        out["unconfirmed"] = True
    if v["label_code"]:
        out["label"] = v["label_code"]
    return out


def _amount(v: dict[str, Any]) -> str:
    return f"{v['quantity']:g} {v['unit']}"


def _days(n: int) -> str:
    if n < 0:
        return "overskredet"
    if n == 0:
        return "udløber i dag"
    return "1 dag" if n == 1 else f"{n} dage"


def summary(ctx: Context) -> dict[str, Any]:
    conn = ctx.conn
    pending = meals.get_pending_confirmations(conn)  # kører materialize_assumptions
    items = stock.list_stock(conn)
    return {
        "zones": [{"name": z["name"], "kind": z["kind"], "items": z["items"]} for z in stock.list_locations(conn)],
        "items": len(items),
        "expiring_soon": len(stock.get_expiring(conn, days=EXPIRING_DAYS)),
        "expiring_days": EXPIRING_DAYS,
        "below_baseline": len(baseline.get_shopping_suggestions(conn)),
        "unconfirmed": sum(1 for i in items if i["unconfirmed"]),
        "pending_confirmations": len(pending["questions"]) + pending["remaining"],
    }


def expiring(ctx: Context) -> dict[str, Any]:
    meals.materialize_assumptions(ctx.conn)
    rows = stock.get_expiring(ctx.conn, days=EXPIRING_DAYS)
    return {"days": EXPIRING_DAYS, "items": [_item(v) for v in rows[:EXPIRING_LIMIT]],
            "more": max(len(rows) - EXPIRING_LIMIT, 0)}


def pending(ctx: Context) -> dict[str, Any]:
    res = meals.get_pending_confirmations(ctx.conn)
    questions = [{"meal_id": q["meal_id"], "assumption_id": q["assumption_id"], "question": q["question"]}
                 for q in res["questions"]]
    return {"questions": questions, "remaining": res["remaining"]}


def _stocktake_order(v: dict[str, Any]) -> tuple:
    days = v["days_left"] if v["days_left"] is not None else 10_000
    return (not v["unconfirmed"], days, v["product"])


def stocktake_text(ctx: Context) -> str:
    conn = ctx.conn
    meals.materialize_assumptions(conn)
    zones = sorted(stock.list_locations(conn), key=lambda z: (_ZONE_ORDER.get(LocationKind(z["kind"]), 9),
                                                              z["sort_order"], z["id"]))
    lines = [
        "Lad os lave den ugentlige optælling. Den skal tage højst 5 minutter.",
        "",
        "Sådan gør du:",
        "- Tag én zone ad gangen i rækkefølgen nedenfor (det letfordærvelige først).",
        "- I hver zone: spørg kort om varerne i listen, ubekræftede og dem med kortest holdbarhed først.",
        "  Saml dem i ét spørgsmål pr. zone, fx \"Køleskab: er der stadig 1 l letmælk og 6 æg?\".",
        "- Svarer brugeren \"ja\", bekræfter du med adjust_stock og samme mængde. Ny mængde: adjust_stock med den.",
        "  Væk eller brugt op: adjust_stock med 0. Smidt ud: discard_stock med en kort årsag.",
        "- Nævner brugeren noget, der ikke er på listen, så læg det ind med add_stock.",
        "- Spring en zone over, hvis brugeren vil. Stop, når de 5 minutter er gået, og opsummér kort.",
        "",
    ]
    for z in zones:
        items = sorted(stock.list_stock(conn, location=z["id"]), key=_stocktake_order)
        if not items:
            continue
        lines.append(f"## {z['name']} ({len(items)} {'vare' if len(items) == 1 else 'varer'})")
        for v in items[:STOCKTAKE_LIMIT]:
            flags = ["ubekræftet"] if v["unconfirmed"] else []
            if v["days_left"] is not None and v["days_left"] <= 7:
                flags.append(_days(v["days_left"]))
            note = f" [{', '.join(flags)}]" if flags else ""
            lines.append(f"- {v['product']}: {_amount(v)} (id {v['id']}){note}")
        if len(items) > STOCKTAKE_LIMIT:
            lines.append(f"- … og {len(items) - STOCKTAKE_LIMIT} mere (spørg samlet: \"resten ser rigtigt ud?\")")
        lines.append("")
    if not any(line.startswith("## ") for line in lines):
        lines.append("Lageret er tomt. Spørg zone for zone, hvad der er, og læg det ind med add_stock.")
    return "\n".join(lines).rstrip() + "\n"


def plan_text(ctx: Context, days: int) -> str:
    conn = ctx.conn
    meals.materialize_assumptions(conn)
    soon = stock.get_expiring(conn, days=max(days, EXPIRING_DAYS))
    lines = [
        f"Lad os lave en madplan for de næste {days} dage ud fra det, vi har.",
        "",
        "Sådan gør du:",
        "- Byg retterne op om varerne, der snart udløber (listen nedenfor), så intet går til spilde.",
        "- Se resten af lageret med list_stock, og brug det, før der foreslås indkøb.",
        "- Spørg kort, hvis du ikke ved det: hvor mange spiser med, og er der noget, I ikke spiser?",
        "- Tjek hver ret med check_recipe, og vis, hvad der mangler.",
        "- Når brugeren har godkendt planen, så gem den med register_meal_plan (dato, navn og ingredienser med "
        "mængder). Det reserverer varerne.",
        "",
    ]
    if soon:
        lines.append(f"## Udløber inden for {max(days, EXPIRING_DAYS)} dage")
        for v in soon[:EXPIRING_LIMIT]:
            est = ", skøn" if v["best_before_estimated"] else ""
            lines.append(f"- {v['product']}: {_amount(v)} i {v['location']} ({_days(v['days_left'])}{est})")
    else:
        lines.append("Intet udløber snart. Tag udgangspunkt i list_stock.")
    return "\n".join(lines) + "\n"


def register(server: MCPServer, ctx: Context) -> None:
    @server.resource("pantry://summary", name="summary", mime_type="application/json",
                     description="Kort status: varer pr. zone, antal der snart udløber, under baseline, "
                                 "ubekræftede og ventende bekræftelser.")
    def summary_resource() -> str:
        return _json(summary(ctx))

    @server.resource("pantry://expiring", name="expiring", mime_type="application/json",
                     description=f"Varer, der udløber inden for {EXPIRING_DAYS} dage, inkl. overskredne. "
                                 "Kortest holdbarhed først.")
    def expiring_resource() -> str:
        return _json(expiring(ctx))

    @server.resource("pantry://pending", name="pending", mime_type="application/json",
                     description="De vigtigste spørgsmål om antaget forbrug fra madplanen (højst 3). "
                                 "Besvares med confirm_consumption.")
    def pending_resource() -> str:
        return _json(pending(ctx))

    @server.prompt(title="Ugentlig optælling",
                   description="Guidet optælling på 5 minutter, zone for zone. Ubekræftede og "
                               "letfordærvelige varer først; mængder rettes med adjust_stock.")
    def weekly_stocktake() -> str:
        return stocktake_text(ctx)

    @server.prompt(title="Madplan ud fra lageret",
                   description="Madplan bygget på det, der snart udløber, og det, der er på lager. "
                               "Gemmes med register_meal_plan, når den er godkendt.")
    def plan_from_pantry(days: int = 5) -> str:
        return plan_text(ctx, days)
