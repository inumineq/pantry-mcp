import pytest


async def call(server, name, **args):
    result = await server.call_tool(name, args)
    assert not result.is_error, result.content
    return result.structured_content


async def test_quantities_accept_a_decimal_comma_in_every_tool(server):
    added = await call(server, "add_stock", items=[{"name": "Hvedemel", "quantity": "2,5", "unit": "kg",
                                                    "location": "skab"}])
    assert added["items"][0]["quantity"] == 2.5
    imported = await call(server, "import_items", source="kvittering", external_ref="k-1", dry_run=False,
                          lines=[{"name": "Smør", "quantity": "1,5"}])
    assert imported["lines"][0]["quantity"] == 1.5
    checked = await call(server, "check_recipe", ingredients=[{"name": "hvedemel", "quantity": "0,5", "unit": "kg"}])
    assert [h["quantity"] for h in checked["have"]] == [0.5]
    adjusted = await call(server, "adjust_stock", ref="Hvedemel", quantity="1,25")
    assert adjusted["items"][0]["quantity"] == 1.25


@pytest.mark.parametrize("name, args, message", [
    ("add_stock", {"items": [{"name": "Smør", "quantity": "abc", "location": "køl"}]},
     "items[0].quantity skal være et tal"),
    ("add_stock", {"items": [{"name": "Smør", "quantity": -1, "location": "køl"}]},
     "items[0].quantity skal være større end 0"),
    ("add_stock", {"items": [{"name": "Smør", "quantity": 1}]}, "items[0].location mangler"),
    ("import_items", {"source": "kvittering", "external_ref": "k-2", "lines": [{"name": "Mel", "quantity": "x"}]},
     "lines[0].quantity skal være et tal"),
    ("confirm_consumption", {"assumption_id": 1, "actual_quantity": "lidt"}, "actual_quantity skal være et tal"),
    ("mark_meal", {"meal_id": 1, "status": "spist"}, "status skal være 'planned', 'cooked' eller 'skipped'"),
    ("get_expiring", {"days": 10**9}, "for stort"),
])
async def test_bad_arguments_give_a_danish_error_instead_of_a_pydantic_error(server, name, args, message):
    result = await call(server, name, **args)
    assert result["status"] == "error"
    assert message in result["message"]


async def test_tool_schemas_still_describe_the_typed_arguments(server):
    tools = {t.name: t.input_schema for t in await server.list_tools()}
    quantity = tools["add_stock"]["$defs"]["NewStockItem"]["properties"]["quantity"]
    assert quantity["type"] == "number" and quantity["exclusiveMinimum"] == 0
    assert tools["add_stock"]["required"] == ["items"]
    assert tools["get_expiring"]["properties"]["days"]["type"] == "integer"
