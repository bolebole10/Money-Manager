from datetime import date

import pytest

from financije.core.categorize import (
    categorize, recategorize, text_matches, validate_pattern,
)
from financije.core.models import CategoryRule, RecurringItem, Rule, Transaction
from financije.core.storage import Storage


@pytest.mark.parametrize("pattern,text,expected", [
    ("konzum", "KONZUM ZAGREB 123", True),
    ("Plodine", "plodine rijeka", True),
    ("LIDL", "KONZUM", False),
    ("", "bilo što", False),
    (r"re:\bINA\b", "INA BENZINSKA POSTAJA", True),
    (r"re:\bINA\b", "MARINA PUNAT", False),
    ("re:^NETFLIX", "netflix.com", True),
])
def test_text_matches(pattern, text, expected):
    assert text_matches(pattern, text) is expected


def test_validate_pattern():
    validate_pattern("KONZUM")
    for bad in ("", "  ", "re:", "re:(nezatvoreno"):
        with pytest.raises(ValueError):
            validate_pattern(bad)


def test_priority_then_age_decides():
    rules = [CategoryRule(1, "BENZ", 10), CategoryRule(2, "INA", 20),
             CategoryRule(3, "INA", 30, priority=5)]
    assert categorize("INA BENZ", rules, default_category_id=99) == 30
    assert categorize("BENZ INA", rules[:2], default_category_id=99) == 10
    assert categorize("NIŠTA", rules, default_category_id=99) == 99


def test_recurring_item_wins_over_rules():
    item = RecurringItem(1, "Netflix", -1199, Rule("monthly_day", day=15), category_id=7,
                         match_pattern="NETFLIX")
    rules = [CategoryRule(1, "NET", 3, priority=100)]
    assert categorize("NETFLIX.COM", rules, [item], 99) == 7
    item.category_id = None                     # stavka bez kategorije ne odlučuje
    assert categorize("NETFLIX.COM", rules, [item], 99) == 3


def test_recategorize_touches_only_uncategorized():
    txs = [Transaction(1, date(2026, 11, 1), -100, "LIDL", category_id=99),
           Transaction(2, date(2026, 11, 1), -100, "LIDL", category_id=None),
           Transaction(3, date(2026, 11, 1), -100, "LIDL", category_id=5),     # ručno
           Transaction(4, date(2026, 11, 1), -100, "DM", category_id=99)]
    rules = [CategoryRule(1, "LIDL", 10)]
    assert recategorize(txs, rules, [], 99) == {1: 10, 2: 10}


def test_new_database_has_default_rules(tmp_path):
    with Storage(tmp_path / "t.db") as db:
        hrana = db.get_category_by_name("Hrana").id
        gorivo = db.get_category_by_name("Gorivo").id
        rules = db.list_category_rules()
        assert categorize("KONZUM 0123 ZAGREB", rules, default_category_id=0) == hrana
        assert categorize("INA BP ZAGREB", rules, default_category_id=0) == gorivo
        assert categorize("MARINA KRK", rules, default_category_id=0) == 0


def test_rule_storage(tmp_path):
    with Storage(tmp_path / "t.db") as db:
        before = len(db.list_category_rules())
        rule = db.add_category_rule(CategoryRule(None, " DM DROGERIE ", db.get_category_by_name("Ostalo").id, 3))
        assert db.list_category_rules()[0].pattern == "DM DROGERIE"     # najveći prioritet prvi
        db.delete_category_rule(rule.id)
        assert len(db.list_category_rules()) == before
        with pytest.raises(KeyError):
            db.delete_category_rule(rule.id)
        with pytest.raises(ValueError):
            db.add_category_rule(CategoryRule(None, "re:[", 1))
