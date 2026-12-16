"""Povezana projekcija: usklađivanje + procjena promjenjivih troškova + projekcija.

Ovo je mjesto gdje se očekivano i stvarno spajaju (M5):
  - kreće od zadnjeg stvarnog stanja (iz izvoda ili ručno upisanog),
  - stavke koje su već plaćene/primljene ili preskočene ne broje se ponovno,
  - izostale i zakašnjele stavke ulaze kao „zaostalo” (osim uz `include_overdue=False`),
  - promjenjivi troškovi procjenjuju se iz dosadašnjih izvoda.
Terminal i preglednik oba pozivaju `build_forecast`.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from .calendar_hr import add_months, month_name
from .projection import Projection, ProjectionEntry, project
from .reconcile import LATE, MISSING, SKIPPED, OccurrenceResult, Reconciliation, run_reconciliation
from .storage import Storage
from .variable import VariableEstimate, estimate_variable


@dataclass
class Forecast:
    projection: Projection
    reconciliation: Reconciliation
    estimate: VariableEstimate
    overdue: list[OccurrenceResult]          # zaostale stavke (uključene ili ne)
    include_overdue: bool
    include_variable: bool
    source: str                              # "import" | "manual" | "argument"


def overdue_label(r: OccurrenceResult) -> str:
    return f"{r.item.name} za {month_name(r.period.month)} (zaostalo)"


def build_forecast(
    db: Storage,
    months: int = 3,
    start: date | None = None,
    balance_cents: int | None = None,
    include_overdue: bool = True,
    include_variable: bool = True,
) -> Forecast:
    """Projekcija od zadnjeg poznatog stanja, ili od zadanog (`start`, `balance_cents`)."""
    if months < 1:
        raise ValueError("Broj mjeseci mora biti barem 1.")
    if balance_cents is None:
        cp = db.latest_checkpoint()
        if cp is None:
            raise ValueError("Nema poznatog stanja. Uvezi izvod, upiši stanje s 'fin stanje IZNOS' "
                             "ili koristi --stanje.")
        start, balance_cents, source = cp.date, cp.balance_cents, cp.source
    else:
        start, source = start or date.today(), "argument"
    end = add_months(start, months)

    rec = run_reconciliation(db)
    settled = {(r.item.id, r.occurrence.due) for r in rec.results
               if r.transaction is not None or r.status == SKIPPED}
    # Ručno preskočena pojavljivanja i u budućnosti (npr. pretplata pauzirana u veljači).
    settled |= {(l.recurring_item_id, l.due_date) for l in db.list_links() if l.status == "skipped"}
    # Zaostalo je ono što je trebalo doći do početka projekcije; kasnija pojavljivanja
    # projekcija ionako dodaje na njihov datum.
    overdue = [r for r in rec.results if r.status in (MISSING, LATE) and r.occurrence.due <= start]
    linked = {r.transaction.id for r in rec.results if r.transaction is not None}
    estimate = estimate_variable(db.list_transactions(), db.list_categories(), rec.coverage, linked)

    p = project(
        start, balance_cents, end, db.list_recurring(active_only=True),
        db.list_transactions(start + timedelta(days=1), end),
        overdue=[ProjectionEntry(start, r.item.amount_cents, overdue_label(r), "overdue") for r in overdue]
        if include_overdue else [],
        settled=settled,
        variable=estimate if include_variable else None,
    )
    return Forecast(p, rec, estimate, overdue, include_overdue, include_variable, source)
