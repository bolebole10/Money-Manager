"""Omogućuje `python -m financije ...` (isto kao naredba `fin`)."""

from .cli import app

app(prog_name="fin")
