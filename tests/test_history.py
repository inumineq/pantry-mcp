from datetime import datetime, timedelta

from pantry_mcp import clock
from pantry_mcp.services import history, stock

MONDAY = datetime(2026, 12, 7, 12, 0, tzinfo=clock.TZ)


def fill(conn, frozen_now):
    added = stock.add_stock(conn, [
        {"name": "Letmælk", "quantity": 2, "location": "køl"},
        {"name": "Bolognese", "quantity": 6, "unit": "portion", "location": "fryser", "label": True},
    ], source="mcp")["items"]
    stock.consume_stock(conn, "F-001", 1, source="dashboard", actor="api")
    stock.discard_stock(conn, added[0]["id"], reason="Udløbet", amount=1)
    frozen_now(MONDAY + timedelta(days=40))
    stock.discard_stock(conn, added[0]["id"], reason="Blev dårlig")
    return {i["product"]: i["id"] for i in added}


def test_list_events_newest_first_with_total_and_meta(conn, frozen_now):
    ids = fill(conn, frozen_now)
    res = history.list_events(conn)
    assert (res["total"], res["limit"], res["offset"]) == (5, 100, 0)
    assert [e["id"] for e in res["events"]] == sorted((e["id"] for e in res["events"]), reverse=True)
    newest = res["events"][0]
    assert (newest["product"], newest["type"], newest["reason"], newest["location"]) == (
        "Letmælk", "discarded", "Blev dårlig", "Køleskab")
    assert newest["meta"] == {"status": "discarded"}
    assert "meta_json" not in newest
    assert history.list_events(conn, stock_item_id=ids["Bolognese"])["total"] == 2


def test_list_events_filters_and_paginates(conn, frozen_now):
    ids = fill(conn, frozen_now)
    assert history.list_events(conn, type="discarded")["total"] == 2
    assert history.list_events(conn, source="dashboard")["events"][0]["actor"] == "api"
    product_id = stock.stock_view(conn, ids["Letmælk"])["product_id"]
    assert history.list_events(conn, product_id=product_id)["total"] == 3
    assert history.list_events(conn, since="2027-01-01")["total"] == 1
    assert history.list_events(conn, until="2027-01-01")["total"] == 4
    first = history.list_events(conn, limit=2)
    second = history.list_events(conn, limit=2, offset=2)
    assert len(first["events"]) == 2 and first["total"] == 5
    assert not {e["id"] for e in first["events"]} & {e["id"] for e in second["events"]}


def test_waste_by_month_counts_discards_newest_month_first(conn, frozen_now):
    fill(conn, frozen_now)
    assert history.waste_by_month(conn) == [
        {"month": "2027-01", "events": 1, "products": "Letmælk"},
        {"month": "2026-12", "events": 1, "products": "Letmælk"},
    ]
    assert len(history.waste_by_month(conn, months=1)) == 1
