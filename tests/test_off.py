import httpx2
import pytest

from pantry_mcp import __version__
from pantry_mcp.services import off, stock

EAN = "4000000000001"
PRODUCT = {
    "status": 1,
    "product": {
        "product_name": "Frozen peas",
        "product_name_da": "Frosne ærter",
        "brands": "Eksempel, Eksempel Foods",
        "categories_tags": ["en:plant-based-foods", "en:frozen-foods", "en:vegetables"],
        "quantity": "450 g",
    },
}


def mock_client(handler):
    requests = []

    def record(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return handler(request)

    return httpx2.Client(transport=httpx2.MockTransport(record)), requests


def test_disabled_lookup_makes_no_call():
    client, requests = mock_client(lambda r: httpx2.Response(200, json=PRODUCT))
    assert off.lookup_ean(EAN, enabled=False, client=client) is None
    assert requests == []


def test_invalid_ean_makes_no_call():
    client, requests = mock_client(lambda r: httpx2.Response(200, json=PRODUCT))
    for ean in ("", "abc", "123", "40000000000011111"):
        assert off.lookup_ean(ean, enabled=True, client=client) is None
    assert requests == []


def test_lookup_sends_only_the_ean_with_a_neutral_user_agent():
    client, requests = mock_client(lambda r: httpx2.Response(200, json=PRODUCT))
    result = off.lookup_ean(EAN, enabled=True, client=client)
    assert result == {"name": "Frosne ærter", "brand": "Eksempel", "category": "Frost", "quantity": "450 g",
                      "source": "openfoodfacts"}
    [request] = requests
    assert request.url.host == "world.openfoodfacts.org"
    assert request.url.path == f"/api/v2/product/{EAN}.json"
    assert set(request.url.params) == {"fields"}
    assert request.headers["user-agent"] == f"pantry-mcp/{__version__}"
    assert "cookie" not in request.headers
    assert "authorization" not in request.headers


def test_lookup_passes_a_timeout():
    seen = {}

    class Recorder:
        def get(self, url, *, params, headers, timeout):
            seen["timeout"] = timeout
            return httpx2.Response(200, json=PRODUCT)

    off.lookup_ean(EAN, enabled=True, client=Recorder())
    assert 0 < seen["timeout"] <= 10


@pytest.mark.parametrize("response", [
    httpx2.Response(404, json={"status": 0}),
    httpx2.Response(200, json={"status": 0, "status_verbose": "product not found"}),
    httpx2.Response(200, json={"status": 1, "product": {"product_name": ""}}),
])
def test_unknown_products_give_none(response):
    client, _ = mock_client(lambda r: response)
    assert off.lookup_ean(EAN, enabled=True, client=client) is None


@pytest.mark.parametrize("response", [
    httpx2.Response(500),
    httpx2.Response(503),
    httpx2.Response(429),
    httpx2.Response(200, text="ikke json"),
])
def test_broken_answers_raise_unavailable(response):
    """Et svar, der ikke siger noget om varen, må ikke ligne en ukendt stregkode."""
    client, _ = mock_client(lambda r: response)
    with pytest.raises(off.Unavailable):
        off.lookup_ean(EAN, enabled=True, client=client)


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.ReadTimeout])
def test_network_errors_and_timeouts_raise_unavailable(error):
    def boom(request):
        raise error("fejl", request=request)

    client, _ = mock_client(boom)
    with pytest.raises(off.Unavailable):
        off.lookup_ean(EAN, enabled=True, client=client)


def test_parse_falls_back_to_english_name_and_unknown_category():
    data = {"status": 1, "product": {"product_name": "Oat drink", "categories_tags": ["en:something-else"]}}
    assert off.parse_product(data) == {"name": "Oat drink", "brand": None, "category": None, "quantity": None,
                                       "source": "openfoodfacts"}


def test_find_local_uses_product_ean_and_ean_alias(conn):
    stock.add_stock(conn, [{"name": "Havregryn", "quantity": 1, "location": "Skab", "ean": "5701234567892"}],
                    source="mcp")
    hit = off.find_local(conn, "5701234567892")
    assert (hit["name"], hit["source"]) == ("Havregryn", "local")
    product_id = hit["product_id"]
    conn.execute("INSERT INTO aliases (product_id, kind, value) VALUES (?, 'ean', '5701234567809')", (product_id,))
    assert off.find_local(conn, "5701234567809")["product_id"] == product_id
    assert off.find_local(conn, EAN) is None
