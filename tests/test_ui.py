"""Dimni test sučelja: aplikacija se izvodi bez greške nad praznom i demo bazom."""

from datetime import date
from pathlib import Path

import pytest

from financije.core.sample_data import create_demo
from financije.core.storage import Storage

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP = str(Path(__file__).resolve().parent.parent / "financije" / "ui" / "app.py")


def run_app(monkeypatch, db_path):
    monkeypatch.setenv("FINANCIJE_DB", str(db_path))
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception, at.exception
    return at


def test_empty_database(monkeypatch, tmp_path):
    at = run_app(monkeypatch, tmp_path / "prazna.db")
    assert any("Nema poznatog stanja" in i.value for i in at.info)


def test_demo_database(monkeypatch, tmp_path):
    with Storage(tmp_path / "demo.db") as db:
        create_demo(db, tmp_path / "izvodi", today=date(2026, 12, 16))
    at = run_app(monkeypatch, tmp_path / "demo.db")
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Stanje računa (16.12.2026.)"] == "292,99 €"
    assert len(at.tabs) == 5
    assert any("Najam za rujan 2026." in e.value for e in at.error)
    at.slider[0].set_value(6).run()                     # dulja projekcija
    assert not at.exception
    at.selectbox(key="transakcije_mjesec").set_value(date(2026, 9, 1)).run()
    assert not at.exception
    at.selectbox(key="uskladi_stavka").set_value(2).run()          # najam: pojedinosti
    assert not at.exception


def test_overview_toggles(monkeypatch, tmp_path):
    with Storage(tmp_path / "demo.db") as db:
        create_demo(db, tmp_path / "izvodi", today=date(2026, 12, 16))
    at = run_app(monkeypatch, tmp_path / "demo.db")
    assert any(m.label.startswith("Pesimistično najniže") for m in at.metric)
    for toggle in at.toggle:
        toggle.set_value(False)
    at.run()
    assert not at.exception
    assert not any(m.label.startswith("Pesimistično najniže") for m in at.metric)
