"""Uvoz bankovnih izvoda (CSV i XLSX) u bazu.

Format izvoda opisuje mala TOML datoteka (koji stupac je datum, opis, iznos, stanje...),
pa se izvod druge banke uveze dodavanjem jedne datoteke formata, bez promjene koda.
Zadani format je `financije/formats/default.toml`: `datum;opis;iznos;stanje`.

Postupak: pročitaj -> normaliziraj (iznosi u centima, datumi) -> izračunaj `fingerprint`
-> razvrstaj -> spremi (postojeći `fingerprint` se preskače, pa ponovni uvoz ne stvara
duplikate) -> zadnje stanje s izvoda postaje poznato stanje računa.
"""

import csv
import hashlib
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from importlib import resources
from pathlib import Path

from .calendar_hr import parse_date
from .categorize import categorize
from .models import BalanceCheckpoint, ImportBatch, Transaction
from .money import parse_amount
from .storage import Storage

_FIELDS = ("date", "description", "amount", "debit", "credit", "balance", "counterparty")


@dataclass
class StatementFormat:
    """Opis izvoda: separator, kodna stranica, format datuma i imena stupaca."""
    name: str
    columns: dict[str, str]
    delimiter: str = ";"
    encoding: str = "utf-8-sig"
    date_format: str = ""          # prazno: DD.MM.YYYY. ili ISO
    skip_rows: int = 0             # redaka prije zaglavlja

    def __post_init__(self):
        unknown = set(self.columns) - set(_FIELDS)
        if unknown:
            raise ValueError(f"Format '{self.name}': nepoznata polja {', '.join(sorted(unknown))}")
        for required in ("date", "description"):
            if not self.columns.get(required):
                raise ValueError(f"Format '{self.name}': nedostaje stupac za '{required}'")
        if not (self.columns.get("amount") or self.columns.get("debit") or self.columns.get("credit")):
            raise ValueError(f"Format '{self.name}': treba stupac 'amount' ili 'debit'/'credit'")


def available_formats() -> list[str]:
    folder = resources.files("financije") / "formats"
    return sorted(p.name.removesuffix(".toml") for p in folder.iterdir() if p.name.endswith(".toml"))


def load_format(spec: str = "default") -> StatementFormat:
    """Učitava format po imenu (ugrađeni, npr. 'default') ili po putanji do .toml datoteke."""
    path = Path(spec)
    if path.suffix == ".toml" or path.exists():
        if not path.exists():
            raise ValueError(f"Datoteka formata ne postoji: {spec}")
        text = path.read_text(encoding="utf-8")
    else:
        if spec not in available_formats():
            raise ValueError(f"Nepoznat format '{spec}'. Ugrađeni: {', '.join(available_formats())}; "
                             "ili zadaj putanju do .toml datoteke.")
        text = (resources.files("financije") / "formats" / f"{spec}.toml").read_text(encoding="utf-8")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"Neispravna datoteka formata '{spec}': {e}") from None
    return StatementFormat(
        name=data.get("name", spec),
        columns=data.get("columns", {}),
        delimiter=data.get("delimiter", ";"),
        encoding=data.get("encoding", "utf-8-sig"),
        date_format=data.get("date_format", ""),
        skip_rows=int(data.get("skip_rows", 0)),
    )


# --- čitanje datoteke --------------------------------------------------------

@dataclass
class StatementRow:
    line: int                        # redak u datoteci (za poruke o greškama)
    date: date
    amount_cents: int
    description: str
    counterparty: str = ""
    balance_cents: int | None = None


@dataclass
class ParsedStatement:
    file_name: str
    rows: list[StatementRow]          # kronološki
    has_balance: bool

    @property
    def period_from(self) -> date:
        return self.rows[0].date

    @property
    def period_to(self) -> date:
        return self.rows[-1].date

    @property
    def closing_balance_cents(self) -> int | None:
        """Stanje nakon zadnje transakcije (ako izvod ima stupac stanja)."""
        balances = [r.balance_cents for r in self.rows if r.balance_cents is not None]
        return balances[-1] if balances else None


def _read_table(path: Path, fmt: StatementFormat) -> list[tuple[int, list]]:
    """Retci datoteke kao (broj retka, vrijednosti), bez redaka prije zaglavlja."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        try:
            with path.open(encoding=fmt.encoding, newline="") as f:
                rows = list(csv.reader(f, delimiter=fmt.delimiter))
        except UnicodeDecodeError:
            raise ValueError(f"Datoteka nije u kodnoj stranici {fmt.encoding} (vidi 'encoding' u formatu).") from None
    elif suffix == ".xlsx":
        from openpyxl import load_workbook
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except Exception as e:  # oštećena ili nije xlsx
            raise ValueError(f"Ne mogu pročitati Excel datoteku: {e}") from None
        rows = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
        wb.close()
    else:
        raise ValueError(f"Nepodržana vrsta datoteke '{path.suffix}' (podržano: .csv, .xlsx)")
    return [(i + 1, row) for i, row in enumerate(rows) if i >= fmt.skip_rows]


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _to_date(value, fmt: StatementFormat) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if fmt.date_format:
        try:
            return datetime.strptime(text, fmt.date_format).date()
        except ValueError:
            raise ValueError(f"Neispravan datum: '{text}' (očekivano {fmt.date_format})") from None
    return parse_date(text)


def _to_cents(value) -> int:
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        try:
            return int((Decimal(str(value)) * 100).quantize(Decimal(1)))
        except InvalidOperation:
            raise ValueError(f"Neispravan iznos: '{value}'") from None
    return parse_amount(str(value))


def parse_statement(path: str | Path, fmt: StatementFormat) -> ParsedStatement:
    """Čita izvod u kronološki niz redaka. Baca ValueError s brojem retka ako nešto ne valja."""
    path = Path(path)
    if not path.exists():
        raise ValueError(f"Datoteka ne postoji: {path}")
    table = [(n, row) for n, row in _read_table(path, fmt) if not all(_blank(v) for v in row)]
    if not table:
        raise ValueError("Izvod je prazan.")

    header_line, header = table[0]
    names = [str(h).strip().casefold() if h is not None else "" for h in header]
    index: dict[str, int] = {}
    for field_name, column in fmt.columns.items():
        if column and column.strip().casefold() in names:
            index[field_name] = names.index(column.strip().casefold())
    missing = [fmt.columns[f] for f in ("date", "description") if f not in index]
    if not ({"amount", "debit", "credit"} & index.keys()):
        missing.append(" / ".join(fmt.columns[f] for f in ("amount", "debit", "credit") if fmt.columns.get(f)))
    if missing:
        found = ", ".join(str(h) for h in header if not _blank(h))
        raise ValueError(f"U izvodu nedostaje stupac {', '.join(repr(m) for m in missing)} "
                         f"(redak {header_line}). Pronađeni stupci: {found}")

    def cell(row: list, field_name: str):
        i = index.get(field_name)
        return row[i] if i is not None and i < len(row) else None

    rows: list[StatementRow] = []
    for line, row in table[1:]:
        try:
            if "amount" in index:
                amount = _to_cents(cell(row, "amount"))
            else:
                debit, credit = cell(row, "debit"), cell(row, "credit")
                if _blank(debit) and _blank(credit):
                    raise ValueError("nema iznosa ni u isplati ni u uplati")
                amount = (0 if _blank(credit) else abs(_to_cents(credit))) \
                    - (0 if _blank(debit) else abs(_to_cents(debit)))
            balance = cell(row, "balance")
            counterparty = "" if _blank(cell(row, "counterparty")) else str(cell(row, "counterparty")).strip()
            description = "" if _blank(cell(row, "description")) else str(cell(row, "description")).strip()
            rows.append(StatementRow(
                line=line,
                date=_to_date(cell(row, "date"), fmt),
                amount_cents=amount,
                description=description or counterparty or "(bez opisa)",
                counterparty=counterparty,
                balance_cents=None if _blank(balance) else _to_cents(balance),
            ))
        except ValueError as e:
            raise ValueError(f"Redak {line}: {e.args[0]}") from None
    if not rows:
        raise ValueError("Izvod nema nijednu transakciju.")

    # Banke izvode slažu uzlazno ili silazno po datumu; interno uvijek kronološki,
    # a unutar dana zadržavamo redoslijed iz izvoda.
    if rows[0].date > rows[-1].date:
        rows.reverse()
    rows.sort(key=lambda r: r.date)
    return ParsedStatement(path.name, rows, has_balance="balance" in index)


# --- spremanje ----------------------------------------------------------------

def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def fingerprints(rows: list[StatementRow]) -> list[str]:
    """Otisak svake transakcije: hash(datum, iznos, opis, redni broj među istima u izvodu).

    Redni broj razlikuje dvije stvarno iste kupovine istog dana (otisci ...|0 i ...|1),
    a ponovni ili preklapajući uvoz istog dana daje iste otiske, pa se preskače.
    """
    seen: dict[tuple, int] = {}
    result = []
    for r in rows:
        key = (r.date.isoformat(), r.amount_cents, _normalize(r.description))
        ordinal = seen.get(key, 0)
        seen[key] = ordinal + 1
        raw = "|".join((*map(str, key), str(ordinal)))
        result.append(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32])
    return result


@dataclass
class ImportResult:
    batch: ImportBatch
    added: int
    skipped: int
    checkpoint: BalanceCheckpoint | None
    added_by_category: dict[int | None, int] = field(default_factory=dict)


def save_statement(
    db: Storage,
    parsed: ParsedStatement,
    closing_balance_cents: int | None = None,
    period_from: date | None = None,
    period_to: date | None = None,
    imported_at: datetime | None = None,
) -> ImportResult:
    """Sprema pročitani izvod, razvrstava nove transakcije i bilježi završno stanje.

    `period_from`/`period_to` zadaju razdoblje izvoda ako je šire od datuma transakcija
    (npr. izvod za cijeli studeni čija je prva transakcija 3.11.).
    `closing_balance_cents` je završno stanje kad izvod nema stupac stanja.
    """
    start = period_from or parsed.period_from
    end = period_to or parsed.period_to
    if start > parsed.period_from or end < parsed.period_to:
        raise ValueError("Zadano razdoblje ne obuhvaća sve transakcije s izvoda "
                         f"({parsed.period_from:%d.%m.%Y.} – {parsed.period_to:%d.%m.%Y.}).")

    closing = closing_balance_cents if closing_balance_cents is not None else parsed.closing_balance_cents
    checkpoint = BalanceCheckpoint(end, closing, "import") if closing is not None else None

    rules = db.list_category_rules()
    items = db.list_recurring(active_only=True)
    default_id = db.uncategorized_id()
    transactions = [
        Transaction(
            id=None, date=r.date, amount_cents=r.amount_cents, description=r.description,
            counterparty=r.counterparty, fingerprint=fp, balance_after_cents=r.balance_cents,
            category_id=categorize(r.description, rules, items, default_id),
        )
        for r, fp in zip(parsed.rows, fingerprints(parsed.rows))
    ]
    batch = ImportBatch(
        id=None, file_name=parsed.file_name,
        imported_at=(imported_at or datetime.now()).isoformat(timespec="seconds"),
        period_from=start, period_to=end,
        closing_balance_cents=closing, closing_balance_date=end if closing is not None else None,
    )
    batch, added, skipped = db.save_import(batch, transactions, checkpoint)

    by_category: dict[int | None, int] = {}
    for tx in transactions:
        if tx.id is not None:
            by_category[tx.category_id] = by_category.get(tx.category_id, 0) + 1
    return ImportResult(batch, added, skipped, checkpoint, by_category)


def import_statement(
    db: Storage,
    path: str | Path,
    fmt: str | StatementFormat = "default",
    closing_balance_cents: int | None = None,
    period_from: date | None = None,
    period_to: date | None = None,
) -> ImportResult:
    """Pročitaj i spremi izvod u jednom koraku."""
    if isinstance(fmt, str):
        fmt = load_format(fmt)
    parsed = parse_statement(path, fmt)
    return save_statement(db, parsed, closing_balance_cents, period_from, period_to)
