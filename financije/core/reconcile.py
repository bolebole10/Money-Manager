"""Usklađivanje očekivanog i stvarnog: koje su se ponavljajuće stavke dogodile na izvodu.

Usklađuju se samo datumi koje pokriva barem jedan uvezeni izvod (prije prvog izvoda
nema podataka, pa ni upozorenja), i to do `as_of` = zadnjeg dana pokrivenog izvodima.

Za svako pojavljivanje stavke:
  1. ručne odluke (povezano / preskočeno) imaju prednost;
  2. kandidati su neiskorištene transakcije s izvoda istog predznaka, čiji opis odgovara
     `match_pattern`, unutar ± `date_window_days` od datuma dospijeća;
  3. parovi se dodjeljuju pohlepno po kvaliteti: (|razlika datuma|, |razlika iznosa|);
     jedna transakcija ide najviše jednom pojavljivanju i obrnuto.

Statusi: ok, deviation (datum i/ili iznos odstupa), missing (izostalo), late (rok prošao,
prozor još traje), upcoming (predstoji), skipped (korisnik preskočio), unmatchable (stavka
nema tekst za prepoznavanje). Upozorenja se uvijek računaju iz podataka, ne spremaju se.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

from .calendar_hr import last_day_of_month, month_name
from .categorize import text_matches
from .models import ImportBatch, Occurrence, OccurrenceLink, RecurringItem, Transaction
from .money import format_amount
from .recurrence import item_occurrences
from .storage import Storage

OK, DEVIATION, MISSING, LATE, UPCOMING, SKIPPED, UNMATCHABLE = (
    "ok", "deviation", "missing", "late", "upcoming", "skipped", "unmatchable")

SYMBOLS = {OK: "✓", DEVIATION: "⚠", MISSING: "✗", LATE: "…", UPCOMING: "•", SKIPPED: "–", UNMATCHABLE: "?"}
STATUS_NAMES = {OK: "u redu", DEVIATION: "odstupa", MISSING: "izostalo", LATE: "kasni",
                UPCOMING: "predstoji", SKIPPED: "preskočeno", UNMATCHABLE: "ne prepoznaje se"}


@dataclass
class OccurrenceResult:
    item: RecurringItem
    occurrence: Occurrence
    status: str
    transaction: Transaction | None = None
    manual: bool = False                 # ručna odluka korisnika

    @property
    def date_diff_days(self) -> int:
        """Koliko dana kasnije (+) ili ranije (−) od očekivanog; 0 ako nema transakcije."""
        return (self.transaction.date - self.occurrence.due).days if self.transaction else 0

    @property
    def amount_diff_cents(self) -> int:
        return self.transaction.amount_cents - self.item.amount_cents if self.transaction else 0

    @property
    def date_off(self) -> bool:
        return self.transaction is not None and self.date_diff_days != 0

    @property
    def amount_off(self) -> bool:
        return self.transaction is not None and abs(self.amount_diff_cents) > allowed_difference(self.item)

    @property
    def period(self) -> date:
        """Mjesec obračuna (po nominalnom datumu): najam za rujan, plaća za studeni."""
        return self.occurrence.nominal.replace(day=1)


@dataclass
class Alert:
    level: str                           # error | warning | info
    kind: str                            # missing | late | date | amount | pattern
    item: RecurringItem
    due: date | None
    message: str


@dataclass
class Reconciliation:
    as_of: date | None                   # zadnji dan pokriven izvodima
    coverage: list[tuple[date, date]]    # spojena razdoblja izvoda
    results: list[OccurrenceResult] = field(default_factory=list)
    alerts: list[Alert] = field(default_factory=list)

    def result_for(self, transaction_id: int) -> OccurrenceResult | None:
        return next((r for r in self.results if r.transaction and r.transaction.id == transaction_id), None)


def allowed_difference(item: RecurringItem) -> int:
    """Dopušteno odstupanje iznosa u centima: veće od apsolutne i postotne tolerancije."""
    return max(item.amount_tolerance_cents, round(abs(item.amount_cents) * item.amount_tolerance_pct / 100))


def merge_coverage(batches: list[ImportBatch]) -> list[tuple[date, date]]:
    """Unija razdoblja izvoda; susjedna razdoblja (31.10. i 1.11.) spajaju se u jedno."""
    spans = sorted((b.period_from, b.period_to) for b in batches)
    merged: list[tuple[date, date]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _covered(d: date, coverage: list[tuple[date, date]]) -> bool:
    return any(start <= d <= end for start, end in coverage)


def reconcile(
    items: list[RecurringItem],
    transactions: list[Transaction],
    links: list[OccurrenceLink],
    batches: list[ImportBatch],
) -> Reconciliation:
    """Usklađuje pojavljivanja stavki s transakcijama s izvoda (ručno upisane se ne broje)."""
    coverage = merge_coverage(batches)
    if not coverage:
        return Reconciliation(None, [])
    as_of = coverage[-1][1]
    # Do kraja mjeseca zadnjeg izvoda (da se vide i stavke tog mjeseca koje tek dolaze), a
    # barem koliko traje prozor prepoznavanja: stavka plaćena unaprijed (siječanjski najam
    # 30.12.) tako se prepozna i projekcija je ne broji ponovno.
    longest_window = max((i.date_window_days for i in items), default=0)
    month_end = last_day_of_month(as_of.year, as_of.month)
    until = max(month_end, as_of + timedelta(days=longest_window))
    statement_txs = [t for t in transactions if t.import_id is not None]
    tx_by_id = {t.id: t for t in transactions}
    manual = {(l.recurring_item_id, l.due_date): l for l in links if l.confirmed_by_user}

    results: list[OccurrenceResult] = []
    pending: list[OccurrenceResult] = []      # čekaju automatsko povezivanje
    used: set[int] = {l.transaction_id for l in manual.values() if l.transaction_id is not None}
    for item in items:
        for o in item_occurrences(item, coverage[0][0], until):
            if o.due <= as_of and not _covered(o.due, coverage):
                continue                       # rupa između izvoda: nema podataka
            decision = manual.get((item.id, o.due))
            if decision is not None:
                if decision.status == "skipped":
                    results.append(OccurrenceResult(item, o, SKIPPED, manual=True))
                    continue
                tx = tx_by_id.get(decision.transaction_id)
                if tx is not None:
                    results.append(OccurrenceResult(item, o, OK, tx, manual=True))
                    continue
            result = OccurrenceResult(item, o, UNMATCHABLE if not item.match_pattern.strip() else UPCOMING)
            results.append(result)
            if result.status != UNMATCHABLE:
                pending.append(result)

    # Svi dopušteni parovi (pojavljivanje, transakcija), najbolji prvi.
    pairs = []
    for i, r in enumerate(pending):
        window = timedelta(days=r.item.date_window_days)
        sign = r.item.amount_cents >= 0
        for t in statement_txs:
            if (t.id not in used and (t.amount_cents >= 0) == sign
                    and abs(t.date - r.occurrence.due) <= window
                    and text_matches(r.item.match_pattern, t.description)):
                quality = (abs((t.date - r.occurrence.due).days), abs(t.amount_cents - r.item.amount_cents))
                pairs.append((quality, r.occurrence.due, i, t.id, t))
    pairs.sort(key=lambda p: p[:4])
    taken: set[int] = set()
    for _, _, i, tx_id, t in pairs:
        if i in taken or tx_id in used:
            continue
        pending[i].transaction = t
        taken.add(i)
        used.add(tx_id)

    for r in results:
        if r.status in (SKIPPED, UNMATCHABLE) or r.manual:
            if r.manual and r.transaction is not None:
                r.status = DEVIATION if (r.date_off or r.amount_off) else OK
            continue
        due, window = r.occurrence.due, timedelta(days=r.item.date_window_days)
        if r.transaction is not None:
            r.status = DEVIATION if (r.date_off or r.amount_off) else OK
        elif due > as_of:
            r.status = UPCOMING
        elif due + window <= as_of:
            r.status = MISSING
        else:
            r.status = LATE

    # Nakon kraja mjeseca zadržavamo samo ono što je već plaćeno unaprijed.
    results = [r for r in results if r.occurrence.due <= month_end or r.transaction is not None or r.manual]
    results.sort(key=lambda r: (r.occurrence.due, r.item.name))
    rec = Reconciliation(as_of, coverage, results)
    rec.alerts = build_alerts(rec)
    return rec


# --- upozorenja -----------------------------------------------------------------------

def _what(r: OccurrenceResult) -> str:
    return f"{r.item.name} za {month_name(r.period.month)} {r.period.year}."


def _days(n: int) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} dan"
    return f"{n} dana"


def build_alerts(rec: Reconciliation) -> list[Alert]:
    alerts: list[Alert] = []
    for r in rec.results:
        income = r.item.amount_cents >= 0
        due = r.occurrence.due
        if r.status == MISSING:
            verb = "uplata nije stigla" if income else "nije plaćeno"
            alerts.append(Alert("error", "missing", r.item, due, f"{_what(r)}: {verb} (očekivano {due:%d.%m.})."))
        elif r.status == LATE:
            verb = "uplata još nije stigla" if income else "još nije plaćeno"
            last = due + timedelta(days=r.item.date_window_days)
            alerts.append(Alert("warning", "late", r.item, due,
                                f"{_what(r)}: {verb} (očekivano {due:%d.%m.}, čeka se do {last:%d.%m.})."))
        elif r.status == DEVIATION:
            if r.date_off:
                when = "kasnije" if r.date_diff_days > 0 else "ranije"
                verb = "stiglo" if income else "plaćeno"
                alerts.append(Alert("warning", "date", r.item, due,
                                    f"{_what(r)}: {verb} {_days(r.date_diff_days)} {when} "
                                    f"({r.transaction.date:%d.%m.} umjesto {due:%d.%m.})."))
            if r.amount_off:
                diff = abs(r.transaction.amount_cents) - abs(r.item.amount_cents)
                alerts.append(Alert("warning", "amount", r.item, due,
                                    f"{_what(r)}: {format_amount(abs(r.transaction.amount_cents))} umjesto "
                                    f"{format_amount(abs(r.item.amount_cents))} "
                                    f"({'+' if diff > 0 else ''}{format_amount(diff)})."))
    seen: set[int] = set()
    for r in rec.results:
        if r.status == UNMATCHABLE and r.item.id not in seen:
            seen.add(r.item.id)
            alerts.append(Alert("info", "pattern", r.item, None,
                                f"Stavka '{r.item.name}' nema tekst za prepoznavanje na izvodu, pa se ne "
                                f"usklađuje (dodaj ga s 'fin stavka uredi {r.item.id} --prepoznaj TEKST')."))
    order = {"error": 0, "warning": 1, "info": 2}
    alerts.sort(key=lambda a: (order[a.level], a.due or date.min, a.item.name))
    return alerts


# --- pokretanje nad bazom -------------------------------------------------------------

def run_reconciliation(db: Storage) -> Reconciliation:
    """Usklađuje podatke iz baze i sprema automatski pronađene parove (ručni ostaju)."""
    rec = reconcile(db.list_recurring(active_only=True), db.list_transactions(),
                    db.list_links(), db.list_import_batches())
    db.replace_auto_links([
        OccurrenceLink(r.item.id, r.occurrence.due, r.transaction.id, "matched")
        for r in rec.results if r.transaction is not None and not r.manual
    ])
    return rec


def find_occurrence(item: RecurringItem, day: date) -> Occurrence:
    """Pojavljivanje stavke čiji je datum dospijeća ili nominalni datum `day`."""
    for o in item_occurrences(item, day - timedelta(days=15), day + timedelta(days=15)):
        if day in (o.due, o.nominal):
            return o
    raise ValueError(f"Stavka '{item.name}' nema pojavljivanje na {day:%d.%m.%Y.}")
