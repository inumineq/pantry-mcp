"""REST /api/v1 og eksport: samme svarformat som tools, 409 ved tvetydighed, 400 ved PantryError."""

import csv
import io
import zipfile
from contextlib import asynccontextmanager

import httpx2

from pantry_mcp import auth, devices
from pantry_mcp.app import create_app
from pantry_mcp.services import meals
from pantry_mcp.services.stock import replay_quantity

BASE = "http://127.0.0.1:8000"
AUTH = {"Authorization": "Bearer test-token"}


@asynccontextmanager
async def running(settings):
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(transport=transport, base_url=BASE, headers=AUTH) as http:
            yield application, http


async def add(http, *items, dry_run=False):
    resp = await http.post("/api/v1/stock", json={"items": list(items), "dry_run": dry_run})
    assert resp.status_code == 200, resp.text
    return resp.json()


MILK = {"name": "Letmælk 1,5% øko.", "quantity": 2, "unit": "stk", "location": "køl", "best_before": "2026-12-09"}
BOLOGNESE = {"name": "Bolognese", "quantity": 6, "unit": "portion", "location": "fryser", "label": True}


async def test_requires_the_token(settings):
    async with running(settings) as (_, http):
        for path in ("/api/v1/locations", "/api/v1/stock", "/api/v1/events", "/api/v1/export"):
            assert (await http.get(path, headers={"Authorization": ""})).status_code == 401


async def test_locations_and_stock_reads(settings, frozen_now):
    async with running(settings) as (application, http):
        locations = (await http.get("/api/v1/locations")).json()
        assert locations["status"] == "ok"
        assert [loc["name"] for loc in locations["locations"]][:2] == ["Køleskab", "Fryser"]

        added = await add(http, MILK, BOLOGNESE)
        assert added["status"] == "ok" and added["dry_run"] is False
        bolognese_id = added["items"][1]["id"]
        assert added["items"][1]["label_code"] == "F-001"

        freezer = (await http.get("/api/v1/stock", params={"location": "fryser"})).json()
        assert [i["product"] for i in freezer["items"]] == ["Bolognese"]
        search = (await http.get("/api/v1/stock/search", params={"q": "mælk"})).json()
        assert [i["product"] for i in search["items"]] == ["Letmælk 1,5% øko."]
        expiring = (await http.get("/api/v1/stock/expiring", params={"days": 3})).json()
        assert [i["product"] for i in expiring["items"]] == ["Letmælk 1,5% øko."]
        one = (await http.get(f"/api/v1/stock/{bolognese_id}")).json()
        assert one["items"][0]["quantity"] == 6


async def test_dry_run_writes_nothing(settings, frozen_now):
    async with running(settings) as (application, http):
        preview = await add(http, MILK, dry_run=True)
        assert preview["dry_run"] is True and preview["items"][0]["quantity"] == 2
        assert (await http.get("/api/v1/stock")).json()["items"] == []
        assert application.state.conn.execute("SELECT COUNT(*) FROM stock_events").fetchone()[0] == 0


async def test_writes_go_through_services_and_the_event_log(settings, frozen_now):
    async with running(settings) as (application, http):
        item_id = (await add(http, BOLOGNESE))["items"][0]["id"]

        consumed = (await http.post("/api/v1/stock/consume", json={"ref": "F-001", "amount": 2})).json()
        assert consumed["status"] == "ok" and consumed["consumed"] == 2 and consumed["items"][0]["quantity"] == 4
        move = {"ref": item_id, "to_location": "køl", "quantity": 1}
        moved = (await http.post("/api/v1/stock/move", json=move)).json()
        assert [i["location"] for i in moved["items"]] == ["Fryser", "Køleskab"]
        adjusted = (await http.post("/api/v1/stock/adjust", json={"ref": item_id, "quantity": 2})).json()
        assert adjusted["items"][0]["quantity"] == 2
        discarded = (await http.post("/api/v1/stock/discard", json={"ref": item_id, "reason": "frostskadet"})).json()
        assert discarded["discarded"] == 2 and discarded["items"][0]["status"] == "discarded"

        conn = application.state.conn
        assert replay_quantity(conn, item_id) == 0
        sources = {(r["source"], r["actor"]) for r in conn.execute("SELECT source, actor FROM stock_events")}
        assert sources == {("app", "api")}


async def test_ambiguous_gives_409_and_pantry_error_400(settings, frozen_now):
    async with running(settings) as (application, http):
        await add(http, MILK, {**MILK, "location": "lager"})
        amb = await http.post("/api/v1/stock/consume", json={"ref": "Letmælk", "amount": 1})
        assert amb.status_code == 409
        assert amb.json()["status"] == "ambiguous" and len(amb.json()["candidates"]) == 2

        err = await http.post("/api/v1/stock", json={"items": [{**MILK, "location": "garage"}]})
        assert err.status_code == 400
        assert err.json()["status"] == "error" and "garage" in err.json()["message"].lower()
        assert (await http.get("/api/v1/stock/999")).status_code == 400
        assert (await http.post("/api/v1/stock/consume", json={"amount": 1})).status_code == 422


async def test_non_finite_numbers_are_a_validation_error_not_500(settings, frozen_now):
    async with running(settings) as (_, http):
        await add(http, MILK)
        consume = await http.post("/api/v1/stock/consume", json={"ref": "letmælk", "amount": "NaN"})
        assert consume.status_code == 400 and consume.json()["status"] == "error"
        json = {"Content-Type": "application/json"}
        for raw in ("NaN", "1e999"):
            adjust = await http.post("/api/v1/stock/adjust", headers=json,
                                     content=f'{{"ref": "letmælk", "quantity": {raw}}}')
            assert adjust.status_code == 422
        added = await http.post("/api/v1/stock", headers=json,
                                content='{"items": [{"name": "Mel", "quantity": 1e999, "location": "skab"}]}')
        assert added.status_code == 422


async def test_baseline_and_shopping_suggestions(settings, frozen_now):
    async with running(settings) as (application, http):
        await add(http, {**MILK, "quantity": 1})
        resp = await http.post("/api/v1/baseline", json={"action": "add", "name": "Letmælk 1,5% øko.",
                                                         "min_quantity": 3, "unit": "stk", "search_term": "letmælk"})
        assert resp.status_code == 200 and resp.json()["baseline"][0]["min_quantity"] == 3
        listed = (await http.get("/api/v1/baseline")).json()
        assert len(listed["baseline"]) == 1
        suggestions = (await http.get("/api/v1/shopping-suggestions")).json()["suggestions"]
        got = [(s["name"], s["missing"], s["search_term"]) for s in suggestions]
        assert got == [("Letmælk 1,5% øko.", 2, "letmælk")]
        dup = await http.post("/api/v1/baseline", json={"action": "add", "name": "Letmælk 1,5% øko.",
                                                        "min_quantity": 1, "unit": "stk"})
        assert dup.status_code == 400


async def test_pending_confirmations_and_confirm(settings, frozen_now):
    async with running(settings) as (application, http):
        await add(http, {"name": "Æg", "quantity": 10, "unit": "stk", "location": "køl"})
        plan = meals.register_meal_plan(application.state.conn, "Uge 49", [
            {"date": "2026-12-06", "name": "Shakshuka", "ingredients": [{"name": "Æg", "quantity": 6, "unit": "stk"}]},
        ])
        meal_id = plan["meals"][0]["id"]

        pending = (await http.get("/api/v1/pending")).json()
        assert pending["status"] == "ok" and len(pending["questions"]) == 1
        assert "shakshuka" in pending["questions"][0]["question"].lower()
        confirmed = await http.post("/api/v1/pending/confirm", json={"meal_id": meal_id})
        assert confirmed.status_code == 200 and confirmed.json()["status"] == "ok"
        assert (await http.get("/api/v1/pending")).json()["questions"] == []


async def test_confirm_correction_logs_the_rest_source_and_actor(settings, frozen_now):
    async with running(settings) as (application, http):
        egg_id = (await add(http, {"name": "Æg", "quantity": 10, "unit": "stk", "location": "køl"}))["items"][0]["id"]
        meals.register_meal_plan(application.state.conn, "Uge 49", [
            {"date": "2026-12-06", "name": "Shakshuka", "ingredients": [{"name": "Æg", "quantity": 6, "unit": "stk"}]},
        ])
        [question] = (await http.get("/api/v1/pending")).json()["questions"]
        resp = await http.post("/api/v1/pending/confirm",
                               json={"assumption_id": question["assumption_id"], "actual_quantity": 4})
        assert resp.status_code == 200, resp.text
        last = (await http.get("/api/v1/events", params={"stock_item_id": egg_id, "limit": 1})).json()["events"][0]
        assert (last["type"], last["delta"], last["source"], last["actor"]) == ("adjusted", 2, "app", "api")


async def test_event_log_filters_and_paginates(settings, frozen_now):
    async with running(settings) as (application, http):
        await add(http, MILK, BOLOGNESE)
        await http.post("/api/v1/stock/consume", json={"ref": "F-001", "amount": 1})
        await http.post("/api/v1/stock/consume", json={"ref": "F-001", "amount": 1})

        everything = (await http.get("/api/v1/events")).json()
        assert everything["total"] == 4 and len(everything["events"]) == 4
        assert everything["events"][0]["id"] > everything["events"][-1]["id"]  # nyeste først

        consumed = (await http.get("/api/v1/events", params={"type": "consumed", "limit": 1})).json()
        assert consumed["total"] == 2 and len(consumed["events"]) == 1
        page2 = (await http.get("/api/v1/events", params={"type": "consumed", "limit": 1, "offset": 1})).json()
        assert page2["events"][0]["id"] != consumed["events"][0]["id"]
        assert consumed["events"][0]["product"] == "Bolognese" and consumed["events"][0]["delta"] == -1

        item_id = everything["events"][-1]["stock_item_id"]
        by_item = (await http.get("/api/v1/events", params={"stock_item_id": item_id})).json()
        assert {e["stock_item_id"] for e in by_item["events"]} == {item_id}
        assert (await http.get("/api/v1/events", params={"since": "2027-01-01"})).json()["total"] == 0
        assert (await http.get("/api/v1/events", params={"type": "stjålet"})).status_code == 422


async def test_export_json_has_all_domain_tables_but_no_secrets(settings, frozen_now):
    async with running(settings) as (application, http):
        await add(http, MILK)
        application.state.conn.execute(
            "INSERT INTO oauth_clients (client_id, info_json, created_at) VALUES ('c', '{}', 'x')")
        auth.app_session_key(application.state.conn)
        devices.start_session(application.state.conn, "Telefon")
        resp = await http.get("/api/v1/export", params={"format": "json"})
        assert resp.status_code == 200
        assert "attachment" in resp.headers["content-disposition"]
        tables = resp.json()["tables"]
        for name in ("locations", "products", "stock_items", "stock_events", "baseline", "imports", "aliases",
                     "meal_plans", "meals", "meal_ingredients", "consumption_assumptions", "schema_version"):
            assert name in tables
        assert not [t for t in tables if t.startswith(("oauth_", "app_secret", "access_", "product_search", "sqlite_"))]
        assert tables["stock_items"][0]["quantity"] == 2
        assert len(tables["locations"]) == 4


async def test_export_csv_is_a_zip_with_one_file_per_table(settings, frozen_now):
    async with running(settings) as (application, http):
        await add(http, MILK)
        resp = await http.get("/api/v1/export", params={"format": "csv"})
        assert resp.status_code == 200 and resp.headers["content-type"] == "application/zip"
        archive = zipfile.ZipFile(io.BytesIO(resp.content))
        names = set(archive.namelist())
        assert {"stock_items.csv", "locations.csv", "stock_events.csv", "baseline.csv"} <= names
        assert not [n for n in names if n.startswith(("oauth_", "product_search"))]
        rows = list(csv.DictReader(io.StringIO(archive.read("stock_items.csv").decode())))
        assert rows[0]["quantity"] == "2.0" and rows[0]["unit"] == "stk"
        empty = archive.read("baseline.csv").decode().splitlines()
        assert empty[0].startswith("id,product_id,category") and len(empty) == 1
        assert (await http.get("/api/v1/export", params={"format": "xml"})).status_code == 422
