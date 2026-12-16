from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

from financije.core.importer import (
    StatementFormat, fingerprints, import_statement, load_format, parse_statement,
)
from financije.core.models import RecurringItem, Rule
from financije.core.storage import Storage

DATA = Path(__file__).resolve().parent.parent / "data"

NOVEMBER = """datum;opis;iznos;stanje
03.11.2026.;KONZUM ZAGREB;-23,45;1.476,55
05.11.2026.;NAJAM STUDENI;-400,00;1.076,55
15.11.2026.;NETFLIX.COM;-11,99;1.064,56
27.11.2026.;PLACA ACME D.O.O.;1.450,00;2.514,56
"""


@pytest.fixture
def db(tmp_path):
    with Storage(tmp_path / "t.db") as s:
        yield s


def write(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_text(text, encoding=encoding)
    return p


def cat_name(db, cat_id):
    return next(c.name for c in db.list_categories() if c.id == cat_id)


# --- čitanje ----------------------------------------------------------------

def test_parse_default_csv_with_decimal_comma(tmp_path):
    p = parse_statement(write(tmp_path, "s.csv", NOVEMBER), load_format())
    assert [r.amount_cents for r in p.rows] == [-2345, -40000, -1199, 145000]
    assert p.rows[0].date == date(2026, 11, 3)
    assert p.has_balance and p.closing_balance_cents == 251456
    assert (p.period_from, p.period_to) == (date(2026, 11, 3), date(2026, 11, 27))


@pytest.mark.parametrize("written", ["2026-11-03", "03.11.2026.", "3.11.2026", "03.11.2026"])
def test_date_formats(tmp_path, written):
    p = parse_statement(write(tmp_path, "s.csv", f"datum;opis;iznos\n{written};X;-1,00\n"), load_format())
    assert p.rows[0].date == date(2026, 11, 3)


def test_header_is_case_insensitive_and_bom_is_ignored(tmp_path):
    path = write(tmp_path, "s.csv", "DATUM;Opis;IZNOS\n03.11.2026.;X;-1,00\n", encoding="utf-8-sig")
    assert parse_statement(path, load_format()).rows[0].amount_cents == -100


def test_descending_statement_is_put_in_order(tmp_path):
    text = ("datum;opis;iznos;stanje\n05.11.2026.;B;-2,00;7,00\n05.11.2026.;A;-1,00;9,00\n"
            "01.11.2026.;Z;10,00;10,00\n")
    p = parse_statement(write(tmp_path, "s.csv", text), load_format())
    assert [r.description for r in p.rows] == ["Z", "A", "B"]
    assert p.closing_balance_cents == 700


def test_statement_without_balance_column(tmp_path):
    p = parse_statement(write(tmp_path, "s.csv", "datum;opis;iznos\n03.11.2026.;X;-1,00\n"), load_format())
    assert not p.has_balance and p.closing_balance_cents is None


def test_xlsx_with_real_dates_and_numbers(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Datum", "Opis", "Iznos", "Stanje"])
    ws.append([date(2026, 11, 3), "KONZUM", -23.45, 1476.55])
    ws.append(["05.11.2026.", "NAJAM", "-400,00", "1.076,55"])
    path = tmp_path / "s.xlsx"
    wb.save(path)
    p = parse_statement(path, load_format())
    assert [(r.date, r.amount_cents, r.balance_cents) for r in p.rows] == [
        (date(2026, 11, 3), -2345, 147655), (date(2026, 11, 5), -40000, 107655)]


def test_other_bank_format_from_toml_file():
    fmt = load_format(str(DATA / "formats" / "primjer_banka.toml"))
    p = parse_statement(DATA / "primjer_banka.csv", fmt)
    assert [r.amount_cents for r in p.rows] == [-2345, -40000, -1199, 145000]
    assert p.rows[0].date == date(2026, 11, 3)
    assert p.rows[0].counterparty == "KONZUM ZAGREB"
    assert p.closing_balance_cents == 251456


@pytest.mark.parametrize("text,msg", [
    ("datum;opis\n03.11.2026.;X\n", "nedostaje stupac"),
    ("datum;opis;iznos\n03.11.2026.;X;abc\n", "Redak 2: Neispravan iznos"),
    ("datum;opis;iznos\n31.02.2026.;X;1\n", "Redak 2: Neispravan datum"),
    ("datum;opis;iznos\n", "nema nijednu transakciju"),
    ("", "prazan"),
])
def test_bad_statements_give_clear_errors(tmp_path, text, msg):
    with pytest.raises(ValueError, match=msg):
        parse_statement(write(tmp_path, "s.csv", text), load_format())


def test_unknown_format_and_file_type(tmp_path):
    with pytest.raises(ValueError, match="Nepoznat format"):
        load_format("nepostoji")
    with pytest.raises(ValueError, match="Nepodržana"):
        parse_statement(write(tmp_path, "s.txt", NOVEMBER), load_format())
    with pytest.raises(ValueError, match="amount"):
        StatementFormat("x", {"date": "d", "description": "o"})


def test_fingerprint_distinguishes_identical_purchases_on_same_day(tmp_path):
    text = "datum;opis;iznos\n03.11.2026.;KAVA;-2,00\n03.11.2026.;kava ;-2,00\n04.11.2026.;KAVA;-2,00\n"
    fps = fingerprints(parse_statement(write(tmp_path, "s.csv", text), load_format()).rows)
    assert len(set(fps)) == 3


# --- spremanje --------------------------------------------------------------

def test_import_saves_transactions_and_checkpoint(db, tmp_path):
    r = import_statement(db, write(tmp_path, "s.csv", NOVEMBER))
    assert (r.added, r.skipped) == (4, 0)
    txs = db.list_transactions()
    assert len(txs) == 4 and all(t.import_id == r.batch.id for t in txs)
    assert txs[-1].balance_after_cents == 251456
    cp = db.latest_checkpoint()
    assert (cp.date, cp.balance_cents, cp.source) == (date(2026, 11, 27), 251456, "import")
    batch = db.list_import_batches()[0]
    assert (batch.period_from, batch.period_to, batch.file_name) == (date(2026, 11, 3), date(2026, 11, 27), "s.csv")


def test_reimport_adds_nothing(db, tmp_path):
    path = write(tmp_path, "s.csv", NOVEMBER)
    import_statement(db, path)
    r = import_statement(db, path)
    assert (r.added, r.skipped) == (0, 4)
    assert len(db.list_transactions()) == 4


def test_overlapping_statement_adds_only_new(db, tmp_path):
    import_statement(db, write(tmp_path, "a.csv", NOVEMBER))
    overlap = ("datum;opis;iznos;stanje\n27.11.2026.;PLACA ACME D.O.O.;1.450,00;2.514,56\n"
               "02.12.2026.;LIDL;-30,00;2.484,56\n")
    r = import_statement(db, write(tmp_path, "b.csv", overlap))
    assert (r.added, r.skipped) == (1, 1)
    assert db.latest_checkpoint().balance_cents == 248456


def test_two_identical_purchases_both_kept_and_not_duplicated(db, tmp_path):
    path = write(tmp_path, "s.csv", "datum;opis;iznos\n03.11.2026.;KAVA;-2,00\n03.11.2026.;KAVA;-2,00\n")
    assert import_statement(db, path).added == 2
    assert import_statement(db, path).added == 0
    assert len(db.list_transactions()) == 2


def test_without_balance_column_uses_given_closing_balance(db, tmp_path):
    path = write(tmp_path, "s.csv", "datum;opis;iznos\n03.11.2026.;X;-1,00\n")
    r = import_statement(db, path, closing_balance_cents=50000, period_to=date(2026, 11, 30))
    assert r.checkpoint.date == date(2026, 11, 30) and r.checkpoint.balance_cents == 50000


def test_without_balance_and_without_closing_no_checkpoint(db, tmp_path):
    r = import_statement(db, write(tmp_path, "s.csv", "datum;opis;iznos\n03.11.2026.;X;-1,00\n"))
    assert r.checkpoint is None and db.latest_checkpoint() is None


def test_period_must_cover_transactions(db, tmp_path):
    with pytest.raises(ValueError, match="razdoblje"):
        import_statement(db, write(tmp_path, "s.csv", NOVEMBER), period_from=date(2026, 11, 10))
    assert db.list_transactions() == [] and db.list_import_batches() == []


def test_import_categorizes_by_rules_and_recurring_items(db, tmp_path):
    db.add_recurring(RecurringItem(None, "Netflix", -1199, Rule("monthly_day", day=15),
                                   category_id=db.get_category_by_name("Pretplate").id,
                                   match_pattern="NETFLIX"))
    r = import_statement(db, write(tmp_path, "s.csv", NOVEMBER))
    cats = {t.description: cat_name(db, t.category_id) for t in db.list_transactions()}
    assert cats == {"KONZUM ZAGREB": "Hrana", "NAJAM STUDENI": "Nerazvrstano",
                    "NETFLIX.COM": "Pretplate", "PLACA ACME D.O.O.": "Nerazvrstano"}
    assert sum(r.added_by_category.values()) == 4


def test_reimport_does_not_record_empty_batch(db, tmp_path):
    path = write(tmp_path, "s.csv", NOVEMBER)
    import_statement(db, path)
    r = import_statement(db, path)
    assert r.batch.id is None
    assert len(db.list_import_batches()) == 1
