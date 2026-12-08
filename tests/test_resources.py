import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from pantry_mcp import clock
from pantry_mcp.domain import MAX_QUESTIONS
from pantry_mcp.services import baseline, meals, stock

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
SKILLS = sorted(PLUGIN.glob("skills/*/SKILL.md"))

HANDLEMCP_TOOLS = {"get_orders", "get_order", "compare_basket", "set_cart_quantities", "add_recipe_to_cart"}
HANDLEMCP_FIELDS = {"delivery_start", "placed_at", "status", "line_total"}
BANKMCP_TOOLS = {"get_transactions"}
RESPONSE_FIELDS = {"missing", "location"}
RESPONSE_STATUSES = {"ambiguous", "new"}


def add(conn, name, quantity, location, **extra):
    return stock.add_stock(conn, [{"name": name, "quantity": quantity, "location": location, **extra}],
                           source="mcp")["items"][0]


async def read(server, uri):
    contents = list(await server.read_resource(uri))
    assert contents[0].mime_type == "application/json"
    return json.loads(contents[0].content)


async def prompt_text(server, name, args=None):
    result = await server.get_prompt(name, args)
    return "\n".join(m.content.text for m in result.messages)


def passed_meals(conn, n_meals):
    """Planlæg `n_meals` retter i går, hver med sit eget produkt, så de giver hvert sit spørgsmål."""
    dishes = []
    for i in range(n_meals):
        add(conn, f"Vare {i}", 10, "køl", best_before="2026-12-20")
        dishes.append({"date": "2026-12-06", "name": f"Ret {i}", "ingredients": [{"name": f"Vare {i}", "quantity": 2}]})
    meals.register_meal_plan(conn, "Plan", dishes)


@pytest.fixture
def stocked(conn):
    milk = add(conn, "Letmælk", 1, "køl", unit="l", best_before="2026-12-08")
    add(conn, "Bolognese", 6, "fryser", unit="portion", best_before="2027-03-01")
    add(conn, "Pasta", 500, "skab", unit="g", best_before="2027-06-01")
    baseline.manage_baseline(conn, "add", name="Æg", min_quantity=10, unit="stk")
    return {"milk": milk}


# --- resources -----------------------------------------------------------------


async def test_resources_are_listed(server):
    uris = {str(r.uri) for r in await server.list_resources()}
    assert uris == {"pantry://summary", "pantry://expiring", "pantry://pending"}


async def test_resources_on_empty_pantry(server):
    summary = await read(server, "pantry://summary")
    assert summary["items"] == 0
    assert all(z["items"] == 0 for z in summary["zones"])
    assert (summary["expiring_soon"], summary["below_baseline"], summary["unconfirmed"],
            summary["pending_confirmations"]) == (0, 0, 0, 0)
    assert await read(server, "pantry://expiring") == {"days": 3, "items": [], "more": 0}
    assert await read(server, "pantry://pending") == {"questions": [], "remaining": 0}


async def test_summary_on_stocked_pantry(server, conn, stocked, frozen_now):
    summary = await read(server, "pantry://summary")
    zones = {z["kind"]: z["items"] for z in summary["zones"]}
    assert (zones["fridge"], zones["freezer"], zones["pantry"]) == (1, 1, 1)
    assert summary["items"] == 3
    assert summary["expiring_soon"] == 1  # kun mælken
    assert summary["below_baseline"] == 1  # ingen æg
    assert summary["unconfirmed"] == 0


async def test_summary_counts_unconfirmed(server, stocked, frozen_now):
    frozen_now(datetime(2027, 1, 1, 12, 0, tzinfo=clock.TZ))  # køleskabets vindue (14 dage) er passeret
    summary = await read(server, "pantry://summary")
    assert summary["unconfirmed"] == 1


async def test_summary_does_not_start_pending_confirmation_timer(server, conn):
    passed_meals(conn, 1)
    await read(server, "pantry://summary")
    asked_at = conn.execute("SELECT asked_at FROM consumption_assumptions").fetchone()[0]
    assert asked_at is None


async def test_storage_items_without_shelf_life_do_not_expire(server):
    result = await server.call_tool("add_stock", {"items": [{"name": "Toiletpapir", "quantity": 1,
                                                               "unit": "pakke", "location": "lager",
                                                               "category": "Husholdning"}]})
    assert not result.is_error
    assert result.structured_content["items"][0]["best_before"] is None


async def test_expiring_is_short_and_actionable(server, stocked):
    data = await read(server, "pantry://expiring")
    assert [i["product"] for i in data["items"]] == ["Letmælk"]
    item = data["items"][0]
    assert item["id"] == stocked["milk"]["id"]
    assert set(item) <= {"id", "product", "location", "quantity", "unit", "best_before", "days_left",
                         "estimated", "unconfirmed", "label"}


async def test_pending_materializes_and_is_capped(server, conn):
    passed_meals(conn, 5)
    assert conn.execute("SELECT COUNT(*) FROM consumption_assumptions").fetchone()[0] == 0
    data = await read(server, "pantry://pending")
    assert conn.execute("SELECT COUNT(*) FROM consumption_assumptions").fetchone()[0] == 5  # materialiseret
    assert len(data["questions"]) == MAX_QUESTIONS
    assert data["remaining"] == 2
    q = data["questions"][0]
    assert set(q) == {"meal_id", "assumption_id", "question"}
    assert q["question"].startswith("Du lavede ret")
    summary = await read(server, "pantry://summary")
    assert summary["pending_confirmations"] == 5


async def test_expiring_reflects_passed_meals(server, conn):
    add(conn, "Fløde", 2, "køl", unit="stk", best_before="2026-12-08")
    meals.register_meal_plan(conn, "Plan", [{"date": "2026-12-06", "name": "Pasta", "ingredients": [
        {"name": "fløde", "quantity": 2}]}])
    data = await read(server, "pantry://expiring")
    assert data["items"] == []  # retten er antaget lavet, og fløden er brugt


# --- prompts -------------------------------------------------------------------


async def tool_names(server):
    return {t.name for t in await server.list_tools()}


async def test_prompts_are_listed_with_danish_descriptions(server):
    prompts = {p.name: p for p in await server.list_prompts()}
    assert set(prompts) == {"weekly_stocktake", "plan_from_pantry"}
    assert "zone for zone" in prompts["weekly_stocktake"].description
    assert "register_meal_plan" in prompts["plan_from_pantry"].description


async def test_weekly_stocktake_orders_perishable_and_unconfirmed_first(server, conn, stocked, frozen_now):
    add(conn, "Smør", 1, "køl", best_before="2027-02-01")
    frozen_now(datetime(2026, 12, 22, 12, 0, tzinfo=clock.TZ))  # 15 dage: køleskabets vindue er passeret
    stock.adjust_stock(conn, "Letmælk", 1)  # mælken bekræftet nu, smørret er ubekræftet
    text = await prompt_text(server, "weekly_stocktake")
    assert "adjust_stock" in text and "5 minutter" in text
    assert text.index("## Køleskab") < text.index("## Fryser") < text.index("## Skab")
    assert text.index("Smør") < text.index("Letmælk")  # ubekræftet før bekræftet
    assert "ubekræftet" in text


async def test_weekly_stocktake_on_empty_pantry(server):
    text = await prompt_text(server, "weekly_stocktake")
    assert "Lageret er tomt" in text and "add_stock" in text


async def test_plan_from_pantry_uses_expiring_and_ends_with_register(server, stocked):
    text = await prompt_text(server, "plan_from_pantry", {"days": "4"})
    assert "4 dage" in text
    assert "Letmælk" in text and "Pasta" not in text
    assert "register_meal_plan" in text and "check_recipe" in text


async def test_prompts_only_name_real_tools(server, stocked):
    tools = await tool_names(server)
    for text in (await prompt_text(server, "weekly_stocktake"), await prompt_text(server, "plan_from_pantry")):
        named = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", text))
        assert named and named <= tools, named - tools


# --- plugin og skill -------------------------------------------------------------


def _schema_properties(schema, out):
    if isinstance(schema, dict):
        out.update((schema.get("properties") or {}).keys())
        for value in schema.values():
            _schema_properties(value, out)
    elif isinstance(schema, list):
        for value in schema:
            _schema_properties(value, out)
    return out


def test_plugin_manifest_and_mcp_config():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == "pantry"
    assert manifest["description"]
    mcp = json.loads((PLUGIN / ".mcp.json").read_text())
    assert mcp["mcpServers"]["pantry"] == {"command": "uvx", "args": ["pantry-mcp"]}


def test_marketplace_lists_the_plugin_under_its_manifest_name_and_folder():
    """Claude Code installerer `<navn>@pantry-mcp` og finder pluginet ud fra `source` i forhold til repoets rod."""
    marketplace = json.loads((PLUGIN.parent / ".claude-plugin" / "marketplace.json").read_text())
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    [entry] = marketplace["plugins"]
    assert marketplace["name"] == "pantry-mcp"
    assert entry["name"] == manifest["name"]
    assert (PLUGIN.parent / entry["source"]).resolve() == PLUGIN.resolve()


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_skill_frontmatter(skill):
    text = skill.read_text()
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert match, "SKILL.md mangler frontmatter"
    fields = dict(line.split(": ", 1) for line in match.group(1).splitlines())
    assert fields["name"] == skill.parent.name
    assert len(fields["description"]) > 50


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
async def test_skill_names_only_existing_tools(server, skill):
    """Alle backtick-navne i en skill skal være Pantry-tools, -prompts, -argumenter eller kendte eksterne navne.

    Omdøbes eller fjernes et Pantry-tool, fejler testen, i stedet for at skillen går i stykker stille."""
    tools = await server.list_tools()
    names = {t.name for t in tools}
    params = set()
    for t in tools:
        _schema_properties(t.input_schema, params)
    prompts = {p.name for p in await server.list_prompts()}
    known = names | prompts | params | RESPONSE_FIELDS | RESPONSE_STATUSES
    known |= HANDLEMCP_TOOLS | HANDLEMCP_FIELDS | BANKMCP_TOOLS
    body = skill.read_text().split("---", 2)[2]
    named = set(re.findall(r"`([a-z][a-z0-9_]*)`", body))
    assert named - known == set()
    assert not (HANDLEMCP_TOOLS | BANKMCP_TOOLS) & names, "eksterne navne kolliderer med Pantry-tools"
    resources = {str(r.uri) for r in await server.list_resources()}
    assert set(re.findall(r"`(pantry://[a-z]+)`", body)) <= resources


def test_pantry_flow_covers_the_core_tools():
    body = (PLUGIN / "skills" / "pantry-flow" / "SKILL.md").read_text().split("---", 2)[2]
    named = set(re.findall(r"`([a-z][a-z0-9_]*)`", body))
    core = {"get_pending_confirmations", "confirm_consumption", "register_meal_plan", "adjust_stock", "add_stock",
            "import_items", "get_shopping_suggestions", "check_recipe", "weekly_stocktake", "plan_from_pantry"}
    assert core <= named
