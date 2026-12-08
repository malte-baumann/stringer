import re
import secrets
import sqlite3
from datetime import timezone
from typing import Any
from unicodedata import normalize

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for

from werkzeug.wrappers import Response as WerkzeugResponse

from . import private, read_submission_key
from .db import JOB_CHARGE, JOB_DETAILS, db, write
from .email import deliver, owner_url
from .finances import decimal_euros, parse_cents, string_prices
from .qr import qr_svg
from .reporting import reporting_period

jobs = Blueprint("jobs", __name__)
STATUS = {"received": "Angenommen", "ready": "Abholbereit", "returned": "Abgeholt"}
KIDS_PRICE_CENTS = 1500


@jobs.app_template_filter()
def tension_in_kg(tension: str) -> str:
    if re.fullmatch(r"[0-9]+(?:[.,][0-9]+)?(?:\s*[/–-]\s*[0-9]+(?:[.,][0-9]+)?)*", tension):
        return f"{tension} Kg"
    return tension


@jobs.app_template_filter()
def payment_status(job: sqlite3.Row) -> str:
    if job["paid_at"] is not None:
        return "Bezahlt"
    if job["status"] == "returned":
        return "Zahlung nicht erfasst"
    return "Unbezahlt"


def utc_now() -> str:
    return current_app.config["NOW"]().astimezone(timezone.utc).isoformat()


@jobs.get("/")
@private
def queue() -> str:
    active = db().execute(JOB_DETAILS + """
        WHERE status != 'returned'
        ORDER BY priority DESC, received_at, jobs.id
    """).fetchall()
    return render_template(
        "queue.html",
        received=[job for job in active if job["status"] == "received"],
        ready=[job for job in active if job["status"] == "ready"],
    )


@jobs.get("/history")
@private
def history() -> str:
    period = reporting_period()
    completed = db().execute(JOB_DETAILS + """
        WHERE status IN ('ready', 'returned')
          AND (:start IS NULL OR COALESCE(ready_at, returned_at) >= :start)
          AND (:end IS NULL OR COALESCE(ready_at, returned_at) < :end)
        ORDER BY COALESCE(ready_at, returned_at) DESC, jobs.id DESC
    """, period.bounds(timestamps=True)).fetchall()
    counts: dict[tuple[str, str], int] = {}
    names: dict[tuple[str, str], str] = {}
    for job in completed:
        first, last = job["first_name"], job["last_name"]
        key = (owner_name_key(first), owner_name_key(last))
        names.setdefault(key, f"{first} {last}")
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts, key=lambda key: (-counts[key], key))
    owners = [(names[key], counts[key]) for key in ordered]
    return render_template(
        "history.html", completed=completed, owners=owners, period=period.key, statuses=STATUS,
    )


def owner_name_key(name: str) -> str:
    return normalize("NFC", " ".join(name.split())).casefold()


def get_job(number: int) -> sqlite3.Row:
    job = db().execute(JOB_DETAILS + " WHERE jobs.id = ?", (number,)).fetchone()
    if job is None:
        abort(404)
    return job


@jobs.route("/jobs/new", methods=["GET", "POST"])
@jobs.route("/jobs/<int:number>/edit", methods=["GET", "POST"])
@private
def new(number: int | None = None) -> Any:
    original = get_job(number) if number is not None else None
    if original is not None and original["status"] == "returned":
        abort(409, description="Dieser Schläger wurde bereits abgeholt.")
    error = None
    if request.method == "POST":
        try:
            number = save_job(number)
        except ValueError as invalid:
            error = str(invalid)
        else:
            return redirect(url_for(".detail", number=number), code=303)
    owners = db().execute("""
        SELECT DISTINCT first_name, last_name FROM jobs ORDER BY last_name COLLATE NOCASE, first_name
    """).fetchall()
    return render_template(
        "job_form.html", owners=owners, prices=string_prices(),
        values=request.form if request.method == "POST" else dict(original or {}),
        original=original, error=error, kids_price=KIDS_PRICE_CENTS,
    ), 400 if error else 200


def save_job(number: int | None) -> int:
    first = request.form.get("first_name", "").strip()
    last = request.form.get("last_name", "").strip()
    tension = request.form.get("tension", "").strip()
    priority = request.form.get("priority") == "1"
    child = request.form.get("child") == "1"
    selection = request.form.get("string_id", "").strip()
    charge = request.form.get("charge", "").strip()
    shown_price = request.form.get("shown_price", "")
    if not all(0 < len(name) <= 80 for name in (first, last)):
        raise ValueError("Gib den Vor- und Nachnamen der Person ein.")
    if len(tension) > 40:
        raise ValueError("Die Besaitungshärte darf höchstens 40 Zeichen lang sein.")
    if selection and not re.fullmatch(r"[0-9]{1,18}", selection):
        raise ValueError("Wähle eine Saite aus der Preisliste.")
    string_id = int(selection) if selection else None
    override = parse_cents(charge) if charge else None
    submission = read_submission_key() if number is None else None
    with write() as connection:
        if submission is not None:
            existing = connection.execute(
                "SELECT id FROM jobs WHERE submission_key = ?", (submission,)
            ).fetchone()
            if existing is not None:
                return int(existing["id"])
        original = get_job(number) if number is not None else None
        if original is not None and original["status"] == "returned":
            abort(409, description="Dieser Schläger wurde bereits abgeholt.")
        selected = connection.execute(
            "SELECT adult_cents FROM strings WHERE id = ?", (string_id,)
        ).fetchone() if string_id is not None else None
        if string_id is not None and selected is None:
            raise ValueError("Wähle eine Saite aus der Preisliste.")
        if original is not None and original["string_id"] == string_id and original["child"] == child:
            suggested = original["suggested_cents"]
        elif child:
            suggested = KIDS_PRICE_CENTS
        else:
            suggested = selected["adult_cents"] if selected else None
        if override is None and shown_price and shown_price != (decimal_euros(suggested) or "open"):
            raise ValueError("Der vorgeschlagene Betrag hat sich geändert. Prüfe ihn und speichere erneut.")
        details = (first, last, tension, priority, child, string_id, suggested, override)
        if number is not None:
            connection.execute("""
                UPDATE jobs SET first_name = ?, last_name = ?, tension = ?, priority = ?,
                    child = ?, string_id = ?, suggested_cents = ?, override_cents = ? WHERE id = ?
            """, (*details, number))
            return number
        cursor = connection.execute("""
            INSERT INTO jobs (first_name, last_name, tension, priority, child, string_id,
                suggested_cents, override_cents, submission_key, owner_token, received_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (*details, submission, secrets.token_urlsafe(24), utc_now()))
        assert cursor.lastrowid is not None
        return cursor.lastrowid


@jobs.get("/jobs/<int:number>")
@private
def detail(number: int) -> str:
    job = get_job(number)
    notification = db().execute("SELECT state FROM pickup_notifications WHERE job_id = ?", (number,)).fetchone()
    return render_template(
        "job.html", job=job, status=STATUS[job["status"]],
        owner_url=owner_url(job["owner_token"]),
        notification=notification["state"] if notification else None,
    )


@jobs.post("/jobs/<int:number>/charge")
@private
def record_missing_charge(number: int) -> WerkzeugResponse:
    get_job(number)
    try:
        charge = parse_cents(request.form.get("charge", ""))
    except ValueError as invalid:
        flash(str(invalid))
    else:
        with write() as connection:
            changed = connection.execute("""
                UPDATE jobs SET override_cents = ?
                WHERE id = ? AND status = 'returned'
                  AND suggested_cents IS NULL AND override_cents IS NULL
            """, (charge, number)).rowcount
        if not changed:
            abort(409, description="Ein Betrag kann nur bei abgeholten Schlägern ohne erfassten Betrag nachgetragen werden.")
        flash("Betrag gespeichert.")
    return redirect(url_for(".detail", number=number), code=303)


@jobs.get("/jobs/<int:number>/qr")
@private
def qr(number: int) -> Response:
    job = get_job(number)
    if job["status"] == "returned":
        abort(410)
    return Response(qr_svg(owner_url(job["owner_token"])), mimetype="image/svg+xml")


@jobs.post("/jobs/<int:number>/ready")
@private
def mark_ready(number: int) -> WerkzeugResponse:
    get_job(number)
    with write() as connection:
        changed = connection.execute("""
            UPDATE jobs SET status = 'ready', ready_at = ?
            WHERE id = ? AND status = 'received'
        """, (utc_now(), number)).rowcount
        if changed:
            connection.execute("""
                UPDATE pickup_notifications SET state = 'queued'
                WHERE job_id = ? AND state = 'subscribed'
            """, (number,))
    sent = deliver(number)
    if sent in {"failed", "uncertain"}:
        flash("Der Schläger ist abholbereit. Der Versand der Abholbenachrichtigung konnte nicht bestätigt werden.")
    return redirect(url_for(".detail", number=number), code=303)


@jobs.post("/jobs/<int:number>/pay")
@private
def mark_paid(number: int) -> WerkzeugResponse:
    with write() as connection:
        job = get_job(number)
        if job["status"] not in ("received", "ready"):
            abort(409, description="Die Zahlung kann nur für angenommene oder abholbereite Aufträge erfasst werden.")
        if job["paid_at"] is None:
            connection.execute("UPDATE jobs SET paid_at = ? WHERE id = ?", (utc_now(), number))
    return redirect(url_for(".detail", number=number), code=303)


@jobs.post("/jobs/<int:number>/return")
@private
def mark_returned(number: int) -> WerkzeugResponse:
    with write() as connection:
        job = get_job(number)
        if job["status"] != "returned":
            if job["status"] != "ready":
                abort(409, description="Der Schläger muss zuerst abholbereit sein.")
            if job["paid_at"] is None:
                abort(409, description="Erfasse zuerst die Zahlung.")
            connection.execute(
                "UPDATE jobs SET status = 'returned', returned_at = ? WHERE id = ?",
                (utc_now(), number),
            )
            connection.execute("UPDATE pickup_notifications SET email = NULL WHERE job_id = ?", (number,))
    return redirect(url_for(".detail", number=number), code=303)


@jobs.route("/owner/<token>", methods=["GET", "POST"])
def owner(token: str) -> Any:
    job = db().execute(f"""
        SELECT id, first_name, status, paid_at, {JOB_CHARGE} AS charge_cents
        FROM jobs WHERE owner_token = ?
    """, (token,)).fetchone()
    if job is None or job["status"] == "returned":
        return render_template("owner.html", public_page=True), 410 if job else 404
    error = None
    if request.method == "POST" and job["status"] == "received":
        email = request.form.get("email", "").strip()
        if len(email) > 254 or not re.fullmatch(r"[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", email):
            error = "Gib eine gültige E-Mail-Adresse ein."
        else:
            with write() as connection:
                connection.execute("""
                    INSERT INTO pickup_notifications (job_id, email)
                    SELECT id, ? FROM jobs WHERE id = ? AND status = 'received'
                    ON CONFLICT (job_id) DO NOTHING
                """, (email, job["id"]))
            return redirect(url_for(".owner", token=token), code=303)
    subscription = db().execute(
        "SELECT 1 FROM pickup_notifications WHERE job_id = ?", (job["id"],)
    ).fetchone()
    unpaid = job["paid_at"] is None
    amount = job["charge_cents"]
    paypal_username = current_app.config["PAYPAL_USERNAME"]
    paypal_url = None
    if unpaid and paypal_username and amount is not None and amount > 0:
        paypal_url = f"https://paypal.me/{paypal_username}/{decimal_euros(amount)}"
    return render_template(
        "owner.html", first_name=job["first_name"], status=STATUS[job["status"]],
        can_subscribe=job["status"] == "received" and subscription is None,
        subscribed=job["status"] == "received" and subscription is not None,
        public_page=True, error=error, unpaid=unpaid, paypal_url=paypal_url,
    ), 400 if error else 200
