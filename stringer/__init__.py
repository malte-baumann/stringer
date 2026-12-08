import hmac
import os
import re
import secrets
from collections.abc import Callable
from datetime import date, datetime, timezone
from functools import wraps
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import (
    Flask, Response, abort, redirect, render_template, request, session, url_for,
)
from werkzeug.exceptions import BadRequest, Conflict, HTTPException
from werkzeug.security import check_password_hash
from werkzeug.wrappers import Response as WerkzeugResponse

from .db import close_db, init_db
from .email import deliver_pickup_email


def private(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def protected(*args: Any, **kwargs: Any) -> Any:
        if not session.get("signed_in"):
            return redirect(url_for("sign_in"), code=303)
        return view(*args, **kwargs)

    return protected


def create_app(config: dict[str, Any] | None = None) -> Flask:
    from .finances import decimal_euros, euro, finance
    from .jobs import jobs

    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=os.environ.get("STRINGER_DATABASE", os.path.join(app.instance_path, "stringer.sqlite")),
        SECRET_KEY=os.environ.get("STRINGER_SECRET_KEY"),
        PASSWORD_HASH=os.environ.get("STRINGER_PASSWORD_HASH"),
        PUBLIC_ORIGIN=os.environ.get("STRINGER_PUBLIC_ORIGIN", "http://localhost:5000"),
        PAYPAL_USERNAME=os.environ.get("PAYPAL_USERNAME"),
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=16_384,
        MAX_FORM_MEMORY_SIZE=16_384,
        SEND_PICKUP_EMAIL=None,
        SMTP_HOST=os.environ.get("STRINGER_SMTP_HOST"),
        SMTP_MODE=os.environ.get("STRINGER_SMTP_MODE", "starttls"),
        SMTP_PORT=int(os.environ.get("STRINGER_SMTP_PORT", "587")),
        SMTP_USER=os.environ.get("STRINGER_SMTP_USER"),
        SMTP_PASSWORD=os.environ.get("STRINGER_SMTP_PASSWORD"),
        MAIL_FROM=os.environ.get("STRINGER_MAIL_FROM"),
        NOW=lambda: datetime.now(timezone.utc),
        TIMEZONE=os.environ.get("STRINGER_TIMEZONE", "Europe/Berlin"),
        LOCAL_MAIL_DIRECTORY=os.path.join(app.instance_path, "mail"),
    )
    if config:
        app.config.update(config)
    paypal_username = (app.config["PAYPAL_USERNAME"] or "").strip()
    if paypal_username and not re.fullmatch(r"[a-zA-Z0-9]{1,20}", paypal_username):
        raise RuntimeError("PAYPAL_USERNAME must be the PayPal.Me handle (up to 20 letters or digits).")
    app.config["PAYPAL_USERNAME"] = paypal_username
    if not app.config["SECRET_KEY"] or not app.config["PASSWORD_HASH"]:
        raise RuntimeError("Set STRINGER_SECRET_KEY and STRINGER_PASSWORD_HASH.")
    public = urlsplit(app.config["PUBLIC_ORIGIN"])
    if (
        public.scheme not in {"http", "https"} or not public.hostname
        or public.path not in {"", "/"} or public.query or public.fragment or public.username
    ):
        raise RuntimeError("STRINGER_PUBLIC_ORIGIN must be the full origin without a path.")
    app.config["PUBLIC_ORIGIN"] = f"{public.scheme}://{public.netloc}"
    app.config["TRUSTED_HOSTS"] = [public.hostname]
    if app.config["SMTP_MODE"] not in {"ssl", "starttls"}:
        raise RuntimeError("STRINGER_SMTP_MODE must be ssl or starttls.")
    if not app.config["TESTING"] and (
        (public.scheme == "https" and not app.config["SMTP_HOST"])
        or (app.config["SMTP_HOST"] and not app.config["MAIL_FROM"])
    ):
        raise RuntimeError("Set STRINGER_SMTP_HOST and STRINGER_MAIL_FROM for email delivery.")
    if not app.config["MAIL_FROM"]:
        app.config["MAIL_FROM"] = "Stringer <stringer@localhost>"
    if not config or "SESSION_COOKIE_SECURE" not in config:
        app.config["SESSION_COOKIE_SECURE"] = public.scheme == "https"

    @app.context_processor
    def template_helpers() -> dict[str, Any]:
        return {"csrf_token": csrf_token, "submission_field": submission_field}

    def password_version() -> str:
        return hmac.new(
            app.config["SECRET_KEY"].encode(), app.config["PASSWORD_HASH"].encode(), "sha256"
        ).hexdigest()

    @app.before_request
    def version_session() -> None:
        if session.get("signed_in") and session.get("password_version") != password_version():
            session.clear()

    @app.before_request
    def protect_forms() -> None:
        if request.method == "POST":
            expected = session.get("csrf_token")
            submitted = request.form.get("csrf_token", "")
            if not expected or not secrets.compare_digest(expected.encode(), submitted.encode()):
                abort(400, description="Das Formular ist abgelaufen. Öffne die Seite erneut und versuche es noch einmal.")

    @app.errorhandler(HTTPException)
    def show_http_error(error: HTTPException) -> WerkzeugResponse:
        title = {
            400: "Ungültige Anfrage",
            403: "Zugriff verweigert",
            404: "Seite nicht gefunden",
            405: "Aktion nicht verfügbar",
            409: "Auftrag konnte nicht geändert werden",
            410: "Link nicht mehr verfügbar",
            413: "Anfrage zu groß",
            500: "Interner Serverfehler",
        }.get(error.code or 500, "Ein Fehler ist aufgetreten")
        description = (
            error.description
            if type(error) in (BadRequest, Conflict) and error.description != type(error).description
            else None
        )
        response = error.get_response()
        response.set_data(render_template("error.html", title=title, description=description))
        return response

    @app.after_request
    def response_headers(response: Response) -> Response:
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/sign-in", methods=["GET", "POST"])
    def sign_in() -> Any:
        if session.get("signed_in"):
            return redirect(url_for("jobs.queue"), code=303)
        if request.method == "POST":
            password = request.form.get("password", "")
            if len(password) <= 1024 and check_password_hash(app.config["PASSWORD_HASH"], password):
                session.clear()
                session["signed_in"] = True
                session["password_version"] = password_version()
                return redirect(url_for("jobs.queue"), code=303)
            return render_template("sign_in.html", error="Das Passwort ist falsch."), 401
        return render_template("sign_in.html")

    @app.post("/sign-out")
    @private
    def sign_out() -> WerkzeugResponse:
        session.clear()
        return redirect(url_for("sign_in"), code=303)

    app.register_blueprint(jobs)
    app.register_blueprint(finance)
    app.add_template_filter(euro)
    app.add_template_filter(decimal_euros)
    display_timezone = ZoneInfo(app.config["TIMEZONE"])
    app.add_template_filter(
        lambda value: datetime.fromisoformat(value).astimezone(display_timezone).strftime("%d.%m.%Y, %H:%M"),
        "local_time",
    )
    app.add_template_filter(lambda value: date.fromisoformat(value).strftime("%d.%m.%Y"), "local_date")
    app.cli.add_command(deliver_pickup_email)
    app.teardown_appcontext(close_db)
    init_db(app.config["DATABASE"])
    return app


def csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def read_submission_key() -> str:
    value = request.form.get("submission_key", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{24}", value):
        raise ValueError("Das Formular ist abgelaufen. Prüfe die Angaben und speichere erneut.")
    return value


def submission_field() -> str:
    try:
        return read_submission_key()
    except ValueError:
        return secrets.token_urlsafe(18)
