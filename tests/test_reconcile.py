from datetime import date as d

import pytest

from financije.core.models import ImportBatch, OccurrenceLink, RecurringItem, Rule, Transaction
from financije.core.reconcile import (
    DEVIATION, LATE, MISSING, OK, SKIPPED, UNMATCHABLE, UPCOMING,
    find_occurrence, merge_coverage, reconcile, run_reconciliation,
)
from financije.core.sample_data import create_demo
from financije.core.storage import Storage


def item(name="Najam", amount=-40000, day=5, shift="next_workday", pattern="NAJAM", item_id=1, **kw):
    return RecurringItem(item_id, name, amount, Rule("monthly_day", day=day, shift=shift),
                         match_pattern=pattern, **kw)


def tx(tx_id, when, amount, text="NAJAM", import_id=1):
    return Transaction(tx_id, when, amount, text, import_id=import_id)


def batch(start, end):
    return ImportBatch(None, "x.csv", "", start, end)


def statuses(rec):
    return {(r.item.name, r.occurrence.due): r.status for r in rec.results}


# --- osnovni slučajevi ----------------------------------------------------------------

def test_rent_paid_on_shifted_date_is_ok_without_alert():
    # 5.12.2026. je subota -> najam dospijeva u ponedjeljak 7.12.
    rec = reconcile([item()], [tx(1, d(2026, 12, 7), -40000)], [], [batch(d(2026, 12, 1), d(2026, 12, 31))])
    assert statuses(rec) == {("Najam", d(2026, 12, 7)): OK}
    assert rec.alerts == []


def test_date_and_amount_deviation():
    rec = reconcile([item()], [tx(1, d(2026, 11, 8), -42000)], [], [batch(d(2026, 11, 1), d(2026, 11, 30))])
    r = rec.results[0]
    assert r.status == DEVIATION and r.date_diff_days == 3 and r.amount_diff_cents == -2000
    assert [a.kind for a in rec.alerts] == ["date", "amount"]
    assert "3 dana kasnije" in rec.alerts[0].message
    assert "420,00 € umjesto 400,00 €" in rec.alerts[1].message


def test_earlier_payment_message():
    rec = reconcile([item()], [tx(1, d(2026, 11, 4), -40000)], [], [batch(d(2026, 11, 1), d(2026, 11, 30))])
    assert "1 dan ranije" in rec.alerts[0].message


@pytest.mark.parametrize("as_of,status", [
    (d(2026, 11, 4), UPCOMING),     # još nije dospjelo
    (d(2026, 11, 5), LATE),         # dospjelo danas, nije stiglo
    (d(2026, 11, 11), LATE),        # rok prošao, prozor (7 dana) još traje
    (d(2026, 11, 12), MISSING),     # prozor istekao
])
def test_missing_late_upcoming(as_of, status):
    rec = reconcile([item()], [], [], [batch(d(2026, 11, 1), as_of)])
    assert statuses(rec)[("Najam", d(2026, 11, 5))] == status
    kinds = [a.kind for a in rec.alerts]
    assert kinds == {UPCOMING: [], LATE: ["late"], MISSING: ["missing"]}[status]


def test_missing_message_names_month():
    rec = reconcile([item(name="Plaća", amount=145000, pattern="ACME", day=30, shift="none")], [], [],
                    [batch(d(2026, 11, 1), d(2026, 12, 15))])
    assert any(a.message == "Plaća za studeni 2026.: uplata nije stigla (očekivano 30.11.)." for a in rec.alerts)


def test_amount_tolerance_takes_larger_of_two():
    power = item(name="Struja", amount=-5500, pattern="HEP", day=20, amount_tolerance_pct=30)
    month = [batch(d(2026, 11, 1), d(2026, 11, 30))]
    assert reconcile([power], [tx(1, d(2026, 11, 20), -7000, "HEP")], [], month).alerts == []
    assert [a.kind for a in reconcile([power], [tx(1, d(2026, 11, 20), -7300, "HEP")], [], month).alerts] == ["amount"]
    power.amount_tolerance_cents = 2000                   # 20 € > 30 % od 55 €
    assert reconcile([power], [tx(1, d(2026, 11, 20), -7300, "HEP")], [], month).alerts == []


def test_outside_window_or_wrong_sign_or_text_is_not_a_match():
    month = [batch(d(2026, 11, 1), d(2026, 11, 30))]
    for t in (tx(1, d(2026, 11, 13), -40000),            # 8 dana nakon 5.11.
              tx(1, d(2026, 11, 5), 40000),              # povrat, krivi predznak
              tx(1, d(2026, 11, 5), -40000, "KONZUM"),   # opis ne odgovara
              tx(1, d(2026, 11, 5), -40000, import_id=None)):   # ručno upisana, nije s izvoda
        assert statuses(reconcile([item()], [t], [], month))[("Najam", d(2026, 11, 5))] == MISSING


def test_each_transaction_used_once_and_nearest_wins():
    netflix = item(name="Netflix", amount=-1199, pattern="NETFLIX", day=15, shift="none")
    txs = [tx(1, d(2026, 11, 14), -1199, "NETFLIX.COM"), tx(2, d(2026, 12, 15), -1199, "NETFLIX.COM")]
    rec = reconcile([netflix], txs, [], [batch(d(2026, 11, 1), d(2026, 12, 31))])
    matched = {r.occurrence.due: r.transaction.id for r in rec.results}
    assert matched == {d(2026, 11, 15): 1, d(2026, 12, 15): 2}


def test_two_charges_in_window_second_stays_unused():
    netflix = item(name="Netflix", amount=-1199, pattern="NETFLIX", day=15, shift="none")
    txs = [tx(1, d(2026, 11, 15), -1199, "NETFLIX"), tx(2, d(2026, 11, 16), -1199, "NETFLIX")]
    rec = reconcile([netflix], txs, [], [batch(d(2026, 11, 1), d(2026, 11, 30))])
    assert rec.results[0].transaction.id == 1 and rec.alerts == []


def test_regex_pattern():
    rec = reconcile([item(pattern=r"re:^NAJAM\b")], [tx(1, d(2026, 11, 5), -40000, "NAJAM STUDENI")], [],
                    [batch(d(2026, 11, 1), d(2026, 11, 30))])
    assert rec.results[0].status == OK


# --- pokrivenost izvodima ---------------------------------------------------------------

def test_merge_coverage():
    batches = [batch(d(2026, 11, 1), d(2026, 11, 30)), batch(d(2026, 10, 1), d(2026, 10, 31)),
               batch(d(2027, 1, 1), d(2027, 1, 31)), batch(d(2026, 11, 10), d(2026, 11, 20))]
    assert merge_coverage(batches) == [(d(2026, 10, 1), d(2026, 11, 30)), (d(2027, 1, 1), d(2027, 1, 31))]


def test_no_statements_no_results():
    rec = reconcile([item()], [], [], [])
    assert rec.as_of is None and rec.results == [] and rec.alerts == []


def test_nothing_before_first_statement_or_in_gaps():
    rec = reconcile([item()], [], [], [batch(d(2026, 10, 1), d(2026, 10, 31)), batch(d(2026, 12, 1), d(2026, 12, 31))])
    dues = {r.occurrence.due for r in rec.results}
    assert d(2026, 9, 7) not in dues and d(2026, 11, 5) not in dues          # prije izvoda i u rupi
    assert {d(2026, 10, 5), d(2026, 12, 7)} <= dues


def test_item_start_date_respected():
    rec = reconcile([item(start_date=d(2026, 11, 1))], [], [], [batch(d(2026, 10, 1), d(2026, 11, 30))])
    assert [r.occurrence.due for r in rec.results] == [d(2026, 11, 5)]


def test_upcoming_until_end_of_last_month():
    rec = reconcile([item(day=20, shift="none")], [], [], [batch(d(2026, 12, 1), d(2026, 12, 16))])
    assert statuses(rec) == {("Najam", d(2026, 12, 20)): UPCOMING}


def test_item_without_pattern_gives_one_info_not_missing():
    rec = reconcile([item(pattern="")], [], [], [batch(d(2026, 10, 1), d(2026, 11, 30))])
    assert {r.status for r in rec.results} == {UNMATCHABLE}
    assert [(a.level, a.kind) for a in rec.alerts] == [("info", "pattern")]


# --- ručne odluke -------------------------------------------------------------------

def test_manual_link_wins_even_with_other_text():
    t = tx(9, d(2026, 11, 6), -40000, "UPLATA IVAN HORVAT")
    link = OccurrenceLink(1, d(2026, 11, 5), 9, "matched", True)
    rec = reconcile([item()], [t], [link], [batch(d(2026, 11, 1), d(2026, 11, 30))])
    r = rec.results[0]
    assert r.manual and r.transaction.id == 9 and r.status == DEVIATION     # datum ipak odstupa
    assert [a.kind for a in rec.alerts] == ["date"]


def test_manual_link_takes_transaction_away_from_auto():
    netflix = item(name="Netflix", amount=-1199, pattern="NETFLIX", day=15, shift="none")
    t = tx(1, d(2026, 11, 15), -1199, "NETFLIX")
    link = OccurrenceLink(1, d(2026, 12, 15), 1, "matched", True)        # korisnik: to je prosinačka
    rec = reconcile([netflix], [t], [link], [batch(d(2026, 11, 1), d(2026, 12, 31))])
    assert statuses(rec)[("Netflix", d(2026, 11, 15))] == MISSING


def test_skipped_has_no_alert():
    link = OccurrenceLink(1, d(2026, 11, 5), None, "skipped", True)
    rec = reconcile([item()], [], [link], [batch(d(2026, 11, 1), d(2026, 11, 30))])
    assert rec.results[0].status == SKIPPED and rec.alerts == []


def test_find_occurrence_by_due_or_nominal():
    it = item()
    assert find_occurrence(it, d(2026, 12, 7)).nominal == d(2026, 12, 5)
    assert find_occurrence(it, d(2026, 12, 5)).due == d(2026, 12, 7)
    with pytest.raises(ValueError, match="nema pojavljivanje"):
        find_occurrence(it, d(2026, 12, 6))


# --- nad bazom ----------------------------------------------------------------------

@pytest.fixture
def demo(tmp_path):
    with Storage(tmp_path / "demo.db") as db:
        result = create_demo(db, tmp_path / "izvodi", today=d(2026, 12, 16))
        yield db, result


def test_demo_every_injected_anomaly_found_exactly_once(demo):
    db, result = demo
    rec = run_reconciliation(db)
    kind_map = {"late": "date", "amount": "amount", "missing": "missing"}
    expected = sorted((kind_map[a.kind], a.item, a.due) for a in result.anomalies)
    found = sorted((a.kind, a.item.name, a.due) for a in rec.alerts)
    assert found == expected                    # svaka točno jednom, bez lažnih upozorenja


def test_demo_rent_shift_and_power_bill_are_quiet(demo):
    db, _ = demo
    rec = run_reconciliation(db)
    assert statuses(rec)[("Najam", d(2026, 12, 7))] == OK
    assert all(r.status == OK for r in rec.results if r.item.name == "Struja" and r.status != UPCOMING)


def test_auto_links_saved_and_manual_decisions_survive(demo):
    db, _ = demo
    rec = run_reconciliation(db)
    auto = [l for l in db.list_links() if not l.confirmed_by_user]
    assert len(auto) == sum(1 for r in rec.results if r.transaction)
    rent = next(i for i in db.list_recurring() if i.name == "Najam")
    db.set_manual_link(rent.id, d(2026, 9, 7), None)                   # najam za rujan: preskoči
    rec = run_reconciliation(db)
    assert statuses(rec)[("Najam", d(2026, 9, 7))] == SKIPPED
    assert not any(a.item.name == "Najam" for a in rec.alerts)
    assert len([l for l in db.list_links() if l.confirmed_by_user]) == 1
    db.remove_manual_link(rent.id, d(2026, 9, 7))
    assert statuses(run_reconciliation(db))[("Najam", d(2026, 9, 7))] == MISSING
    with pytest.raises(KeyError):
        db.remove_manual_link(rent.id, d(2026, 9, 7))


def test_manual_link_moves_transaction(tmp_path):
    with Storage(tmp_path / "t.db") as db:
        it = db.add_recurring(item(item_id=None))
        db.set_manual_link(it.id, d(2026, 11, 5), None)
        t = db.add_transaction(tx(None, d(2026, 11, 5), -40000, import_id=None))
        db.set_manual_link(it.id, d(2026, 11, 5), t.id)
        db.set_manual_link(it.id, d(2026, 12, 7), t.id)       # ista transakcija -> stara veza nestaje
        assert [(l.due_date, l.status) for l in db.list_links()] == [(d(2026, 12, 7), "matched")]


def test_payment_in_advance_for_next_month_is_recognized():
    rec = reconcile([item()], [tx(1, d(2026, 12, 7), -40000), tx(2, d(2026, 12, 30), -40000)], [],
                    [batch(d(2026, 12, 1), d(2026, 12, 31))])
    assert statuses(rec) == {("Najam", d(2026, 12, 7)): OK, ("Najam", d(2027, 1, 5)): DEVIATION}
    assert rec.results[1].transaction.id == 2 and rec.results[1].date_diff_days == -6
