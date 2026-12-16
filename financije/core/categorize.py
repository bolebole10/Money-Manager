"""Razvrstavanje transakcija u kategorije — namjerno jednostavno.

Redoslijed:
  1. ponavljajuća stavka čiji `match_pattern` odgovara opisu (npr. NETFLIX -> Pretplate),
     jer transakcija koja je ta stavka treba dobiti njezinu kategoriju;
  2. pravila ključnih riječi po prioritetu (veći prvi), npr. KONZUM -> Hrana;
  3. inače „Nerazvrstano”.

Nema učenja ni mjerenja točnosti (to je drugi projekt); korisnik dodaje pravila sam.
"""

import re

from .models import CategoryRule, RecurringItem


def text_matches(pattern: str, text: str) -> bool:
    """Odgovara li opis uzorku: podniz bez razlike velikih/malih slova, ili regex s `re:`."""
    if not pattern.strip():
        return False
    if pattern.startswith("re:"):
        return re.search(pattern[3:], text, re.IGNORECASE) is not None
    return pattern.strip().casefold() in text.casefold()


def validate_pattern(pattern: str) -> None:
    if not pattern.strip() or pattern.strip() == "re:":
        raise ValueError("Uzorak ne smije biti prazan.")
    if pattern.startswith("re:"):
        try:
            re.compile(pattern[3:])
        except re.error as e:
            raise ValueError(f"Neispravan regularni izraz '{pattern[3:]}': {e}") from None


def sort_rules(rules: list[CategoryRule]) -> list[CategoryRule]:
    """Veći prioritet prvi; kod istog prioriteta starije pravilo (manji id) prvo."""
    return sorted(rules, key=lambda r: (-r.priority, r.id or 0))


def categorize(
    description: str,
    rules: list[CategoryRule],
    items: list[RecurringItem] = (),
    default_category_id: int | None = None,
) -> int | None:
    """Vraća id kategorije za opis transakcije."""
    for item in items:
        if item.category_id is not None and text_matches(item.match_pattern, description):
            return item.category_id
    for rule in sort_rules(rules):
        if text_matches(rule.pattern, description):
            return rule.category_id
    return default_category_id


def recategorize(
    transactions: list,
    rules: list[CategoryRule],
    items: list[RecurringItem],
    uncategorized_id: int | None,
) -> dict[int, int]:
    """Nove kategorije za nerazvrstane transakcije (bez kategorije ili „Nerazvrstano”).

    Ručno razvrstane transakcije se ne diraju. Vraća {id_transakcije: id_kategorije}
    samo za one kojima se kategorija mijenja.
    """
    changes = {}
    for tx in transactions:
        if tx.category_id not in (None, uncategorized_id):
            continue
        new = categorize(tx.description, rules, items, uncategorized_id)
        if new != tx.category_id:
            changes[tx.id] = new
    return changes
