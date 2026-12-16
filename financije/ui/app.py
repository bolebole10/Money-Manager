"""Sučelje u pregledniku (Streamlit): tanki sloj iznad jezgre, kao i `fin` u terminalu.

Pokretanje: `fin ui` (ili `streamlit run financije/ui/app.py`). Baza se bira isto kao
za `fin`: varijabla FINANCIJE_DB ili ~/.financije/financije.db.

Prva verzija: pregled stanja i projekcije s upozorenjima, očekivane stavke, usklađivanje,
transakcije i uvoz izvoda. Uređivanje i izvještaji dolaze u kasnijim milestoneima.
"""

import tempfile
from datetime import date, timedelta
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from financije.core.calendar_hr import add_months, month_name
from financije.core.importer import available_formats, load_format, parse_statement, save_statement
from financije.core.money import format_amount
from financije.core.forecast import build_forecast, overdue_label
from financije.core.reconcile import (
    DEVIATION, MISSING, STATUS_NAMES, SYMBOLS, Reconciliation, run_reconciliation,
)
from financije.core.recurrence import describe_rule, item_occurrences
from financije.core.storage import Storage, default_db_path

ACCENT = "#257de0"          # jedna serija po grafu: plava
MUTED = "#8a8a8a"           # referentna crta (čitljiva na svijetloj i tamnoj temi)
# Tekst, osi i mreža ostaju u bojama Streamlitove teme (svijetla/tamna).
# Brojevi na osi s točkom za tisućice, kao u ostatku aplikacije: 3.500
EURO_AXIS = dict(format=",.0f", labelExpr="replace(datum.label, ',', '.')", tickCount=6)
KIND_NAMES = {"fixed": "fiksni", "variable": "promjenjivi", "income": "prihod", "other": "ostalo"}


def text_color() -> str:
    """Boja natpisa u grafovima: Vega je ne uzima iz teme, pa je biramo po temi preglednika."""
    return "#efefef" if st.context.theme.type == "dark" else "#191919"


def fmt_date(d: date) -> str:
    return d.strftime("%d.%m.%Y.")


def euros(cents: int) -> float:
    return cents / 100


def month_label(d: date) -> str:
    return f"{month_name(d.month)} {d.year}."


def show_alerts(rec: Reconciliation) -> None:
    """Upozorenja iz usklađivanja: crveno izostalo, žuto odstupanja i kašnjenja."""
    if rec.as_of is None:
        return
    errors = [a.message for a in rec.alerts if a.level == "error"]
    warnings = [a.message for a in rec.alerts if a.level == "warning"]
    infos = [a.message for a in rec.alerts if a.level == "info"]
    if errors:
        st.error("**Izostalo:**\n" + "\n".join(f"- {m}" for m in errors))
    if warnings:
        st.warning("**Odstupanja:**\n" + "\n".join(f"- {m}" for m in warnings))
    for m in infos:
        st.info(m)
    if not rec.alerts:
        st.success(f"Sve očekivane stavke do {fmt_date(rec.as_of)} su u redu.")


# --- Pregled -----------------------------------------------------------------------

def projection_chart(points: pd.DataFrame, min_row: pd.Series, with_range: bool) -> alt.Chart:
    base = alt.Chart(points).encode(
        x=alt.X("datum:T", title=None, axis=alt.Axis(format="%d.%m.", grid=False)),
    )
    y = alt.Y("stanje:Q", title="Stanje (€)", axis=alt.Axis(**EURO_AXIS))
    tooltip = [alt.Tooltip("dan:N", title="Datum"), alt.Tooltip("stanje_txt:N", title="Očekivano")]
    if with_range:
        tooltip.append(alt.Tooltip("raspon_txt:N", title="Raspon"))
    tooltip.append(alt.Tooltip("promjene:N", title="Promjene"))

    if with_range:
        # Pojas između pesimistične i optimistične procjene promjenjivih troškova.
        band = base.mark_area(color=ACCENT, opacity=0.18, interpolate="step-after").encode(
            y=alt.Y("pesimisticno:Q", title="Stanje (€)", axis=alt.Axis(**EURO_AXIS)), y2="optimisticno:Q")
    else:
        band = base.mark_area(color=ACCENT, opacity=0.1, interpolate="step-after").encode(y=y)
    line = base.mark_line(color=ACCENT, strokeWidth=2, interpolate="step-after").encode(y=y)
    # Nevidljive točke kao veća meta za prelazak mišem.
    hover = base.mark_point(size=120, opacity=0).encode(y=y, tooltip=tooltip)

    min_df = pd.DataFrame([min_row])
    min_point = alt.Chart(min_df).mark_point(filled=True, size=90, color=ACCENT, opacity=1).encode(
        x="datum:T", y="stanje:Q", tooltip=tooltip)
    min_label = alt.Chart(min_df).mark_text(dy=-14, fontWeight="bold", color=text_color()).encode(
        x="datum:T", y="stanje:Q", text=alt.value(f"najniže {min_row['stanje_txt']}"))

    layers = [band, line, hover, min_point, min_label]
    lowest = points["pesimisticno"].min() if with_range else points["stanje"].min()
    if lowest < 0:
        zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
            color=MUTED, strokeDash=[6, 4], strokeWidth=1.5).encode(y="y:Q")
        layers.insert(0, zero)
    return alt.layer(*layers).properties(height=320)


def page_overview(db: Storage, rec: Reconciliation) -> None:
    show_alerts(rec)
    cp = db.latest_checkpoint()
    if cp is None:
        st.info("Nema poznatog stanja računa. Uvezi izvod (kartica **Izvodi**) ili upiši stanje "
                "naredbom `fin stanje IZNOS`. Za probne podatke: `python3 pokreni.py`.")
        return

    c1, c2, c3 = st.columns([2, 1, 1])
    months = c1.slider("Projekcija za idućih (mjeseci)", 1, 12, 3)
    with_overdue = c2.toggle("Zaostale stavke", value=True,
                             help="Izostale i zakašnjele stavke ulaze na prvi dan, jer su i dalje dužne/očekivane.")
    with_variable = c3.toggle("Promjenjivi troškovi", value=True,
                              help="Procjena iz zadnja 3 puna mjeseca izvoda (hrana, gorivo, izlasci...).")
    fc = build_forecast(db, months, include_overdue=with_overdue, include_variable=with_variable)
    p = fc.projection
    unsorted_id = db.uncategorized_id()
    unsorted = sum(1 for t in db.list_transactions() if t.category_id in (None, unsorted_id))

    m1, m2, m3, m4 = st.columns(4)
    m1.metric(f"Stanje računa ({fmt_date(cp.date)})", format_amount(cp.balance_cents))
    m2.metric(f"Najniže stanje ({fmt_date(p.min_date)})", format_amount(p.min_balance_cents))
    if p.has_range:
        m3.metric(f"Pesimistično najniže ({fmt_date(p.min_low_date)})", format_amount(p.min_low_cents))
    m4.metric("Nerazvrstanih transakcija", unsorted)
    if p.min_balance_cents < 0:
        st.error(f"Upozorenje: stanje pada ispod nule ({format_amount(p.min_balance_cents)} "
                 f"dana {fmt_date(p.min_date)}).")
    elif p.has_range and p.min_low_cents < 0:
        st.warning("Oprez: uz veće promjenjive troškove stanje bi moglo pasti ispod nule "
                   f"({format_amount(p.min_low_cents)} dana {fmt_date(p.min_low_date)}).")

    rows = [{"datum": p.start_date, "stanje": euros(p.start_balance_cents),
             "pesimisticno": euros(p.start_balance_cents), "optimisticno": euros(p.start_balance_cents),
             "promjene": "polazno stanje"}]
    for day in p.days:
        changes = "; ".join(f"{e.label} {format_amount(e.amount_cents)}" for e in day.entries)
        rows.append({"datum": day.date, "stanje": euros(day.balance_cents), "pesimisticno": euros(day.low_cents),
                     "optimisticno": euros(day.high_cents), "promjene": changes or "—"})
    points = pd.DataFrame(rows)
    points["dan"] = points["datum"].map(fmt_date)
    points["stanje_txt"] = points["stanje"].map(lambda v: format_amount(round(v * 100)))
    points["raspon_txt"] = [f"{format_amount(round(lo * 100))} – {format_amount(round(hi * 100))}"
                            for lo, hi in zip(points["pesimisticno"], points["optimisticno"])]
    points["datum"] = pd.to_datetime(points["datum"])
    # Isto najniže stanje kao u metrici iznad (dani projekcije, bez polaznog stanja).
    min_row = points.loc[points["datum"] == pd.Timestamp(p.min_date)].iloc[0]

    st.subheader("Projekcija stanja")
    parts = ["ponavljajuće i planirane stavke"]
    if with_overdue and fc.overdue:
        parts.append(f"zaostale stavke na {fmt_date(p.days[0].date)}")
    if with_variable and fc.estimate.available:
        parts.append(f"promjenjivi troškovi ~{format_amount(fc.estimate.monthly_cents)} mjesečno "
                     "(svijetli pojas: raspon od optimistične do pesimistične procjene)")
    st.caption(f"Od stvarnog stanja {fmt_date(p.start_date)} do {fmt_date(p.end_date)}: " + "; ".join(parts) + ".")
    st.altair_chart(projection_chart(points, min_row, p.has_range), width="stretch")

    if fc.overdue:
        state = "uključene" if with_overdue else "nisu uključene"
        st.markdown(f"**Zaostale stavke** ({state}): " + "; ".join(
            f"{overdue_label(r)} {format_amount(r.item.amount_cents)}" for r in fc.overdue))

    left, right = st.columns(2)
    with left:
        st.subheader("Idućih 30 dana")
        soon = [
            {"Datum": fmt_date(e.date), "Stavka": e.label, "Iznos": format_amount(e.amount_cents),
             "Stanje nakon": format_amount(day.balance_cents)}
            for day in p.days if day.date <= p.start_date + timedelta(days=30) for e in day.entries
        ]
        if soon:
            st.dataframe(pd.DataFrame(soon), hide_index=True, width="stretch")
        else:
            st.write("Nema očekivanih promjena.")
    with right:
        st.subheader("Stanje na kraju mjeseca")
        month_rows = []
        for d, _ in p.month_ends:
            day = p.day(d)
            row = {"Mjesec": month_label(d), "Očekivano": format_amount(day.balance_cents)}
            if p.has_range:
                row["Optimistično"] = format_amount(day.high_cents)
                row["Pesimistično"] = format_amount(day.low_cents)
            month_rows.append(row)
        st.dataframe(pd.DataFrame(month_rows), hide_index=True, width="stretch")

        if with_variable:
            st.subheader("Promjenjivi troškovi")
            est = fc.estimate
            if not est.available:
                st.write("Još nema procjene: izvodi ne pokrivaju nijedan cijeli mjesec.")
            else:
                st.dataframe(pd.DataFrame([
                    {"Kategorija": c.category.name, "Mjesečno (medijan)": format_amount(c.monthly_cents),
                     "Raspon": f"{format_amount(c.low_cents)} – {format_amount(c.high_cents)}"}
                    for c in est.categories
                ]), hide_index=True, width="stretch")
                st.caption("Iz izvoda za: " + ", ".join(month_label(m) for m in est.months)
                           + ". Bez transakcija ponavljajućih stavki.")

    with st.expander("Tablica projekcije po danima"):
        table = points[["dan", "promjene", "stanje_txt", "raspon_txt"]].rename(
            columns={"dan": "Datum", "promjene": "Promjene", "stanje_txt": "Očekivano", "raspon_txt": "Raspon"})
        st.dataframe(table, hide_index=True, width="stretch")


# --- Očekivano --------------------------------------------------------------------

def page_expected(db: Storage) -> None:
    items = db.list_recurring()
    if not items:
        st.info("Nema ponavljajućih stavki. Dodaj ih naredbom `fin stavka dodaj` "
                "(npr. `fin stavka dodaj Najam -400 --pravilo monthly_day:5 --pomak next`).")
        return
    categories = {c.id: c.name for c in db.list_categories()}
    today = date.today()
    rows = []
    for item in items:
        upcoming = item_occurrences(item, today, add_months(today, 13))
        rows.append({
            "ID": item.id,
            "Naziv": item.name,
            "Iznos": format_amount(item.amount_cents),
            "Pravilo": describe_rule(item.rule),
            "Kategorija": categories.get(item.category_id, ""),
            "Prepoznaje se po": item.match_pattern,
            "Sljedeći datum": fmt_date(upcoming[0].due) if upcoming else "—",
            "Aktivna": "da" if item.active else "ne",
        })
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    monthly = sum(i.amount_cents for i in items if i.active and i.rule.type != "yearly"
                  and i.rule.type != "weekly")
    st.caption(f"Mjesečni zbroj stavki koje se ponavljaju svaki mjesec: {format_amount(monthly)}. "
               "Dodavanje i uređivanje zasad u terminalu (`fin stavka ...`).")

    st.subheader("Raspored za idućih 60 dana")
    schedule = sorted(
        ((o, item) for item in items for o in item_occurrences(item, today, today + timedelta(days=60))),
        key=lambda pair: (pair[0].due, pair[1].name),
    )
    st.dataframe(pd.DataFrame([
        {"Datum": fmt_date(o.due) + (f" (po pravilu {o.nominal:%d.%m.})" if o.due != o.nominal else ""),
         "Stavka": item.name, "Iznos": format_amount(item.amount_cents)}
        for o, item in schedule
    ]), hide_index=True, width="stretch")


# --- Usklađivanje ------------------------------------------------------------------

STATUS_COLORS = {"✓": "#2f9e44", "⚠": "#e8a200", "✗": "#e5484d", "…": "#e8a200"}


def page_reconcile(db: Storage, rec: Reconciliation) -> None:
    if rec.as_of is None:
        st.info("Nema uvezenih izvoda, pa nema ni usklađivanja. Uvezi izvod u kartici **Izvodi**.")
        return
    st.caption(f"Izvodi pokrivaju razdoblje do {fmt_date(rec.as_of)}. Svaka ćelija je jedno pojavljivanje "
               "stavke u tom mjesecu: ✓ u redu · ⚠ odstupa datum ili iznos · ✗ izostalo · … kasni · "
               "• predstoji · – preskočeno · * ručna odluka.")
    periods = sorted({r.period for r in rec.results})
    items = dict(sorted({r.item.id: r.item for r in rec.results}.items()))
    grid = []
    for item_id, item in items.items():
        row = {"Stavka": item.name}
        for p in periods:
            here = [r for r in rec.results if r.item.id == item_id and r.period == p]
            row[month_label(p)] = " ".join(SYMBOLS[r.status] + ("*" if r.manual else "") for r in here)
        grid.append(row)
    frame = pd.DataFrame(grid)

    def colour(value):
        for symbol, color in STATUS_COLORS.items():
            if isinstance(value, str) and symbol in value:
                return f"color: {color}; font-weight: bold; text-align: center"
        return "text-align: center"

    st.dataframe(frame.style.map(colour, subset=frame.columns[1:]), hide_index=True, width="stretch")

    show_alerts(rec)

    st.subheader("Pojedinosti stavke")
    item_id = st.selectbox("Stavka", list(items), format_func=lambda i: f"#{i} {items[i].name}",
                           key="uskladi_stavka")
    rows = []
    for r in (r for r in rec.results if r.item.id == item_id):
        status = f"{SYMBOLS[r.status]} {STATUS_NAMES[r.status]}"
        if r.status == DEVIATION:
            status += " (" + ", ".join((["datum"] if r.date_off else []) + (["iznos"] if r.amount_off else [])) + ")"
        rows.append({
            "Mjesec": month_label(r.period),
            "Očekivano": f"{fmt_date(r.occurrence.due)}  {format_amount(r.item.amount_cents)}",
            "Stvarno": (f"{fmt_date(r.transaction.date)}  {format_amount(r.transaction.amount_cents)}"
                        f"  (#{r.transaction.id})") if r.transaction else "—",
            "Status": status + (" · ručno" if r.manual else ""),
        })
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    if any(r.status == MISSING for r in rec.results if r.item.id == item_id):
        st.caption(f"Ako je stavka plaćena s drugim opisom: `fin povezi {item_id} DATUM ID_TRANSAKCIJE`; "
                   f"ako je taj mjesec namjerno izostala: `fin preskoci {item_id} DATUM`.")


# --- Transakcije ------------------------------------------------------------------

def spending_chart(df: pd.DataFrame) -> alt.Chart:
    sort = alt.EncodingSortField(field="iznos", order="descending")
    bars = alt.Chart(df).mark_bar(color=ACCENT, size=18, cornerRadiusEnd=4).encode(
        x=alt.X("iznos:Q", title="Troškovi (€)", axis=alt.Axis(**EURO_AXIS),
                scale=alt.Scale(domainMax=float(df["iznos"].max()) * 1.15)),   # mjesto za natpis
        y=alt.Y("kategorija:N", title=None, sort=sort, axis=alt.Axis(labelLimit=200, ticks=False)),
        tooltip=[alt.Tooltip("kategorija:N", title="Kategorija"), alt.Tooltip("iznos_txt:N", title="Ukupno"),
                 alt.Tooltip("broj:Q", title="Transakcija")],
    )
    labels = bars.mark_text(align="left", dx=6, color=text_color()).encode(text="iznos_txt:N")
    return (bars + labels).properties(height=alt.Step(34))


def page_transactions(db: Storage) -> None:
    txs = db.list_transactions()
    if not txs:
        st.info("Nema transakcija. Uvezi izvod u kartici **Izvodi**.")
        return
    categories = {c.id: c.name for c in db.list_categories()}
    df = pd.DataFrame([{
        "datum": t.date, "opis": t.description, "iznos_c": t.amount_cents,
        "kategorija": categories.get(t.category_id, "Nerazvrstano"),
        "izvor": "izvod" if t.import_id else "ručno",
    } for t in txs])
    df["mjesec"] = df["datum"].map(lambda d: date(d.year, d.month, 1))

    months = sorted(df["mjesec"].unique(), reverse=True)
    f1, f2, f3 = st.columns([1, 1, 2])
    month = f1.selectbox("Mjesec", ["Svi"] + months, key="transakcije_mjesec",
                         format_func=lambda m: m if m == "Svi" else month_label(m))
    cat = f2.selectbox("Kategorija", ["Sve"] + sorted(df["kategorija"].unique()))
    text = f3.text_input("Opis sadrži", "")

    view = df
    if month != "Svi":
        view = view[view["mjesec"] == month]
    if cat != "Sve":
        view = view[view["kategorija"] == cat]
    if text.strip():
        view = view[view["opis"].str.contains(text.strip(), case=False, regex=False)]

    income = int(view.loc[view["iznos_c"] > 0, "iznos_c"].sum())
    spent = int(view.loc[view["iznos_c"] < 0, "iznos_c"].sum())
    m1, m2, m3 = st.columns(3)
    m1.metric("Prihodi", format_amount(income))
    m2.metric("Troškovi", format_amount(spent))
    m3.metric("Razlika", format_amount(income + spent))

    expenses = view[view["iznos_c"] < 0]
    if not expenses.empty:
        by_cat = expenses.groupby("kategorija")["iznos_c"].agg(["sum", "count"]).reset_index()
        by_cat = pd.DataFrame({
            "kategorija": by_cat["kategorija"], "iznos": -by_cat["sum"] / 100,
            "iznos_txt": (-by_cat["sum"]).map(format_amount), "broj": by_cat["count"],
        })
        st.subheader("Troškovi po kategorijama")
        st.altair_chart(spending_chart(by_cat), width="stretch")

    st.subheader(f"Transakcije ({len(view)})")
    table = view.sort_values("datum", ascending=False)
    st.dataframe(pd.DataFrame({
        "Datum": table["datum"].map(fmt_date), "Opis": table["opis"],
        "Iznos": table["iznos_c"].map(format_amount), "Kategorija": table["kategorija"],
        "Izvor": table["izvor"],
    }), hide_index=True, width="stretch")
    st.caption("Kategoriju mijenjaš u terminalu: `fin transakcija kategorija ID KATEGORIJA` "
               "ili pravilom `fin pravilo dodaj UZORAK KATEGORIJA`.")


# --- Izvodi -----------------------------------------------------------------------

def page_imports(db: Storage) -> None:
    if "import_message" in st.session_state:
        st.success(st.session_state.pop("import_message"))

    st.subheader("Uvoz izvoda")
    st.caption("CSV ili Excel sa stupcima `datum;opis;iznos;stanje` (stanje nije obavezno). "
               "Ponovni uvoz istog izvoda ne stvara duplikate.")
    uploaded = st.file_uploader("Datoteka izvoda", type=["csv", "xlsx"])
    fmt_name = st.selectbox("Format", available_formats())
    if uploaded is not None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / uploaded.name
            path.write_bytes(uploaded.getvalue())
            try:
                parsed = parse_statement(path, load_format(fmt_name))
            except ValueError as e:
                st.error(f"Izvod se ne može pročitati: {e}")
                parsed = None
        if parsed is not None:
            st.write(f"**{len(parsed.rows)}** transakcija, od {fmt_date(parsed.period_from)} "
                     f"do {fmt_date(parsed.period_to)}.")
            st.dataframe(pd.DataFrame([
                {"Datum": fmt_date(r.date), "Opis": r.description, "Iznos": format_amount(r.amount_cents),
                 "Stanje": format_amount(r.balance_cents) if r.balance_cents is not None else ""}
                for r in parsed.rows[:10]
            ]), hide_index=True, width="stretch")
            closing = None
            if parsed.has_balance:
                st.write(f"Stanje na kraju izvoda: **{format_amount(parsed.closing_balance_cents)}**")
            elif st.checkbox(f"Izvod nema stupac stanja. Upiši stanje računa na {fmt_date(parsed.period_to)}"):
                closing = round(st.number_input("Stanje (€)", value=0.0, step=10.0, format="%.2f") * 100)
            if st.button("Uvezi", type="primary"):
                result = save_statement(db, parsed, closing)
                if result.added == 0:
                    msg = f"Izvod {parsed.file_name} je već uvezen: ništa nije dodano."
                else:
                    msg = (f"Uvezeno {result.added} novih transakcija iz {parsed.file_name}"
                           f" (preskočeno {result.skipped} koje već postoje).")
                    if result.checkpoint:
                        msg += f" Stanje računa na {fmt_date(result.checkpoint.date)}: " \
                               f"{format_amount(result.checkpoint.balance_cents)}."
                    alerts = [a for a in run_reconciliation(db).alerts if a.level != "info"]
                    msg += (f" Usklađivanje: {len(alerts)} upozorenja (vidi Pregled ili Usklađivanje)."
                            if alerts else " Usklađivanje: sve je u redu.")
                st.session_state["import_message"] = msg
                st.rerun()

    st.subheader("Uvezeni izvodi")
    batches = db.list_import_batches()
    if not batches:
        st.write("Još nema uvezenih izvoda.")
        return
    st.dataframe(pd.DataFrame([{
        "Datoteka": b.file_name,
        "Razdoblje": f"{fmt_date(b.period_from)} – {fmt_date(b.period_to)}",
        "Transakcija": db.count_import_transactions(b.id),
        "Završno stanje": format_amount(b.closing_balance_cents) if b.closing_balance_cents is not None else "—",
        "Uvezeno": b.imported_at.replace("T", " "),
    } for b in reversed(batches)]), hide_index=True, width="stretch")


# --- glavni dio --------------------------------------------------------------------

def main() -> None:
    st.set_page_config(page_title="Money-Manager", page_icon="💶", layout="wide")
    db_path = default_db_path()
    st.title("Money-Manager")
    st.caption(f"Baza: `{db_path}`")

    with Storage(db_path) as db:
        rec = run_reconciliation(db)
        overview, expected, reconciliation, transactions, imports = st.tabs(
            ["Pregled", "Očekivano", "Usklađivanje", "Transakcije", "Izvodi"])
        with overview:
            page_overview(db, rec)
        with expected:
            page_expected(db)
        with reconciliation:
            page_reconcile(db, rec)
        with transactions:
            page_transactions(db)
        with imports:
            page_imports(db)


main()
