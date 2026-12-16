"""Projekcija stanja računa.

Polazi od poznatog stanja na dan `start_date` (to stanje već uključuje sve s tog dana)
i za svaki sljedeći dan do `end_date` dodaje:
  - pojavljivanja ponavljajućih stavki, osim onih koje su već plaćene/primljene ili
    preskočene (`settled`, iz usklađivanja),
  - zaostale stavke (izostale ili zakašnjele, a nisu preskočene) na prvi dan projekcije,
    jer je novac i dalje dužan/očekivan,
  - ručno upisane jednokratne stavke na svoj datum,
  - procjenu promjenjivih troškova kao jednak dnevni iznos (mjesečna procjena / broj dana
    u mjesecu). Uz očekivanu crtu (medijan) računaju se i optimistična (najmanji mjesec) i
    pesimistična (najveći mjesec).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction

from .calendar_hr import last_day_of_month
from .models import RecurringItem, Transaction
from .recurrence import item_occurrences
from .variable import VariableEstimate


@dataclass
class ProjectionEntry:
    date: date
    amount_cents: int
    label: str
    kind: str          # "recurring" | "one_off" | "overdue"


@dataclass
class ProjectionDay:
    date: date
    balance_cents: int                       # očekivano stanje na kraju dana
    entries: list[ProjectionEntry] = field(default_factory=list)
    low_cents: int = 0                       # pesimistično (najveći promjenjivi troškovi)
    high_cents: int = 0                      # optimistično (najmanji promjenjivi troškovi)
    variable_cents: int = 0                  # procijenjeni promjenjivi troškovi do tog dana (zbirno)


@dataclass
class Projection:
    start_date: date
    start_balance_cents: int
    end_date: date
    days: list[ProjectionDay]
    month_ends: list[tuple[date, int]]       # očekivano stanje na zadnji dan svakog mjeseca
    min_balance_cents: int
    min_date: date
    min_low_cents: int = 0                   # najniže pesimistično stanje
    min_low_date: date | None = None

    @property
    def has_range(self) -> bool:
        return any(d.low_cents != d.high_cents for d in self.days)

    def day(self, d: date) -> ProjectionDay | None:
        return next((x for x in self.days if x.date == d), None)


def project(
    start_date: date,
    start_balance_cents: int,
    end_date: date,
    items: list[RecurringItem],
    transactions: list[Transaction],
    *,
    overdue: list[ProjectionEntry] = (),
    settled: set[tuple[int, date]] = frozenset(),
    variable: VariableEstimate | None = None,
) -> Projection:
    if end_date < start_date:
        raise ValueError("Kraj projekcije ne može biti prije početka.")

    first = start_date + timedelta(days=1)
    by_date: dict[date, list[ProjectionEntry]] = {}

    recurring = [
        ProjectionEntry(o.due, item.amount_cents, item.name, "recurring")
        for item in items
        for o in item_occurrences(item, first, end_date)
        if (item.id, o.due) not in settled
    ]
    one_off = [
        ProjectionEntry(t.date, t.amount_cents, t.description, "one_off")
        for t in transactions
        if first <= t.date <= end_date
    ]
    late = [ProjectionEntry(first, e.amount_cents, e.label, "overdue") for e in overdue] if first <= end_date else []
    # Unutar dana: zaostale, pa ponavljajuće stavke po imenu, zatim jednokratne.
    for entry in late + sorted(recurring, key=lambda e: e.label) + one_off:
        by_date.setdefault(entry.date, []).append(entry)

    # Mjesečni iznosi promjenjivih troškova: očekivano (medijan), optimistično, pesimistično.
    rates = (0, 0, 0)
    if variable is not None and variable.available:
        rates = (variable.monthly_cents, variable.low_cents, variable.high_cents)

    days: list[ProjectionDay] = []
    month_ends: list[tuple[date, int]] = []
    fixed = start_balance_cents
    spent = [Fraction(0)] * 3
    min_balance, min_date = start_balance_cents, start_date
    min_low, min_low_date = start_balance_cents, start_date
    current = first
    while current <= end_date:
        entries = by_date.get(current, [])
        fixed += sum(e.amount_cents for e in entries)
        days_in_month = last_day_of_month(current.year, current.month).day
        spent = [s + Fraction(r, days_in_month) for s, r in zip(spent, rates)]
        expected, optimistic_spent, pessimistic_spent = (round(s) for s in spent)
        day = ProjectionDay(current, fixed - expected, entries,
                            low_cents=fixed - pessimistic_spent, high_cents=fixed - optimistic_spent,
                            variable_cents=expected)
        days.append(day)
        # Prvi dan projekcije uvijek postavlja minimum, kasniji samo ako je strogo manji.
        if len(days) == 1 or day.balance_cents < min_balance:
            min_balance, min_date = day.balance_cents, current
        if len(days) == 1 or day.low_cents < min_low:
            min_low, min_low_date = day.low_cents, current
        if current == last_day_of_month(current.year, current.month):
            month_ends.append((current, day.balance_cents))
        current += timedelta(days=1)

    return Projection(start_date, start_balance_cents, end_date, days, month_ends,
                      min_balance, min_date, min_low, min_low_date)
