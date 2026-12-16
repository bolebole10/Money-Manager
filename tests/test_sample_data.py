from datetime import date

import pytest

from financije.core.importer import import_statement
from financije.core.sample_data import (
    NETFLIX_NEW, NETFLIX_OLD, START_BALANCE_CENTS, create_demo, generate,
)
from financije.core.storage import Storage

TODAY = date(2026, 12, 16)


def lines(data, text):
    return [x for s in data.statements for x in s.lines if text in x.description]


@pytest.fixture
def data():
    return generate(TODAY)


def test_is_repeatable(data):
    again = generate(TODAY)
    assert again.statements == data.statements and again.anomalies == data.anomalies
    assert generate(TODAY, seed=7).statements != data.statements


def test_statements_cover_six_months_until_today(data):
    assert data.statements[0].period_from == date(2026, 6, 1)
    assert data.statements[-1].period_to == TODAY
    assert len(data.statements) == 7
    for prev, nxt in zip(data.statements, data.statements[1:]):
        assert (nxt.period_from - prev.period_to).days == 1      # bez rupa između izvoda


def test_has_eight_recurring_items(data):
    assert len(data.items) == 8
    assert all(i.match_pattern and i.start_date == date(2026, 6, 1) for i in data.items)


def test_injected_anomalies(data):
    found = {(a.kind, a.item, a.due) for a in data.anomalies}
    assert found == {
        ("late", "Plaća", date(2026, 7, 31)),
        ("missing", "Najam", date(2026, 9, 7)),
        ("amount", "Netflix", date(2026, 10, 15)),
        ("amount", "Netflix", date(2026, 11, 15)),
        ("amount", "Netflix", date(2026, 12, 15)),
        ("missing", "Plaća", date(2026, 11, 30)),
    }


def test_anomalies_are_really_in_the_statements(data):
    salaries = {x.date for x in lines(data, "PLACA")}
    assert date(2026, 8, 3) in salaries and date(2026, 7, 31) not in salaries   # kasni 3 dana
    assert date(2026, 11, 30) not in salaries                                    # izostala
    assert len(salaries) == 5                     # lipanj, srpanj (stigla 3.8.), kolovoz, rujan, listopad
    assert not [x for x in lines(data, "NAJAM") if x.date.month == 9]            # izostao najam
    netflix = {x.date: x.amount_cents for x in lines(data, "NETFLIX")}
    assert netflix[date(2026, 9, 15)] == NETFLIX_OLD and netflix[date(2026, 10, 15)] == NETFLIX_NEW


def test_rent_paid_on_shifted_date_not_flagged(data):
    rents = {x.date for x in lines(data, "NAJAM")}
    assert date(2026, 12, 7) in rents          # 5.12.2026. je subota -> ponedjeljak 7.12.
    assert not any(a.item == "Najam" and a.due.month == 12 for a in data.anomalies)


def test_running_balance_is_consistent(data):
    balance = START_BALANCE_CENTS
    for s in data.statements:
        for x in s.lines:
            balance += x.amount_cents
            assert x.balance_cents == balance


def test_create_demo_imports_everything(tmp_path):
    with Storage(tmp_path / "demo.db") as db:
        result = create_demo(db, tmp_path / "izvodi", today=TODAY)
        assert len(result.files) == 7 and all(f.exists() for f in result.files)
        assert len(db.list_recurring()) == 8
        txs = db.list_transactions()
        assert len(txs) == sum(r.added for r in result.imports)
        cp = db.latest_checkpoint()
        assert cp.date == TODAY and cp.balance_cents == START_BALANCE_CENTS + sum(t.amount_cents for t in txs)
        batches = db.list_import_batches()
        assert batches[0].period_from == date(2026, 6, 1) and batches[-1].period_to == TODAY

        cats = {c.id: c.name for c in db.list_categories()}
        by_text = {t.description: cats[t.category_id] for t in txs}
        assert by_text["PLACA ACME D.O.O."] == "Plaća"
        assert by_text["NETFLIX.COM"] == "Pretplate"
        assert by_text["KONZUM ZAGREB"] == "Hrana"
        assert by_text["INA BP ZAGREB"] == "Gorivo"
        assert by_text["DM DROGERIE"] == "Nerazvrstano"

        # Ponovni uvoz generiranih izvoda ne dodaje ništa.
        assert sum(import_statement(db, f).added for f in result.files) == 0


def test_create_demo_refuses_non_empty_database(tmp_path):
    with Storage(tmp_path / "demo.db") as db:
        create_demo(db, tmp_path / "izvodi", today=TODAY)
        with pytest.raises(ValueError, match="već sadrži"):
            create_demo(db, tmp_path / "izvodi", today=TODAY)


@pytest.mark.parametrize("today", [date(2026, 12, 1), date(2026, 12, 3), date(2027, 3, 31), date(2027, 1, 7)])
def test_works_on_any_day(today):
    data = generate(today, months=3)
    kinds = [(a.kind, a.item) for a in data.anomalies]
    assert ("missing", "Plaća") in kinds and ("late", "Plaća") in kinds
    assert len({a.due for a in data.anomalies if a.item == "Plaća"}) == 2
