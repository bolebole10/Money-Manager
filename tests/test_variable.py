from datetime import date as d

from financije.core.models import Category, Transaction
from financije.core.variable import estimate_variable, full_months

FOOD, FUEL, RENT = Category(1, "Hrana", "variable"), Category(2, "Gorivo", "variable"), Category(3, "Stanovanje", "fixed")
CATS = [FOOD, FUEL, RENT]


def tx(tx_id, when, amount, cat, import_id=1):
    return Transaction(tx_id, when, amount, "x", category_id=cat.id, import_id=import_id)


def test_full_months():
    assert full_months([(d(2026, 9, 15), d(2026, 12, 16))]) == [d(2026, 10, 1), d(2026, 11, 1)]
    assert full_months([(d(2026, 9, 1), d(2026, 11, 30))]) == [d(2026, 9, 1), d(2026, 10, 1), d(2026, 11, 1)]
    assert full_months([(d(2026, 9, 2), d(2026, 9, 30))]) == []
    assert full_months([(d(2026, 1, 1), d(2026, 1, 31)), (d(2026, 3, 1), d(2026, 3, 31))]) == [
        d(2026, 1, 1), d(2026, 3, 1)]


def test_median_and_range_from_last_three_full_months():
    # Ručno: Hrana rujan 300 €, listopad 200 + 300 = 500 €, studeni 400 − 50 (povrat) = 350 €
    #   -> medijan 350 €, raspon 300–500 €.
    # Gorivo samo u listopadu 100 € -> mjeseci 0, 100, 0 -> medijan 0 €, raspon 0–100 €.
    txs = [
        tx(1, d(2026, 8, 10), -99900, FOOD),          # kolovoz: izvan zadnja 3 mjeseca
        tx(2, d(2026, 9, 3), -30000, FOOD),
        tx(3, d(2026, 10, 3), -20000, FOOD), tx(4, d(2026, 10, 20), -30000, FOOD),
        tx(5, d(2026, 11, 3), -40000, FOOD), tx(6, d(2026, 11, 4), 5000, FOOD),
        tx(7, d(2026, 12, 3), -99900, FOOD),          # prosinac nije potpun
        tx(8, d(2026, 10, 9), -10000, FUEL),
        tx(9, d(2026, 10, 5), -40000, RENT),          # fiksni trošak se ne procjenjuje
        tx(10, d(2026, 11, 9), -99900, FOOD, import_id=None),    # ručno upisana, nije s izvoda
        tx(11, d(2026, 11, 15), -99900, FOOD),        # povezana s ponavljajućom stavkom
    ]
    est = estimate_variable(txs, CATS, [(d(2026, 8, 1), d(2026, 12, 16))], linked_ids={11})
    assert est.months == [d(2026, 9, 1), d(2026, 10, 1), d(2026, 11, 1)]
    food, fuel = est.categories
    assert (food.monthly_cents, food.low_cents, food.high_cents) == (35000, 30000, 50000)
    assert [v for _, v in food.by_month] == [30000, 50000, 35000]
    assert (fuel.monthly_cents, fuel.low_cents, fuel.high_cents) == (0, 0, 10000)
    assert (est.monthly_cents, est.low_cents, est.high_cents) == (35000, 30000, 60000)


def test_fewer_months_available():
    est = estimate_variable([tx(1, d(2026, 11, 3), -10000, FOOD)], CATS, [(d(2026, 11, 1), d(2026, 12, 10))])
    assert est.months == [d(2026, 11, 1)] and est.categories[0].monthly_cents == 10000


def test_no_full_month_no_estimate():
    est = estimate_variable([tx(1, d(2026, 11, 3), -10000, FOOD)], CATS, [(d(2026, 11, 2), d(2026, 11, 30))])
    assert not est.available and est.categories == [] and est.monthly_cents == 0
