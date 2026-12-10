import re
import sqlite3
from datetime import date
from typing import Any

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from . import private, read_submission_key
from .db import JOB_DETAILS, db, write
from .reporting import reporting_period

finance = Blueprint("finance", __name__)


def parse_cents(value: str) -> int:
    amount = value.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,2})?", amount):
        raise ValueError("Gib einen Eurobetrag mit höchstens zwei Nachkommastellen ein.")
    euros, _, fraction = amount.partition(".")
    return int(euros) * 100 + int(fraction.ljust(2, "0"))


def euro(cents: int | None) -> str:
    if cents is None:
        return "Offen"
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    grouped = f"{whole:,}".replace(",", ".")
    return f"{sign}{grouped},{fraction:02d}\u00a0€"


def decimal_euros(cents: int | None) -> str:
    if cents is None:
        return ""
    return f"{cents // 100}.{cents % 100:02d}"


def string_prices() -> list[sqlite3.Row]:
    return db().execute("SELECT * FROM strings ORDER BY name").fetchall()


def read_purchase_amount_and_note() -> tuple[int, str]:
    amount = parse_cents(request.form.get("amount", ""))
    note = request.form.get("note", "").strip()
    if len(note) > 250:
        raise ValueError("Die Notiz darf höchstens 250 Zeichen lang sein.")
    return amount, note


@finance.route("/prices", methods=["GET", "POST"])
@finance.route("/prices/<int:number>", methods=["POST"])
@private
def prices(number: int | None = None) -> Any:
    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        try:
            if number is None and not 0 < len(name) <= 80:
                raise ValueError("Gib einen Namen für die Saite mit höchstens 80 Zeichen ein.")
            cents = parse_cents(request.form.get("price", ""))
            with write() as connection:
                if number is None:
                    connection.execute("INSERT INTO strings (name, adult_cents) VALUES (?, ?)", (name, cents))
                else:
                    changed = connection.execute(
                        "UPDATE strings SET adult_cents = ? WHERE id = ?", (cents, number)
                    ).rowcount
                    if not changed:
                        abort(404)
        except ValueError as invalid:
            error = str(invalid)
        except sqlite3.IntegrityError:
            error = "Eine Saite mit diesem Namen gibt es bereits."
        else:
            flash("Besaitungspreis gespeichert.")
            return redirect(url_for(".prices"), code=303)
    return render_template(
        "prices.html", prices=string_prices(), error=error, edited=number, values=request.form,
    ), 400 if error else 200


@finance.route("/purchases", methods=["GET", "POST"])
@private
def purchases() -> Any:
    period = reporting_period(selectable=True)
    filters = period.query
    error = None
    if request.method == "POST":
        try:
            purchase_date = request.form.get("date", "")
            parsed_date = date.fromisoformat(purchase_date)
            if parsed_date.isoformat() != purchase_date:
                raise ValueError
        except ValueError:
            error = "Gib das Kaufdatum ein."
        else:
            try:
                submission = read_submission_key()
                amount, note = read_purchase_amount_and_note()
                with write() as connection:
                    connection.execute(
                        """
                        INSERT INTO purchases (submission_key, purchased_on, amount_cents, note)
                        VALUES (?, ?, ?, ?) ON CONFLICT (submission_key) DO NOTHING
                        """,
                        (submission, purchase_date, amount, note),
                    )
            except ValueError as invalid:
                error = str(invalid)
            else:
                flash("Kauf gespeichert.")
                return redirect(url_for(".purchases", **filters), code=303)
    records = db().execute("""
        SELECT * FROM purchases
        WHERE (:start IS NULL OR purchased_on >= :start) AND (:end IS NULL OR purchased_on < :end)
        ORDER BY purchased_on DESC, id DESC
    """, period.bounds()).fetchall()
    income_entries = db().execute("""
        WITH entries AS (
            SELECT orders.*, COALESCE(paid_at, returned_at) AS income_at
            FROM (""" + JOB_DETAILS + """) orders
            WHERE paid_at IS NOT NULL OR status = 'returned'
        )
        SELECT * FROM entries
        WHERE (:start IS NULL OR income_at >= :start) AND (:end IS NULL OR income_at < :end)
        ORDER BY income_at DESC, id DESC
    """, period.bounds(timestamps=True)).fetchall()
    spending = sum(purchase["amount_cents"] for purchase in records)
    income = sum(job["charge_cents"] for job in income_entries if job["charge_cents"] is not None)
    return render_template(
        "purchases.html", purchases=records, income_entries=income_entries, spending=spending,
        income=income, balance=income - spending, filters=filters,
        selectable_years=range(period.today.year, period.today.year - 6, -1),
        selected_year=period.start.year if period.start else None,
        selected_month=period.start.month if period.start and period.key == "month" else None,
        today=period.today.isoformat(), error=error, values=request.form,
    ), 400 if error else 200


@finance.route("/purchases/<int:number>/edit", methods=["GET", "POST"])
@private
def edit_purchase(number: int) -> Any:
    period = reporting_period(selectable=True)
    purchase = db().execute("SELECT * FROM purchases WHERE id = ?", (number,)).fetchone()
    if purchase is None:
        abort(404)
    return_url = url_for(".purchases", **period.query)
    amount = decimal_euros(purchase["amount_cents"]).replace(".", ",")
    note = purchase["note"]
    error = None
    if request.method == "POST":
        amount = request.form.get("amount", "")
        note = request.form.get("note", "")
        try:
            cents, clean_note = read_purchase_amount_and_note()
        except ValueError as invalid:
            error = str(invalid)
        else:
            with write() as connection:
                updated = connection.execute(
                    "UPDATE purchases SET amount_cents = ?, note = ? WHERE id = ?",
                    (cents, clean_note, number),
                ).rowcount
                if not updated:
                    abort(404)
            flash("Kauf aktualisiert.")
            return redirect(return_url, code=303)
    return render_template(
        "purchase_edit.html", purchase=purchase, amount=amount, note=note,
        return_url=return_url, error=error,
    ), 400 if error else 200
