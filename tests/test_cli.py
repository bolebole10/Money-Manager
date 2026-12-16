import pytest
from typer.testing import CliRunner

from financije.cli import app

runner = CliRunner()


@pytest.fixture
def run(tmp_path):
    db = str(tmp_path / "cli.db")

    def _run(*args):
        return runner.invoke(app, ["--db", db, *args], env={"COLUMNS": "150"})
    return _run


def test_add_list_and_negative_amount(run):
    r = run("stavka", "dodaj", "Najam", "-400", "--pravilo", "monthly_day:5", "--pomak", "next",
            "--kategorija", "Stanovanje", "--prepoznaj", "NAJAM")
    assert r.exit_code == 0, r.output
    assert "-400,00 €" in r.output
    r = run("stavka", "popis")
    assert r.exit_code == 0, r.output
    assert "Najam" in r.output and "svakog 5. u mjesecu" in r.output and "Stanovanje" in r.output


def test_decimal_negative_amount(run):
    r = run("stavka", "dodaj", "Netflix", "-11,99", "--pravilo", "monthly_day:15")
    assert r.exit_code == 0, r.output
    assert "-11,99 €" in r.output


def test_edit_and_delete(run):
    run("stavka", "dodaj", "Netflix", "-11,99", "--pravilo", "monthly_day:15")
    r = run("stavka", "uredi", "1", "--iznos", "-13,99", "--neaktivna")
    assert r.exit_code == 0, r.output
    assert "Netflix" not in run("stavka", "popis").output          # neaktivne se ne prikazuju
    r = run("stavka", "popis", "--sve")
    assert "-13,99 €" in r.output
    assert run("stavka", "obrisi", "1").exit_code == 0
    assert "Netflix" not in run("stavka", "popis", "--sve").output


def test_schedule_shows_shifted_dates(run):
    run("stavka", "dodaj", "Najam", "-400", "--pravilo", "monthly_day:5", "--pomak", "next")
    r = run("raspored", "--od", "2026-12-01", "--mjeseci", "1")
    assert r.exit_code == 0, r.output
    assert "07.12.2026." in r.output and "očekivano 05.12." in r.output


def test_transactions(run):
    r = run("transakcija", "dodaj", "20.12.2026.", "-120", "Poklon [mama]")
    assert r.exit_code == 0, r.output
    r = run("transakcija", "popis")
    assert "Poklon [mama]" in r.output and "-120,00 €" in r.output


def test_balance_show_and_set(run):
    assert "Nema" in run("stanje").output
    r = run("stanje", "1.240,00", "--datum", "27.11.2026.")
    assert r.exit_code == 0, r.output
    assert "1.240,00 €" in r.output and "27.11.2026." in r.output
    assert "1.240,00 €" in run("stanje").output


def test_projection_from_explicit_balance(run):
    run("stavka", "dodaj", "Plaća", "1500", "--pravilo", "last_workday")
    run("stavka", "dodaj", "Najam", "-400", "--pravilo", "monthly_day:5", "--pomak", "next")
    run("transakcija", "dodaj", "20.12.2026.", "-120", "Poklon")
    r = run("projekcija", "--stanje", "500", "--od", "2026-11-27", "--mjeseci", "2")
    assert r.exit_code == 0, r.output
    assert "studeni 2026." in r.output and "2.000,00 €" in r.output   # kraj studenog
    assert "Poklon" in r.output
    assert "Najniže stanje" in r.output
    assert "ispod nule" not in r.output


def test_projection_uses_checkpoint(run):
    run("stanje", "300", "--datum", "2026-12-01")
    run("stavka", "dodaj", "Najam", "-400", "--pravilo", "monthly_day:5", "--pomak", "next")
    r = run("projekcija", "--mjeseci", "1")
    assert r.exit_code == 0, r.output
    assert "-100,00 €" in r.output and "ispod nule" in r.output


def test_projection_without_balance_is_friendly(run):
    r = run("projekcija")
    assert r.exit_code == 1
    assert "Nema poznatog stanja" in r.output
    assert "Traceback" not in r.output


@pytest.mark.parametrize("args,msg", [
    (("stavka", "dodaj", "X", "abc", "--pravilo", "last_workday"), "Neispravan iznos"),
    (("stavka", "dodaj", "X", "10", "--pravilo", "monthly_day:40"), "Neispravno pravilo"),
    (("stavka", "dodaj", "X", "10", "--pravilo", "last_workday", "--pomak", "gore"), "pomak"),
    (("stavka", "dodaj", "X", "10", "--pravilo", "last_workday", "--kategorija", "Nepostoji"), "Nepostoji"),
    (("stavka", "obrisi", "99"), "#99"),
    (("stavka", "uredi", "99", "--iznos", "5"), "#99"),
    (("transakcija", "dodaj", "32.12.2026", "-5", "X"), "Neispravan datum"),
    (("projekcija", "--stanje", "100", "--mjeseci", "0"), "mjeseci"),
])
def test_errors_are_friendly(run, args, msg):
    r = run(*args)
    assert r.exit_code == 1, r.output
    assert msg.lower() in r.output.lower()
    assert "Traceback" not in r.output


# --- M3: uvoz, razvrstavanje, demo -------------------------------------------------

STATEMENT = "datum;opis;iznos;stanje\n03.11.2026.;KONZUM ZAGREB;-23,45;976,55\n05.11.2026.;DM DROGERIE;-10,00;966,55\n"


def test_import_and_reimport(run, tmp_path):
    path = tmp_path / "izvod.csv"
    path.write_text(STATEMENT, encoding="utf-8")
    r = run("uvoz", str(path))
    assert r.exit_code == 0, r.output
    assert "novih transakcija 2" in r.output and "966,55 €" in r.output
    assert "Hrana 1" in r.output and "Nerazvrstanih: 1" in r.output
    r = run("uvoz", str(path))
    assert "već uvezen" in r.output
    assert len(run("transakcija", "popis").output.split("KONZUM")) == 2      # točno jednom
    r = run("izvodi")
    assert "izvod.csv" in r.output and "03.11.2026. – 05.11.2026." in r.output
    assert "966,55 €" in run("stanje").output


def test_import_without_balance_column(run, tmp_path):
    path = tmp_path / "izvod.csv"
    path.write_text("datum;opis;iznos\n03.11.2026.;LIDL;-5,00\n", encoding="utf-8")
    r = run("uvoz", str(path))
    assert r.exit_code == 0, r.output
    assert "nema stupac stanja" in r.output
    assert "Nema poznatog stanja" in run("stanje").output
    path.write_text("datum;opis;iznos\n04.11.2026.;LIDL;-5,00\n", encoding="utf-8")
    r = run("uvoz", str(path), "--zavrsno-stanje", "250", "--do", "30.11.2026.")
    assert r.exit_code == 0, r.output
    assert "Stanje računa na 30.11.2026.: 250,00 €" in r.output


def test_import_other_bank_format(run):
    from pathlib import Path
    data = Path(__file__).resolve().parent.parent / "data"
    r = run("uvoz", str(data / "primjer_banka.csv"), "--format", str(data / "formats" / "primjer_banka.toml"))
    assert r.exit_code == 0, r.output
    assert "novih transakcija 4" in r.output and "2.514,56 €" in r.output


def test_import_errors_are_friendly(run, tmp_path):
    path = tmp_path / "los.csv"
    path.write_text("datum;opis;iznos\n03.11.2026.;X;abc\n", encoding="utf-8")
    for args, msg in [((str(path),), "Redak 2"), (("nema.csv",), "ne postoji"),
                      ((str(path), "--format", "nepostoji"), "Nepoznat format")]:
        r = run("uvoz", *args)
        assert r.exit_code == 1 and msg in r.output and "Traceback" not in r.output


def test_rules_and_manual_category(run, tmp_path):
    path = tmp_path / "izvod.csv"
    path.write_text(STATEMENT, encoding="utf-8")
    run("uvoz", str(path))
    assert "DM DROGERIE" in run("transakcija", "popis", "--nerazvrstano").output
    r = run("pravilo", "dodaj", "dm drogerie", "Ostalo", "--prioritet", "5")
    assert r.exit_code == 0, r.output
    assert "Razvrstano postojećih transakcija: 1" in r.output
    assert "Nema transakcija" in run("transakcija", "popis", "--nerazvrstano").output
    assert "dm drogerie" in run("pravilo", "popis").output
    r = run("transakcija", "kategorija", "1", "Izlasci")
    assert r.exit_code == 0 and "Savjet" in r.output
    assert "KONZUM" in run("transakcija", "popis", "--kategorija", "Izlasci").output
    r = run("kategorija", "dodaj", "Ljubimci", "--vrsta", "variable")
    assert r.exit_code == 0 and "Ljubimci" in run("kategorija", "popis").output


def test_demo(run, tmp_path):
    r = run("demo", "--danas", "2026-12-16", "--mapa", str(tmp_path / "izvodi"))
    assert r.exit_code == 0, r.output
    assert "Dodano 8 ponavljajućih stavki" in r.output
    assert "7 izvoda" in r.output and "01.06.2026. – 16.12.2026." in r.output
    assert "Najam za rujan 2026.: nije plaćeno" in r.output
    assert len(list((tmp_path / "izvodi").glob("*.csv"))) == 7
    r = run("demo", "--danas", "2026-12-16", "--mapa", str(tmp_path / "izvodi"))
    assert r.exit_code == 1 and "već sadrži" in r.output


# --- M4: usklađivanje -------------------------------------------------------------

@pytest.fixture
def demo_run(run, tmp_path):
    r = run("demo", "--danas", "2026-12-16", "--mapa", str(tmp_path / "izvodi"))
    assert r.exit_code == 0, r.output
    return run


def test_demo_reports_found_anomalies(run, tmp_path):
    r = run("demo", "--danas", "2026-12-16", "--mapa", str(tmp_path / "izvodi"))
    assert "ubačeno 6 odstupanja; usklađivanje je pronašlo 6 upozorenja" in r.output
    assert "Najam za rujan 2026.: nije plaćeno (očekivano 07.09.)" in r.output


def test_grid_and_details(demo_run):
    r = demo_run("uskladi")
    assert r.exit_code == 0, r.output
    assert "ruj 26" in r.output and "#2 Najam" in r.output and "✗" in r.output
    r = demo_run("uskladi", "--stavka", "2")
    assert r.exit_code == 0, r.output
    assert "07.12.2026.  -400,00 €" in r.output and "izostalo" in r.output


def test_skip_link_unlink(demo_run):
    r = demo_run("preskoci", "2", "5.9.2026")              # nominalni datum je dovoljan
    assert r.exit_code == 0, r.output
    assert "Najam za rujan" not in demo_run("upozorenja").output
    r = demo_run("transakcija", "dodaj", "30.11.2026.", "1450", "Gotovina od poslodavca")
    tx_id = r.output.split("#")[1].split(":")[0]
    r = demo_run("povezi", "1", "30.11.2026", tx_id)
    assert r.exit_code == 0 and "u redu" in r.output, r.output
    assert "Plaća za studeni" not in demo_run("upozorenja").output
    r = demo_run("odvezi", "2", "07.09.2026.")
    assert "izostalo" in r.output
    assert "Najam za rujan" in demo_run("upozorenja").output


@pytest.mark.parametrize("args,msg", [
    (("povezi", "2", "6.9.2026", "5"), "nema pojavljivanje"),
    (("povezi", "99", "6.9.2026", "5"), "#99"),
    (("povezi", "2", "7.9.2026", "9999"), "#9999"),
    (("odvezi", "2", "7.9.2026"), "nema ručne odluke"),
    (("uskladi", "--stavka", "99"), "#99"),
])
def test_reconcile_errors_are_friendly(demo_run, args, msg):
    r = demo_run(*args)
    assert r.exit_code == 1 and msg in r.output and "Traceback" not in r.output, r.output


def test_reconcile_without_statements(run):
    assert "Nema uvezenih izvoda" in run("upozorenja").output
    assert "Nema uvezenih izvoda" in run("uskladi").output


def test_import_runs_reconciliation(run, tmp_path):
    run("stavka", "dodaj", "Najam", "-400", "--pravilo", "monthly_day:5", "--pomak", "next", "--prepoznaj", "NAJAM")
    path = tmp_path / "izvod.csv"
    path.write_text("datum;opis;iznos;stanje\n01.11.2026.;LIDL;-5,00;995,00\n30.11.2026.;LIDL;-5,00;990,00\n",
                    encoding="utf-8")
    r = run("uvoz", str(path))
    assert "Usklađivanje nakon uvoza" in r.output and "Najam za studeni 2026.: nije plaćeno" in r.output


# --- M5: povezana projekcija --------------------------------------------------------

def test_linked_projection(demo_run):
    r = demo_run("projekcija", "--mjeseci", "2")
    assert r.exit_code == 0, r.output
    assert "stanje 292,99 €, s izvoda" in r.output
    assert "Plaća za studeni (zaostalo)" in r.output and "Najam za rujan (zaostalo)" in r.output
    assert "Procjena promjenjivih troškova" in r.output and "Hrana" in r.output
    assert "Pesimistično" in r.output and "Optimistično" in r.output
    r = demo_run("projekcija", "--mjeseci", "2", "--bez-zaostalih", "--bez-procjene")
    assert r.exit_code == 0, r.output
    assert "nisu uključene" in r.output and "nisu uključeni" in r.output
    assert "Pesimistično" not in r.output
    assert "(zaostalo)" not in r.output.split("Očekivane promjene")[1]
