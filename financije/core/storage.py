"""Pohrana podataka u lokalnu SQLite datoteku.

Shema verzije 1 sadrži sve tablice iz dizajna (i one koje koriste tek kasniji
milestonei: uvoz izvoda, usklađivanje, pravila razvrstavanja), kako ne bi
trebala migracija. Datumi se spremaju kao ISO tekst, pravila kao JSON.
"""

import json
import os
import sqlite3
from datetime import date
from pathlib import Path

from .categorize import validate_pattern
from .models import (
    CATEGORY_KINDS, BalanceCheckpoint, Category, CategoryRule, ImportBatch, OccurrenceLink,
    RecurringItem, Transaction,
)
from .recurrence import rule_from_dict, rule_to_dict, validate_rule

SCHEMA_VERSION = "1"

DEFAULT_CATEGORIES = [
    ("Plaća", "income"),
    ("Stanovanje", "fixed"),
    ("Režije", "fixed"),
    ("Pretplate", "fixed"),
    ("Hrana", "variable"),
    ("Gorivo", "variable"),
    ("Izlasci", "variable"),
    ("Ostalo", "other"),
    ("Nerazvrstano", "other"),
]

UNCATEGORIZED = "Nerazvrstano"

# Zadana pravila razvrstavanja za novu bazu (uzorak, kategorija).
# `re:\b...\b` traži cijelu riječ, da npr. INA ne odgovara riječi MARINA.
DEFAULT_CATEGORY_RULES = [
    ("KONZUM", "Hrana"), ("LIDL", "Hrana"), ("SPAR", "Hrana"), ("PLODINE", "Hrana"),
    ("KAUFLAND", "Hrana"), ("TOMMY", "Hrana"), ("STUDENAC", "Hrana"), ("PEKARA", "Hrana"),
    (r"re:\bINA\b", "Gorivo"), ("PETROL", "Gorivo"), ("TIFON", "Gorivo"), ("CRODUX", "Gorivo"),
    ("CAFFE", "Izlasci"), ("RESTORAN", "Izlasci"), ("PIZZERIA", "Izlasci"), ("KINO", "Izlasci"),
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS category (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('fixed', 'variable', 'income', 'other'))
);
CREATE TABLE IF NOT EXISTS recurring_item (
    id                     INTEGER PRIMARY KEY,
    name                   TEXT NOT NULL,
    amount_cents           INTEGER NOT NULL,
    category_id            INTEGER REFERENCES category(id) ON DELETE SET NULL,
    rule_json              TEXT NOT NULL,
    match_pattern          TEXT NOT NULL DEFAULT '',
    amount_tolerance_cents INTEGER NOT NULL DEFAULT 0,
    amount_tolerance_pct   REAL NOT NULL DEFAULT 0,
    date_window_days       INTEGER NOT NULL DEFAULT 7,
    start_date             TEXT,
    end_date               TEXT,
    active                 INTEGER NOT NULL DEFAULT 1,
    note                   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS import_batch (
    id                    INTEGER PRIMARY KEY,
    file_name             TEXT NOT NULL,
    imported_at           TEXT NOT NULL,
    period_from           TEXT,
    period_to             TEXT,
    closing_balance_cents INTEGER,
    closing_balance_date  TEXT
);
CREATE TABLE IF NOT EXISTS "transaction" (
    id                  INTEGER PRIMARY KEY,
    date                TEXT NOT NULL,
    amount_cents        INTEGER NOT NULL,
    description         TEXT NOT NULL,
    counterparty        TEXT NOT NULL DEFAULT '',
    category_id         INTEGER REFERENCES category(id) ON DELETE SET NULL,
    import_id           INTEGER REFERENCES import_batch(id) ON DELETE CASCADE,
    fingerprint         TEXT UNIQUE,
    balance_after_cents INTEGER,
    note                TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_transaction_date ON "transaction"(date);
CREATE TABLE IF NOT EXISTS balance_checkpoint (
    date          TEXT PRIMARY KEY,
    balance_cents INTEGER NOT NULL,
    source        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS occurrence_link (
    recurring_item_id INTEGER NOT NULL REFERENCES recurring_item(id) ON DELETE CASCADE,
    due_date          TEXT NOT NULL,
    transaction_id    INTEGER REFERENCES "transaction"(id) ON DELETE CASCADE,
    status            TEXT NOT NULL CHECK (status IN ('matched', 'skipped')),
    confirmed_by_user INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (recurring_item_id, due_date)
);
CREATE TABLE IF NOT EXISTS category_rule (
    id          INTEGER PRIMARY KEY,
    pattern     TEXT NOT NULL,
    category_id INTEGER NOT NULL REFERENCES category(id) ON DELETE CASCADE,
    priority    INTEGER NOT NULL DEFAULT 0
);
"""


def default_db_path() -> Path:
    """Putanja baze: varijabla FINANCIJE_DB ili ~/.financije/financije.db."""
    env = os.environ.get("FINANCIJE_DB")
    if env:
        return Path(env)
    return Path.home() / ".financije" / "financije.db"


def _d(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


class Storage:
    """Pristup bazi. Koristi se kao `with Storage(path) as db: ...`."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._init_schema()

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(_SCHEMA)
            row = self.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if row is None:
                self.conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
                self.conn.executemany("INSERT INTO category (name, kind) VALUES (?, ?)", DEFAULT_CATEGORIES)
                self.conn.executemany(
                    "INSERT INTO category_rule (pattern, category_id) "
                    "SELECT ?, id FROM category WHERE name = ?",
                    DEFAULT_CATEGORY_RULES,
                )

    # --- kategorije -------------------------------------------------------

    def list_categories(self) -> list[Category]:
        rows = self.conn.execute("SELECT id, name, kind FROM category ORDER BY id").fetchall()
        return [Category(r["id"], r["name"], r["kind"]) for r in rows]

    def get_category_by_name(self, name: str) -> Category | None:
        # Usporedba u Pythonu jer SQLite NOCASE ne zna za č, ć, š, ž, đ.
        wanted = name.strip().casefold()
        return next((c for c in self.list_categories() if c.name.casefold() == wanted), None)

    def add_category(self, name: str, kind: str) -> Category:
        if kind not in CATEGORY_KINDS:
            raise ValueError(f"Nepoznata vrsta kategorije: '{kind}'")
        if self.get_category_by_name(name):
            raise ValueError(f"Kategorija '{name}' već postoji.")
        with self.conn:
            cur = self.conn.execute("INSERT INTO category (name, kind) VALUES (?, ?)", (name.strip(), kind))
        return Category(cur.lastrowid, name.strip(), kind)

    def uncategorized_id(self) -> int | None:
        cat = self.get_category_by_name(UNCATEGORIZED)
        return cat.id if cat else None

    # --- pravila razvrstavanja --------------------------------------------

    def list_category_rules(self) -> list[CategoryRule]:
        rows = self.conn.execute(
            "SELECT * FROM category_rule ORDER BY priority DESC, id").fetchall()
        return [CategoryRule(r["id"], r["pattern"], r["category_id"], r["priority"]) for r in rows]

    def add_category_rule(self, rule: CategoryRule) -> CategoryRule:
        validate_pattern(rule.pattern)
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO category_rule (pattern, category_id, priority) VALUES (?, ?, ?)",
                (rule.pattern.strip(), rule.category_id, rule.priority),
            )
        rule.id = cur.lastrowid
        return rule

    def delete_category_rule(self, rule_id: int) -> None:
        with self.conn:
            cur = self.conn.execute("DELETE FROM category_rule WHERE id = ?", (rule_id,))
        if cur.rowcount == 0:
            raise KeyError(f"Pravilo #{rule_id} ne postoji.")

    # --- ponavljajuće stavke ----------------------------------------------

    def _recurring_params(self, item: RecurringItem) -> tuple:
        validate_rule(item.rule)
        return (
            item.name, item.amount_cents, item.category_id, json.dumps(rule_to_dict(item.rule)),
            item.match_pattern, item.amount_tolerance_cents, item.amount_tolerance_pct,
            item.date_window_days, _iso(item.start_date), _iso(item.end_date),
            int(item.active), item.note,
        )

    def add_recurring(self, item: RecurringItem) -> RecurringItem:
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO recurring_item (name, amount_cents, category_id, rule_json,
                       match_pattern, amount_tolerance_cents, amount_tolerance_pct,
                       date_window_days, start_date, end_date, active, note)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                self._recurring_params(item),
            )
        item.id = cur.lastrowid
        return item

    def update_recurring(self, item: RecurringItem) -> None:
        with self.conn:
            cur = self.conn.execute(
                """UPDATE recurring_item SET name = ?, amount_cents = ?, category_id = ?,
                       rule_json = ?, match_pattern = ?, amount_tolerance_cents = ?,
                       amount_tolerance_pct = ?, date_window_days = ?, start_date = ?,
                       end_date = ?, active = ?, note = ?
                   WHERE id = ?""",
                (*self._recurring_params(item), item.id),
            )
        if cur.rowcount == 0:
            raise KeyError(f"Stavka #{item.id} ne postoji.")

    def delete_recurring(self, item_id: int) -> None:
        with self.conn:
            cur = self.conn.execute("DELETE FROM recurring_item WHERE id = ?", (item_id,))
        if cur.rowcount == 0:
            raise KeyError(f"Stavka #{item_id} ne postoji.")

    def get_recurring(self, item_id: int) -> RecurringItem:
        row = self.conn.execute("SELECT * FROM recurring_item WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise KeyError(f"Stavka #{item_id} ne postoji.")
        return self._row_to_recurring(row)

    def list_recurring(self, active_only: bool = False) -> list[RecurringItem]:
        sql = "SELECT * FROM recurring_item"
        if active_only:
            sql += " WHERE active = 1"
        rows = self.conn.execute(sql + " ORDER BY id").fetchall()
        return [self._row_to_recurring(r) for r in rows]

    @staticmethod
    def _row_to_recurring(r: sqlite3.Row) -> RecurringItem:
        return RecurringItem(
            id=r["id"], name=r["name"], amount_cents=r["amount_cents"],
            rule=rule_from_dict(json.loads(r["rule_json"])), category_id=r["category_id"],
            match_pattern=r["match_pattern"], amount_tolerance_cents=r["amount_tolerance_cents"],
            amount_tolerance_pct=r["amount_tolerance_pct"], date_window_days=r["date_window_days"],
            start_date=_d(r["start_date"]), end_date=_d(r["end_date"]),
            active=bool(r["active"]), note=r["note"],
        )

    # --- transakcije --------------------------------------------------------

    def add_transaction(self, tx: Transaction) -> Transaction:
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO "transaction" (date, amount_cents, description, counterparty,
                       category_id, import_id, fingerprint, balance_after_cents, note)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (tx.date.isoformat(), tx.amount_cents, tx.description, tx.counterparty,
                 tx.category_id, tx.import_id, tx.fingerprint, tx.balance_after_cents, tx.note),
            )
        tx.id = cur.lastrowid
        return tx

    def list_transactions(self, start: date | None = None, end: date | None = None) -> list[Transaction]:
        sql, params = 'SELECT * FROM "transaction" WHERE 1 = 1', []
        if start:
            sql += " AND date >= ?"
            params.append(start.isoformat())
        if end:
            sql += " AND date <= ?"
            params.append(end.isoformat())
        rows = self.conn.execute(sql + " ORDER BY date, id", params).fetchall()
        return [self._row_to_transaction(r) for r in rows]

    @staticmethod
    def _row_to_transaction(r: sqlite3.Row) -> Transaction:
        return Transaction(
            id=r["id"], date=date.fromisoformat(r["date"]), amount_cents=r["amount_cents"],
            description=r["description"], category_id=r["category_id"],
            counterparty=r["counterparty"], import_id=r["import_id"],
            fingerprint=r["fingerprint"], balance_after_cents=r["balance_after_cents"],
            note=r["note"],
        )

    def get_transaction(self, tx_id: int) -> Transaction:
        row = self.conn.execute('SELECT * FROM "transaction" WHERE id = ?', (tx_id,)).fetchone()
        if row is None:
            raise KeyError(f"Transakcija #{tx_id} ne postoji.")
        return self._row_to_transaction(row)

    def set_transaction_categories(self, changes: dict[int, int | None]) -> None:
        """Postavlja kategorije transakcijama: {id_transakcije: id_kategorije}."""
        with self.conn:
            self.conn.executemany(
                'UPDATE "transaction" SET category_id = ? WHERE id = ?',
                [(cat, tx) for tx, cat in changes.items()],
            )

    def delete_transaction(self, tx_id: int) -> None:
        with self.conn:
            cur = self.conn.execute('DELETE FROM "transaction" WHERE id = ?', (tx_id,))
        if cur.rowcount == 0:
            raise KeyError(f"Transakcija #{tx_id} ne postoji.")

    # --- poznata stanja računa ----------------------------------------------

    def add_checkpoint(self, cp: BalanceCheckpoint) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO balance_checkpoint (date, balance_cents, source) VALUES (?, ?, ?)",
                (cp.date.isoformat(), cp.balance_cents, cp.source),
            )

    def latest_checkpoint(self) -> BalanceCheckpoint | None:
        r = self.conn.execute(
            "SELECT * FROM balance_checkpoint ORDER BY date DESC LIMIT 1"
        ).fetchone()
        if r is None:
            return None
        return BalanceCheckpoint(date.fromisoformat(r["date"]), r["balance_cents"], r["source"])

    # --- uvezeni izvodi -----------------------------------------------------

    def save_import(
        self,
        batch: ImportBatch,
        transactions: list[Transaction],
        checkpoint: BalanceCheckpoint | None = None,
    ) -> tuple[ImportBatch, int, int]:
        """Sprema izvod u jednoj transakciji baze: sve ili ništa.

        Transakcije čiji `fingerprint` već postoji preskaču se (ponovni ili preklapajući
        uvoz). Izvod bez ijedne nove transakcije ne bilježi se (`batch.id` ostaje None).
        Vraća (izvod, broj dodanih, broj preskočenih).
        """
        added = 0
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO import_batch (file_name, imported_at, period_from, period_to,
                       closing_balance_cents, closing_balance_date) VALUES (?, ?, ?, ?, ?, ?)""",
                (batch.file_name, batch.imported_at, _iso(batch.period_from), _iso(batch.period_to),
                 batch.closing_balance_cents, _iso(batch.closing_balance_date)),
            )
            batch.id = cur.lastrowid
            for tx in transactions:
                tx.import_id = batch.id
                cur = self.conn.execute(
                    """INSERT OR IGNORE INTO "transaction" (date, amount_cents, description,
                           counterparty, category_id, import_id, fingerprint,
                           balance_after_cents, note)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (tx.date.isoformat(), tx.amount_cents, tx.description, tx.counterparty,
                     tx.category_id, tx.import_id, tx.fingerprint, tx.balance_after_cents, tx.note),
                )
                if cur.rowcount:
                    tx.id = cur.lastrowid
                    added += 1
            if added == 0:
                # Izvod bez ijedne nove transakcije već je uvezen: ne bilježi ga ponovno.
                self.conn.execute("DELETE FROM import_batch WHERE id = ?", (batch.id,))
                batch.id = None
            if checkpoint is not None:
                self.conn.execute(
                    "INSERT OR REPLACE INTO balance_checkpoint (date, balance_cents, source) VALUES (?, ?, ?)",
                    (checkpoint.date.isoformat(), checkpoint.balance_cents, checkpoint.source),
                )
        return batch, added, len(transactions) - added

    def list_import_batches(self) -> list[ImportBatch]:
        rows = self.conn.execute("SELECT * FROM import_batch ORDER BY period_from, id").fetchall()
        return [
            ImportBatch(
                id=r["id"], file_name=r["file_name"], imported_at=r["imported_at"],
                period_from=_d(r["period_from"]), period_to=_d(r["period_to"]),
                closing_balance_cents=r["closing_balance_cents"],
                closing_balance_date=_d(r["closing_balance_date"]),
            )
            for r in rows
        ]

    def count_import_transactions(self, batch_id: int) -> int:
        return self.conn.execute(
            'SELECT COUNT(*) FROM "transaction" WHERE import_id = ?', (batch_id,)).fetchone()[0]

    # --- veze pojavljivanja s transakcijama (usklađivanje) ------------------------

    def list_links(self) -> list[OccurrenceLink]:
        rows = self.conn.execute(
            "SELECT * FROM occurrence_link ORDER BY due_date, recurring_item_id").fetchall()
        return [
            OccurrenceLink(r["recurring_item_id"], date.fromisoformat(r["due_date"]),
                           r["transaction_id"], r["status"], bool(r["confirmed_by_user"]))
            for r in rows
        ]

    def set_manual_link(self, item_id: int, due: date, transaction_id: int | None) -> None:
        """Ručna odluka: transakcija je to pojavljivanje, ili (bez transakcije) „preskočeno”.

        Ista transakcija ne može biti ručno povezana s dva pojavljivanja: stara veza se briše.
        """
        status = "matched" if transaction_id is not None else "skipped"
        with self.conn:
            if transaction_id is not None:
                self.conn.execute("DELETE FROM occurrence_link WHERE transaction_id = ?", (transaction_id,))
            self.conn.execute(
                "INSERT OR REPLACE INTO occurrence_link VALUES (?, ?, ?, ?, 1)",
                (item_id, due.isoformat(), transaction_id, status),
            )

    def remove_manual_link(self, item_id: int, due: date) -> None:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM occurrence_link WHERE recurring_item_id = ? AND due_date = ? "
                "AND confirmed_by_user = 1", (item_id, due.isoformat()))
        if cur.rowcount == 0:
            raise KeyError(f"Za stavku #{item_id} na {due:%d.%m.%Y.} nema ručne odluke.")

    def replace_auto_links(self, links: list[OccurrenceLink]) -> None:
        """Briše sve automatske veze i sprema nove; ručne ostaju netaknute."""
        with self.conn:
            self.conn.execute("DELETE FROM occurrence_link WHERE confirmed_by_user = 0")
            self.conn.executemany(
                "INSERT OR IGNORE INTO occurrence_link VALUES (?, ?, ?, 'matched', 0)",
                [(l.recurring_item_id, l.due_date.isoformat(), l.transaction_id) for l in links],
            )
