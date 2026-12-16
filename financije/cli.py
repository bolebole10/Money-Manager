"""Terminalsko sučelje `fin`: tanki sloj iznad jezgre (financije.core)."""

import os
import socket
import subprocess
import sys
import time
import webbrowser
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .core.calendar_hr import add_months, month_name, parse_date
from .core.categorize import recategorize
from .core.importer import ImportResult, load_format, parse_statement, save_statement
from .core.models import CATEGORY_KINDS, BalanceCheckpoint, CategoryRule, RecurringItem, Transaction
from .core.money import format_amount, parse_amount
from .core.forecast import build_forecast, overdue_label
from .core.recurrence import describe_rule, item_occurrences, parse_rule_spec
from .core.reconcile import (
    DEVIATION, LATE, MISSING, OK, SKIPPED, STATUS_NAMES, SYMBOLS, UNMATCHABLE, UPCOMING,
    Reconciliation, find_occurrence, run_reconciliation,
)
from .core.sample_data import create_demo
from .core.storage import Storage, default_db_path

app = typer.Typer(help="Osobne financije: očekivane stavke i projekcija stanja.",
                  no_args_is_help=True, add_completion=False)
stavka_app = typer.Typer(help="Ponavljajuće stavke (plaća, najam, pretplate...).", no_args_is_help=True)
transakcija_app = typer.Typer(help="Jednokratne stavke i transakcije.", no_args_is_help=True)
kategorija_app = typer.Typer(help="Kategorije troškova i prihoda.", no_args_is_help=True)
pravilo_app = typer.Typer(help="Pravila razvrstavanja (ključna riječ -> kategorija).", no_args_is_help=True)
app.add_typer(stavka_app, name="stavka")
app.add_typer(transakcija_app, name="transakcija")
app.add_typer(kategorija_app, name="kategorija")
app.add_typer(pravilo_app, name="pravilo")

_KIND_NAMES = {"fixed": "fiksni", "variable": "promjenjivi", "income": "prihod", "other": "ostalo"}

# Naredbe koje primaju iznos kao argument: bez ovoga bi se "-400" čitao kao opcija.
NEG = {"ignore_unknown_options": True}

_SHIFTS = {"none": "none", "next": "next_workday", "prev": "prev_workday"}


def out() -> Console:
    return Console(highlight=False)


def fmt_date(d: date) -> str:
    return d.strftime("%d.%m.%Y.")


@contextmanager
def friendly_errors():
    """Greške iz jezgre prikazuje kao poruku na hrvatskom umjesto tracebacka."""
    try:
        yield
    except (ValueError, KeyError) as e:
        message = e.args[0] if e.args else str(e)
        out().print(f"[red]Greška:[/red] {escape(str(message))}")
        raise typer.Exit(1) from None


@contextmanager
def open_db(ctx: typer.Context):
    with friendly_errors(), Storage(ctx.obj["db"]) as db:
        yield db


def parse_shift(text: str) -> str:
    if text not in _SHIFTS:
        raise ValueError(f"Neispravan pomak: '{text}' (dopušteno: none, next, prev)")
    return _SHIFTS[text]


def category_id(db: Storage, name: str | None) -> int | None:
    if name is None:
        return None
    cat = db.get_category_by_name(name)
    if cat is None:
        known = ", ".join(c.name for c in db.list_categories())
        raise ValueError(f"Kategorija '{name}' ne postoji. Postojeće: {known}")
    return cat.id


def optional_date(text: str | None, default: date | None = None) -> date | None:
    return parse_date(text) if text else default


@app.callback()
def main(
    ctx: typer.Context,
    db: Path = typer.Option(None, "--db", help="Putanja do baze (zadano: FINANCIJE_DB ili ~/.financije/financije.db)."),
):
    ctx.obj = {"db": db or default_db_path()}


# --- ponavljajuće stavke ----------------------------------------------------

@stavka_app.command("dodaj", context_settings=NEG)
def stavka_dodaj(
    ctx: typer.Context,
    naziv: str = typer.Argument(..., help="Naziv stavke, npr. Najam."),
    iznos: str = typer.Argument(..., help="Iznos: prihod pozitivan, trošak negativan (npr. -400 ili -11,99)."),
    pravilo: str = typer.Option(..., help="monthly_day:5 | last_workday | nth_workday:1 | weekly:2:2026-01-09 | yearly:3-14"),
    pomak: str = typer.Option("none", help="Ako datum padne na neradni dan: none | next | prev."),
    kategorija: str = typer.Option(None, help="Ime kategorije."),
    prepoznaj: str = typer.Option("", help="Tekst po kojem se stavka prepoznaje u izvodu."),
    od: str = typer.Option(None, help="Vrijedi od datuma."),
    do: str = typer.Option(None, help="Vrijedi do datuma."),
    napomena: str = typer.Option("", help="Bilješka."),
):
    """Dodaj očekivanu ponavljajuću stavku."""
    with open_db(ctx) as db:
        item = db.add_recurring(RecurringItem(
            None, naziv, parse_amount(iznos), parse_rule_spec(pravilo, parse_shift(pomak)),
            category_id=category_id(db, kategorija), match_pattern=prepoznaj,
            start_date=optional_date(od), end_date=optional_date(do), note=napomena,
        ))
        out().print(f"Dodana stavka #{item.id}: {escape(item.name)} {format_amount(item.amount_cents)}"
                    f" — {describe_rule(item.rule)}")


@stavka_app.command("popis")
def stavka_popis(
    ctx: typer.Context,
    sve: bool = typer.Option(False, "--sve", help="Prikaži i neaktivne stavke."),
):
    """Popis ponavljajućih stavki."""
    with open_db(ctx) as db:
        categories = {c.id: c.name for c in db.list_categories()}
        items = db.list_recurring(active_only=not sve)
        if not items:
            out().print("Nema ponavljajućih stavki. Dodaj ih s 'fin stavka dodaj'.")
            return
        today = date.today()
        table = Table(title="Ponavljajuće stavke")
        for col in ("ID", "Naziv", "Iznos", "Pravilo", "Kategorija", "Sljedeći datum"):
            table.add_column(col, justify="right" if col in ("ID", "Iznos") else "left")
        for item in items:
            upcoming = item_occurrences(item, today, add_months(today, 13))
            table.add_row(
                str(item.id),
                escape(item.name) + ("" if item.active else " (neaktivna)"),
                format_amount(item.amount_cents),
                describe_rule(item.rule),
                escape(categories.get(item.category_id, "")),
                fmt_date(upcoming[0].due) if upcoming else "—",
            )
        out().print(table)


@stavka_app.command("uredi", context_settings=NEG)
def stavka_uredi(
    ctx: typer.Context,
    item_id: int = typer.Argument(..., metavar="ID"),
    naziv: str = typer.Option(None),
    iznos: str = typer.Option(None),
    pravilo: str = typer.Option(None),
    pomak: str = typer.Option(None),
    kategorija: str = typer.Option(None),
    prepoznaj: str = typer.Option(None),
    aktivna: bool = typer.Option(None, "--aktivna/--neaktivna"),
):
    """Promijeni postojeću stavku (navedi samo ono što mijenjaš)."""
    with open_db(ctx) as db:
        item = db.get_recurring(item_id)
        if naziv is not None:
            item.name = naziv
        if iznos is not None:
            item.amount_cents = parse_amount(iznos)
        if pravilo is not None or pomak is not None:
            shift = parse_shift(pomak) if pomak is not None else item.rule.shift
            if pravilo is not None:
                item.rule = parse_rule_spec(pravilo, shift)
            else:
                item.rule.shift = shift
        if kategorija is not None:
            item.category_id = category_id(db, kategorija)
        if prepoznaj is not None:
            item.match_pattern = prepoznaj
        if aktivna is not None:
            item.active = aktivna
        db.update_recurring(item)
        out().print(f"Stavka #{item_id} ažurirana.")


@stavka_app.command("obrisi")
def stavka_obrisi(ctx: typer.Context, item_id: int = typer.Argument(..., metavar="ID")):
    """Obriši stavku."""
    with open_db(ctx) as db:
        db.delete_recurring(item_id)
        out().print(f"Stavka #{item_id} obrisana.")


@app.command("raspored")
def raspored(
    ctx: typer.Context,
    mjeseci: int = typer.Option(1, help="Koliko mjeseci unaprijed."),
    od: str = typer.Option(None, help="Od datuma (zadano: danas)."),
):
    """Nadolazeća pojavljivanja ponavljajućih stavki."""
    with open_db(ctx) as db:
        start = optional_date(od, date.today())
        end = add_months(start, mjeseci)
        rows = sorted(
            ((o, item) for item in db.list_recurring(active_only=True)
             for o in item_occurrences(item, start, end)),
            key=lambda pair: (pair[0].due, pair[1].name),
        )
        if not rows:
            out().print("U tom razdoblju nema očekivanih stavki.")
            return
        table = Table(title=f"Raspored {fmt_date(start)} – {fmt_date(end)}")
        table.add_column("Datum")
        table.add_column("Stavka")
        table.add_column("Iznos", justify="right")
        for o, item in rows:
            when = fmt_date(o.due)
            if o.due != o.nominal:
                when += f" (očekivano {o.nominal:%d.%m.})"
            table.add_row(when, escape(item.name), format_amount(item.amount_cents))
        out().print(table)


# --- transakcije ------------------------------------------------------------

@transakcija_app.command("dodaj", context_settings=NEG)
def transakcija_dodaj(
    ctx: typer.Context,
    datum: str = typer.Argument(..., help="Datum, npr. 20.12.2026."),
    iznos: str = typer.Argument(..., help="Iznos (trošak negativan)."),
    opis: str = typer.Argument(..., help="Opis."),
    kategorija: str = typer.Option(None),
):
    """Dodaj jednokratnu stavku (planirani ili već nastali trošak/prihod)."""
    with open_db(ctx) as db:
        tx = db.add_transaction(Transaction(
            None, parse_date(datum), parse_amount(iznos), opis, category_id=category_id(db, kategorija)))
        out().print(f"Dodana transakcija #{tx.id}: {fmt_date(tx.date)} {escape(opis)} {format_amount(tx.amount_cents)}")


@transakcija_app.command("popis")
def transakcija_popis(
    ctx: typer.Context,
    od: str = typer.Option(None),
    do: str = typer.Option(None),
    kategorija: str = typer.Option(None, help="Samo transakcije ove kategorije."),
    nerazvrstano: bool = typer.Option(False, "--nerazvrstano", help="Samo nerazvrstane."),
):
    """Popis transakcija."""
    with open_db(ctx) as db:
        categories = {c.id: c.name for c in db.list_categories()}
        txs = db.list_transactions(optional_date(od), optional_date(do))
        if kategorija is not None:
            wanted = category_id(db, kategorija)
            txs = [t for t in txs if t.category_id == wanted]
        if nerazvrstano:
            txs = [t for t in txs if t.category_id in (None, db.uncategorized_id())]
        if not txs:
            out().print("Nema transakcija.")
            return
        table = Table(title="Transakcije")
        for col in ("ID", "Datum", "Opis", "Iznos", "Kategorija"):
            table.add_column(col, justify="right" if col in ("ID", "Iznos") else "left")
        for t in txs:
            table.add_row(str(t.id), fmt_date(t.date), escape(t.description),
                          format_amount(t.amount_cents), escape(categories.get(t.category_id, "")))
        out().print(table)


@transakcija_app.command("kategorija")
def transakcija_kategorija(
    ctx: typer.Context,
    tx_id: int = typer.Argument(..., metavar="ID"),
    kategorija: str = typer.Argument(..., help="Nova kategorija."),
    zapamti: str = typer.Option(None, help="Dodaj i pravilo: transakcije s ovim tekstom ubuduće idu u tu kategoriju."),
):
    """Promijeni kategoriju transakcije."""
    with open_db(ctx) as db:
        tx = db.get_transaction(tx_id)
        cat = category_id(db, kategorija)
        db.set_transaction_categories({tx_id: cat})
        console = out()
        console.print(f"Transakcija #{tx_id} ({escape(tx.description)}) je sada u kategoriji {escape(kategorija)}.")
        if zapamti:
            _add_rule(db, zapamti, cat, 0)
        else:
            console.print(f"Savjet: da se ovo ubuduće radi samo, dodaj pravilo: "
                          f"fin pravilo dodaj \"{escape(tx.description)}\" \"{escape(kategorija)}\"")


@transakcija_app.command("obrisi")
def transakcija_obrisi(ctx: typer.Context, tx_id: int = typer.Argument(..., metavar="ID")):
    """Obriši transakciju."""
    with open_db(ctx) as db:
        db.delete_transaction(tx_id)
        out().print(f"Transakcija #{tx_id} obrisana.")


# --- stanje i projekcija ------------------------------------------------------

@app.command("stanje", context_settings=NEG)
def stanje(
    ctx: typer.Context,
    iznos: str = typer.Argument(None, help="Stvarno stanje računa. Bez iznosa prikazuje zadnje poznato."),
    datum: str = typer.Option(None, help="Na koji dan (zadano: danas)."),
):
    """Upiši ili prikaži stvarno stanje računa."""
    with open_db(ctx) as db:
        if iznos is None:
            cp = db.latest_checkpoint()
            if cp is None:
                out().print("Nema poznatog stanja. Upiši ga s 'fin stanje IZNOS'.")
            else:
                out().print(f"Zadnje poznato stanje na {fmt_date(cp.date)}: {format_amount(cp.balance_cents)}")
            return
        cp = BalanceCheckpoint(optional_date(datum, date.today()), parse_amount(iznos), "manual")
        db.add_checkpoint(cp)
        out().print(f"Stanje na {fmt_date(cp.date)}: {format_amount(cp.balance_cents)}")


@app.command("projekcija", context_settings=NEG)
def projekcija(
    ctx: typer.Context,
    mjeseci: int = typer.Option(3, help="Koliko mjeseci unaprijed."),
    stanje_: str = typer.Option(None, "--stanje", help="Početno stanje (inače zadnje poznato)."),
    od: str = typer.Option(None, help="Datum početnog stanja uz --stanje (zadano: danas)."),
    bez_zaostalih: bool = typer.Option(False, "--bez-zaostalih", help="Ne uključuj izostale i zakašnjele stavke."),
    bez_procjene: bool = typer.Option(False, "--bez-procjene", help="Bez procjene promjenjivih troškova."),
):
    """Projekcija stanja: od stvarnog stanja, s zaostalim stavkama i procjenom promjenjivih troškova."""
    with open_db(ctx) as db:
        balance = parse_amount(stanje_) if stanje_ is not None else None
        start = optional_date(od, date.today()) if stanje_ is not None else None
        fc = build_forecast(db, mjeseci, start, balance, include_overdue=not bez_zaostalih,
                            include_variable=not bez_procjene)
        p = fc.projection
        console = out()
        origin = {"import": "s izvoda", "manual": "ručno upisano", "argument": "zadano"}[fc.source]
        console.print(f"Projekcija od {fmt_date(p.start_date)} (stanje {format_amount(p.start_balance_cents)}, "
                      f"{origin}) do {fmt_date(p.end_date)}")

        if fc.overdue:
            total = sum(r.item.amount_cents for r in fc.overdue)
            if fc.include_overdue:
                console.print(f"Zaostale stavke uključene su na {fmt_date(p.days[0].date)} "
                              f"(ukupno {format_amount(total)}; isključi s --bez-zaostalih):")
            else:
                console.print(f"Zaostale stavke [bold]nisu[/bold] uključene (ukupno {format_amount(total)}):")
            for r in fc.overdue:
                console.print(f"  • {escape(overdue_label(r))}: {format_amount(r.item.amount_cents)} "
                              f"(očekivano {fmt_date(r.occurrence.due)})")

        est = fc.estimate
        if not fc.include_variable:
            console.print("Promjenjivi troškovi nisu uključeni (--bez-procjene).")
        elif not est.available:
            console.print("Promjenjivi troškovi nisu procijenjeni: izvodi još ne pokrivaju nijedan cijeli mjesec.")
        else:
            months_used = ", ".join(f"{month_name(m.month)} {m.year}." for m in est.months)
            table = Table(title="Procjena promjenjivih troškova", caption=f"iz izvoda za: {months_used}")
            table.add_column("Kategorija")
            table.add_column("Mjesečno (medijan)", justify="right")
            table.add_column("Raspon", justify="right")
            for c in est.categories:
                table.add_row(escape(c.category.name), format_amount(c.monthly_cents),
                              f"{format_amount(c.low_cents)} – {format_amount(c.high_cents)}")
            table.add_row("[bold]Ukupno[/bold]", f"[bold]{format_amount(est.monthly_cents)}[/bold]",
                          f"{format_amount(est.low_cents)} – {format_amount(est.high_cents)}")
            console.print(table)

        events = Table(title="Očekivane promjene (bez dnevnih promjenjivih troškova)")
        events.add_column("Datum")
        events.add_column("Stavka")
        events.add_column("Iznos", justify="right")
        events.add_column("Stanje", justify="right")
        for day in p.days:
            for i, e in enumerate(day.entries):
                last = i == len(day.entries) - 1
                bal = format_amount(day.balance_cents) if last else ""
                if last and day.balance_cents < 0:
                    bal = f"[red]{bal}[/red]"
                label = escape(e.label) + (" (jednokratno)" if e.kind == "one_off" else "")
                if e.kind == "overdue":
                    label = f"[yellow]{label}[/yellow]"
                events.add_row(fmt_date(day.date) if i == 0 else "", label, format_amount(e.amount_cents), bal)
        if events.row_count:
            console.print(events)
        else:
            console.print("U tom razdoblju nema očekivanih promjena.")

        months = Table(title="Stanje na kraju mjeseca")
        months.add_column("Mjesec")
        if p.has_range:
            for col in ("Očekivano", "Optimistično", "Pesimistično"):
                months.add_column(col, justify="right")
        else:
            months.add_column("Stanje", justify="right")
        ends = [(f"{month_name(d.month)} {d.year}.", p.day(d)) for d, _ in p.month_ends]
        if p.days and p.days[-1].date not in {d for d, _ in p.month_ends}:
            ends.append((f"{fmt_date(p.days[-1].date)} (kraj projekcije)", p.days[-1]))
        for label, day in ends:
            values = [day.balance_cents] + ([day.high_cents, day.low_cents] if p.has_range else [])
            months.add_row(label, *(f"[red]{format_amount(v)}[/red]" if v < 0 else format_amount(v) for v in values))
        console.print(months)

        console.print(f"Najniže stanje: [bold]{format_amount(p.min_balance_cents)}[/bold] dana {fmt_date(p.min_date)}")
        if p.has_range:
            console.print(f"Pesimistično najniže: {format_amount(p.min_low_cents)} dana {fmt_date(p.min_low_date)}")
        if p.min_balance_cents < 0:
            console.print("[bold red]Upozorenje: stanje pada ispod nule![/bold red]")
        elif p.has_range and p.min_low_cents < 0:
            console.print("[yellow]Oprez: uz veće promjenjive troškove stanje bi moglo pasti ispod nule.[/yellow]")


# --- kategorije i pravila razvrstavanja ------------------------------------------

@kategorija_app.command("popis")
def kategorija_popis(ctx: typer.Context):
    """Popis kategorija."""
    with open_db(ctx) as db:
        table = Table(title="Kategorije")
        table.add_column("ID", justify="right")
        table.add_column("Naziv")
        table.add_column("Vrsta")
        for c in db.list_categories():
            table.add_row(str(c.id), escape(c.name), _KIND_NAMES[c.kind])
        out().print(table)


@kategorija_app.command("dodaj")
def kategorija_dodaj(
    ctx: typer.Context,
    naziv: str = typer.Argument(...),
    vrsta: str = typer.Option("variable", help="fixed | variable | income | other"),
):
    """Dodaj kategoriju (vrsta 'variable' ulazi u procjenu promjenjivih troškova)."""
    with open_db(ctx) as db:
        if vrsta not in CATEGORY_KINDS:
            raise ValueError(f"Nepoznata vrsta '{vrsta}' (dopušteno: {', '.join(CATEGORY_KINDS)})")
        cat = db.add_category(naziv, vrsta)
        out().print(f"Dodana kategorija #{cat.id}: {escape(cat.name)} ({_KIND_NAMES[vrsta]})")


def _add_rule(db: Storage, pattern: str, cat_id: int, priority: int) -> None:
    """Dodaje pravilo i odmah ga primjenjuje na nerazvrstane transakcije."""
    rule = db.add_category_rule(CategoryRule(None, pattern, cat_id, priority))
    changes = recategorize(db.list_transactions(), db.list_category_rules(),
                           db.list_recurring(active_only=True), db.uncategorized_id())
    db.set_transaction_categories(changes)
    out().print(f"Dodano pravilo #{rule.id}: '{escape(rule.pattern)}'. "
                f"Razvrstano postojećih transakcija: {len(changes)}.")


@pravilo_app.command("popis")
def pravilo_popis(ctx: typer.Context):
    """Popis pravila razvrstavanja (prvo ono s većim prioritetom)."""
    with open_db(ctx) as db:
        categories = {c.id: c.name for c in db.list_categories()}
        rules = db.list_category_rules()
        if not rules:
            out().print("Nema pravila. Dodaj ih s 'fin pravilo dodaj'.")
            return
        table = Table(title="Pravila razvrstavanja")
        for col in ("ID", "Ako opis sadrži", "Kategorija", "Prioritet"):
            table.add_column(col, justify="right" if col in ("ID", "Prioritet") else "left")
        for r in rules:
            table.add_row(str(r.id), escape(r.pattern), escape(categories.get(r.category_id, "")), str(r.priority))
        out().print(table)


@pravilo_app.command("dodaj")
def pravilo_dodaj(
    ctx: typer.Context,
    uzorak: str = typer.Argument(..., help="Tekst u opisu (ili regex s prefiksom re:)."),
    kategorija: str = typer.Argument(...),
    prioritet: int = typer.Option(0, help="Veći prioritet ima prednost."),
):
    """Dodaj pravilo razvrstavanja i primijeni ga na nerazvrstane transakcije."""
    with open_db(ctx) as db:
        _add_rule(db, uzorak, category_id(db, kategorija), prioritet)


@pravilo_app.command("obrisi")
def pravilo_obrisi(ctx: typer.Context, rule_id: int = typer.Argument(..., metavar="ID")):
    """Obriši pravilo razvrstavanja."""
    with open_db(ctx) as db:
        db.delete_category_rule(rule_id)
        out().print(f"Pravilo #{rule_id} obrisano.")


# --- uvoz izvoda ------------------------------------------------------------------

def _print_import(db: Storage, result: ImportResult) -> None:
    console = out()
    b = result.batch
    if result.added == 0:
        console.print(f"Izvod [bold]{escape(b.file_name)}[/bold] je već uvezen: "
                      f"sve transakcije ({result.skipped}) već postoje, ništa nije dodano.")
        return
    console.print(f"Izvod [bold]{escape(b.file_name)}[/bold] ({fmt_date(b.period_from)} – {fmt_date(b.period_to)}): "
                  f"novih transakcija {result.added}, preskočeno (već uvezeno) {result.skipped}.")
    if result.added:
        categories = {c.id: c.name for c in db.list_categories()}
        counts = sorted(result.added_by_category.items(), key=lambda kv: -kv[1])
        console.print("Razvrstano: " + ", ".join(f"{escape(categories.get(k, '—'))} {n}" for k, n in counts))
        unsorted = result.added_by_category.get(db.uncategorized_id(), 0)
        if unsorted:
            console.print(f"Nerazvrstanih: {unsorted}. Pogledaj ih s 'fin transakcija popis --nerazvrstano'.")
    if result.checkpoint:
        console.print(f"Stanje računa na {fmt_date(result.checkpoint.date)}: "
                      f"[bold]{format_amount(result.checkpoint.balance_cents)}[/bold]")


@app.command("uvoz", context_settings=NEG)
def uvoz(
    ctx: typer.Context,
    datoteka: Path = typer.Argument(..., help="Izvod u CSV ili XLSX formatu."),
    format_: str = typer.Option("default", "--format", help="Ime ugrađenog formata ili putanja do .toml datoteke."),
    zavrsno_stanje: str = typer.Option(None, "--zavrsno-stanje", help="Stanje na kraju izvoda, ako izvod nema stupac stanja."),
    od: str = typer.Option(None, help="Početak razdoblja izvoda (zadano: prva transakcija)."),
    do: str = typer.Option(None, help="Kraj razdoblja izvoda (zadano: zadnja transakcija)."),
):
    """Uvezi bankovni izvod. Ponovni uvoz istog izvoda ne stvara duplikate."""
    with open_db(ctx) as db:
        parsed = parse_statement(datoteka, load_format(format_))
        closing = parse_amount(zavrsno_stanje) if zavrsno_stanje else None
        end = optional_date(do) or parsed.period_to
        if closing is None and not parsed.has_balance:
            if sys.stdin.isatty():
                answer = typer.prompt(f"Izvod nema stupac stanja. Stanje računa na {fmt_date(end)} "
                                      "(Enter za preskok)", default="", show_default=False)
                closing = parse_amount(answer) if answer.strip() else None
            if closing is None:
                out().print("Izvod nema stupac stanja, pa stanje računa nije ažurirano "
                            "(može se zadati s --zavrsno-stanje).")
        result = save_statement(db, parsed, closing, optional_date(od), optional_date(do))
        _print_import(db, result)
        out().print()
        _print_alerts(run_reconciliation(db), title="Usklađivanje nakon uvoza")


@app.command("izvodi")
def izvodi(ctx: typer.Context):
    """Popis uvezenih izvoda."""
    with open_db(ctx) as db:
        batches = db.list_import_batches()
        if not batches:
            out().print("Nema uvezenih izvoda. Uvezi ga s 'fin uvoz DATOTEKA'.")
            return
        table = Table(title="Uvezeni izvodi")
        for col in ("ID", "Datoteka", "Razdoblje", "Transakcija", "Završno stanje", "Uvezeno"):
            table.add_column(col, justify="right" if col in ("ID", "Transakcija", "Završno stanje") else "left")
        for b in batches:
            table.add_row(
                str(b.id), escape(b.file_name), f"{fmt_date(b.period_from)} – {fmt_date(b.period_to)}",
                str(db.count_import_transactions(b.id)),
                format_amount(b.closing_balance_cents) if b.closing_balance_cents is not None else "—",
                b.imported_at.replace("T", " "),
            )
        out().print(table)


@app.command("demo")
def demo(
    ctx: typer.Context,
    mapa: Path = typer.Option(None, help="Kamo spremiti generirane izvode (zadano: mapa demo_izvodi uz bazu)."),
    danas: str = typer.Option(None, help="Zadnji dan izvoda (zadano: danas)."),
    mjeseci: int = typer.Option(6, help="Koliko mjeseci izvoda generirati."),
    seed: int = typer.Option(42, help="Sjeme slučajnih brojeva (isti seed = isti podaci)."),
):
    """Napuni praznu bazu probnim stavkama i izvodima s namjerno ubačenim odstupanjima."""
    with open_db(ctx) as db:
        folder = mapa or Path(ctx.obj["db"]).parent / "demo_izvodi"
        result = create_demo(db, folder, optional_date(danas), mjeseci, seed)
        console = out()
        added = sum(r.added for r in result.imports)
        unsorted = sum(r.added_by_category.get(db.uncategorized_id(), 0) for r in result.imports)
        first, last = result.imports[0].batch, result.imports[-1].batch
        console.print(f"Dodano {len(result.items)} ponavljajućih stavki (pogledaj ih s 'fin stavka popis').")
        console.print(f"Generirano i uvezeno {len(result.files)} izvoda ({fmt_date(first.period_from)} – "
                      f"{fmt_date(last.period_to)}), ukupno {added} transakcija, od toga nerazvrstanih {unsorted}.")
        console.print(f"Izvodi su spremljeni u mapu {escape(str(folder))}.")
        console.print(f"Stanje računa na {fmt_date(last.period_to)}: "
                      f"[bold]{format_amount(result.imports[-1].checkpoint.balance_cents)}[/bold]")
        rec = run_reconciliation(db)
        console.print()
        _print_alerts(rec, title="Usklađivanje")
        found = sum(1 for a in rec.alerts if a.level != "info")
        console.print(f"\nU izvode je namjerno ubačeno {len(result.anomalies)} odstupanja; "
                      f"usklađivanje je pronašlo {found} upozorenja. Mreža: 'fin --db {escape(str(ctx.obj['db']))} uskladi'.")


@app.command("ui")
def ui(
    ctx: typer.Context,
    port: int = typer.Option(8501, help="Port lokalnog web poslužitelja."),
    preglednik: bool = typer.Option(True, "--preglednik/--bez-preglednika",
                                    help="Otvori preglednik kad se sučelje pokrene."),
):
    """Otvori sučelje u pregledniku (Streamlit)."""
    app_path = Path(__file__).resolve().parent / "ui" / "app.py"
    db = Path(ctx.obj["db"]).resolve()
    url = f"http://localhost:{port}"
    out().print(f"Pokrećem sučelje nad bazom {escape(str(db))} na {url} (Ctrl+C za kraj).")
    env = {**os.environ, "FINANCIJE_DB": str(db)}
    # headless: Streamlit tada ne pita za email pri prvom pokretanju; preglednik otvaramo sami.
    proc = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(app_path),
                             "--server.port", str(port), "--server.headless", "true",
                             "--browser.gatherUsageStats", "false", "--client.toolbarMode", "minimal"],
                            env=env)
    try:
        if preglednik and _wait_for_port(port, proc):
            webbrowser.open(url)
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait()


def _wait_for_port(port: int, proc: subprocess.Popen, timeout: float = 30) -> bool:
    """Čeka da poslužitelj počne slušati na portu (ili da proces završi)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and proc.poll() is None:
        with socket.socket() as sock:
            sock.settimeout(0.5)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.3)
    return False


# --- usklađivanje -----------------------------------------------------------------

_STATUS_STYLE = {OK: "green", DEVIATION: "yellow", MISSING: "bold red", LATE: "yellow",
                 UPCOMING: "dim", SKIPPED: "dim", UNMATCHABLE: "dim"}
_LEVEL_STYLE = {"error": ("red", "✗"), "warning": ("yellow", "⚠"), "info": ("cyan", "i")}


def _print_alerts(rec: Reconciliation, title: str = "Upozorenja") -> None:
    console = out()
    if rec.as_of is None:
        console.print("Nema uvezenih izvoda, pa nema ni usklađivanja. Uvezi izvod s 'fin uvoz DATOTEKA'.")
        return
    if not rec.alerts:
        console.print(f"[green]{title}: sve očekivane stavke do {fmt_date(rec.as_of)} su u redu.[/green]")
        return
    console.print(f"[bold]{title}[/bold] (izvodi do {fmt_date(rec.as_of)}):")
    for a in rec.alerts:
        style, mark = _LEVEL_STYLE[a.level]
        console.print(f"  [{style}]{mark}[/{style}] {escape(a.message)}")


def _symbol(status: str, manual: bool = False) -> str:
    style = _STATUS_STYLE[status]
    return f"[{style}]{SYMBOLS[status]}[/{style}]" + ("*" if manual else "")


@app.command("upozorenja")
def upozorenja(ctx: typer.Context):
    """Odstupanja između očekivanog i izvoda: izostale, zakašnjele i promijenjene stavke."""
    with open_db(ctx) as db:
        _print_alerts(run_reconciliation(db))


@app.command("uskladi")
def uskladi(
    ctx: typer.Context,
    detalji: bool = typer.Option(False, "--detalji", help="Popis po pojavljivanjima umjesto mreže."),
    stavka: int = typer.Option(None, metavar="ID", help="Samo ova stavka (uz --detalji)."),
):
    """Usklađivanje: koje su se očekivane stavke dogodile na izvodu (mreža stavka × mjesec)."""
    with open_db(ctx) as db:
        rec = run_reconciliation(db)
        console = out()
        if rec.as_of is None:
            _print_alerts(rec)
            return
        results = [r for r in rec.results if stavka is None or r.item.id == stavka]
        if stavka is not None and not results:
            raise ValueError(f"Za stavku #{stavka} nema pojavljivanja u razdoblju izvoda.")
        if detalji or stavka is not None:
            table = Table(title=f"Usklađivanje (izvodi do {fmt_date(rec.as_of)})")
            for col in ("Stavka", "Mjesec", "Očekivano", "Stvarno", "Status"):
                table.add_column(col)
            for r in results:
                expected = f"{fmt_date(r.occurrence.due)}  {format_amount(r.item.amount_cents)}"
                actual = "—"
                if r.transaction:
                    t = r.transaction
                    actual = f"{fmt_date(t.date)}  {format_amount(t.amount_cents)}  (#{t.id})"
                status = f"{_symbol(r.status)} {STATUS_NAMES[r.status]}"
                if r.status == DEVIATION:
                    parts = (["datum"] if r.date_off else []) + (["iznos"] if r.amount_off else [])
                    status += f" ({', '.join(parts)})"
                if r.manual:
                    status += " · ručno"
                table.add_row(f"#{r.item.id} {escape(r.item.name)}", f"{month_name(r.period.month)} {r.period.year}.",
                              expected, actual, status)
            console.print(table)
        else:
            periods = sorted({r.period for r in results})
            table = Table(title=f"Usklađivanje (izvodi do {fmt_date(rec.as_of)})")
            table.add_column("Stavka")
            for p in periods:
                table.add_column(f"{month_name(p.month)[:3]} {p.year % 100:02d}", justify="center")
            items = dict(sorted({r.item.id: r.item for r in results}.items()))
            for item_id, item in items.items():
                cells = []
                for p in periods:
                    here = [r for r in results if r.item.id == item_id and r.period == p]
                    cells.append(" ".join(_symbol(r.status, r.manual) for r in here) or "")
                table.add_row(f"#{item_id} {escape(item.name)}", *cells)
            console.print(table)
            console.print("[green]✓[/green] u redu  [yellow]⚠[/yellow] odstupa  [bold red]✗[/bold red] izostalo  "
                          "[yellow]…[/yellow] kasni  • predstoji  – preskočeno  * ručna odluka")
            console.print("Pojedinosti: 'fin uskladi --detalji' ili 'fin uskladi --stavka ID'.")
        console.print()
        _print_alerts(rec)


def _occurrence(db: Storage, item_id: int, datum: str):
    item = db.get_recurring(item_id)
    return item, find_occurrence(item, parse_date(datum))


def _print_occurrence_status(db: Storage, item_id: int, due: date) -> None:
    rec = run_reconciliation(db)
    r = next((r for r in rec.results if r.item.id == item_id and r.occurrence.due == due), None)
    if r is not None:
        out().print(f"Status: {_symbol(r.status)} {STATUS_NAMES[r.status]}")


@app.command("povezi")
def povezi(
    ctx: typer.Context,
    item_id: int = typer.Argument(..., metavar="ID_STAVKE"),
    datum: str = typer.Argument(..., help="Očekivani datum pojavljivanja (iz 'fin uskladi --detalji')."),
    tx_id: int = typer.Argument(..., metavar="ID_TRANSAKCIJE"),
):
    """Ručno poveži transakciju s pojavljivanjem stavke (npr. najam plaćen s drugim opisom)."""
    with open_db(ctx) as db:
        item, o = _occurrence(db, item_id, datum)
        t = db.get_transaction(tx_id)
        db.set_manual_link(item.id, o.due, t.id)
        out().print(f"Povezano: {escape(item.name)} ({fmt_date(o.due)}) ↔ transakcija #{t.id} "
                    f"{fmt_date(t.date)} {escape(t.description)} {format_amount(t.amount_cents)}")
        _print_occurrence_status(db, item.id, o.due)


@app.command("preskoci")
def preskoci(
    ctx: typer.Context,
    item_id: int = typer.Argument(..., metavar="ID_STAVKE"),
    datum: str = typer.Argument(..., help="Očekivani datum pojavljivanja."),
):
    """Označi pojavljivanje kao preskočeno (npr. pretplata pauzirana taj mjesec)."""
    with open_db(ctx) as db:
        item, o = _occurrence(db, item_id, datum)
        db.set_manual_link(item.id, o.due, None)
        out().print(f"Preskočeno: {escape(item.name)} ({fmt_date(o.due)}); za to pojavljivanje nema upozorenja.")


@app.command("odvezi")
def odvezi(
    ctx: typer.Context,
    item_id: int = typer.Argument(..., metavar="ID_STAVKE"),
    datum: str = typer.Argument(..., help="Očekivani datum pojavljivanja."),
):
    """Poništi ručnu odluku (povezano ili preskočeno); pojavljivanje se opet usklađuje samo."""
    with open_db(ctx) as db:
        item, o = _occurrence(db, item_id, datum)
        db.remove_manual_link(item.id, o.due)
        out().print(f"Ručna odluka za {escape(item.name)} ({fmt_date(o.due)}) je poništena.")
        _print_occurrence_status(db, item.id, o.due)
