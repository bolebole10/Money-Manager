"""Generator probnih podataka: ponavljajuće stavke i izvodi za zadnjih nekoliko mjeseci.

Izvodi su u zadanom formatu (`datum;opis;iznos;stanje`), po jedan CSV za svaki mjesec.
Uz redovite stavke (plaća, najam, pretplate, režije) i nasumične kupovine (hrana, gorivo,
izlasci) generator **namjerno ubacuje anomalije** koje usklađivanje (M4) mora prepoznati:

  - plaća jedan mjesec stiže 3 dana kasnije,
  - Netflix poskupljuje (11,99 € -> 13,99 €) u zadnja tri mjeseca,
  - jedan mjesec najam nije plaćen,
  - u zadnjem mjesecu plaća nije stigla.

Sve je ponovljivo: isti `seed` i isti `today` daju iste izvode. Isti generator koriste
testovi i demonstracija (`fin demo`).
"""

import csv
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from .calendar_hr import add_months, last_day_of_month, month_name, next_workday
from .importer import ImportResult, import_statement
from .models import RecurringItem
from .money import format_amount
from .recurrence import item_occurrences, parse_rule_spec
from .storage import Storage

START_BALANCE_CENTS = 200000
NETFLIX_OLD, NETFLIX_NEW = -1199, -1399

# naziv, iznos, pravilo, pomak, kategorija, prepoznaj, tolerancija %, opis na izvodu
DEMO_ITEMS = [
    ("Plaća", 145000, "last_workday", "none", "Plaća", "ACME D.O.O.", 0, "PLACA ACME D.O.O."),
    ("Najam", -40000, "monthly_day:5", "next_workday", "Stanovanje", "NAJAM", 0, "NAJAM {mjesec}"),
    ("Netflix", NETFLIX_OLD, "monthly_day:15", "none", "Pretplate", "NETFLIX", 0, "NETFLIX.COM"),
    ("Spotify", -1099, "monthly_day:22", "none", "Pretplate", "SPOTIFY", 0, "SPOTIFY AB"),
    ("Teretana", -3500, "monthly_day:1", "next_workday", "Pretplate", "FITNES", 0, "FITNES CENTAR FORMA"),
    ("Struja", -5500, "monthly_day:20", "next_workday", "Režije", "HEP", 30, "HEP OPSKRBA RACUN"),
    ("Internet", -2500, "monthly_day:10", "next_workday", "Režije", "INTERNET", 0, "INTERNET I TV PAKET"),
    ("Mobitel", -1500, "monthly_day:12", "next_workday", "Režije", "MOBITEL", 0, "MOBITEL PRETPLATA"),
]

# (koliko puta mjesečno, raspon iznosa u eurima, mogući opisi)
VARIABLE_SPENDING = [
    ((10, 14), (5, 75), ["KONZUM ZAGREB", "LIDL ZAGREB", "SPAR ZAGREB", "PLODINE ZAGREB",
                         "KAUFLAND ZAGREB", "STUDENAC ZAGREB", "PEKARA KLAS"]),
    ((2, 3), (45, 70), ["INA BP ZAGREB", "PETROL ZAGREB", "TIFON ZAGREB", "CRODUX ZAGREB"]),
    ((2, 5), (8, 45), ["CAFFE BAR KORZO", "PIZZERIA NAPOLI", "RESTORAN DUBRAVA", "KINO CEDEVITA"]),
    ((1, 2), (10, 60), ["DM DROGERIE", "LJEKARNA CENTAR", "ATM ISPLATA"]),
]


@dataclass(frozen=True)
class Anomaly:
    """Namjerno ubačeno odstupanje: `kind` je late, amount ili missing."""
    kind: str
    item: str
    due: date
    message: str


@dataclass
class StatementLine:
    date: date
    description: str
    amount_cents: int
    balance_cents: int = 0


@dataclass
class GeneratedStatement:
    period_from: date
    period_to: date
    lines: list[StatementLine]


@dataclass
class DemoData:
    items: list[RecurringItem]
    statements: list[GeneratedStatement]
    anomalies: list[Anomaly]


@dataclass
class DemoResult:
    files: list[Path]
    anomalies: list[Anomaly]
    items: list[RecurringItem]
    imports: list[ImportResult] = field(default_factory=list)


def demo_items(start: date, category_ids: dict[str, int]) -> list[RecurringItem]:
    """Ponavljajuće stavke demo podataka (još nespremljene), važe od `start`."""
    return [
        RecurringItem(
            None, name, amount, parse_rule_spec(rule, shift),
            category_id=category_ids.get(category), match_pattern=pattern,
            amount_tolerance_pct=float(tolerance), start_date=start,
        )
        for name, amount, rule, shift, category, pattern, tolerance, _ in DEMO_ITEMS
    ]


def generate(today: date, months: int = 6, seed: int = 42,
             category_ids: dict[str, int] | None = None) -> DemoData:
    """Stavke i izvodi od 1. dana mjeseca prije `months` mjeseci do `today` (uključivo)."""
    if months < 3:
        raise ValueError("Demo treba barem 3 mjeseca izvoda.")
    rng = random.Random(seed)
    start = add_months(today, -months).replace(day=1)
    end = today
    items = demo_items(start, category_ids or {})
    descriptions = {row[0]: row[7] for row in DEMO_ITEMS}
    lines: list[StatementLine] = []
    anomalies: list[Anomaly] = []

    salary = next(i for i in items if i.name == "Plaća")
    salary_dues = [o.due for o in item_occurrences(salary, start, end)]
    # Izostala plaća: zadnja čiji je prozor prepoznavanja (7 dana) već istekao do `end`.
    missing_salary = max(d for d in salary_dues if d + timedelta(days=salary.date_window_days) <= end)
    late_salary = salary_dues[1] if salary_dues[1] != missing_salary else salary_dues[0]
    # Najam izostaje u srednjem mjesecu; Netflix poskupljuje u zadnja tri mjeseca.
    rent_missing_month = add_months(start, months // 2)
    netflix_from = add_months(today, -2).replace(day=1)

    for item in items:
        for o in item_occurrences(item, start, end):
            when, amount = o.due, item.amount_cents
            text = descriptions[item.name].format(mjesec=month_name(o.nominal.month).upper())
            if item.name == "Plaća" and o.due == missing_salary:
                anomalies.append(Anomaly("missing", item.name, o.due,
                                         f"plaća za {month_name(o.due.month)} nije stigla"))
                continue
            if item.name == "Plaća" and o.due == late_salary:
                when = next_workday(o.due + timedelta(days=3))
                anomalies.append(Anomaly("late", item.name, o.due,
                                         f"plaća stigla {when:%d.%m.} umjesto {o.due:%d.%m.}"))
            if item.name == "Najam" and (o.nominal.year, o.nominal.month) == (
                    rent_missing_month.year, rent_missing_month.month):
                anomalies.append(Anomaly("missing", item.name, o.due,
                                         f"najam za {month_name(o.nominal.month)} nije plaćen"))
                continue
            if item.name == "Netflix" and o.due >= netflix_from:
                amount = NETFLIX_NEW
                anomalies.append(Anomaly("amount", item.name, o.due, "Netflix 13,99 € umjesto 11,99 €"))
            if item.name == "Struja":
                amount = -rng.randint(4200, 6800)          # unutar tolerancije od 30 %
            if when <= end:
                lines.append(StatementLine(when, text, amount))

    month_start = start
    while month_start <= end:
        month_end = min(last_day_of_month(month_start.year, month_start.month), end)
        span = (month_end - month_start).days
        for (low, high), (min_eur, max_eur), texts in VARIABLE_SPENDING:
            for _ in range(rng.randint(low, high)):
                lines.append(StatementLine(
                    month_start + timedelta(days=rng.randint(0, span)),
                    rng.choice(texts),
                    -rng.randint(min_eur * 100, max_eur * 100),
                ))
        month_start = add_months(month_start, 1)

    # Prihodi prvi unutar dana; tekući saldo kao u pravom izvodu.
    lines.sort(key=lambda line: (line.date, line.amount_cents < 0))
    balance = START_BALANCE_CENTS
    for line in lines:
        balance += line.amount_cents
        line.balance_cents = balance

    statements = []
    month_start = start
    while month_start <= end:
        month_end = min(last_day_of_month(month_start.year, month_start.month), end)
        month_lines = [x for x in lines if month_start <= x.date <= month_end]
        if month_lines:
            statements.append(GeneratedStatement(month_start, month_end, month_lines))
        month_start = add_months(month_start, 1)

    anomalies.sort(key=lambda a: (a.due, a.item))
    return DemoData(items, statements, anomalies)


def _csv_amount(cents: int) -> str:
    return format_amount(cents).removesuffix(" €")


def write_statement(path: Path, statement: GeneratedStatement) -> None:
    """Zapisuje izvod u zadanom formatu (datum;opis;iznos;stanje)."""
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["datum", "opis", "iznos", "stanje"])
        for line in statement.lines:
            writer.writerow([line.date.strftime("%d.%m.%Y."), line.description,
                             _csv_amount(line.amount_cents), _csv_amount(line.balance_cents)])


def create_demo(db: Storage, folder: Path, today: date | None = None,
                months: int = 6, seed: int = 42) -> DemoResult:
    """Puni praznu bazu demo stavkama, zapisuje izvode u `folder` i uvozi ih."""
    if db.list_recurring() or db.list_transactions():
        raise ValueError("Baza već sadrži podatke. Za demo koristi novu bazu, npr. 'fin --db demo.db demo'.")
    category_ids = {c.name: c.id for c in db.list_categories()}
    data = generate(today or date.today(), months, seed, category_ids)
    for item in data.items:
        db.add_recurring(item)

    folder.mkdir(parents=True, exist_ok=True)
    result = DemoResult([], data.anomalies, data.items)
    for statement in data.statements:
        path = folder / f"izvod_{statement.period_from:%Y-%m}.csv"
        write_statement(path, statement)
        result.files.append(path)
        result.imports.append(import_statement(
            db, path, period_from=statement.period_from, period_to=statement.period_to))
    return result
