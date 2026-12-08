import dataclasses
import re
from datetime import timedelta

import httpx2
import pytest
from fastapi.testclient import TestClient

from pantry_mcp import auth, clock, webapp
from pantry_mcp.app import UnsafeConfig, check_settings, create_app
from pantry_mcp.config import PasswordHash
from pantry_mcp.services import baseline, meals, stock

BASE = "http://127.0.0.1:8000"
AUTH = {"Authorization": "Bearer test-token"}
SAME = {**AUTH, "Origin": BASE}


@pytest.fixture
def make_client(settings, frozen_now):
    """`make_client(**overrides)` giver en TestClient med kørende lifespan mod en app med de indstillinger."""
    clients = []

    def make(**overrides) -> TestClient:
        client = TestClient(create_app(dataclasses.replace(settings, **overrides)), base_url=BASE)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


def conn_of(client):
    return client.app.state.conn


def fill(conn):
    """Et lille lager: bolognese i fryseren, mælk i køleskabet, en baseline og en spist ret i går."""
    today = clock.today()
    added = stock.add_stock(conn, [
        {"name": "Bolognese", "quantity": 6, "unit": "portion", "location": "Fryser", "category": "Færdigretter",
         "label": True},
        {"name": "Letmælk", "quantity": 1, "unit": "l", "location": "Køleskab", "category": "Mejeri",
         "best_before": (today + timedelta(days=1)).isoformat()},
        {"name": "Yoghurt", "quantity": 1, "location": "Køleskab", "category": "Mejeri",
         "best_before": (today - timedelta(days=2)).isoformat()},
        {"name": "Hakkede tomater", "quantity": 2, "unit": "dåse", "location": "Skab", "category": "Kolonial"},
    ], source="mcp")["items"]
    baseline.manage_baseline(conn, "add", name="Hakkede tomater", min_quantity=4, unit="dåse")
    meals.register_meal_plan(conn, "Uge", [{"date": (today - timedelta(days=1)).isoformat(), "name": "Pasta",
                                            "ingredients": [{"name": "Letmælk", "quantity": 0.5, "unit": "l"}]}])
    return {i["product"]: i for i in added}


def events(conn, item_id):
    return conn.execute("SELECT type, delta, source, reason FROM stock_events WHERE stock_item_id = ? ORDER BY id",
                        (item_id,)).fetchall()


VIEWS = ["/app/", "/app/zone/2", "/app/tilfoej", "/app/indkoeb", "/app/bekraeft",
         "/app/optaelling", "/app/optaelling/2", "/app/historik", "/app/velkommen",
         "/app/udpak", "/app/udpak/vare", "/app/udpak/faerdig"]


@pytest.mark.parametrize("path", VIEWS)
def test_every_view_renders_with_an_empty_store(client, path):
    resp = client.get(path, headers=AUTH)
    assert resp.status_code == 200
    assert "<html lang=\"da\">" in resp.text
    assert resp.headers["x-frame-options"] == "DENY"


@pytest.mark.parametrize("path", VIEWS)
def test_every_view_renders_with_a_filled_store(client, path):
    fill(conn_of(client))
    resp = client.get(path, headers=AUTH)
    assert resp.status_code == 200
    assert "Fejl" not in resp.text


def test_overview_shows_zone_counts_use_soon_and_shortage(client):
    fill(conn_of(client))
    text = client.get("/app/", headers=AUTH).text
    assert text.index("Brug snart") < text.index("Fryser")
    assert "Yoghurt" in text and "Letmælk" in text  # udløbet og under 3 dage
    assert "Bolognese" not in text.split("Zoner")[0]
    assert "1 på indkøbslisten" in text


def test_zone_groups_by_category_with_colour_codes(client):
    fill(conn_of(client))
    text = client.get("/app/zone/1", headers=AUTH).text
    assert "<h2>Mejeri</h2>" in text
    assert "state-soon" in text and "Udløber i morgen" in text
    assert "state-expired" in text


def test_an_estimated_best_before_can_be_corrected(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Letmælk", "quantity": 1, "location": "køl"}], source="app")["items"][0]
    page = client.get(f"/app/vare/{item['id']}", headers=AUTH).text
    assert "Datoen er et estimat" in page
    response = client.post(f"/app/vare/{item['id']}/dato", data={"best_before": "2026-12-11"}, headers=SAME,
                           follow_redirects=False)
    assert response.status_code == 303, response.text
    updated = stock.stock_view(conn, item["id"])
    assert (updated["best_before"], updated["best_before_estimated"]) == ("2026-12-11", False)


def test_clear_date_button_removes_date_through_http_route(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Vare med dato", "quantity": 1, "location": "køl",
                                   "best_before": "2026-12-20"}], source="app")["items"][0]
    response = client.post(f"/app/vare/{item['id']}/dato",
                           data={"best_before": "2026-12-20", "clear_date": "1"}, headers=SAME,
                           follow_redirects=False)
    assert response.status_code == 303, response.text
    assert stock.stock_view(conn, item["id"])["best_before"] is None


@pytest.mark.parametrize("item,expected", [
    ({"days_left": -1, "best_before": "2026-12-06", "best_before_estimated": False, "unconfirmed": True}, "expired"),
    ({"days_left": 2, "best_before": "2026-12-09", "best_before_estimated": True, "unconfirmed": False}, "soon"),
    ({"days_left": 3, "best_before": "2026-12-10", "best_before_estimated": False, "unconfirmed": True},
     "unconfirmed"),
    ({"days_left": None, "best_before": None, "best_before_estimated": False, "unconfirmed": False}, "ok"),
])
def test_freshness_colours(item, expected):
    item = {"last_confirmed_at": "2026-09-01T12:00:00+02:00", **item}
    assert webapp.freshness(item)["state"] == expected


# --- acceptkriteriet: se fryseren og marker en vare som brugt ----------------------------------


def test_used_on_a_freezer_item_draws_it_and_logs_source_app(client):
    items = fill(conn_of(client))
    bolognese = items["Bolognese"]
    page = client.get("/app/zone/2", headers=AUTH).text
    assert "Bolognese" in page and "6 portion" in page

    resp = client.post(f"/app/vare/{bolognese['id']}/brugt", headers={**SAME, "HX-Request": "true"})
    assert resp.status_code == 200
    assert "Markeret som brugt" in resp.text

    conn = conn_of(client)
    after = stock.stock_view(conn, bolognese["id"])
    assert (after["quantity"], after["status"]) == (0.0, "consumed")
    last = events(conn, bolognese["id"])[-1]
    assert (last["type"], last["delta"], last["source"]) == ("consumed", -6.0, "app")
    assert stock.replay_quantity(conn, bolognese["id"]) == 0.0
    assert "Bolognese" not in client.get("/app/zone/2", headers=AUTH).text


def test_used_warns_when_it_takes_reserved_stock(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Oksekød", "quantity": 1, "unit": "pakke", "location": "køl"}],
                          source="mcp")["items"][0]
    today = clock.today().isoformat()
    conn.execute("INSERT INTO meal_plans (title, start_date, end_date, source, created_at)"
                 " VALUES ('Uge', ?, ?, 'chat', 'x')", (today, today))
    meal = conn.execute("INSERT INTO meals (meal_plan_id, date, name, status)"
                        " VALUES (1, ?, 'Aftensmad', 'planned')", (today,)).lastrowid
    conn.execute("INSERT INTO meal_ingredients (meal_id, name, planned_quantity, unit, stock_item_id)"
                 " VALUES (?, 'oksekød', 1, 'pakke', ?)", (meal, item["id"]))

    resp = client.post(f"/app/vare/{item['id']}/brugt", headers={**SAME, "HX-Request": "true"})

    assert 'class="notice"' in resp.text
    assert "Markeret som brugt." in resp.text
    assert "Advarsel: 1 pakke reserveret til madplanen blev brugt." in resp.text


def test_minus_one_consumes_one_unit_and_warns_when_reserved(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Oksekød", "quantity": 3, "unit": "pakke", "location": "køl"}],
                           source="mcp")["items"][0]
    today = clock.today().isoformat()
    conn.execute("INSERT INTO meal_plans (title, start_date, end_date, source, created_at)"
                 " VALUES ('Uge', ?, ?, 'chat', 'x')", (today, today))
    meal = conn.execute("INSERT INTO meals (meal_plan_id, date, name, status)"
                        " VALUES (1, ?, 'Aftensmad', 'planned')", (today,)).lastrowid
    conn.execute("INSERT INTO meal_ingredients (meal_id, name, planned_quantity, unit, stock_item_id)"
                 " VALUES (?, 'oksekød', 3, 'pakke', ?)", (meal, item["id"]))

    resp = client.post(f"/app/vare/{item['id']}/minus-en", headers={**SAME, "HX-Request": "true"})

    assert "Brugt 1 pakke." in resp.text
    assert "Advarsel: 1 pakke reserveret til madplanen blev brugt." in resp.text
    assert stock.stock_view(conn, item["id"])["quantity"] == 2.0


def test_minus_one_consuming_last_unit_returns_done_card(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Ærter", "quantity": 1, "unit": "pose", "location": "fryser"}],
                           source="mcp")["items"][0]

    resp = client.post(f"/app/vare/{item['id']}/minus-en", headers={**SAME, "HX-Request": "true"})

    assert 'class="item done"' in resp.text
    assert "Brugt 1 pose." in resp.text
    assert stock.stock_view(conn, item["id"])["status"] == "consumed"


def test_minus_one_is_hidden_for_weight_units(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Mel", "quantity": 1000, "unit": "g", "location": "skab"}],
                           source="mcp")["items"][0]
    location_id = conn.execute("SELECT id FROM locations WHERE kind = 'pantry'").fetchone()[0]
    zone = client.get(f"/app/zone/{location_id}", headers=AUTH)
    assert "minus-en" not in zone.text
    detail = client.get(f"/app/vare/{item['id']}", headers=AUTH)
    assert "minus-en" not in detail.text


def test_unpack_does_not_start_scanner_automatically(client):
    response = client.get("/app/udpak/vare", headers=AUTH)
    assert response.status_code == 200
    assert "data-scan-auto" not in response.text


def test_minus_one_reports_shortfall_when_less_than_one_unit(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Ærter", "quantity": 0.5, "unit": "pose", "location": "fryser"}],
                           source="mcp")["items"][0]

    resp = client.post(f"/app/vare/{item['id']}/minus-en", headers={**SAME, "HX-Request": "true"})

    assert "Brugt 0,5 pose." in resp.text
    assert "Underskud: der manglede 0,5 pose." in resp.text
    assert stock.stock_view(conn, item["id"])["status"] == "consumed"


def test_actions_without_htmx_redirect_back_to_the_zone(client):
    items = fill(conn_of(client))
    resp = client.post(f"/app/vare/{items['Bolognese']['id']}/halvt", headers=SAME, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/app/zone/2"
    assert stock.stock_view(conn_of(client), items["Bolognese"]["id"])["quantity"] == 3.0


def test_move_and_discard_use_source_app(client):
    items = fill(conn_of(client))
    conn = conn_of(client)
    milk, yoghurt = items["Letmælk"]["id"], items["Yoghurt"]["id"]
    resp = client.post(f"/app/vare/{milk}/flyt", data={"to_location": "2"},
                       headers={**SAME, "HX-Request": "true"})
    assert "Flyttet til Fryser" in resp.text
    assert stock.stock_view(conn, milk)["location"] == "Fryser"
    client.post(f"/app/vare/{yoghurt}/kasser", data={"reason": "Udløbet"}, headers=SAME)
    assert stock.stock_view(conn, yoghurt)["status"] == "discarded"
    assert events(conn, milk)[-1]["source"] == "app"
    assert (events(conn, yoghurt)[-1]["source"], events(conn, yoghurt)[-1]["reason"]) == ("app", "Udløbet")


def test_failed_action_shows_the_error_on_the_card(client):
    items = fill(conn_of(client))
    resp = client.post(f"/app/vare/{items['Bolognese']['id']}/flyt", data={"to_location": "2"},
                       headers={**SAME, "HX-Request": "true"})
    assert resp.status_code == 200
    assert "ligger allerede i Fryser" in resp.text


def test_item_page_gathers_every_action_for_the_sheet(client):
    items = fill(conn_of(client))
    bolognese = items["Bolognese"]
    resp = client.get(f"/app/vare/{bolognese['id']}", headers=AUTH)
    assert resp.status_code == 200
    body = resp.text.split("data-sheet-body")[1]  # det, appen viser i arket
    assert "Bolognese" in body and "6 portion" in body and bolognese["label_code"] in body
    for action in ("brugt", "halvt", "minus-en", "flyt", "kasser"):
        assert f'action="/app/vare/{bolognese["id"]}/{action}"' in body
    assert 'name="to_location" value="1"' in body and 'name="to_location" value="2"' not in body  # ikke egen zone
    assert all(f'value="{reason}"' in body for reason in webapp.DISCARD_REASONS)


def test_item_page_is_404_for_unknown_and_used_items(client):
    items = fill(conn_of(client))
    assert client.get("/app/vare/999", headers=AUTH).status_code == 404
    stock.consume_stock(conn_of(client), items["Yoghurt"]["id"], "brugt", source="mcp")
    gone = client.get(f"/app/vare/{items['Yoghurt']['id']}", headers=AUTH)
    assert gone.status_code == 404 and "ikke længere på lager" in gone.text


def test_item_rows_link_to_the_item_page_and_keep_plain_forms(client):
    """Uden JavaScript er kortet stadig links og formularer, der virker."""
    items = fill(conn_of(client))
    item_id = items["Bolognese"]["id"]
    zone = client.get("/app/zone/2", headers=AUTH).text
    assert f'href="/app/vare/{item_id}"' in zone
    assert f'<form method="post" action="/app/vare/{item_id}/brugt"' in zone
    overview = client.get("/app/", headers=AUTH).text
    assert f'href="/app/vare/{items["Letmælk"]["id"]}"' in overview.split("Zoner")[0]


# --- CSRF -------------------------------------------------------------------------------------


@pytest.mark.parametrize("headers", [
    {},
    {"Origin": "http://evil.example"},
    {"Origin": "null"},
    {"Referer": "http://evil.example/side"},
    {"Origin": "http://127.0.0.1:9999"},
])
def test_csrf_rejects_foreign_or_missing_origin(client, headers):
    items = fill(conn_of(client))
    item_id = items["Bolognese"]["id"]
    before = len(events(conn_of(client), item_id))
    resp = client.post(f"/app/vare/{item_id}/brugt", headers={**AUTH, **headers})
    assert resp.status_code == 403
    assert len(events(conn_of(client), item_id)) == before
    assert stock.stock_view(conn_of(client), item_id)["quantity"] == 6.0


def test_csrf_accepts_same_host_referer_and_forwarded_host(client):
    items = fill(conn_of(client))
    item_id = items["Bolognese"]["id"]
    ok = client.post(f"/app/vare/{item_id}/halvt", headers={**AUTH, "Referer": f"{BASE}/app/zone/2"})
    assert ok.status_code == 200
    proxied = {**AUTH, "Origin": "https://pantry.example.ts.net", "X-Forwarded-Host": "pantry.example.ts.net"}
    assert client.post(f"/app/vare/{item_id}/halvt", headers=proxied).status_code == 200


@pytest.mark.parametrize(("origin", "host", "status"), [
    ("https://pantry.example.com", "pantry.example.com:443", 200),
    ("http://pantry.example.com", "pantry.example.com:80", 200),
    ("https://pantry.example.com:443", "pantry.example.com", 200),
    ("https://PANTRY.example.com", "pantry.example.com", 200),
    ("https://pantry.example.com", "pantry.example.com:8443", 403),
    ("http://pantry.example.com", "pantry.example.com:443", 403),
])
def test_csrf_treats_a_default_port_like_no_port(client, origin, host, status):
    """En proxy på 443, der sender `Host: vært:443`, må ikke få alle POST afvist."""
    item_id = fill(conn_of(client))["Bolognese"]["id"]
    resp = client.post(f"/app/vare/{item_id}/halvt", headers={**AUTH, "Origin": origin, "Host": host})
    assert resp.status_code == status


# --- adgang -----------------------------------------------------------------------------------
#
# Matricen: kun token, kun OAuth, begge, `none` og ingen af dem (kun localhost).

PASSWORD = "hemmelig-adgangskode"
OTHER_HOST = {"Host": "pantry.example.ts.net"}


def with_oauth(make_client, **overrides):
    return make_client(oauth_password=PasswordHash.from_plain(PASSWORD), public_url=BASE, **overrides)


def oauth_token(client) -> str:
    """Et gyldigt OAuth-adgangstoken, udstedt af appens egen provider."""
    conn_of(client).execute(
        "INSERT OR IGNORE INTO oauth_clients (client_id, info_json, created_at) VALUES ('c', '{}', 'x')")
    return client.app.state.oauth._issue("c", "g", ["pantry"], None).access_token


def password_login(client, password=PASSWORD, headers=None):
    return client.post("/app/login", data={"password": password}, headers={"Origin": BASE, **(headers or {})},
                       follow_redirects=False)


def assert_logged_in(client, resp):
    assert resp.status_code == 303
    assert resp.headers["location"] == "/app/"
    set_cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=lax" in set_cookie and "path=/app" in set_cookie
    assert client.get("/app/").status_code == 200  # cookien er gemt i klienten


def test_token_mode_requires_bearer_or_login_cookie(client):
    denied = client.get("/app/", follow_redirects=False)
    assert denied.status_code == 401
    assert "invitation" in denied.text
    assert client.get("/app/", headers={"Authorization": "Bearer forkert"}).status_code == 401
    assert client.get("/app/", headers=AUTH).status_code == 200

    assert client.get("/app/login?token=forkert", follow_redirects=False).status_code == 401
    assert client.get("/app/").status_code == 401

    resp = client.get("/app/login?token=test-token", follow_redirects=False)
    cookie = resp.cookies[webapp.COOKIE]
    assert cookie and "test-token" not in cookie
    assert_logged_in(client, resp)


def test_token_only_has_no_password_form_and_no_old_login_path(client):
    assert client.get("/app/login").status_code == 401
    assert 'type="password"' not in client.get("/app/login").text
    assert client.post("/app/login", data={"password": "x"}, headers={"Origin": BASE},
                       follow_redirects=False).headers["location"] == "/app/login"
    resp = client.get("/login?token=test-token", follow_redirects=False)
    assert resp.status_code == 401 and webapp.COOKIE not in resp.cookies


def test_with_oauth_the_login_link_still_gives_a_cookie(make_client):
    """Appens login-link kolliderede med OAuth's /login. Nu ligger det på /app/login."""
    client = with_oauth(make_client)
    resp = client.get("/app/login?token=test-token", follow_redirects=False)
    assert webapp.COOKIE in resp.cookies
    assert_logged_in(client, resp)
    # OAuth's eget login er uændret.
    oauth_login = client.get("/login?request=ukendt")
    assert oauth_login.status_code == 400 and "Start forbindelsen forfra" in oauth_login.text


def test_oauth_only_accepts_oauth_bearer_and_not_a_static_token(make_client):
    client = with_oauth(make_client, token=None, host="0.0.0.0")
    assert client.get("/app/", headers=OTHER_HOST).status_code == 401  # ikke længere kun localhost
    assert client.get("/app/", headers={**OTHER_HOST, **AUTH}).status_code == 401
    bearer = {"Authorization": f"Bearer {oauth_token(client)}"}
    assert client.get("/app/", headers={**OTHER_HOST, **bearer}).status_code == 200
    assert client.get("/api/v1/locations", headers={**OTHER_HOST, **bearer}).status_code == 200


def test_oauth_only_logs_in_with_the_password_form(make_client):
    client = with_oauth(make_client, token=None)
    denied = client.get("/app/")
    assert denied.status_code == 401 and 'href="/app/login"' in denied.text
    form = client.get("/app/login")
    assert form.status_code == 200 and 'type="password"' in form.text
    assert client.get("/app/login?token=test-token").status_code == 401  # intet login-link uden token

    wrong = password_login(client, "forkert")
    assert wrong.status_code == 401 and "Forkert adgangskode." in wrong.text
    assert webapp.COOKIE not in wrong.cookies
    assert_logged_in(client, password_login(client))


@pytest.mark.parametrize("headers", [{"Origin": "http://evil.example"}, {"Origin": "null"}])
def test_password_login_requires_same_origin(make_client, headers):
    client = with_oauth(make_client, token=None)
    resp = password_login(client, headers=headers)
    assert resp.status_code == 403 and webapp.COOKIE not in resp.cookies


def test_password_login_is_locked_after_repeated_failures(make_client):
    client = with_oauth(make_client, token=None)
    for _ in range(auth.MAX_FAILURES):
        assert password_login(client, "forkert").status_code == 401
    locked = password_login(client)  # selv den rigtige adgangskode afvises nu
    assert locked.status_code == 429 and webapp.COOKIE not in locked.cookies


def test_both_token_and_oauth_accept_every_way_in(make_client):
    client = with_oauth(make_client)
    assert client.get("/app/", headers=AUTH).status_code == 200
    assert client.get("/app/", headers={"Authorization": f"Bearer {oauth_token(client)}"}).status_code == 200
    assert client.get("/app/login").status_code == 200  # formularen findes også her
    assert_logged_in(client, password_login(client))


def test_cookie_survives_a_restart_but_not_a_new_token_or_revoke_all(make_client):
    first = make_client()
    first.get("/app/login?token=test-token")
    cookie = first.cookies.get(webapp.COOKIE)

    restarted = make_client()
    restarted.cookies.set(webapp.COOKIE, cookie, path="/app")
    assert restarted.get("/app/").status_code == 200

    new_token = make_client(token="et-andet-token")
    new_token.cookies.set(webapp.COOKIE, cookie, path="/app")
    assert new_token.get("/app/").status_code == 401

    auth.revoke_all(conn_of(restarted))
    assert restarted.get("/app/").status_code == 401
    assert first.get("/app/").status_code == 401


def test_forged_cookie_is_refused(client):
    client.cookies.set(webapp.COOKIE, "0" * 64, path="/app")
    assert client.get("/app/").status_code == 401


def test_none_mode_opens_the_app_but_not_the_api(make_client):
    client = make_client(app_auth="none", allowed_hosts=frozenset({"pantry.example.ts.net"}))
    assert client.get("/app/").status_code == 200
    assert client.get("/app/indkoeb", headers=OTHER_HOST).status_code == 200
    assert client.get("/app/login", follow_redirects=False).headers["location"] == "/app/"
    assert client.post("/api/v1/x").status_code == 401
    assert client.post("/mcp").status_code == 401


@pytest.mark.parametrize("host", ["evil.example:8000", "evil.example", "127.0.0.1.evil.example"])
def test_none_mode_refuses_unknown_hosts_against_dns_rebinding(make_client, host):
    """En side, der rebinder sit navn til 127.0.0.1, sender sin egen vært i Host (audit L1)."""
    client = make_client(app_auth="none")
    foreign = {"Host": host, "Origin": f"http://{host}"}
    assert client.get("/app/", headers=foreign).status_code == 403
    resp = client.post("/app/tilfoej", data={"name": "Rebind", "quantity": "1", "location": "1"},
                       headers=foreign)
    assert resp.status_code == 403
    assert conn_of(client).execute("SELECT COUNT(*) FROM stock_items").fetchone()[0] == 0


@pytest.mark.parametrize(("host", "overrides"), [
    ("127.0.0.1:8000", {}),
    ("localhost:8000", {}),
    ("[::1]:8000", {}),
    ("pantry.example.ts.net", {"allowed_hosts": frozenset({"pantry.example.ts.net", "kiosk.local"})}),
    ("Kiosk.local:8000", {"allowed_hosts": frozenset({"pantry.example.ts.net", "kiosk.local"})}),
])
def test_none_mode_accepts_localhost_and_allowed_hosts(make_client, host, overrides):
    client = make_client(app_auth="none", **overrides)
    assert client.get("/app/", headers={"Host": host}).status_code == 200
    resp = client.post("/app/tilfoej", data={"name": "Kaffe", "quantity": "1", "location": "1"},
                       headers={"Host": host, "Origin": f"http://{host}"})
    assert resp.status_code == 200


def test_allowed_hosts_are_read_from_the_environment(monkeypatch):
    from pantry_mcp.config import Settings

    monkeypatch.setenv("PANTRY_ALLOWED_HOSTS", "pantry.example.ts.net, Kiosk.local  tablet.lan")
    assert Settings.from_env().allowed_hosts == {"pantry.example.ts.net", "kiosk.local", "tablet.lan"}
    monkeypatch.delenv("PANTRY_ALLOWED_HOSTS")
    assert Settings.from_env().allowed_hosts == frozenset()


@pytest.mark.parametrize("overrides", [
    {"app_auth": "none", "host": "0.0.0.0"},
    {"app_auth": "åben"},
])
def test_unsafe_app_settings_are_refused(settings, overrides):
    with pytest.raises(UnsafeConfig, match="PANTRY_APP_AUTH"):
        check_settings(dataclasses.replace(settings, **overrides))


def test_none_mode_is_refused_when_the_server_is_public(settings):
    """Funnel-opsætningen fra claude-ai.md på 127.0.0.1 ville ellers åbne appen for hele internettet."""
    public = dataclasses.replace(settings, app_auth="none", oauth_password=PasswordHash.from_plain(PASSWORD),
                                 public_url="https://pantry.example.ts.net")
    with pytest.raises(UnsafeConfig, match="PANTRY_APP_AUTH=token"):
        check_settings(public)


def test_default_is_token(monkeypatch):
    from pantry_mcp.config import Settings

    monkeypatch.delenv("PANTRY_APP_AUTH", raising=False)
    assert Settings.from_env().app_auth == "token"
    monkeypatch.setenv("PANTRY_APP_AUTH", "None")
    assert Settings.from_env().app_auth == "none"


def test_root_redirects_and_static_files_are_served_without_auth(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/app/"
    for path, needle in [("/static/app.css", "--accent"), ("/static/vendor/htmx.min.js", "htmx"),
                         ("/static/vendor/zxing.min.js", "BrowserMultiFormatReader"),
                         ("/static/manifest.webmanifest", "/app/")]:
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert needle in resp.text
    assert client.get("/static/icon-192.png").content.startswith(b"\x89PNG")


def test_all_app_routes_are_covered_by_the_guard_bypass(client):
    paths = [getattr(r, "path", "") for r in client.app.routes]
    mine = [p for p in paths if p.startswith(webapp.PREFIX) or p in ("/", webapp.STATIC)]
    assert mine
    assert all(webapp.is_app_path(p if p != webapp.STATIC else p + "/x") for p in mine)
    assert not webapp.is_app_path("/mcp")
    assert not webapp.is_app_path("/api/v1/x")
    assert not webapp.is_app_path("/appx")


# --- tilføj -----------------------------------------------------------------------------------


def test_add_puts_stock_in_the_chosen_zone_with_source_app(client):
    resp = client.post("/app/tilfoej", headers=SAME, data={
        "name": "Rugbrød", "quantity": "1,5", "unit": "stk", "location": "2", "category": "Brød"})
    assert resp.status_code == 200
    assert "Lagt i Fryser: 1,5 stk Rugbrød" in resp.text
    conn = conn_of(client)
    [item] = stock.list_stock(conn, location="Fryser")
    assert (item["product"], item["quantity"]) == ("Rugbrød", 1.5)
    assert events(conn, item["id"])[0]["source"] == "app"


def test_add_with_an_ambiguous_name_offers_candidates(client):
    conn = conn_of(client)
    stock.add_stock(conn, [{"name": "Letmælk øko", "quantity": 1, "location": "Køleskab"},
                           {"name": "Letmælk laktosefri", "quantity": 1, "location": "Køleskab"}], source="mcp")
    resp = client.post("/app/tilfoej", headers=SAME, data={"name": "Letmælk", "quantity": "1",
                                                                  "location": "1"})
    assert "passer på flere varer" in resp.text
    assert 'value="Letmælk øko"' in resp.text and 'value="Letmælk laktosefri"' in resp.text


@pytest.mark.parametrize("quantity", ["mange", "nan", "inf", "1e999"])
def test_add_rejects_bad_quantity(client, quantity):
    resp = client.post("/app/tilfoej", headers=SAME, data={"name": "Æg", "quantity": quantity,
                                                                  "location": "1"})
    assert resp.status_code == 400
    assert "ikke et tal" in resp.text


# --- pak en levering ud -------------------------------------------------------------------------


def unpack(client, varer="", **data):
    return client.post("/app/udpak/vare", headers=SAME, follow_redirects=False,
                       data={"quantity": "1", "unit": "stk", "varer": varer, **data})


def test_unpack_adds_one_item_at_a_time_and_carries_the_ids_along(client):
    conn = conn_of(client)
    first = unpack(client, name="Rugbrød", location="2")
    assert first.status_code == 303
    [bread] = stock.list_stock(conn, location="Fryser")
    assert first.headers["location"] == f"/app/udpak/vare?varer={bread['id']}"
    assert events(conn, bread["id"])[0]["source"] == "app"

    step = client.get(first.headers["location"], headers=AUTH).text
    assert "Rugbrød ligger i Fryser" in step and "Næste vare" in step
    assert f'name="varer" value="{bread["id"]}"' in step
    assert 'value="2" required\n        checked' in step  # næste vare foreslås i samme zone

    second = unpack(client, varer=str(bread["id"]), name="Smør", location="1", quantity="2")
    [butter] = stock.list_stock(conn, location="Køleskab")
    assert second.headers["location"] == f"/app/udpak/vare?varer={bread['id']},{butter['id']}"


def test_unpack_summary_groups_by_zone_and_ignores_unknown_ids(client):
    bread = unpack(client, name="Rugbrød", location="2").headers["location"].split("=")[1]
    ids = unpack(client, varer=bread, name="Smør", location="1", quantity="2").headers["location"].split("=")[1]
    done = client.get(f"/app/udpak/faerdig?varer={ids},999,abc", headers=AUTH).text
    assert 'data-count="2"' in done and "varer er på plads" in done
    assert done.index("Køleskab") < done.index("Smør") < done.index("Fryser") < done.index("Rugbrød")  # zonernes orden
    assert "Ingen varer pakket ud" in client.get("/app/udpak/faerdig", headers=AUTH).text


def test_unpack_keeps_the_progress_when_an_item_fails(client):
    bread = unpack(client, name="Rugbrød", location="2").headers["location"].split("=")[1]
    bad = unpack(client, varer=bread, name="Æg", location="1", quantity="mange")
    assert bad.status_code == 400 and "ikke et tal" in bad.text
    assert f'name="varer" value="{bread}"' in bad.text and 'value="Æg"' in bad.text
    assert stock.list_stock(conn_of(client), location="Køleskab") == []


def test_unpack_requires_same_origin(client):
    resp = client.post("/app/udpak/vare", headers={**AUTH, "Origin": "http://evil.example"},
                       data={"name": "Rugbrød", "quantity": "1", "location": "2"})
    assert resp.status_code == 403
    assert stock.list_stock(conn_of(client), location="Fryser") == []


# --- app-skal: installation, scanner og introduktion ---------------------------------------------


def test_manifest_and_icons_make_the_app_installable(client):
    manifest = client.get("/static/manifest.webmanifest").json()
    assert (manifest["display"], manifest["start_url"], manifest["scope"]) == ("standalone", "/app/", "/app/")
    purposes = {icon["purpose"] for icon in manifest["icons"]}
    assert {"any", "maskable"} <= purposes
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).status_code == 200, icon["src"]
    page = client.get("/app/", headers=AUTH).text
    assert 'rel="manifest"' in page and 'rel="apple-touch-icon" href="/static/apple-touch-icon.png"' in page
    assert page.count('name="theme-color"') == 2 and "viewport-fit=cover" in page
    assert client.get("/static/apple-touch-icon.png").content.startswith(b"\x89PNG")


def test_fonts_are_served_locally_with_their_licences(client):
    css = client.get("/static/app.css").text
    for name in ("schibsted-grotesk-400-700.woff2", "ibm-plex-mono-400.woff2", "ibm-plex-mono-500.woff2"):
        assert name in css
        assert client.get(f"/static/fonts/{name}").content[:4] == b"wOF2"
    for licence in ("OFL-SchibstedGrotesk.txt", "OFL-IBMPlex.txt"):
        assert "SIL OPEN FONT LICENSE" in client.get(f"/static/fonts/{licence}").text
    assert "prefers-reduced-motion" in css and "prefers-color-scheme: dark" in css


def test_scanner_sheet_always_offers_manual_entry(client):
    page = client.get("/app/tilfoej", headers=AUTH).text
    assert 'id="scanner"' in page and "data-scan-start" in page and "data-scan-form" in page
    assert "data-scan-manual" in page and 'inputmode="numeric"' in page
    assert "data-scan-torch" in page
    scanner = client.get("/static/scanner.js").text
    assert "BarcodeDetector" in scanner and "zxing.min.js" in scanner and "isSecureContext" in scanner
    assert all(fmt in scanner for fmt in ("ean_13", "ean_8", "upc_a", "upc_e"))


def test_pages_only_load_scripts_the_csp_allows(client):
    """CSP'en tillader kun scripts fra serveren selv, så ingen side må have indlejret script."""
    import re

    for path in VIEWS:
        resp = client.get(path, headers=AUTH)
        assert "script-src" not in resp.headers["content-security-policy"]  # default-src 'self' gælder
        for tag in re.findall(r"<script\b[^>]*>", resp.text):
            assert 'src="/static/' in tag, (path, tag)
        assert not re.search(r"\son[a-z]+=", resp.text), path


def test_welcome_explains_install_on_both_platforms_and_can_be_skipped(client):
    page = client.get("/app/velkommen", headers=AUTH).text
    assert 'data-platform="ios"' in page and "Føj til hjemmeskærm" in page
    assert 'data-platform="android"' in page and "Føj til startskærm" in page
    assert "Spring over" in page and "data-camera-ask" in page
    assert 'aria-label="Hovedmenu"' not in page  # ingen bundmenu på introduktionen
    assert "/static/boot.js" not in page
    assert 'href="/app/velkommen"' in client.get("/app/", headers=AUTH).text  # kan åbnes igen


def test_first_visit_script_is_left_out_of_kiosk_and_denied_pages(client):
    assert "/static/boot.js" in client.get("/app/", headers=AUTH).text
    assert "/static/boot.js" not in client.get("/app/?kiosk=1", headers=AUTH).text
    denied = client.get("/app/")
    assert denied.status_code == 401 and "/static/boot.js" not in denied.text
    assert 'aria-label="Hovedmenu"' not in denied.text
    assert "pantry.onboarded" in client.get("/static/boot.js").text


def test_pages_without_the_menu_are_entered_and_left_with_a_full_page_load(client):
    """Boostet navigation skifter kun indholdet i <body>; `bare`, `kiosk` og meta refresh ville blive hængende."""
    def body(path, headers=AUTH):
        return re.search(r"<body[^>]*>", client.get(path, headers=headers).text).group(0)

    assert 'hx-boost="true"' in body("/app/")
    assert 'hx-boost="false"' in body("/app/velkommen")
    assert 'hx-boost="false"' in body("/app/?kiosk=1")
    assert 'hx-boost="false"' in body("/app/", headers={})  # 401-siden
    assert '<a class="row" href="/app/velkommen" hx-boost="false">' in client.get("/app/", headers=AUTH).text


def test_an_expired_login_answers_401_to_htmx_and_fetch_so_the_app_can_send_the_user_to_login(client):
    """En omdirigering ville blive fulgt i baggrunden, og login-siden ville havne inde i siden som indhold."""
    item = fill(conn_of(client))["Letmælk"]["id"]
    htmx = {"HX-Request": "true", "Origin": BASE}
    for resp in (client.get("/app/produkter", params={"name": "mæ"}, headers=htmx, follow_redirects=False),
                 client.post(f"/app/vare/{item}/brugt", headers=htmx, follow_redirects=False),
                 client.get("/app/ean/5701234567892", follow_redirects=False)):
        assert resp.status_code == 401, resp.request.url


def test_only_the_apps_own_pages_are_html_so_htmx_swaps_nothing_else(client):
    """HTMX bytter kun HTML ind. Appens fejlsider vises; FastAPI's egne fejl må ikke erstatte siden."""
    def html(resp):
        return resp.headers["content-type"].startswith("text/html")

    unknown_zone = client.get("/app/zone/999", headers=AUTH)
    no_quantity = client.post("/app/tilfoej", data={"name": "Letmælk", "quantity": ""}, headers=SAME)
    assert (unknown_zone.status_code, no_quantity.status_code) == (404, 400)
    assert html(unknown_zone) and html(no_quantity)

    no_answer = client.post("/app/optaelling/1/1", data={}, headers=SAME)
    no_route = client.get("/app/findes-ikke", headers=AUTH)
    assert (no_answer.status_code, no_route.status_code) == (422, 404)
    assert not html(no_answer) and not html(no_route)


def test_overview_counts_open_questions(client):
    fill(conn_of(client))
    page = client.get("/app/", headers=AUTH).text
    assert 'class="count mono">1<' in page
    assert "Pak en levering ud" in page


def test_product_autocomplete_returns_options(client):
    fill(conn_of(client))
    resp = client.get("/app/produkter", params={"name": "bolo"}, headers=AUTH)
    assert '<option value="Bolognese">' in resp.text


def test_ean_lookup_is_local_first_and_skips_the_network_when_disabled(client, monkeypatch):
    conn = conn_of(client)
    stock.add_stock(conn, [{"name": "Havregryn", "quantity": 1, "location": "Skab", "ean": "5701234567892",
                            "category": "Kolonial"}], source="mcp")

    def no_network(*args, **kwargs):
        raise AssertionError("intet netkald, når OFF_LOOKUP=false")

    monkeypatch.setattr("httpx2.Client", no_network)
    hit = client.get("/app/ean/5701234567892", headers=AUTH).json()
    assert (hit["found"], hit["name"], hit["source"], hit["location_id"]) == (True, "Havregryn", "local", 3)
    assert client.get("/app/ean/4000000000001", headers=AUTH).json()["found"] is False
    assert client.get("/app/ean/abc", headers=AUTH).status_code == 400


def test_ean_lookup_falls_back_to_open_food_facts_when_enabled(make_client, monkeypatch):
    client = make_client(off_lookup=True)
    calls = []

    def fake_lookup(ean, *, enabled, client=None):
        calls.append((ean, enabled))
        return {"name": "Frosne ærter", "brand": "Eksempel", "category": "Frost", "quantity": "450 g",
                "source": "openfoodfacts"}

    monkeypatch.setattr(webapp.off, "lookup_ean", fake_lookup)
    hit = client.get("/app/ean/4000000000001", headers=AUTH).json()
    assert calls == [("4000000000001", True)]
    assert (hit["name"], hit["location_id"]) == ("Frosne ærter", 2)  # Frost → fryseren


@pytest.mark.parametrize(("off_answer", "expected"), [
    ("404", {"found": False, "ean": "4006381333931"}),
    ("refused", {"found": False, "ean": "4006381333931", "unavailable": True}),
])
def test_ean_lookup_tells_an_unknown_code_from_open_food_facts_being_unreachable(make_client, monkeypatch,
                                                                                 off_answer, expected):
    """Appen skal kunne sige "ukendt stregkode" og "kunne ikke nå Open Food Facts" hver for sig."""
    client = make_client(off_lookup=True)

    def answer(request):
        if off_answer == "refused":
            raise httpx2.ConnectError("forbindelsen blev afvist", request=request)
        return httpx2.Response(404, json={"status": 0, "status_verbose": "product not found"})

    real_client = httpx2.Client
    monkeypatch.setattr("httpx2.Client", lambda **kwargs: real_client(transport=httpx2.MockTransport(answer), **kwargs))
    resp = client.get("/app/ean/4006381333931", headers=AUTH)
    assert (resp.status_code, resp.json()) == (200, expected)


# --- indkøb, bekræft, optælling og historik ------------------------------------------------------


def test_shopping_list_has_checkboxes_and_copy_text(client):
    fill(conn_of(client))
    text = client.get("/app/indkoeb", headers=AUTH).text
    assert 'data-check' in text
    assert "Hakkede tomater" in text
    assert "2 dåse" in text
    assert "data-copy-text" in text
    assert "Kopiér liste" in text


def test_shopping_list_marks_unconfirmed_stock_and_links_to_counting(client):
    conn = conn_of(client)
    item = stock.add_stock(conn, [{"name": "Letmælk", "quantity": 1, "unit": "l", "location": "Køleskab"}],
                           source="import")["items"][0]
    location_id = conn.execute("SELECT location_id FROM stock_items WHERE id = ?", (item["id"],)).fetchone()[0]
    baseline.manage_baseline(conn, "add", name="Letmælk", min_quantity=3, unit="l")
    conn.execute("UPDATE stock_items SET last_confirmed_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                 (item["id"],))

    response = client.get("/app/indkoeb", headers=AUTH)

    assert "Tjek først: ubekræftet lager tæller med." in response.text
    assert f'href="optaelling/{location_id}"' in response.text


def test_shopping_list_links_to_all_zones_for_unconfirmed_stock(client):
    conn = conn_of(client)
    stock.add_stock(conn, [{"name": "Letmælk", "quantity": 1, "unit": "l", "location": "Køleskab"}],
                    source="import")
    stock.add_stock(conn, [{"name": "Letmælk", "quantity": 1, "unit": "l", "location": "Skab"}],
                    source="import")
    baseline.manage_baseline(conn, "add", name="Letmælk", min_quantity=3, unit="l")
    conn.execute("UPDATE stock_items SET last_confirmed_at = '2000-01-01T00:00:00+00:00'")

    response = client.get("/app/indkoeb", headers=AUTH)

    assert 'href="optaelling"' in response.text


def test_shopping_warning_preserves_uncertain_note(client):
    conn = conn_of(client)
    stock.add_stock(conn, [{"name": "Letmælk", "quantity": 1, "unit": "stk", "location": "Køleskab"}],
                           source="import")["items"][0]
    item = stock.add_stock(conn, [{"name": "Letmælk", "quantity": 1, "unit": "l", "location": "Køleskab"}],
                           source="import")["items"][0]
    baseline.manage_baseline(conn, "add", name="Letmælk", min_quantity=3, unit="l")
    conn.execute("UPDATE stock_items SET last_confirmed_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                 (item["id"],))

    response = client.get("/app/indkoeb", headers=AUTH)

    assert "Tjek først" in response.text
    assert "anden enhed, som ikke er talt med" in response.text


def test_confirm_yes_resolves_the_question(client):
    fill(conn_of(client))
    page = client.get("/app/bekraeft", headers=AUTH).text
    assert "Du lavede pasta i går" in page
    conn = conn_of(client)
    aid = conn.execute("SELECT id FROM consumption_assumptions").fetchone()[0]
    resp = client.post(f"/app/bekraeft/{aid}/ja", headers=SAME, follow_redirects=False)
    assert resp.status_code == 303
    assert conn.execute("SELECT status FROM consumption_assumptions WHERE id = ?", (aid,)).fetchone()[0] == "confirmed"
    assert "Ingen spørgsmål" in client.get("/app/bekraeft", headers=AUTH).text


def test_confirm_other_amount_and_not_made(client):
    items = fill(conn_of(client))
    conn = conn_of(client)
    client.get("/app/bekraeft", headers=AUTH)
    aid, meal_id = conn.execute("SELECT id, meal_id FROM consumption_assumptions").fetchone()
    client.post(f"/app/bekraeft/{aid}/maengde", data={"quantity": "0,25"}, headers=SAME)
    assert stock.stock_view(conn, items["Letmælk"]["id"])["quantity"] == 0.75
    client.post(f"/app/ret/{meal_id}/ikke-lavet", headers=SAME)
    assert stock.stock_view(conn, items["Letmælk"]["id"])["quantity"] == 1.0
    assert conn.execute("SELECT status FROM meals WHERE id = ?", (meal_id,)).fetchone()[0] == "skipped"


def test_confirm_answers_from_the_app_log_source_app(client):
    items = fill(conn_of(client))
    conn = conn_of(client)
    milk = items["Letmælk"]["id"]
    client.get("/app/bekraeft", headers=AUTH)
    aid, meal_id = conn.execute("SELECT id, meal_id FROM consumption_assumptions").fetchone()
    assert events(conn, milk)[-1]["source"] == "assumption"  # selve antagelsen
    client.post(f"/app/bekraeft/{aid}/maengde", data={"quantity": "0,25"}, headers=SAME)
    assert tuple(events(conn, milk)[-1])[:3] == ("adjusted", 0.25, "app")
    client.post(f"/app/ret/{meal_id}/ikke-lavet", headers=SAME)
    assert tuple(events(conn, milk)[-1])[:3] == ("adjusted", 0.25, "app")


def test_count_walks_a_zone_and_yes_calls_adjust_stock(client):
    items = fill(conn_of(client))
    conn = conn_of(client)
    milk, yoghurt = items["Letmælk"]["id"], items["Yoghurt"]["id"]
    page = client.get("/app/optaelling/1", headers=AUTH).text
    assert "Yoghurt" in page and "1 af 2" in page  # FIFO: udløbet yoghurt først

    resp = client.post(f"/app/optaelling/1/{yoghurt}", data={"answer": "nej", "done": ""}, headers=SAME,
                       follow_redirects=False)
    assert resp.headers["location"] == f"/app/optaelling/1?done={yoghurt}"
    assert stock.stock_view(conn, yoghurt)["status"] == "consumed"

    page = client.get(resp.headers["location"], headers=AUTH).text
    assert "Letmælk" in page
    resp = client.post(f"/app/optaelling/1/{milk}", data={"answer": "ja", "done": str(yoghurt)},
                       headers=SAME, follow_redirects=False)
    last = events(conn, milk)[-1]
    assert (last["type"], last["source"], last["reason"]) == ("adjusted", "app", "bekræftet")
    done = client.get(resp.headers["location"], headers=AUTH).text
    assert "er gennemgået" in done and "Videre til Fryser" in done


def test_count_other_amount(client):
    items = fill(conn_of(client))
    bolognese = items["Bolognese"]["id"]
    client.post(f"/app/optaelling/2/{bolognese}", data={"answer": "maengde", "quantity": "4"}, headers=SAME)
    assert stock.stock_view(conn_of(client), bolognese)["quantity"] == 4.0


def test_count_rejects_a_quantity_that_is_not_a_number(client):
    items = fill(conn_of(client))
    bolognese = items["Bolognese"]["id"]
    resp = client.post(f"/app/optaelling/2/{bolognese}", data={"answer": "maengde", "quantity": "nan"},
                       headers=SAME)
    assert resp.status_code == 400 and "ikke et tal" in resp.text
    assert stock.stock_view(conn_of(client), bolognese)["quantity"] == 6.0


def test_history_shows_events_and_waste_per_month(client):
    items = fill(conn_of(client))
    client.post(f"/app/vare/{items['Yoghurt']['id']}/kasser", data={"reason": "Udløbet"}, headers=SAME)
    text = client.get("/app/historik", headers=AUTH).text
    assert "December 2026" in text and "1 kassering" in text
    assert "Kasseret</strong> Yoghurt" in text
    assert "Appen" in text and "Assistenten" in text
    assert "Claude" not in text  # appen er neutral over for, hvilken assistent husstanden bruger
