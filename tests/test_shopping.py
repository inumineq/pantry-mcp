from datetime import timedelta

import pytest

from pantry_mcp import clock
from pantry_mcp.domain import Source
from pantry_mcp.services import baseline, shopping, stock


def ms(seconds=0):
    """Telefonens tid for et tryk i millisekunder, `seconds` fra serverens nu."""
    return int(clock.now().timestamp() * 1000) + seconds * 1000


def check(line, checked, *, op, at=None, seen=None):
    change = {"op": op, "kind": "check", "line": line, "checked": checked, "at": ms() if at is None else at}
    if seen is not None:
        change["seen"] = seen
    return change


def add_line(line, text, *, op=None, at=None):
    return {"op": op or "add-" + line[2:], "kind": "add", "line": line, "text": text, "at": ms() if at is None else at}


def remove(line):
    return {"op": "rm-" + line[2:], "kind": "remove", "line": line, "at": ms()}


def apply(conn, *changes):
    return shopping.apply_changes(conn, list(changes), source=Source.APP)


def mark(conn):
    return shopping.get_list(conn)["mark"]


def suggestion(conn, name):
    return next((s for s in shopping.get_list(conn)["suggestions"] if s["name"] == name), None)


def free(conn):
    return {f["text"]: f for f in shopping.get_list(conn)["free_lines"]}


def put(conn, name, quantity, unit, location, **extra):
    return stock.add_stock(conn, [{"name": name, "quantity": quantity, "unit": unit, "location": location, **extra}],
                           source="import")["items"][0]


def tomatoes(conn):
    """Én dåse på lager og en baseline på fire: forslaget mangler tre."""
    put(conn, "Hakkede tomater", 1, "dåse", "Skab", category="Kolonial")
    b = baseline.manage_baseline(conn, "add", name="Hakkede tomater", min_quantity=4, unit="dåse")["baseline"][0]
    return f"b:{b['id']}"


def stocked_events(conn):
    return conn.execute("SELECT COUNT(*) FROM stock_events WHERE type = 'added' AND source = 'app'").fetchone()[0]


def stock_lines(conn, keys, choices=None):
    return shopping.stock_lines(conn, keys, choices, source=Source.APP)


# --- parse_line -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "expected"), [
    ("2 mælk", (2.0, None, "mælk")),
    ("500 g hakket okse", (500.0, "g", "hakket okse")),
    ("500g hakket okse", (500.0, "g", "hakket okse")),
    ("1,5 l letmælk", (1.5, "l", "letmælk")),
    ("2 x æg", (2.0, None, "æg")),
    ("2x æg", (2.0, None, "æg")),
    ("2 dåser tomater", (2.0, "dåse", "tomater")),
    ("2 xylitol tyggegummi", (2.0, None, "xylitol tyggegummi")),
    ("bagepapir", (None, None, "bagepapir")),
    ("Kokosmælk 17-19%", (None, None, "Kokosmælk 17-19%")),
    ("2 g", (None, None, "2 g")),
    ("0 mælk", (None, None, "0 mælk")),
    ("  2   mælk ", (2.0, None, "mælk")),
])
def test_parse_line_reads_a_leading_quantity_and_unit(text, expected):
    parsed = shopping.parse_line(text)
    assert (parsed["quantity"], parsed["unit"], parsed["name"]) == expected


# --- kryds: LWW ----------------------------------------------------------------------------------


def test_an_old_check_from_an_offline_queue_loses_to_a_newer_one(conn):
    key = tomatoes(conn)
    seen = mark(conn)
    apply(conn, check(key, True, at=ms(-60), op="phone-a-1", seen=seen))
    apply(conn, check(key, False, at=ms(-600), op="phone-b-1", seen=seen))  # B's kø, trykket før A
    assert suggestion(conn, "Hakkede tomater")["checked"] is True
    apply(conn, check(key, False, at=ms(-30), op="phone-b-2", seen=seen))
    assert suggestion(conn, "Hakkede tomater")["checked"] is False


def test_the_same_change_twice_does_nothing(conn):
    key = tomatoes(conn)
    tick = check(key, True, at=ms(-10), op="phone-a-1", seen=mark(conn))
    first, again = apply(conn, tick), apply(conn, tick)
    assert (first["applied"], again["applied"], again["ignored"]) == (1, 0, 1)
    apply(conn, check(key, False, at=ms(-5), op="phone-a-2", seen=mark(conn)))
    apply(conn, tick)
    assert suggestion(conn, "Hakkede tomater")["checked"] is False


def test_two_taps_in_the_same_millisecond_end_the_same_whatever_order_they_arrive_in(conn):
    put(conn, "Havregryn", 0.1, "kg", "Skab")
    put(conn, "Rosiner", 0.1, "kg", "Skab")
    keys = [f"b:{baseline.manage_baseline(conn, 'add', name=n, min_quantity=1, unit='kg')['baseline'][0]['id']}"
            for n in ("Havregryn", "Rosiner")]
    seen, at = mark(conn), ms(-1)
    apply(conn, check(keys[0], True, at=at, op="aaaa-0001", seen=seen), check(keys[0], False, at=at, op="zzzz-0001",
                                                                             seen=seen))
    apply(conn, check(keys[1], False, at=at, op="zzzz-0001", seen=seen), check(keys[1], True, at=at, op="aaaa-0001",
                                                                              seen=seen))
    assert [suggestion(conn, n)["checked"] for n in ("Havregryn", "Rosiner")] == [False, False]


def test_a_phone_clock_that_runs_ahead_cannot_lock_a_check(conn, frozen_now):
    key = tomatoes(conn)
    apply(conn, check(key, True, at=ms(3600), op="fast-clock", seen=mark(conn)))
    frozen_now(clock.now() + timedelta(seconds=5))
    apply(conn, check(key, False, at=ms(), op="right-clock", seen=mark(conn)))
    assert suggestion(conn, "Hakkede tomater")["checked"] is False


def test_a_free_line_can_be_checked_and_unchecked(conn):
    apply(conn, add_line("f:paper-001", "bagepapir"), check("f:paper-001", True, op="tick-0001", at=ms(-2)))
    assert free(conn)["bagepapir"]["checked"] is True
    apply(conn, check("f:paper-001", False, op="tick-0002", at=ms(-1)))
    assert free(conn)["bagepapir"]["checked"] is False


def test_a_removed_line_stays_removed_when_its_add_is_sent_again(conn):
    add = add_line("f:paper-001", "bagepapir")
    apply(conn, add, remove("f:paper-001"))
    again = apply(conn, add, check("f:paper-001", True, op="tick-0001"))
    assert free(conn) == {}
    assert (again["applied"], again["ignored"]) == (0, 2)


def test_a_bad_change_is_rejected_without_blocking_the_rest(conn):
    key = tomatoes(conn)
    result = apply(conn, check(key, True, op="no-seen-01"), {"op": "x"}, "tekst",
                   add_line("f:paper-001", "bagepapir"), add_line("f:empty-001", "   "))
    assert [r["op"] for r in result["rejected"]] == ["no-seen-01", "x", None, "add-empty-001"]
    assert "seen" in result["rejected"][0]["message"]
    assert list(free(conn)) == ["bagepapir"]
    assert suggestion(conn, "Hakkede tomater")["checked"] is False


# --- kryds: levetid målt i lagerhændelser -------------------------------------------------------


def test_new_stock_after_the_list_the_phone_saw_lifts_the_check(conn):
    key = tomatoes(conn)
    apply(conn, check(key, True, op="tick-0001", seen=mark(conn)))
    assert suggestion(conn, "Hakkede tomater")["checked"] is True
    put(conn, "Hakkede tomater", 1, "dåse", "Skab")
    row = suggestion(conn, "Hakkede tomater")
    assert (row["missing"], row["checked"]) == (2, False)


def test_the_check_survives_when_the_suggestion_disappears_without_new_stock(conn):
    key = tomatoes(conn)
    baseline_id = int(key[2:])
    apply(conn, check(key, True, op="tick-0001", seen=mark(conn)))
    baseline.manage_baseline(conn, "update", baseline_id=baseline_id, min_quantity=1)
    assert suggestion(conn, "Hakkede tomater") is None
    baseline.manage_baseline(conn, "update", baseline_id=baseline_id, min_quantity=4)
    assert suggestion(conn, "Hakkede tomater")["checked"] is True


def test_moving_stock_does_not_lift_the_check(conn):
    key = tomatoes(conn)
    apply(conn, check(key, True, op="tick-0001", seen=mark(conn)))
    stock.move_stock(conn, "Hakkede tomater", "Lager", quantity=0.5)
    assert suggestion(conn, "Hakkede tomater")["checked"] is True


def test_an_offline_check_from_before_a_restock_is_lifted_by_it(conn):
    key = tomatoes(conn)
    seen_offline = mark(conn)
    put(conn, "Hakkede tomater", 1, "dåse", "Skab")  # en anden pakker en levering ud imens
    result = apply(conn, check(key, True, op="queued-01", seen=seen_offline))
    assert result["applied"] == 1
    assert suggestion(conn, "Hakkede tomater")["checked"] is False


def test_a_seen_mark_from_the_future_is_set_back_to_the_servers_own(conn):
    key = tomatoes(conn)
    apply(conn, check(key, True, op="tick-0001", seen=10**9))
    put(conn, "Hakkede tomater", 1, "dåse", "Skab")
    assert suggestion(conn, "Hakkede tomater")["checked"] is False


def test_a_category_check_is_lifted_by_new_stock_in_the_category(conn):
    put(conn, "Fuldkornspasta", 1, "pakke", "Skab", category="Pasta")
    b = baseline.manage_baseline(conn, "add", category="pasta", min_quantity=3, unit="pakke")["baseline"][0]
    apply(conn, check(f"b:{b['id']}", True, op="tick-0001", seen=mark(conn)))
    put(conn, "Spaghetti", 1, "pakke", "Skab", category="Pasta")
    assert suggestion(conn, "pasta")["checked"] is False


# --- læg på lager (B5) ----------------------------------------------------------------------------


def test_stocking_twice_stocks_once(conn):
    key = tomatoes(conn)
    apply(conn, add_line("f:paper-001", "bagepapir"), check(key, True, op="tick-0001", seen=mark(conn)),
          check("f:paper-001", True, op="tick-0002"))
    first = stock_lines(conn, [key, "f:paper-001"])
    again = stock_lines(conn, [key, "f:paper-001"])  # svaret gik tabt, og telefonen prøver igen
    assert [o["status"] for o in first["outcomes"]] == ["stocked", "stocked"]
    assert [o["status"] for o in again["outcomes"]] == ["skipped", "skipped"]
    assert stocked_events(conn) == 2
    tomato = first["outcomes"][0]["item"]
    assert (tomato["product"], tomato["quantity"], tomato["unit"], tomato["location"]) == (
        "Hakkede tomater", 3.0, "dåse", "Skab")
    assert suggestion(conn, "Hakkede tomater") is None and free(conn) == {}
    row = conn.execute("SELECT stock_item_id FROM shopping_lines WHERE id = 'paper-001'").fetchone()
    assert row[0] == first["outcomes"][1]["item"]["id"]


def test_only_checked_lines_are_stocked(conn):
    key = tomatoes(conn)
    apply(conn, add_line("f:paper-001", "bagepapir"))
    result = stock_lines(conn, [key, "f:paper-001", "f:unknown-01", "nonsens"])
    assert [o["status"] for o in result["outcomes"]] == ["skipped"] * 4
    assert stocked_events(conn) == 0


def test_eggs_on_the_list_become_a_new_product_and_not_egg_noodles(conn):
    noodles = put(conn, "Æggenudler", 1, "pakke", "Skab")
    apply(conn, add_line("f:eggs-0001", "æg"), check("f:eggs-0001", True, op="tick-0001"))
    [outcome] = stock_lines(conn, ["f:eggs-0001"])["outcomes"]
    assert outcome["status"] == "stocked"
    assert outcome["item"]["product"] == "æg" and outcome["item"]["product_id"] != noodles["product_id"]
    assert stock.stock_view(conn, noodles["id"])["quantity"] == 1.0


@pytest.mark.parametrize(("text", "quantity", "unit"), [("2 mælk", 2.0, "stk"), ("500 g hakket okse", 500.0, "g"),
                                                         ("kaffe", 1.0, "stk")])
def test_a_quantity_first_in_the_line_is_the_amount_stocked(conn, text, quantity, unit):
    apply(conn, add_line("f:line-0001", text), check("f:line-0001", True, op="tick-0001"))
    [outcome] = stock_lines(conn, ["f:line-0001"])["outcomes"]
    assert (outcome["item"]["quantity"], outcome["item"]["unit"]) == (quantity, unit)


def test_a_free_line_lands_where_the_product_last_was(conn):
    put(conn, "Smør", 1, "stk", "Fryser")
    apply(conn, add_line("f:butter-01", "smør"), check("f:butter-01", True, op="tick-0001"))
    [outcome] = stock_lines(conn, ["f:butter-01"])["outcomes"]
    assert (outcome["item"]["product"], outcome["item"]["location"]) == ("Smør", "Fryser")


def pasta_category(conn):
    """Kategorien Pasta skal have to pakker; lageret er tomt for pasta, men kender Fuldkornspasta."""
    pasta = put(conn, "Fuldkornspasta", 1, "pakke", "Skab", category="Pasta")
    stock.consume_stock(conn, pasta["id"], "brugt")
    b = baseline.manage_baseline(conn, "add", category="Pasta", min_quantity=2, unit="pakke")["baseline"][0]
    key = f"b:{b['id']}"
    apply(conn, check(key, True, op="tick-0001", seen=mark(conn)))
    return key, pasta["product_id"]


def test_a_category_line_asks_which_product_and_stocks_the_chosen_one(conn):
    key, pasta_id = pasta_category(conn)
    [asked] = stock_lines(conn, [key])["outcomes"]
    assert (asked["status"], asked["question"]) == ("needs_choice", "Hvilken vare i Pasta blev det?")
    assert [c["product_id"] for c in asked["candidates"]] == [pasta_id]
    assert stocked_events(conn) == 0

    [chosen] = stock_lines(conn, [key], {key: {"product_id": pasta_id}})["outcomes"]
    assert (chosen["status"], chosen["item"]["product_id"], chosen["item"]["quantity"]) == ("stocked", pasta_id, 2.0)
    assert suggestion(conn, "Pasta") is None


def test_a_category_line_can_take_the_name_of_another_product(conn):
    key, _ = pasta_category(conn)
    [chosen] = stock_lines(conn, [key], {key: {"name": "Penne"}})["outcomes"]
    assert (chosen["status"], chosen["item"]["product"], chosen["item"]["category"]) == ("stocked", "Penne", "Pasta")
    assert suggestion(conn, "Pasta") is None  # Penne tæller med i kategorien


def test_an_ambiguous_free_line_waits_for_a_choice_while_the_rest_is_stocked(conn):
    fine = put(conn, "Havregryn fine", 1, "pakke", "Skab")
    put(conn, "Havregryn grove", 1, "pakke", "Skab")
    apply(conn, add_line("f:oats-0001", "havregryn"), add_line("f:paper-001", "bagepapir"),
          check("f:oats-0001", True, op="tick-0001"), check("f:paper-001", True, op="tick-0002"))
    asked, paper = stock_lines(conn, ["f:oats-0001", "f:paper-001"])["outcomes"]
    assert (asked["status"], paper["status"]) == ("needs_choice", "stocked")
    assert {c["name"] for c in asked["candidates"]} == {"Havregryn fine", "Havregryn grove"}
    assert free(conn)["havregryn"]["checked"] is True

    [chosen] = stock_lines(conn, ["f:oats-0001"], {"f:oats-0001": {"product_id": fine["product_id"]}})["outcomes"]
    assert (chosen["status"], chosen["item"]["product_id"]) == ("stocked", fine["product_id"])
    assert free(conn) == {}


def test_stocking_dry_run_writes_nothing(conn):
    key = tomatoes(conn)
    apply(conn, check(key, True, op="tick-0001", seen=mark(conn)))
    result = shopping.stock_lines(conn, [key], source=Source.APP, dry_run=True)
    assert result["outcomes"][0]["status"] == "stocked"
    assert stocked_events(conn) == 0 and suggestion(conn, "Hakkede tomater")["checked"] is True


# --- assistentens linjer --------------------------------------------------------------------------


def test_the_assistant_adding_the_same_lines_again_makes_no_duplicates(conn):
    first = shopping.add_lines(conn, ["bagepapir", "2 mælk", "Bagepapir"], source=Source.MCP)
    again = shopping.add_lines(conn, ["BAGEPAPIR", " 2  mælk"], source=Source.MCP)
    assert [line["text"] for line in first["added"]] == ["bagepapir", "2 mælk"]
    assert [line["text"] for line in first["existing"]] == ["bagepapir"]
    assert again["added"] == [] and [line["text"] for line in again["existing"]] == ["bagepapir", "2 mælk"]
    lines = free(conn)
    assert list(lines) == ["bagepapir", "2 mælk"]
    assert (lines["2 mælk"]["name"], lines["2 mælk"]["quantity"], lines["2 mælk"]["added_by"]) == ("mælk", 2.0, "mcp")


def test_the_assistant_can_add_a_line_again_once_the_old_one_is_gone(conn):
    [line] = shopping.add_lines(conn, ["bagepapir"], source=Source.MCP)["added"]
    apply(conn, remove(line["key"]))
    assert len(shopping.add_lines(conn, ["bagepapir"], source=Source.MCP)["added"]) == 1


def test_the_assistant_dry_run_adds_nothing(conn):
    result = shopping.add_lines(conn, ["kaffe"], source=Source.MCP, dry_run=True)
    assert [line["text"] for line in result["added"]] == ["kaffe"] and free(conn) == {}


def test_unknown_baseline_id_is_rejected_without_blocking_a_valid_line(conn):
    rejected = check("b:9223372036854775808", True, op="missing-001", seen=0)
    result = apply(conn, rejected, add_line("f:paper-001", "bagepapir"))
    assert [row["op"] for row in result["rejected"]] == ["missing-001"]
    assert result["applied"] == 1
