import math
from datetime import date, datetime, timedelta

import pytest

from pantry_mcp import clock
from pantry_mcp.domain import PantryError
from pantry_mcp.services import meals, stock

MONDAY = datetime(2026, 12, 7, 12, 0, tzinfo=clock.TZ)  # frozen_now i conftest
TUESDAY = "2026-12-08"
WEDNESDAY = "2026-12-09"

SHAKSHUKA = {"date": TUESDAY, "name": "Shakshuka",
             "ingredients": [{"name": "æg", "quantity": 6}, {"name": "hakkede tomater", "quantity": 400, "unit": "g"},
                             {"name": "olivenolie", "quantity": 2, "unit": "spsk"}, {"name": "salt"}]}
BOLOGNESE = {"date": WEDNESDAY, "name": "Bolognese",
             "ingredients": [{"name": "hakket oksekød", "quantity": 500, "unit": "g"},
                             {"name": "kokosmælk", "quantity": 1, "unit": "dl"}, {"name": "salt"}]}


def add(conn, name, quantity, location, **extra):
    return stock.add_stock(conn, [{"name": name, "quantity": quantity, "location": location, **extra}],
                           source="mcp")["items"][0]


def view(conn, item):
    return stock.stock_view(conn, item["id"])


def at(frozen_now, day: int):
    """Sæt tiden til mandag + `day` dage kl. 12."""
    frozen_now(MONDAY + timedelta(days=day))


def assumptions(conn):
    return conn.execute("SELECT * FROM consumption_assumptions ORDER BY id").fetchall()


def snapshot(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY id").fetchall()
            for t in ("stock_items", "stock_events", "meal_plans", "meals", "meal_ingredients",
                      "consumption_assumptions")}


def assert_replay(conn):
    for row in conn.execute("SELECT id, quantity FROM stock_items").fetchall():
        assert stock.replay_quantity(conn, row["id"]) == row["quantity"]


@pytest.fixture
def pantry(conn):
    return {
        "eggs": add(conn, "Æg", 10, "køl", best_before="2026-12-20"),
        "tomatoes": add(conn, "Hakkede tomater", 800, "skab", unit="g", best_before="2027-06-01"),
        "beef": add(conn, "Hakket oksekød", 0.5, "køl", unit="kg", category="Kød", best_before="2026-12-10"),
        "coconut": add(conn, "Kokosmælk", 400, "skab", unit="ml", best_before="2027-03-01"),
    }


def plan(conn, *dishes):
    return meals.register_meal_plan(conn, "Ugens aftensmad", list(dishes))


# --- registrering ----------------------------------------------------------------


def test_register_reserves_stock_in_its_own_unit(conn, pantry):
    res = plan(conn, SHAKSHUKA, BOLOGNESE)
    assert [m["name"] for m in res["meals"]] == ["Shakshuka", "Bolognese"]
    assert (view(conn, pantry["eggs"])["reserved"], view(conn, pantry["eggs"])["available"]) == (6.0, 4.0)
    assert view(conn, pantry["beef"])["reserved"] == 0.5  # 500 g gemt som 0,5 kg
    assert view(conn, pantry["coconut"])["reserved"] == 100.0  # 1 dl gemt som 100 ml
    assert res["meals"][0]["missing"] == []
    plan_row = conn.execute("SELECT * FROM meal_plans").fetchone()
    assert (plan_row["start_date"], plan_row["end_date"], plan_row["source"]) == (TUESDAY, WEDNESDAY, "chat")


def test_register_splits_over_items_and_reports_missing(conn):
    first = add(conn, "Æg", 4, "køl", best_before="2026-12-10")
    second = add(conn, "Æg", 1, "køl", best_before="2026-12-20")
    res = plan(conn, {"date": TUESDAY, "name": "Shakshuka", "ingredients": [{"name": "æg", "quantity": 6}]})
    assert (view(conn, first)["reserved"], view(conn, second)["reserved"]) == (4.0, 1.0)
    assert [(m["name"], m["missing"]) for m in res["meals"][0]["missing"]] == [("æg", 1.0)]


def test_packs_against_grams_reserve_and_assume_one_pack(conn, frozen_now):
    beef = add(conn, "Hakket oksekød", 3, "køl", unit="pakke")
    res = plan(conn, {"date": TUESDAY, "name": "Lasagne",
                      "ingredients": [{"name": "hakket oksekød", "quantity": 400, "unit": "g"}]})
    assert res["meals"][0]["missing"] == []
    assert view(conn, beef)["reserved"] == 1.0
    at(frozen_now, 2)
    meals.materialize_assumptions(conn)
    assert view(conn, beef)["quantity"] == 2.0
    assert_replay(conn)


def test_register_uses_default_unit_when_ingredient_unit_is_missing(conn):
    tomatoes = add(conn, "Hakkede tomater", 2, "skab", unit="dåse")
    result = plan(conn, {"date": TUESDAY, "name": "Tomatsauce",
                         "ingredients": [{"name": "hakkede tomater", "quantity": 1}]})
    assert view(conn, tomatoes)["reserved"] == 1.0
    assert result["meals"][0]["ingredients"][0]["unit"] == "stk"


def test_register_uses_default_unit_for_missing_remainder_and_empty_unit(conn):
    tomatoes = add(conn, "Hakkede tomater", 2, "skab", unit="dåse")
    result = plan(conn, {"date": TUESDAY, "name": "Tomatsauce",
                         "ingredients": [{"name": "hakkede tomater", "quantity": 3, "unit": ""}]})
    assert view(conn, tomatoes)["reserved"] == 2.0
    assert result["meals"][0]["missing"] == [
        {"name": "hakkede tomater", "missing": 1.0, "unit": "stk", "uncertain": True}
    ]


def test_register_does_not_double_book(conn):
    eggs = add(conn, "Æg", 6, "køl")
    plan(conn, {"date": TUESDAY, "name": "Shakshuka", "ingredients": [{"name": "æg", "quantity": 4}]})
    res = plan(conn, {"date": WEDNESDAY, "name": "Omelet", "ingredients": [{"name": "æg", "quantity": 4}]})
    assert view(conn, eggs)["reserved"] == 6.0
    assert [m["missing"] for m in res["meals"][0]["missing"]] == [2.0]


def test_registering_the_same_plan_again_saves_nothing_and_returns_the_saved_plan(conn):
    add(conn, "Æg", 4, "køl")
    add(conn, "Kokosmælk", 3, "skab")
    omelet = {"date": TUESDAY, "name": "Omelet",
              "ingredients": [{"name": "æg", "quantity": 6}, {"name": "kokosmælk", "quantity": 4, "unit": "dåse"},
                              {"name": "olivenolie", "quantity": 1, "unit": "spsk"}, {"name": "salt"}]}
    first = plan(conn, omelet)
    before = snapshot(conn)
    again = plan(conn, omelet)
    assert snapshot(conn) == before
    assert again["already_registered"] is True and "allerede gemt" in again["message"]
    assert (again["meal_plan_id"], again["meals"]) == (first["meal_plan_id"], first["meals"])
    assert again["meals"][0]["missing"] == [{"name": "æg", "missing": 2.0, "unit": "stk", "uncertain": False},
                                            {"name": "kokosmælk", "missing": 1.0, "unit": "dåse", "uncertain": True}]


def test_a_repeated_plan_is_only_consumed_once(conn, frozen_now):
    eggs = add(conn, "Æg", 10, "køl")
    omelet = {"date": TUESDAY, "name": "Omelet", "ingredients": [{"name": "æg", "quantity": 6}]}
    plan(conn, omelet)
    plan(conn, omelet)
    at(frozen_now, 2)
    meals.materialize_assumptions(conn)
    assert view(conn, eggs)["quantity"] == 4.0


def test_a_plan_whose_meals_were_all_skipped_can_be_registered_again(conn):
    add(conn, "Æg", 10, "køl")
    omelet = {"date": TUESDAY, "name": "Omelet", "ingredients": [{"name": "æg", "quantity": 6}]}
    first = plan(conn, omelet)
    meals.mark_meal(conn, first["meals"][0]["id"], "skipped")
    again = plan(conn, omelet)
    assert again["already_registered"] is False and again["meal_plan_id"] != first["meal_plan_id"]


def test_register_dry_run_writes_nothing(conn, pantry):
    before = snapshot(conn)
    res = meals.register_meal_plan(conn, "Uge", [SHAKSHUKA], dry_run=True)
    assert res["dry_run"] is True and res["meals"][0]["status"] == "planned"
    assert snapshot(conn) == before


@pytest.mark.parametrize("dishes", [[], [{"name": "Shakshuka"}], [{"date": TUESDAY, "name": ""}],
                                    *([{"date": TUESDAY, "name": "X", "ingredients": [{"name": "æg", "quantity": q}]}]
                                      for q in (0, math.nan, math.inf))])
def test_register_rejects_bad_input(conn, dishes):
    with pytest.raises(PantryError):
        meals.register_meal_plan(conn, "Uge", dishes)


# --- antagelser ------------------------------------------------------------------


def test_nothing_is_assumed_before_the_day_has_passed(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    frozen_now(datetime(2026, 12, 8, 23, 59, tzinfo=clock.TZ))  # sent på selve dagen
    assert meals.materialize_assumptions(conn) == {"meals": 0, "assumptions": 0, "auto_confirmed": 0}
    assert view(conn, pantry["eggs"])["quantity"] == 10.0


def test_materialize_draws_with_assumption_source_and_frees_reservation(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    at(frozen_now, 2)
    res = meals.materialize_assumptions(conn)
    assert res == {"meals": 1, "assumptions": 2, "auto_confirmed": 0}  # æg og tomater; olie og salt springes over
    eggs = view(conn, pantry["eggs"])
    assert (eggs["quantity"], eggs["reserved"]) == (4.0, 0.0)
    assert view(conn, pantry["tomatoes"])["quantity"] == 400.0
    ev = conn.execute("SELECT type, delta, source FROM stock_events WHERE stock_item_id = ? ORDER BY id DESC",
                      (pantry["eggs"]["id"],)).fetchone()
    assert tuple(ev) == ("consumed", -6.0, "assumption")
    assert conn.execute("SELECT status FROM meals").fetchone()[0] == "cooked"
    assert [a["status"] for a in assumptions(conn)] == ["pending", "pending"]


def test_materialize_is_idempotent_and_leaves_unasked_assumptions_pending(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA, BOLOGNESE)
    seen = []
    for day in range(0, 14):
        for hour in (8, 20):
            frozen_now(MONDAY.replace(hour=hour) + timedelta(days=day))
            meals.materialize_assumptions(conn)
            meals.materialize_assumptions(conn)
        events = conn.execute("SELECT COUNT(*) FROM stock_events").fetchone()[0]
        statuses = [a["status"] for a in assumptions(conn)]
        seen.append((day, view(conn, pantry["eggs"])["quantity"], len(statuses), statuses.count("confirmed"), events))
    by_day = {d: rest for d, *rest in seen}
    assert by_day[1] == [10.0, 0, 0, 4]          # tirsdag: retten er ikke passeret endnu
    assert by_day[2][:3] == [4.0, 2, 0]          # onsdag: shakshuka er trukket fra én gang
    assert by_day[3][:3] == [4.0, 4, 0]          # torsdag: bolognese også
    assert by_day[8][:3] == [4.0, 4, 0]          # endnu ikke 7 døgn
    assert by_day[9][:3] == [4.0, 4, 0]          # ingen spørgsmål er vist endnu
    assert by_day[10][:3] == [4.0, 4, 0]
    assert by_day[13][:3] == [4.0, 4, 0]
    assert len({rest[3] for d, *rest in seen if d >= 3}) == 1  # ingen nye hændelser efter torsdag
    assert view(conn, pantry["beef"])["status"] == "consumed"
    assert view(conn, pantry["coconut"])["quantity"] == 300.0
    assert_replay(conn)


def test_auto_confirmation_waits_seven_days_from_first_question(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    at(frozen_now, 2)
    meals.materialize_assumptions(conn)

    at(frozen_now, 12)
    assert meals.materialize_assumptions(conn)["auto_confirmed"] == 0
    assert {a["status"] for a in assumptions(conn)} == {"pending"}

    meals.get_pending_confirmations(conn)
    asked_at = assumptions(conn)[0]["asked_at"]
    at(frozen_now, 19)
    assert meals.materialize_assumptions(conn)["auto_confirmed"] == 2
    assert assumptions(conn)[0]["asked_at"] == asked_at


def test_materialize_takes_only_what_is_left_and_the_question_says_so(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    stock.consume_stock(conn, pantry["eggs"]["id"], 6)  # nogen har spist æg i mellemtiden: 4 tilbage
    at(frozen_now, 3)
    meals.materialize_assumptions(conn)
    assert view(conn, pantry["eggs"])["status"] == "consumed"
    [q] = [q for q in meals.get_pending_confirmations(conn)["questions"] if q["product"] == "Æg"]
    assert (q["planned"], q["assumed"]) == (6.0, 4.0)
    assert q["question"] == ("Du lavede shakshuka i tirsdags. Planen siger 6 æg, men der var kun 4 på lager, "
                             "så jeg har trukket 4 fra. Hvor mange brugte du?")
    assert_replay(conn)


def test_materialize_uses_stock_bought_after_planning(conn, frozen_now):
    plan(conn, {"date": TUESDAY, "name": "Shakshuka", "ingredients": [{"name": "æg", "quantity": 6}]})
    eggs = add(conn, "Æg", 10, "køl")
    at(frozen_now, 2)
    meals.materialize_assumptions(conn)
    assert view(conn, eggs)["quantity"] == 4.0


# --- spørgsmål -------------------------------------------------------------------


@pytest.mark.parametrize("meal_day, phrase", [(date(2026, 12, 9), "i går"), (date(2026, 12, 8), "i tirsdags"),
                                              (date(2026, 12, 6), "i søndags"), (date(2026, 12, 5), "i lørdags"),
                                              (date(2026, 12, 4), "i fredags"),
                                              (date(2026, 12, 2), "onsdag den 2. december")])
def test_when_uses_danish_weekdays(meal_day, phrase):
    assert meals.when(meal_day, date(2026, 12, 10)) == phrase


def test_questions_put_valuable_and_perishable_first_and_never_staples(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA, BOLOGNESE)
    at(frozen_now, 3)  # torsdag
    res = meals.get_pending_confirmations(conn)
    assert [q["product"] for q in res["questions"]] == ["Hakket oksekød", "Æg", "Kokosmælk"]
    assert res["remaining"] == 1  # hakkede tomater venter
    beef, eggs, coconut = res["questions"]
    assert beef["question"] == "Du lavede bolognese i går. Planen siger 0,5 kg hakket oksekød. Hvor meget brugte du?"
    assert eggs["question"] == "Du lavede shakshuka i tirsdags. Planen siger 6 æg. Hvor mange brugte du?"
    assert coconut["question"] == "Du lavede bolognese i går. Planen siger 100 ml kokosmælk. Hvor meget brugte du?"
    assert all("salt" not in q["question"] and "olie" not in q["question"] for q in res["questions"])
    assert conn.execute("SELECT COUNT(*) FROM consumption_assumptions WHERE asked_at IS NOT NULL").fetchone()[0] == 3


def test_questions_are_capped_at_three(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA, BOLOGNESE)
    at(frozen_now, 3)
    assert len(meals.get_pending_confirmations(conn, limit=10)["questions"]) == 3
    assert len(meals.get_pending_confirmations(conn, limit=1)["questions"]) == 1


def test_unshown_questions_do_not_start_the_auto_confirmation_timer(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA, BOLOGNESE)
    at(frozen_now, 3)

    result = meals.get_pending_confirmations(conn, limit=1)
    asked = conn.execute("SELECT COUNT(*) FROM consumption_assumptions WHERE asked_at IS NOT NULL").fetchone()[0]
    assert len(result["questions"]) == 1
    assert result["remaining"] == 3
    assert asked == 1

    meals.get_pending_confirmations(conn, mark_asked=False)
    asked_after_count = conn.execute(
        "SELECT COUNT(*) FROM consumption_assumptions WHERE asked_at IS NOT NULL").fetchone()[0]
    assert asked_after_count == 1


def test_uncertain_units_are_flagged_in_the_question(conn, frozen_now):
    add(conn, "Kokosmælk", 3, "skab", unit="stk")
    plan(conn, {"date": TUESDAY, "name": "Karry",
                "ingredients": [{"name": "kokosmælk", "quantity": 2, "unit": "dåse"}]})
    at(frozen_now, 2)
    [q] = meals.get_pending_confirmations(conn)["questions"]
    assert q["uncertain"] is True
    assert "regnet i antal" in q["question"]


# --- svar ------------------------------------------------------------------------


def questions_by_product(conn):
    return {q["product"]: q for q in meals.get_pending_confirmations(conn)["questions"]}


def test_yes_confirms_every_assumption_for_the_meal(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    at(frozen_now, 2)
    meal_id = conn.execute("SELECT id FROM meals").fetchone()[0]
    res = meals.confirm_consumption(conn, meal_id=meal_id)
    assert {r["status"] for r in res["resolved"]} == {"confirmed"}
    assert [a["status"] for a in assumptions(conn)] == ["confirmed", "confirmed"]
    assert view(conn, pantry["eggs"])["quantity"] == 4.0
    assert meals.get_pending_confirmations(conn)["questions"] == []


def test_corrections_and_rejection_keep_replay_in_sync(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA, BOLOGNESE)
    at(frozen_now, 3)
    qs = questions_by_product(conn)

    used_less = meals.confirm_consumption(conn, assumption_id=qs["Æg"]["assumption_id"], actual_quantity=4)
    assert used_less["resolved"][0]["status"] == "corrected"
    assert view(conn, pantry["eggs"])["quantity"] == 6.0
    last = conn.execute("SELECT type, delta, source FROM stock_events WHERE stock_item_id = ? ORDER BY id DESC",
                        (pantry["eggs"]["id"],)).fetchone()
    assert tuple(last) == ("adjusted", 2.0, "assumption")

    meals.confirm_consumption(conn, assumption_id=qs["Kokosmælk"]["assumption_id"], actual_quantity=250)
    assert view(conn, pantry["coconut"])["quantity"] == 150.0

    meals.confirm_consumption(conn, assumption_id=qs["Hakket oksekød"]["assumption_id"], rejected=True)
    beef = view(conn, pantry["beef"])
    assert (beef["quantity"], beef["status"]) == (0.5, "active")

    tomatoes = [q for q in meals.get_pending_confirmations(conn)["questions"] if q["product"] == "Hakkede tomater"]
    meals.confirm_consumption(conn, assumption_id=tomatoes[0]["assumption_id"], remaining_quantity=300)
    assert view(conn, pantry["tomatoes"])["quantity"] == 300.0

    statuses = {a["stock_item_id"]: (a["status"], a["assumed_delta"]) for a in assumptions(conn)}
    assert statuses == {pantry["eggs"]["id"]: ("corrected", -4.0), pantry["coconut"]["id"]: ("corrected", -250.0),
                        pantry["beef"]["id"]: ("rejected", 0.0), pantry["tomatoes"]["id"]: ("corrected", -500.0)}
    assert_replay(conn)


def test_answers_carry_the_callers_source_and_actor(conn, frozen_now, pantry):
    meal_id = plan(conn, SHAKSHUKA)["meals"][0]["id"]
    at(frozen_now, 2)
    qs = questions_by_product(conn)
    meals.confirm_consumption(conn, assumption_id=qs["Æg"]["assumption_id"], actual_quantity=4,
                              source="app", actor="test")
    meals.mark_meal(conn, meal_id, "skipped", source="app", actor="test")
    rows = conn.execute("SELECT type, source, actor FROM stock_events WHERE stock_item_id = ? ORDER BY id",
                        (pantry["eggs"]["id"],)).fetchall()
    assert [tuple(r) for r in rows] == [("added", "mcp", None), ("consumed", "assumption", None),
                                        ("adjusted", "app", "test"), ("adjusted", "app", "test")]


def test_putting_back_does_not_confirm_the_item(conn, frozen_now, pantry):
    """En afvisning eller en droppet ret lægger varen tilbage, men ingen har set den: ikke bekræftet."""
    beef_meal = plan(conn, SHAKSHUKA, BOLOGNESE)["meals"][1]["id"]
    added_at = {k: view(conn, v)["last_confirmed_at"] for k, v in pantry.items()}
    at(frozen_now, 3)
    qs = questions_by_product(conn)
    meals.confirm_consumption(conn, assumption_id=qs["Æg"]["assumption_id"], rejected=True)
    meals.mark_meal(conn, beef_meal, "skipped")
    for key in ("eggs", "beef", "coconut"):
        item = view(conn, pantry[key])
        assert item["quantity"] == pantry[key]["quantity"]
        assert item["last_confirmed_at"] == added_at[key]
    assert_replay(conn)
    # En rettelse med det, der er tilbage, er en observation og bekræfter stadig.
    tomatoes = questions_by_product(conn)["Hakkede tomater"]
    meals.confirm_consumption(conn, assumption_id=tomatoes["assumption_id"], remaining_quantity=300)
    assert view(conn, pantry["tomatoes"])["last_confirmed_at"] == clock.iso(clock.now())


def test_adjust_stock_can_skip_the_confirmation(conn, frozen_now):
    item = add(conn, "Letmælk", 2, "køl")
    at(frozen_now, 1)
    stock.adjust_stock(conn, item["id"], 3, confirm=False)
    after = view(conn, item)
    assert (after["quantity"], after["last_confirmed_at"]) == (3.0, item["last_confirmed_at"])
    assert stock.replay_quantity(conn, item["id"]) == 3.0


def test_using_more_than_assumed_only_takes_what_exists(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    at(frozen_now, 2)
    qs = questions_by_product(conn)
    res = meals.confirm_consumption(conn, assumption_id=qs["Æg"]["assumption_id"], actual_quantity=12)
    assert (res["resolved"][0]["taken"], res["resolved"][0]["shortfall"]) == (10.0, 2.0)
    assert view(conn, pantry["eggs"])["status"] == "consumed"
    assert_replay(conn)


def test_confirm_validates_arguments(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    at(frozen_now, 2)
    meal_id = conn.execute("SELECT id FROM meals").fetchone()[0]
    for kwargs in [{}, {"assumption_id": 1, "meal_id": meal_id}, {"meal_id": meal_id, "actual_quantity": 2},
                   {"assumption_id": 1, "actual_quantity": 2, "rejected": True},
                   {"assumption_id": 1, "actual_quantity": -1}, {"assumption_id": 999},
                   {"assumption_id": 1, "actual_quantity": math.nan},
                   {"assumption_id": 1, "remaining_quantity": math.inf}]:
        with pytest.raises(PantryError):
            meals.confirm_consumption(conn, **kwargs)


def test_confirm_dry_run_writes_nothing(conn, frozen_now, pantry):
    plan(conn, SHAKSHUKA)
    at(frozen_now, 2)
    meals.materialize_assumptions(conn)
    before = snapshot(conn)
    res = meals.confirm_consumption(conn, assumption_id=1, rejected=True, dry_run=True)
    assert res["items"][0]["quantity"] == 10.0
    assert snapshot(conn) == before


# --- mark_meal -------------------------------------------------------------------


def test_skipping_a_planned_meal_releases_the_reservation(conn, frozen_now, pantry):
    res = plan(conn, SHAKSHUKA)
    meal_id = res["meals"][0]["id"]
    meals.mark_meal(conn, meal_id, "skipped")
    assert view(conn, pantry["eggs"])["available"] == 10.0
    at(frozen_now, 5)
    assert meals.materialize_assumptions(conn)["meals"] == 0
    assert view(conn, pantry["eggs"])["quantity"] == 10.0


def test_skipping_after_the_assumption_puts_everything_back(conn, frozen_now, pantry):
    meal_id = plan(conn, SHAKSHUKA)["meals"][0]["id"]
    at(frozen_now, 2)
    meals.materialize_assumptions(conn)
    res = meals.mark_meal(conn, meal_id, "skipped")
    assert res["rolled_back"] == 2
    assert view(conn, pantry["eggs"])["quantity"] == 10.0
    assert view(conn, pantry["tomatoes"])["quantity"] == 800.0
    assert {a["status"] for a in assumptions(conn)} == {"rejected"}
    assert meals.get_pending_confirmations(conn)["questions"] == []
    assert_replay(conn)


def test_cooked_early_draws_now_and_planned_again_restores(conn, pantry):
    meal_id = plan(conn, SHAKSHUKA)["meals"][0]["id"]
    meals.mark_meal(conn, meal_id, "cooked")
    assert view(conn, pantry["eggs"])["quantity"] == 4.0
    assert meals.mark_meal(conn, meal_id, "cooked")["rolled_back"] == 0  # to gange trækker ikke igen
    assert view(conn, pantry["eggs"])["quantity"] == 4.0
    meals.mark_meal(conn, meal_id, "planned")
    eggs = view(conn, pantry["eggs"])
    assert (eggs["quantity"], eggs["reserved"]) == (10.0, 6.0)
    assert_replay(conn)


def test_mark_meal_rejects_unknown_status_and_meal(conn):
    with pytest.raises(PantryError):
        meals.mark_meal(conn, 1, "eaten")
    with pytest.raises(PantryError):
        meals.mark_meal(conn, 999, "skipped")


# --- tools -----------------------------------------------------------------------


async def call(server, name, **args):
    result = await server.call_tool(name, args)
    assert not result.is_error, result.content
    return result.structured_content


async def test_tools_full_flow(server, conn, frozen_now, pantry):
    res = await call(server, "register_meal_plan", title="Ugens aftensmad", meals=[SHAKSHUKA, BOLOGNESE])
    assert res["status"] == "ok"
    shakshuka_id = res["meals"][0]["id"]
    assert view(conn, pantry["eggs"])["reserved"] == 6.0

    at(frozen_now, 2)
    pending = await call(server, "get_pending_confirmations")
    assert pending["status"] == "ok"
    assert pending["questions"][0]["question"] == ("Du lavede shakshuka i går. Planen siger 6 æg. "
                                                   "Hvor mange brugte du?")

    answered = await call(server, "confirm_consumption", meal_id=shakshuka_id)
    assert {r["status"] for r in answered["resolved"]} == {"confirmed"}

    at(frozen_now, 3)
    beef = next(q for q in (await call(server, "get_pending_confirmations"))["questions"]
                if q["product"] == "Hakket oksekød")
    fixed = await call(server, "confirm_consumption", assumption_id=beef["assumption_id"], actual_quantity=0.4)
    assert fixed["items"][0]["quantity"] == 0.1

    bolognese_id = res["meals"][1]["id"]
    skipped = await call(server, "mark_meal", meal_id=bolognese_id, status="skipped")
    assert skipped["meal"]["status"] == "skipped"
    assert view(conn, pantry["beef"])["quantity"] == 0.5
    assert_replay(conn)


async def test_tool_repeated_meal_plan_answers_with_the_saved_plan(server, conn, pantry):
    first = await call(server, "register_meal_plan", title="Ugens aftensmad", meals=[SHAKSHUKA])
    again = await call(server, "register_meal_plan", title="Ugens aftensmad", meals=[SHAKSHUKA])
    assert again["status"] == "ok" and again["already_registered"] is True
    assert again["meal_plan_id"] == first["meal_plan_id"]
    assert view(conn, pantry["eggs"])["reserved"] == 6.0


async def test_tool_errors_are_structured(server):
    res = await call(server, "confirm_consumption")
    assert res["status"] == "error"
    res = await call(server, "mark_meal", meal_id=42, status="skipped")
    assert res["status"] == "error"
