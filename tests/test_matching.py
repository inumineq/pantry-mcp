import pytest

from pantry_mcp.domain import Ambiguous, PantryError
from pantry_mcp.services.matching import normalize, resolve_product, search_products, words


def _product(conn, name, **cols):
    keys = ["name", "created_at", *cols]
    vals = [name, "2026-12-01T10:00:00+01:00", *cols.values()]
    return conn.execute(
        f"INSERT INTO products ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})", vals
    ).lastrowid


def _aliases(conn, product_id):
    return {(r["kind"], r["value"]) for r in conn.execute("SELECT kind, value FROM aliases WHERE product_id = ?",
                                                         (product_id,))}


def test_words_drop_punctuation_and_keep_danish_letters():
    assert words("Kokosmælk 17-19% øko.") == ["kokosmælk", "17", "19", "øko"]
    assert normalize("  LETMÆLK 1,5%  Øko. ") == "letmælk 1 5 øko"


def test_prefix_search_finds_compound_name_with_oko_suffix(conn):
    coco = _product(conn, "Kokosmælk 17-19% øko.")
    _product(conn, "Letmælk 1,5% øko.")
    assert resolve_product(conn, name="kokosmælk") == coco
    assert resolve_product(conn, name="KOKOSMÆLK øko") == coco
    assert resolve_product(conn, name="kokos") == coco


def test_fts_match_saves_the_name_as_alias(conn):
    coco = _product(conn, "Kokosmælk 17-19% øko.")
    resolve_product(conn, name="kokosmælk")
    assert ("name", "kokosmælk") in _aliases(conn, coco)


def test_exact_name_ignores_case_and_punctuation(conn):
    milk = _product(conn, "Letmælk 1,5% øko.")
    _product(conn, "Letmælk 0,5%")
    assert resolve_product(conn, name="letmælk 1,5% øko") == milk
    assert _aliases(conn, milk) == set()  # eksakte navne skal ikke gemmes som alias


def test_two_prefix_hits_are_ambiguous_with_candidates(conn):
    a = _product(conn, "Letmælk 1,5% øko.")
    b = _product(conn, "Letmælk 0,5%")
    with pytest.raises(Ambiguous) as e:
        resolve_product(conn, name="letmælk", create=True)
    assert e.value.query == "letmælk"
    assert {c["product_id"] for c in e.value.candidates} == {a, b}
    assert set(e.value.candidates[0]) == {"product_id", "name", "brand", "in_stock"}
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 2


def test_candidates_are_capped_and_list_products_in_stock_first(conn):
    ids = [_product(conn, f"Ost nr {i}") for i in range(7)]
    conn.execute("INSERT INTO stock_items (product_id, location_id, quantity, unit, added_at, last_confirmed_at)"
                 " VALUES (?, 1, 2, 'stk', 'x', 'x')", (ids[6],))
    with pytest.raises(Ambiguous) as e:
        resolve_product(conn, name="ost")
    assert len(e.value.candidates) == 5
    assert e.value.candidates[0] == {"product_id": ids[6], "name": "Ost nr 6", "brand": None, "in_stock": 2.0}


def test_search_falls_back_to_substrings_so_maelk_is_ambiguous(conn):
    _product(conn, "Letmælk 1,5% øko.")
    _product(conn, "Kokosmælk 17-19% øko.")
    assert {c["name"] for c in search_products(conn, "mælk")} == {"Letmælk 1,5% øko.", "Kokosmælk 17-19% øko."}


def test_resolve_does_not_use_substrings_so_a_new_product_is_created(conn):
    milk = _product(conn, "Letmælk 1,5% øko.")
    new = resolve_product(conn, name="Mælk", create=True)
    assert new != milk
    assert conn.execute("SELECT name FROM products WHERE id = ?", (new,)).fetchone()[0] == "Mælk"


def test_a_new_name_that_only_prefixes_a_known_product_creates_its_own(conn):
    noodles = _product(conn, "Æggenudler")
    eggs = resolve_product(conn, name="Æg", create=True)
    assert eggs != noodles
    assert conn.execute("SELECT name FROM products WHERE id = ?", (eggs,)).fetchone()[0] == "Æg"
    assert _aliases(conn, noodles) == set()


def test_a_new_name_made_of_whole_words_of_one_product_matches_it(conn):
    coco = _product(conn, "Kokosmælk 17-19% øko.")
    assert resolve_product(conn, name="Kokosmælk øko", create=True) == coco


def test_a_prefix_hit_still_reads_but_is_not_saved_as_alias(conn):
    coco = _product(conn, "Kokosmælk 17-19% øko.")
    assert resolve_product(conn, name="kokos") == coco
    assert _aliases(conn, coco) == set()


def test_unknown_without_create_is_an_error(conn):
    with pytest.raises(PantryError):
        resolve_product(conn, name="Kokosmælk")


def test_create_uses_defaults_and_detects_organic(conn):
    pid = resolve_product(conn, name="Havregryn øko.", create=True,
                          defaults={"category": "Kolonial", "default_unit": "pakke", "default_shelf_life_days": 180})
    row = conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone()
    assert (row["category"], row["default_unit"], row["default_shelf_life_days"], row["is_organic"]) == (
        "Kolonial", "pakke", 180, 1)


def test_store_ref_is_saved_and_wins_over_the_name(conn):
    pid = resolve_product(conn, name="Kokosmælk 17-19% øko.", product_ref="1001", source="handle:test", create=True)
    assert ("store_ref", "handle:test:1001") in _aliases(conn, pid)
    _product(conn, "Andet navn")
    assert resolve_product(conn, name="Andet navn", product_ref="1001", source="handle:test") == pid


def test_store_ref_is_added_to_a_product_matched_by_name(conn):
    milk = _product(conn, "Letmælk 1,5% øko.")
    assert resolve_product(conn, name="Letmælk 1,5% øko.", product_ref="2002", source="handle:test") == milk
    assert resolve_product(conn, product_ref="2002", source="handle:test") == milk


def test_ean_matches_column_and_alias(conn):
    a = _product(conn, "Rugbrød", ean="5700000000001")
    b = _product(conn, "Smør")
    assert resolve_product(conn, ean="5700000000001") == a
    assert resolve_product(conn, name="Smør", ean="5700000000002") == b
    assert resolve_product(conn, ean="5700000000002") == b


def test_new_product_gets_the_ean_column(conn):
    pid = resolve_product(conn, name="Kaffe", ean="5700000000003", create=True)
    assert conn.execute("SELECT ean FROM products WHERE id = ?", (pid,)).fetchone()[0] == "5700000000003"
    assert _aliases(conn, pid) == set()
