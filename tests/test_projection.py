from datetime import date as d

import pytest

from financije.core.models import RecurringItem, Rule, Transaction
from financije.core.projection import project

ITEMS = [
    RecurringItem(1, "Plaća", 150000, Rule("last_workday")),
    RecurringItem(2, "Najam", -40000, Rule("monthly_day", day=5, shift="next_workday")),
    RecurringItem(3, "Netflix", -1199, Rule("monthly_day", day=15)),
]


def test_hand_computed_example():
    # Ručni izračun, stanje 500,00 € na 27.11.2026.:
    #   30.11. Plaća      +1500,00 -> 2000,00
    #    7.12. Najam       -400,00 -> 1600,00   (5.12. je subota)
    #   15.12. Netflix      -11,99 -> 1588,01
    #   20.12. Poklon      -120,00 -> 1468,01   (planirana jednokratna stavka)
    #   31.12. Plaća      +1500,00 -> 2968,01
    #    5.1.  Najam       -400,00 -> 2568,01
    #   15.1.  Netflix      -11,99 -> 2556,02
    #   29.1.  Plaća      +1500,00 -> 4056,02   (31.1. je nedjelja)
    tx = [Transaction(None, d(2026, 12, 20), -12000, "Poklon"),
          Transaction(None, d(2026, 11, 27), -999, "Već uračunato u stanje")]
    p = project(d(2026, 11, 27), 50000, d(2027, 1, 31), ITEMS, tx)

    assert len(p.days) == 65
    assert p.days[0].date == d(2026, 11, 28) and p.days[-1].date == d(2027, 1, 31)
    assert p.month_ends == [(d(2026, 11, 30), 200000), (d(2026, 12, 31), 296801), (d(2027, 1, 31), 405602)]
    by_date = {day.date: day for day in p.days}
    assert [e.label for e in by_date[d(2026, 12, 7)].entries] == ["Najam"]
    assert by_date[d(2026, 12, 20)].entries[0].kind == "one_off"
    assert by_date[d(2026, 12, 20)].balance_cents == 146801
    assert (p.min_balance_cents, p.min_date) == (50000, d(2026, 11, 28))


def test_same_day_order_recurring_first():
    items = [RecurringItem(1, "Plaća", 150000, Rule("monthly_day", day=10)),
             RecurringItem(2, "Najam", -40000, Rule("monthly_day", day=10))]
    tx = [Transaction(None, d(2026, 12, 10), -1000, "Kava")]
    p = project(d(2026, 12, 1), 0, d(2026, 12, 10), items, tx)
    assert [e.label for e in p.days[-1].entries] == ["Najam", "Plaća", "Kava"]
    assert p.days[-1].balance_cents == 109000


def test_minimum_goes_negative():
    p = project(d(2026, 12, 1), 30000, d(2026, 12, 31), ITEMS[:2], [])
    assert (p.min_balance_cents, p.min_date) == (-10000, d(2026, 12, 7))
    assert p.month_ends == [(d(2026, 12, 31), 140000)]


def test_inactive_and_ended_items_ignored():
    items = [RecurringItem(1, "Stara pretplata", -1000, Rule("monthly_day", day=10), end_date=d(2026, 11, 30)),
             RecurringItem(2, "Pauzirano", -2000, Rule("monthly_day", day=10), active=False)]
    p = project(d(2026, 12, 1), 10000, d(2026, 12, 31), items, [])
    assert all(not day.entries for day in p.days)
    assert p.month_ends == [(d(2026, 12, 31), 10000)]


def test_empty_range_and_invalid():
    p = project(d(2026, 12, 1), 30000, d(2026, 12, 1), ITEMS, [])
    assert p.days == [] and p.month_ends == []
    assert (p.min_balance_cents, p.min_date) == (30000, d(2026, 12, 1))
    with pytest.raises(ValueError):
        project(d(2026, 12, 2), 0, d(2026, 12, 1), ITEMS, [])


# --- M5: promjenjivi troškovi, zaostale i već plaćene stavke -------------------------

from financije.core.models import Category                                  # noqa: E402
from financije.core.projection import ProjectionEntry                       # noqa: E402
from financije.core.variable import CategoryEstimate, VariableEstimate      # noqa: E402


def estimate(monthly, low, high):
    cat = CategoryEstimate(Category(1, "Hrana", "variable"), monthly, low, high, [])
    return VariableEstimate([d(2026, 11, 1)], [cat])


def test_hand_computed_with_variable_spending():
    # Ručni izračun, stanje 1000,00 € na 30.11.2026., promjenjivi troškovi 310 €/mj.
    # (optimistično 155 €, pesimistično 620 €); prosinac ima 31 dan -> 10 € (5 €, 20 €) dnevno.
    #    7.12. Najam  -400 -> 1000 − 400 − 7·10  =  530,00
    #   30.12.        -> 1000 − 400 − 30·10 =  300,00  (najniže, dan prije plaće)
    #   31.12. Plaća +1500 -> 1000 − 400 + 1500 − 310 = 1790,00
    # pesimistično 30.12.: 1000 − 400 − 30·20 = 0,00; 31.12.: 1000 − 400 + 1500 − 620 = 1480,00
    # optimistično 31.12.: 1000 − 400 + 1500 − 155 = 1945,00
    items = ITEMS[:2]
    p = project(d(2026, 11, 30), 100000, d(2026, 12, 31), items, [], variable=estimate(31000, 15500, 62000))
    assert p.days[0].balance_cents == 99000
    assert p.day(d(2026, 12, 7)).balance_cents == 53000
    assert (p.min_balance_cents, p.min_date) == (30000, d(2026, 12, 30))
    assert (p.min_low_cents, p.min_low_date) == (0, d(2026, 12, 30))
    last = p.day(d(2026, 12, 31))
    assert (last.balance_cents, last.high_cents, last.low_cents) == (179000, 194500, 148000)
    assert last.variable_cents == 31000
    assert p.month_ends == [(d(2026, 12, 31), 179000)] and p.has_range


def test_variable_rate_follows_month_length():
    # Od 31.12. do 28.2.: puni siječanj i puna veljača -> točno 2 × 280 €, bez greške zaokruživanja.
    p = project(d(2026, 12, 31), 100000, d(2027, 2, 28), [], [], variable=estimate(28000, 28000, 28000))
    assert p.day(d(2027, 1, 31)).balance_cents == 72000
    assert p.day(d(2027, 2, 28)).balance_cents == 44000
    assert not p.has_range


def test_overdue_on_first_day_and_settled_skipped():
    overdue = [ProjectionEntry(d(2026, 11, 30), -40000, "Najam za studeni (zaostalo)", "overdue")]
    settled = {(2, d(2026, 12, 7))}                 # prosinački najam već plaćen unaprijed
    p = project(d(2026, 11, 30), 100000, d(2026, 12, 31), ITEMS[1:2], [], overdue=overdue, settled=settled)
    first = p.days[0]
    assert first.date == d(2026, 12, 1) and [e.kind for e in first.entries] == ["overdue"]
    assert first.balance_cents == 60000
    assert all(e.kind != "recurring" for day in p.days for e in day.entries)
    assert p.days[-1].balance_cents == 60000
