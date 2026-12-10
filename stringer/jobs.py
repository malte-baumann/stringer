import re
import secrets
import sqlite3
from datetime import timezone
from typing import Any
from unicodedata import normalize

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for

from werkzeug.wrappers import Response as WerkzeugResponse

from . import read_submission_key
from .auth import private
from .db import JOB_DETAILS, RACKET_CHARGE, db, write
from .email import deliver, owner_url
from .finances import decimal_euros, parse_cents, string_prices
from .qr import qr_svg
from .reporting import reporting_period

jobs = Blueprint("jobs", __name__)
STATUS = {"received": "Angenommen", "ready": "Abholbereit", "returned": "Abgeholt"}
KIDS_PRICE_CENTS = 1500
MAX_RACKETS = 50
RACKET_FIELDS = ("string_id", "tension", "child", "charge", "shown_price")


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
    completed = db().execute("""
        SELECT orders.*, in_period.racket_count_in_period, in_period.last_completion
        FROM (""" + JOB_DETAILS + """) orders
        JOIN (
            SELECT job_id, COUNT(*) AS racket_count_in_period, MAX(ready_at) AS last_completion
            FROM job_rackets
            WHERE ready_at IS NOT NULL AND (:start IS NULL OR ready_at >= :start)
              AND (:end IS NULL OR ready_at < :end)
            GROUP BY job_id
        ) in_period ON in_period.job_id = orders.id
        ORDER BY in_period.last_completion DESC, orders.id DESC
    """, period.bounds(timestamps=True)).fetchall()
    counts: dict[tuple[str, str], int] = {}
    names: dict[tuple[str, str], str] = {}
    for job in completed:
        first, last = job["first_name"], job["last_name"]
        key = (owner_name_key(first), owner_name_key(last))
        names.setdefault(key, f"{first} {last}")
        counts[key] = counts.get(key, 0) + job["racket_count_in_period"]
    ordered = sorted(counts, key=lambda key: (-counts[key], key))
    owners = [(names[key], counts[key]) for key in ordered]
    return render_template(
        "history.html", completed=completed, owners=owners, period=period, statuses=STATUS,
        total=sum(counts.values()),
    )


def owner_name_key(name: str) -> str:
    return normalize("NFC", " ".join(name.split())).casefold()


def get_job(number: int) -> sqlite3.Row:
    job = db().execute(JOB_DETAILS + " WHERE jobs.id = ?", (number,)).fetchone()
    if job is None:
        abort(404)
    return job


def job_rackets(number: int) -> list[sqlite3.Row]:
    return db().execute(f"""
        SELECT job_rackets.*, strings.name AS string_name, {RACKET_CHARGE} AS charge_cents
        FROM job_rackets LEFT JOIN strings ON strings.id = job_rackets.string_id
        WHERE job_rackets.job_id = ? ORDER BY position
    """, (number,)).fetchall()


@jobs.route("/jobs/new", methods=["GET", "POST"])
@jobs.route("/jobs/<int:number>/edit", methods=["GET", "POST"])
@private
def new(number: int | None = None) -> Any:
    original = get_job(number) if number is not None else None
    if original is not None and original["status"] == "returned":
        abort(409, description="Dieser Schläger wurde bereits abgeholt.")
    error = None
    values = request.form if request.method == "POST" else dict(original or {})
    originals = job_rackets(number) if number is not None else []
    rackets = [dict(racket) for racket in originals] or [{}]
    if request.method == "POST":
        rackets = [racket_fields(index) for index in range(1, len(rackets) + 1)]
        try:
            if number is None:
                count = request.form.get("racket_count", "1")
                if not re.fullmatch(r"[1-9][0-9]?", count) or int(count) > MAX_RACKETS:
                    raise ValueError(f"Erfasse zwischen 1 und {MAX_RACKETS} Schläger pro Annahme.")
                rackets = [racket_fields(index) for index in range(1, int(count) + 1)]
            saved = save_job(number, rackets)
        except ValueError as invalid:
            error = str(invalid)
        else:
            return redirect(url_for(".detail", number=saved), code=303)
    owners = db().execute("""
        SELECT DISTINCT first_name, last_name FROM jobs ORDER BY last_name COLLATE NOCASE, first_name
    """).fetchall()
    return render_template(
        "job_form.html", owners=owners, prices=string_prices(),
        values=values, rackets=rackets, originals=originals, original=original, error=error,
        kids_price=KIDS_PRICE_CENTS, max_rackets=MAX_RACKETS,
    ), 400 if error else 200


def racket_fields(index: int) -> dict[str, str]:
    suffix = f"_{index}" if index > 1 else ""
    return {field: request.form.get(field + suffix, "") for field in RACKET_FIELDS}


def racket_details(
    connection: sqlite3.Connection, values: dict[str, str], original: sqlite3.Row | None,
) -> tuple[str, bool, int | None, int | None, int | None]:
    tension = values["tension"].strip()
    child = values["child"] == "1"
    selection = values["string_id"].strip()
    charge = values["charge"].strip()
    shown_price = values["shown_price"]
    if len(tension) > 40:
        raise ValueError("Die Besaitungshärte darf höchstens 40 Zeichen lang sein.")
    if selection and not re.fullmatch(r"[0-9]{1,18}", selection):
        raise ValueError("Wähle eine Saite aus der Preisliste.")
    string_id = int(selection) if selection else None
    override = parse_cents(charge) if charge else None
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
    return tension, child, string_id, suggested, override


def save_job(number: int | None, rackets: list[dict[str, str]]) -> int:
    first = request.form.get("first_name", "").strip()
    last = request.form.get("last_name", "").strip()
    priority = request.form.get("priority") == "1"
    if not all(0 < len(name) <= 80 for name in (first, last)):
        raise ValueError("Gib den Vor- und Nachnamen der Person ein.")
    with write() as connection:
        originals: list[sqlite3.Row | None]
        if number is None:
            submission = read_submission_key()
            existing = connection.execute(
                "SELECT id FROM jobs WHERE submission_key = ?", (submission,)
            ).fetchone()
            if existing is not None:
                return int(existing["id"])
            cursor = connection.execute("""
                INSERT INTO jobs (first_name, last_name, priority, submission_key, owner_token, received_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (first, last, priority, submission, secrets.token_urlsafe(24), utc_now()))
            assert cursor.lastrowid is not None
            number = cursor.lastrowid
            originals = [None] * len(rackets)
        else:
            if get_job(number)["status"] == "returned":
                abort(409, description="Dieser Auftrag wurde bereits abgeholt.")
            originals = list(job_rackets(number))
            connection.execute(
                "UPDATE jobs SET first_name = ?, last_name = ?, priority = ? WHERE id = ?",
                (first, last, priority, number),
            )

        for position, (racket, original) in enumerate(zip(rackets, originals, strict=True), 1):
            try:
                details = racket_details(connection, racket, original)
            except ValueError as invalid:
                if len(rackets) == 1:
                    raise
                raise ValueError(f"Schläger {position}: {invalid}") from invalid
            connection.execute("""
                INSERT INTO job_rackets (job_id, position, tension, child, string_id, suggested_cents, override_cents)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (job_id, position) DO UPDATE SET
                    tension = excluded.tension, child = excluded.child, string_id = excluded.string_id,
                    suggested_cents = excluded.suggested_cents, override_cents = excluded.override_cents
            """, (number, position, *details))
    return number


@jobs.get("/jobs/<int:number>")
@private
def detail(number: int) -> str:
    job = get_job(number)
    notification = db().execute("SELECT state FROM pickup_notifications WHERE job_id = ?", (number,)).fetchone()
    return render_template(
        "job.html", job=job, status=STATUS[job["status"]], rackets=job_rackets(number),
        owner_url=owner_url(job["owner_token"]),
        notification=notification["state"] if notification else None,
    )


@jobs.post("/jobs/<int:number>/charge")
@jobs.post("/jobs/<int:number>/rackets/<int:position>/charge")
@private
def record_missing_charge(number: int, position: int = 1) -> WerkzeugResponse:
    get_job(number)
    try:
        charge = parse_cents(request.form.get("charge", ""))
    except ValueError as invalid:
        flash(str(invalid))
    else:
        with write() as connection:
            changed = connection.execute("""
                UPDATE job_rackets SET override_cents = ?
                WHERE job_id = ? AND position = ?
                  AND suggested_cents IS NULL AND override_cents IS NULL
                  AND EXISTS (SELECT 1 FROM jobs WHERE id = job_id AND status = 'returned')
            """, (charge, number, position)).rowcount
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
@jobs.post("/jobs/<int:number>/rackets/<int:position>/ready")
@private
def mark_ready(number: int, position: int | None = None) -> WerkzeugResponse:
    with write() as connection:
        job = get_job(number)
        if position is None:
            if job["racket_count"] > 1:
                abort(409, description="Wähle den Schläger aus, der fertig ist.")
            position = 1
        if not 1 <= position <= job["racket_count"]:
            abort(404)
        if job["status"] == "received":
            now = utc_now()
            connection.execute("""
                UPDATE job_rackets SET ready_at = ?
                WHERE job_id = ? AND position = ? AND ready_at IS NULL
            """, (now, number, position))
            changed = connection.execute("""
                UPDATE jobs SET status = 'ready', ready_at = ? WHERE id = ?
                  AND NOT EXISTS (SELECT 1 FROM job_rackets WHERE job_id = jobs.id AND ready_at IS NULL)
            """, (now, number)).rowcount
            if changed:
                connection.execute("""
                    UPDATE pickup_notifications SET state = 'queued'
                    WHERE job_id = ? AND state = 'subscribed'
                """, (number,))
    sent = deliver(number)
    if sent in {"failed", "uncertain"}:
        flash("Der Auftrag ist abholbereit. Der Versand der Abholbenachrichtigung konnte nicht bestätigt werden.")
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
    job = db().execute("""
        SELECT id, first_name, status, paid_at, charge_cents, racket_count
        FROM (""" + JOB_DETAILS + """) WHERE owner_token = ?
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
        rackets=job_rackets(job["id"]) if job["racket_count"] > 1 else (),
        amount=amount,
    ), 400 if error else 200
