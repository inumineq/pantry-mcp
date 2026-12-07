"""Første start uden .env, opsætningen og enheder med hver sin session i Pantry-appen."""

import dataclasses
import logging
import re
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from pantry_mcp import auth, clock, webapp
from pantry_mcp.app import UnsafeConfig, create_app
from pantry_mcp.config import PasswordHash
from pantry_mcp.db import open_db
from pantry_mcp.services import devices

BASE = "http://127.0.0.1:8000"
ORIGIN = {"Origin": BASE}
PUBLIC = "https://pantry.example.ts.net"
PASSWORD = "fire tilfældige ord til pantry"
STRONG = "et-langt-og-tilfaeldigt-token"
API = "/api/v1/locations"


@pytest.fixture
def start(settings, frozen_now):
    """`start(**overrides)` starter serveren som `pantry-mcp serve` i en container uden noget i miljøet."""
    clients = []

    def make(**overrides) -> TestClient:
        fresh = dataclasses.replace(settings, token=None, host="0.0.0.0")
        client = TestClient(create_app(dataclasses.replace(fresh, **overrides)), base_url=BASE)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for c in clients:
        c.__exit__(None, None, None)


def stored(client):
    return client.app.state.conn.execute("SELECT * FROM access_secrets").fetchall()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def set_up(client, password=PASSWORD, again=None, name="Køkkenets tablet"):
    return client.post("/app/opsaetning", headers=ORIGIN, data={
        "code": client.app.state.setup.code, "password": password, "again": again or password, "name": name})


def browser(client) -> TestClient:
    """En anden browser mod samme server, uden cookies."""
    return TestClient(client.app, base_url=BASE)


def invite(client, name="Annes iPhone") -> str:
    page = client.post("/app/enheder/invitation", data={"name": name}, headers=ORIGIN)
    assert page.status_code == 200
    return re.search(r'value="([^"]+/app/invitation/[^"]+)"', page.text)[1]


def redeem(link, phone, name=""):
    return phone.post(urlsplit(link).path, data={"name": name}, headers=ORIGIN, follow_redirects=False)


def device_names(client):
    return sorted(d.name for d in devices.list_devices(client.app.state.conn))


# --- første start og opsætningen ---------------------------------------------------------------


def test_first_start_without_secrets_makes_strong_ones_and_logs_a_setup_code(start, caplog):
    with caplog.at_level(logging.WARNING, "pantry_mcp.app"):
        client = start()
    [row] = stored(client)
    assert len(row["token"]) >= 32 and row["setup_done_at"] is None
    code = client.app.state.setup.code
    assert re.fullmatch(r"([A-Z2-9]{4}-){2}[A-Z2-9]{4}", code)
    assert code in caplog.text and "/app/opsaetning" in caplog.text

    assert client.get(API).status_code == 401
    assert client.get(API, headers=bearer(row["token"])).status_code == 200
    denied = client.get("/app/")
    assert denied.status_code == 401 and "/app/opsaetning" in denied.text
    assert client.get("/app/login", follow_redirects=False).headers["location"] == "/app/opsaetning"


def test_a_restart_keeps_the_secrets_and_replaces_the_code(start):
    first = start()
    old_code = first.app.state.setup.code
    second = start()
    assert stored(second)[0]["token"] == stored(first)[0]["token"]
    assert second.app.state.setup.code != old_code
    assert second.post("/app/opsaetning", data={"code": old_code}, headers=ORIGIN).status_code == 401


def test_setup_takes_the_code_then_a_password_and_closes_for_good(start):
    client = start(public_url=PUBLIC)
    code = client.app.state.setup.code
    assert client.post("/app/opsaetning", data={"code": "AAAA-BBBB-CCCC"}, headers=ORIGIN).status_code == 401
    step = client.post("/app/opsaetning", data={"code": code.lower().replace("-", " ")}, headers=ORIGIN)
    assert step.status_code == 200 and 'type="password"' in step.text

    for password, again in [("kort", "kort"), (PASSWORD, PASSWORD + "x")]:
        refused = set_up(client, password, again)
        assert refused.status_code == 400 and webapp.COOKIE not in refused.cookies
    assert stored(client)[0]["setup_done_at"] is None

    done = set_up(client)
    assert done.status_code == 200 and f"{PUBLIC}/mcp" in done.text
    assert client.get("/app/").status_code == 200
    assert device_names(client) == ["Køkkenets tablet"]
    assert client.get("/app/opsaetning").status_code == 404
    assert client.post("/app/opsaetning", data={"code": code}, headers=ORIGIN).status_code == 404
    assert stored(client)[0]["setup_done_at"] is not None


def test_setup_needs_same_origin(start):
    client = start()
    resp = client.post("/app/opsaetning", data={"code": client.app.state.setup.code})
    assert resp.status_code == 403


def test_the_chosen_password_logs_in_to_the_app_and_oauth(start):
    client = start(public_url=PUBLIC)
    set_up(client)
    restarted = start(public_url=PUBLIC)
    assert restarted.app.state.setup is None
    assert restarted.get("/app/opsaetning").status_code == 404
    login = restarted.post("/app/login", data={"password": PASSWORD, "name": "Bos telefon"}, headers=ORIGIN,
                           follow_redirects=False)
    assert login.status_code == 303 and restarted.get("/app/").status_code == 200
    assert device_names(restarted) == ["Bos telefon", "Køkkenets tablet"]
    assert restarted.app.state.oauth.password is restarted.app.state.password


def test_the_setup_code_is_locked_after_repeated_wrong_guesses(start):
    client = start()
    for _ in range(auth.MAX_FAILURES):
        assert client.post("/app/opsaetning", data={"code": "forkert"}, headers=ORIGIN).status_code == 401
    assert set_up(client).status_code == 429
    assert stored(client)[0]["setup_done_at"] is None


def test_values_in_the_environment_win_over_the_stored_ones(start):
    generated = stored(start())[0]["token"]
    client = start(token=STRONG, oauth_password=PasswordHash.from_plain(PASSWORD))
    assert client.app.state.setup is None
    assert client.get(API, headers=bearer(generated)).status_code == 401
    assert client.get(API, headers=bearer(STRONG)).status_code == 200


def test_an_install_configured_in_the_environment_stores_nothing(start):
    client = start(token=STRONG, oauth_password=PasswordHash.from_plain(PASSWORD), public_url=PUBLIC)
    assert stored(client) == [] and client.app.state.setup is None
    assert client.get("/app/opsaetning").status_code == 404
    assert client.get("/app/login").status_code == 200


def test_a_refused_configuration_stores_no_secrets(settings):
    with pytest.raises(UnsafeConfig, match="PANTRY_APP_AUTH"):
        create_app(dataclasses.replace(settings, token=None, host="0.0.0.0", app_auth="none"))
    conn = open_db(settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM access_secrets").fetchone()[0] == 0
    conn.close()


def test_behind_tailscale_serve_on_loopback_the_server_also_makes_its_secrets(start):
    """compose.tailscale.yaml lytter på 127.0.0.1, men tailnettet når serveren gennem proxyen."""
    client = start(host="127.0.0.1")
    proxied = {"Host": "pantry.example.ts.net", "X-Forwarded-Proto": "https"}
    assert client.get(API, headers=proxied).status_code == 401
    assert client.get(API, headers={**proxied, **bearer(stored(client)[0]["token"])}).status_code == 200
    assert client.get("/app/", headers=proxied).status_code == 401
    assert client.app.state.setup is not None


def test_without_login_in_the_app_there_is_no_setup(start):
    client = start(host="127.0.0.1", app_auth="none")
    assert stored(client) and client.app.state.setup is None
    assert client.get("/app/opsaetning").status_code == 404


# --- enheder og invitationer -------------------------------------------------------------------


@pytest.fixture
def admin(start):
    """En server, der er sat op, og en browser, der er logget ind som "Køkkenets tablet"."""
    client = start()
    assert set_up(client).status_code == 200
    return client


def test_an_invite_logs_in_one_phone_once(admin):
    link = invite(admin)
    assert link.startswith(BASE + "/app/invitation/")
    phone = browser(admin)
    preview = phone.get(urlsplit(link).path)
    assert preview.status_code == 200 and "Annes iPhone" in preview.text
    assert redeem(link, phone).status_code == 303
    assert phone.get("/app/").status_code == 200
    assert device_names(admin) == ["Annes iPhone", "Køkkenets tablet"]

    thief = browser(admin)
    assert redeem(link, thief).status_code == 410
    assert thief.get(urlsplit(link).path).status_code == 410
    assert thief.get("/app/").status_code == 401


def test_an_invite_expires_after_a_quarter(admin, frozen_now):
    link = invite(admin)
    frozen_now(clock.now() + devices.INVITE_TTL + timedelta(seconds=1))
    assert redeem(link, browser(admin)).status_code == 410


def test_the_invite_page_shows_a_qr_code_and_uses_the_public_address(start):
    client = start(public_url=PUBLIC)
    set_up(client)
    page = client.post("/app/enheder/invitation", data={"name": "Annes iPhone"}, headers=ORIGIN)
    assert re.search(r'<svg [^>]*class="qr"', page.text)
    assert f'value="{PUBLIC}/app/invitation/' in page.text


def test_only_a_logged_in_device_can_invite(admin):
    stranger = browser(admin)
    assert stranger.get("/app/enheder").status_code == 401
    assert stranger.post("/app/enheder/invitation", data={"name": "x"}, headers=ORIGIN).status_code == 401
    assert admin.post("/app/enheder/invitation", data={"name": "x"}).status_code == 403


def test_actions_from_a_device_carry_its_name_in_the_history(admin):
    added = admin.post("/app/tilfoej", headers=ORIGIN, follow_redirects=False,
                       data={"name": "Havregryn", "quantity": "1", "location": "1"})
    assert added.status_code in (200, 303)
    script = browser(admin)
    script.post("/app/tilfoej", headers={**ORIGIN, **bearer(stored(admin)[0]["token"])},
                data={"name": "Kaffe", "quantity": "1", "location": "1"})
    rows = admin.app.state.conn.execute(
        "SELECT p.name, e.source, e.actor FROM stock_events e JOIN stock_items s ON s.id = e.stock_item_id "
        "JOIN products p ON p.id = s.product_id ORDER BY e.id").fetchall()
    assert [tuple(r) for r in rows] == [("Havregryn", "app", "Køkkenets tablet"), ("Kaffe", "app", None)]
    assert "Køkkenets tablet" in admin.get("/app/historik").text


def test_revoking_one_device_logs_out_only_that_one(admin):
    phone = browser(admin)
    redeem(invite(admin, "Tabt telefon"), phone)
    page = admin.get("/app/enheder").text
    assert "Tabt telefon" in page and "Køkkenets tablet" in page
    [lost] = [d for d in devices.list_devices(admin.app.state.conn) if d.name == "Tabt telefon"]
    resp = admin.post(f"/app/enheder/{lost.id}/fjern", headers=ORIGIN, follow_redirects=False)
    assert resp.headers["location"] == "/app/enheder"
    assert phone.get("/app/").status_code == 401
    assert admin.get("/app/").status_code == 200


def test_revoking_your_own_device_logs_you_out(admin):
    [me] = devices.list_devices(admin.app.state.conn)
    resp = admin.post(f"/app/enheder/{me.id}/fjern", headers=ORIGIN, follow_redirects=False)
    assert resp.headers["location"] == "/app/login"
    assert admin.get("/app/").status_code == 401


def test_revoke_all_logs_out_every_device_and_voids_invites(admin):
    link = invite(admin)
    counts = auth.revoke_all(admin.app.state.conn)
    assert counts["devices"] == 1 and counts["invites"] == 1
    assert admin.get("/app/").status_code == 401
    assert redeem(link, browser(admin)).status_code == 410


def test_password_login_guesses_a_name_when_none_is_given(admin):
    phone = browser(admin)
    phone.post("/app/login", data={"password": PASSWORD}, headers={**ORIGIN, "User-Agent": "Mozilla/5.0 (iPhone)"})
    assert device_names(admin) == ["Køkkenets tablet", "iPhone"]


# --- kommandolinjen ----------------------------------------------------------------------------


@pytest.fixture
def cli(settings, monkeypatch, capsys):
    """`cli(*args)` kører `pantry-mcp` mod samme database som serveren og returnerer det, den skrev."""
    from pantry_mcp.cli import main

    for name in ("PANTRY_TOKEN", "PANTRY_PUBLIC_URL", "PANTRY_OAUTH_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PANTRY_DB", str(settings.db_path))

    def run(*args: str) -> str:
        main(list(args))
        return capsys.readouterr().out

    return run


def test_cli_invite_lets_the_first_phone_in_without_a_password(start, cli):
    """Installationer med kun PANTRY_TOKEN har ingen adgangskode. Den første telefon kommer ind sådan."""
    server = start(token=STRONG)
    out = cli("invite", "--name", "Annes iPhone", "--url", BASE + "/")
    link = re.search(r"http://\S+/app/invitation/\S+", out)[0]
    assert "▀" in out or "█" in out
    phone = browser(server)
    assert redeem(link, phone).status_code == 303
    assert phone.get("/app/").status_code == 200
    assert device_names(server) == ["Annes iPhone"]


def test_cli_invite_needs_an_address(start, cli):
    start(token=STRONG)
    with pytest.raises(SystemExit, match="--url"):
        cli("invite")


def test_cli_token_prints_the_generated_token(start, cli, monkeypatch):
    server = start()
    assert cli("token").strip() == stored(server)[0]["token"]
    monkeypatch.setenv("PANTRY_TOKEN", STRONG)
    assert cli("token").strip() == STRONG
