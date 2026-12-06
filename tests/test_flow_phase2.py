"""Acceptkriteriet for fase 2 som ét forløb gennem MCP-tools.

En levering går ind, en madplan fører til bekræftelsesspørgsmål bagefter, og indkøbsforslag
kommer ud af baseline. Alle data er generiske.
"""

from datetime import datetime

from pantry_mcp import clock
from pantry_mcp.services.stock import replay_quantity

ORDER = [
    {"name": "Æg str. M/L øko.", "quantity": 10, "unit": "stk", "product_ref": "2001", "category": "Mejeri"},
    {"name": "Kokosmælk 17-19% øko.", "quantity": 3, "unit": "stk", "product_ref": "2002", "category": "Kolonial"},
    {"name": "Letmælk 1,5% øko.", "quantity": 1, "unit": "stk", "product_ref": "2003", "category": "Mejeri"},
    {"name": "Tandpasta", "quantity": 1, "product_ref": "2004", "skip": True},
]


async def call(server, tool, **args):
    result = await server.call_tool(tool, args)
    assert not result.is_error, result.content
    return result.structured_content


async def egg_quantity(server):
    res = await call(server, "search_stock", query="æg")
    return sum(i["quantity"] for i in res["items"] if i["product"].startswith("Æg"))


async def test_delivery_meal_plan_questions_and_shopping(server, conn, frozen_now):
    # 1. Levering: forslag først, intet skrives.
    preview = await call(server, "import_items", source="shop:test", external_ref="order-1", lines=ORDER)
    assert preview["status"] == "ok" and preview["dry_run"] is True
    zones = {line["product"]: line["location"] for line in preview["lines"] if line["status"] != "skipped"}
    assert zones["Æg str. M/L øko."] == "Køleskab"
    assert zones["Kokosmælk 17-19% øko."] == "Skab over komfur"
    assert await egg_quantity(server) == 0

    # 2. Brugeren bekræfter. Samme ordre kan ikke importeres to gange.
    done = await call(server, "import_items", source="shop:test", external_ref="order-1", lines=ORDER, dry_run=False)
    assert done["status"] == "ok"
    assert await egg_quantity(server) == 10
    again = await call(server, "import_items", source="shop:test", external_ref="order-1", lines=ORDER, dry_run=False)
    assert again["status"] == "error"

    # 3. Næste levering (forslag) med samme produkt-id genkendes direkte, selv med et andet navn.
    repeat = await call(server, "import_items", source="shop:test", external_ref="order-2",
                        lines=[{"name": "Økologiske æg", "quantity": 1, "unit": "stk", "product_ref": "2001"}])
    assert repeat["lines"][0]["status"] == "matched"
    assert repeat["lines"][0]["product"] == "Æg str. M/L øko."

    # 4. Madplan: shakshuka i morgen med 6 æg. Æggene reserveres.
    plan = await call(server, "register_meal_plan", title="Ugens aftensmad", meals=[
        {"date": "2026-12-08", "name": "Shakshuka",
         "ingredients": [{"name": "æg", "quantity": 6, "unit": "stk"},
                         {"name": "salt", "quantity": 1, "unit": "tsk"}]},
    ])
    assert plan["status"] == "ok"
    eggs = [i for i in (await call(server, "search_stock", query="æg"))["items"] if i["product"].startswith("Æg")]
    assert sum(i["reserved"] for i in eggs) == 6
    assert sum(i["available"] for i in eggs) == 4  # 10 æg på lager, 6 reserveret

    # 5. Dagen efter retten: Pantry har antaget forbruget og spørger kort, uden at nævne salt.
    frozen_now(datetime(2026, 12, 9, 9, 0, tzinfo=clock.TZ))
    pending = await call(server, "get_pending_confirmations")
    questions = pending["questions"]
    assert 1 <= len(questions) <= 3
    assert all("salt" not in q["question"].lower() for q in questions)
    egg_q = next(q for q in questions if "æg" in q["question"].lower())
    assert "shakshuka" in egg_q["question"].lower() and "i går" in egg_q["question"]
    assert await egg_quantity(server) == 4  # 10 − 6 antaget

    # 6. "Jeg brugte kun 4." Lageret rettes, og spørgsmålet forsvinder.
    await call(server, "confirm_consumption", assumption_id=egg_q["assumption_ids"][0], actual_quantity=4)
    assert await egg_quantity(server) == 6  # 10 − 4 faktisk brugt
    assert not any("æg" in q["question"].lower()
                   for q in (await call(server, "get_pending_confirmations"))["questions"])

    # 7. Indkøb: baseline siger mindst 2 letmælk, vi har 1.
    await call(server, "manage_baseline", action="add", name="Letmælk 1,5% øko.", min_quantity=2, unit="stk",
               search_term="letmælk øko")
    suggestions = (await call(server, "get_shopping_suggestions"))["suggestions"]
    milk = next(s for s in suggestions if s["name"] == "Letmælk 1,5% øko.")
    assert milk["missing"] == 1 and milk["search_term"] == "letmælk øko"

    # Loggen kan altid genskabe beholdningen.
    for (item_id,) in conn.execute("SELECT id FROM stock_items"):
        quantity = conn.execute("SELECT quantity FROM stock_items WHERE id = ?", (item_id,)).fetchone()[0]
        assert replay_quantity(conn, item_id) == quantity
