"""Procjena promjenjivih troškova (hrana, gorivo, izlasci...) iz dosadašnjih izvoda.

Za svaku kategoriju vrste `variable`: zbroj troškova po kalendarskom mjesecu za zadnjih
N **potpunih** mjeseci pokrivenih izvodima (zadano N = 3), bez transakcija koje su
povezane s ponavljajućim stavkama. Procjena mjesečnog troška je **medijan** (otporan na
jedan skup mjesec), a raspon min/max tih mjeseci. Mjesec bez ijednog troška u kategoriji
broji se kao 0 €. Ako nema nijednog potpunog mjeseca, procjene nema.
"""

import statistics
from dataclasses import dataclass, field
from datetime import date

from .calendar_hr import add_months, last_day_of_month
from .models import Category, Transaction

DEFAULT_MONTHS = 3


@dataclass
class CategoryEstimate:
    category: Category
    monthly_cents: int                 # medijan (pozitivan broj = trošak)
    low_cents: int                     # najmanji mjesec
    high_cents: int                    # najveći mjesec
    by_month: list[tuple[date, int]]   # (prvi dan mjeseca, trošak)


@dataclass
class VariableEstimate:
    months: list[date]                 # korišteni potpuni mjeseci (prvi dan)
    categories: list[CategoryEstimate] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return bool(self.months)

    @property
    def monthly_cents(self) -> int:
        return sum(c.monthly_cents for c in self.categories)

    @property
    def low_cents(self) -> int:
        return sum(c.low_cents for c in self.categories)

    @property
    def high_cents(self) -> int:
        return sum(c.high_cents for c in self.categories)


def full_months(coverage: list[tuple[date, date]]) -> list[date]:
    """Kalendarski mjeseci koje izvodi pokrivaju od prvog do zadnjeg dana."""
    result = []
    for start, end in coverage:
        month = start.replace(day=1)
        if month < start:
            month = add_months(month, 1)
        while last_day_of_month(month.year, month.month) <= end:
            result.append(month)
            month = add_months(month, 1)
    return result


def estimate_variable(
    transactions: list[Transaction],
    categories: list[Category],
    coverage: list[tuple[date, date]],
    linked_ids: set[int] = frozenset(),
    months: int = DEFAULT_MONTHS,
) -> VariableEstimate:
    """Procjena po kategorijama vrste `variable` iz zadnjih `months` potpunih mjeseci izvoda."""
    used = full_months(coverage)[-months:]
    estimate = VariableEstimate(used)
    if not used:
        return estimate
    variable = [c for c in categories if c.kind == "variable"]
    totals = {(c.id, m): 0 for c in variable for m in used}
    for t in transactions:
        key = (t.category_id, t.date.replace(day=1))
        if t.import_id is not None and t.id not in linked_ids and key in totals:
            totals[key] -= t.amount_cents          # trošak je negativan iznos -> pozitivan zbroj
    for c in variable:
        by_month = [(m, max(totals[(c.id, m)], 0)) for m in used]
        values = [v for _, v in by_month]
        estimate.categories.append(CategoryEstimate(
            c, round(statistics.median(values)), min(values), max(values), by_month))
    return estimate
