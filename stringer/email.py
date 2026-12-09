import os
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path
from urllib.parse import urlsplit

import click
from flask import current_app, url_for
from flask.cli import with_appcontext

from .db import db, write


class DeliveryRejected(Exception):
    """The message was not accepted and can be retried."""


def owner_url(token: str) -> str:
    return current_app.config["PUBLIC_ORIGIN"] + url_for("jobs.owner", token=token)


def send_smtp(message: EmailMessage) -> None:
    config = current_app.config
    server: smtplib.SMTP | None = None
    context = ssl.create_default_context()
    try:
        if config["SMTP_MODE"] == "ssl":
            server = smtplib.SMTP_SSL(config["SMTP_HOST"], config["SMTP_PORT"], timeout=8, context=context)
        else:
            server = smtplib.SMTP(config["SMTP_HOST"], config["SMTP_PORT"], timeout=8)
            server.starttls(context=context)
        if config["SMTP_USER"]:
            server.login(config["SMTP_USER"], config["SMTP_PASSWORD"])
    except (OSError, smtplib.SMTPException) as error:
        if server is not None:
            server.close()
        raise DeliveryRejected from error

    try:
        server.send_message(message)
    except (
        smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError,
    ) as error:
        raise DeliveryRejected from error
    finally:
        server.close()


def deliver(number: int, *, eligible: str = "queued") -> str | None:
    claimed_at = current_app.config["NOW"]().isoformat()
    with write() as connection:
        subscription = connection.execute("""
            UPDATE pickup_notifications SET state = 'sending', claimed_at = ?
            WHERE job_id = ? AND state = ?
              AND EXISTS (SELECT 1 FROM jobs WHERE id = ? AND status = 'ready')
            RETURNING email
        """, (claimed_at, number, eligible, number)).fetchone()
        if subscription is None:
            return None
        token, racket_count = connection.execute("""
            SELECT owner_token, (SELECT COUNT(*) FROM job_rackets WHERE job_id = jobs.id)
            FROM jobs WHERE id = ?
        """, (number,)).fetchone()

    config = current_app.config
    hostname = urlsplit(config["PUBLIC_ORIGIN"]).hostname
    message = EmailMessage()
    message["From"] = config["MAIL_FROM"]
    message["To"] = subscription["email"]
    multiple = racket_count > 1
    title = "Deine Schläger sind fertig bespannt." if multiple else "Dein Schläger ist fertig bespannt."
    pickup = "deine Schläger" if multiple else "den Schläger"
    pronoun = "sie" if multiple else "ihn"
    message["Subject"] = title
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = f"<pickup-{token}@{hostname}>"
    message.set_content(
        f"{title} Im nächsten Training bringe ich {pickup} mit.\n\n"
        f"Du hast es eilig? Melde dich bei mir, dann kannst du {pronoun} auch bei mir abholen.\n\n"
        f"{owner_url(token)}\n"
    )

    state = "sent"
    try:
        if config["SEND_PICKUP_EMAIL"] is not None:
            config["SEND_PICKUP_EMAIL"](message)
        elif config["SMTP_HOST"]:
            send_smtp(message)
        else:
            directory = Path(config["LOCAL_MAIL_DIRECTORY"])
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            file_path = directory / f"pickup-{number}.eml"
            with os.fdopen(os.open(file_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
                file.write(message.as_bytes())
    except DeliveryRejected:
        state = "failed"
    except (OSError, smtplib.SMTPException):
        # The server may have accepted the message before the connection failed.
        state = "uncertain"
    with write() as connection:
        connection.execute("""
            UPDATE pickup_notifications
            SET state = ?, claimed_at = NULL, email = CASE WHEN ? IN ('failed', 'uncertain') AND
                EXISTS (SELECT 1 FROM jobs WHERE id = ? AND status = 'ready')
                THEN email ELSE NULL END
            WHERE job_id = ?
        """, (state, state, number, number))
    if state != "sent":
        current_app.logger.warning("Pickup email for job %s: %s", number, state)
    return state


@click.command("deliver-pickup-email")
@click.option("--retry-failed", is_flag=True, help="Retry messages explicitly rejected before delivery.")
@click.option("--retry-unconfirmed", type=click.IntRange(min=1), metavar="JOB",
              help="Retry this job after verifying its email was not accepted by the provider.")
@with_appcontext
def deliver_pickup_email(retry_failed: bool, retry_unconfirmed: int | None) -> None:
    if retry_failed and retry_unconfirmed is not None:
        raise click.UsageError("Choose only one retry mode.")
    stale_before = (current_app.config["NOW"]() - timedelta(minutes=5)).isoformat()
    with write() as connection:
        connection.execute("""
            UPDATE pickup_notifications SET state = 'uncertain', claimed_at = NULL
            WHERE state = 'sending' AND claimed_at < ?
        """, (stale_before,))

    # The request context supplies the same URL rules used to render QR codes.
    with current_app.test_request_context(base_url=current_app.config["PUBLIC_ORIGIN"]):
        state = "failed" if retry_failed else "queued"
        if retry_unconfirmed is not None:
            state = "uncertain"
        candidates = db().execute("""
            SELECT n.job_id FROM pickup_notifications n
            JOIN jobs ON jobs.id = n.job_id
            WHERE n.state = ? AND jobs.status = 'ready' AND (? IS NULL OR n.job_id = ?)
            ORDER BY n.job_id
        """, (state, retry_unconfirmed, retry_unconfirmed)).fetchall()
        delivered = sum(deliver(row["job_id"], eligible=state) == "sent" for row in candidates)
    click.echo(f"Delivered {delivered} of {len(candidates)} pickup notifications.")
