from dataclasses import replace

from fastapi.testclient import TestClient

from pantry_mcp.app import HomeAssistantIngress, create_app

PREFIX = "/api/hassio_ingress/demo"
ORIGIN = "https://homeassistant.example"
HEADERS = {"X-Forwarded-Prefix": PREFIX, "X-Forwarded-Host": "homeassistant.example", "X-Remote-User-Name": "Kokken"}


def test_home_assistant_serves_prefixed_pages_and_logs_its_user(settings):
    app = create_app(replace(settings, host="127.0.0.1", home_assistant_ingress=True))
    with TestClient(app, base_url="http://pantry:8000", client=(HomeAssistantIngress.SUPERVISOR, 2000)) as client:
        redirect = client.get("/app", headers=HEADERS, follow_redirects=False)
        assert redirect.headers["location"] == PREFIX + "/app/"

        page = client.get("/app/tilfoej", headers=HEADERS)
        assert page.status_code == 200
        assert page.headers["X-Frame-Options"] == "SAMEORIGIN"
        assert "frame-ancestors 'self'" in page.headers["Content-Security-Policy"]
        assert f'action="{PREFIX}/app/tilfoej"' in page.text
        assert f'src="{PREFIX}/static/scanner.js?' in page.text
        assert 'rel="manifest"' not in page.text

        result = client.post("/app/tilfoej", headers={**HEADERS, "Origin": ORIGIN},
                             data={"name": "Æbler", "quantity": "2", "unit": "stk", "location": "Køleskab"})
        assert result.status_code == 200
        assert app.state.conn.execute("SELECT actor FROM stock_events").fetchone()[0] == "Kokken"
        assert client.get("/mcp", headers=HEADERS).status_code == 403
        assert client.get("/app/enheder", headers=HEADERS).status_code == 403


def test_home_assistant_only_allows_local_health_check_outside_ingress(settings):
    app = create_app(replace(settings, host="127.0.0.1", home_assistant_ingress=True))
    with TestClient(app, client=("127.0.0.1", 2000)) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/app/").status_code == 403
