from datetime import date as d

import pytest

from financije.core.forecast import build_forecast
from financije.core.importer import import_statement
from financije.core.models import RecurringItem, Rule
from financije.core.sample_data import create_demo
from financije.core.storage import Storage


@pytest.fixture
def demo(tmp_path):
    with Storage(tmp_path / "demo.db") as db:
        create_demo(db, tmp_path / "izvodi", today=d(2026, 12, 16))
        yield db


def overdue_entries(fc):
    return [(e.label, e.amount_cents) for e in fc.projection.days[0].entries if e.kind == "overdue"]


def test_starts_from_statement_balance(demo):
    fc = build_forecast(demo)
    p = fc.projection
    assert (p.start_date, p.start_balance_cents, fc.source) == (d(2026, 12, 16), 29299, "import")
    assert p.end_date == d(2027, 3, 16)


def test_missing_salary_and_rent_are_overdue(demo):
    fc = build_forecast(demo)
    assert overdue_entries(fc) == [("Najam za rujan (zaostalo)", -40000), ("Plaća za studeni (zaostalo)", 145000)]
    without = build_forecast(demo, include_overdue=False)
    assert overdue_entries(without) == []
    for a, b in zip(fc.projection.days, without.projection.days):
        assert a.balance_cents - b.balance_cents == 145000 - 40000


def test_skipping_missing_salary_visibly_lowers_projection(demo):
    before = build_forecast(demo).projection.days[-1].balance_cents
    salary = next(i for i in demo.list_recurring() if i.name == "Plaća")
    demo.set_manual_link(salary.id, d(2026, 11, 30), None)      # plaća za studeni neće doći
    after = build_forecast(demo)
    assert ("Plaća za studeni (zaostalo)", 145000) not in overdue_entries(after)
    assert before - after.projection.days[-1].balance_cents == 145000


def test_variable_estimate_from_last_full_months(demo):
    fc = build_forecast(demo)
    assert fc.estimate.months == [d(2026, 9, 1), d(2026, 10, 1), d(2026, 11, 1)]
    assert {c.category.name for c in fc.estimate.categories} == {"Hrana", "Gorivo", "Izlasci"}
    assert fc.projection.has_range
    off = build_forecast(demo, include_variable=False)
    assert not off.projection.has_range
    assert off.projection.days[-1].balance_cents > fc.projection.days[-1].balance_cents


def test_paid_early_is_not_counted_again(tmp_path):
    with Storage(tmp_path / "t.db") as db:
        db.add_recurring(RecurringItem(None, "Najam", -40000, Rule("monthly_day", day=5, shift="next_workday"),
                                       match_pattern="NAJAM"))
        path = tmp_path / "izvod.csv"
        # Siječanjski najam (5.1.2027.) plaćen već 30.12.
        path.write_text("datum;opis;iznos;stanje\n07.12.2026.;NAJAM PROSINAC;-400,00;600,00\n"
                        "30.12.2026.;NAJAM SIJECANJ;-400,00;200,00\n", encoding="utf-8")
        import_statement(db, path, period_from=d(2026, 12, 1), period_to=d(2026, 12, 31))
        fc = build_forecast(db, months=1)
        assert fc.projection.start_date == d(2026, 12, 31)
        assert [e for day in fc.projection.days for e in day.entries] == []   # 5.1. već plaćen
        assert fc.projection.days[-1].balance_cents == 20000


def test_explicit_balance_and_errors(demo, tmp_path):
    fc = build_forecast(demo, months=1, start=d(2026, 12, 20), balance_cents=50000)
    assert fc.source == "argument" and fc.projection.start_date == d(2026, 12, 20)
    with pytest.raises(ValueError, match="mjeseci"):
        build_forecast(demo, months=0)
    with Storage(tmp_path / "prazna.db") as empty:
        with pytest.raises(ValueError, match="Nema poznatog stanja"):
            build_forecast(empty)


def test_future_skip_is_respected(demo):
    netflix = next(i for i in demo.list_recurring() if i.name == "Netflix")
    def netflix_dates(fc):
        return [day.date for day in fc.projection.days for e in day.entries if e.label == "Netflix"]
    assert d(2027, 2, 15) in netflix_dates(build_forecast(demo))
    demo.set_manual_link(netflix.id, d(2027, 2, 15), None)           # pauzirano u veljači
    assert d(2027, 2, 15) not in netflix_dates(build_forecast(demo))
