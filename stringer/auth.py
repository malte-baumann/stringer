import secrets
import time
from collections.abc import Callable
from datetime import timedelta
from functools import wraps
from typing import Any
from urllib.parse import urlsplit

from authlib.integrations.flask_client import OAuth, OAuthError
from authlib.integrations.requests_client import OAuth2Session
from cryptography.fernet import Fernet, InvalidToken
from flask import Flask, current_app, g, redirect, render_template, request, session, url_for
from joserfc.errors import JoseError
from requests import RequestException

from .db import db, write

SESSION_LIFETIME = timedelta(days=30)
LOGIN_TIMEOUT = 600
HTTP_TIMEOUT = 3
PROVIDER_ERRORS = (OAuthError, JoseError, RequestException, KeyError, TypeError, ValueError)
REFRESH_ERRORS = (*PROVIDER_ERRORS, InvalidToken)


def now() -> int:
    return int(time.time())


def has_operator_role(claims: dict[str, Any]) -> bool:
    roles = claims.get("stringer_roles")
    return isinstance(roles, list) and "operator" in roles


def private(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def protected(*args: Any, **kwargs: Any) -> Any:
        session_id = session.get("operator_session")
        if not session_id:
            return redirect(url_for("sign_in"), code=303)
        if not current_app.extensions["stringer_auth"].authenticate(session_id):
            session.clear()
            return redirect(url_for("start_sign_in"), code=303)
        g.operator_authenticated = True
        return view(*args, **kwargs)

    return protected


class OperatorAuth:
    def __init__(self, app: Flask):
        for setting in ("SECRET_KEY", "OIDC_ISSUER", "OIDC_CLIENT_ID",
                        "OIDC_CLIENT_SECRET", "SESSION_ENCRYPTION_KEY"):
            if not app.config[setting]:
                raise RuntimeError(f"Set STRINGER_{setting}.")
        self.issuer = app.config["OIDC_ISSUER"].rstrip("/")
        issuer_url = urlsplit(self.issuer)
        if (
            issuer_url.scheme != "https" or not issuer_url.hostname or issuer_url.username is not None
            or issuer_url.query or issuer_url.fragment
        ):
            raise RuntimeError("STRINGER_OIDC_ISSUER must be an HTTPS issuer URL.")
        self.client_id = app.config["OIDC_CLIENT_ID"]
        self.client_secret = app.config["OIDC_CLIENT_SECRET"]
        try:
            self.cipher = Fernet(app.config["SESSION_ENCRYPTION_KEY"])
        except (TypeError, ValueError) as error:
            raise RuntimeError("STRINGER_SESSION_ENCRYPTION_KEY must be a Fernet key.") from error
        self.provider = OAuth(app).register(
            "keycloak",
            client_id=self.client_id,
            client_secret=self.client_secret,
            server_metadata_url=f"{self.issuer}/.well-known/openid-configuration",
            client_kwargs={
                "scope": "openid",
                "code_challenge_method": "S256",
                "token_endpoint_auth_method": "client_secret_basic",
                "default_timeout": HTTP_TIMEOUT,
            },
        )

    def metadata(self) -> dict[str, Any]:
        metadata = self.provider.load_server_metadata()
        if metadata.get("issuer") != self.issuer:
            raise ValueError("Unexpected OIDC discovery issuer")
        for name in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "jwks_uri"):
            endpoint = urlsplit(metadata[name])
            if endpoint.scheme != "https" or not endpoint.hostname:
                raise ValueError("Invalid OIDC endpoint")
        return metadata

    def token_fields(self, token: dict[str, Any]) -> tuple[bytes, int]:
        refresh_token = token["refresh_token"]
        access_token = token["access_token"]
        lifetime = min(int(token["expires_in"]), int(SESSION_LIFETIME.total_seconds()))
        if (
            not isinstance(refresh_token, str) or not refresh_token
            or not isinstance(access_token, str) or not access_token or lifetime <= 0
        ):
            raise ValueError("Incomplete OIDC token response")
        return self.cipher.encrypt(refresh_token.encode()), now() + lifetime - min(15, lifetime // 10)

    def authenticate(self, session_id: str) -> bool:
        query = "SELECT * FROM operator_sessions WHERE id = ?"
        row = db().execute(query, (session_id,)).fetchone()
        if row is None:
            return False
        current_time = now()
        if current_time < min(row["expires_at"], row["refresh_at"]):
            return True

        # Serialize refreshes so parallel requests cannot reuse a rotating refresh token.
        with write() as connection:
            row = connection.execute(query, (session_id,)).fetchone()
            if row is None:
                return False
            current_time = now()
            if current_time >= row["expires_at"]:
                connection.execute("DELETE FROM operator_sessions WHERE id = ?", (session_id,))
                return False
            if current_time < row["refresh_at"]:
                return True
            try:
                metadata = self.metadata()
                refresh_token = self.cipher.decrypt(row["refresh_token"]).decode()
                with OAuth2Session(
                    self.client_id, self.client_secret,
                    token_endpoint_auth_method="client_secret_basic", default_timeout=HTTP_TIMEOUT,
                ) as client:
                    token = client.refresh_token(
                        metadata["token_endpoint"], refresh_token=refresh_token, allow_redirects=False,
                    )
                fields = self.token_fields(token)
                userinfo = self.provider.userinfo(
                    token={"access_token": token["access_token"], "token_type": "Bearer"},
                    allow_redirects=False,
                )
                if userinfo.get("sub") != row["subject"] or not has_operator_role(userinfo):
                    raise ValueError("Operator authorization ended")
            except REFRESH_ERRORS:
                current_app.logger.info("Keycloak operator session could not be renewed.")
                connection.execute("DELETE FROM operator_sessions WHERE id = ?", (session_id,))
                return False
            if now() >= row["expires_at"]:
                connection.execute("DELETE FROM operator_sessions WHERE id = ?", (session_id,))
                return False
            connection.execute(
                "UPDATE operator_sessions SET refresh_token = ?, refresh_at = ? WHERE id = ?",
                (*fields, session_id),
            )
        return True


def init_auth(app: Flask) -> None:
    auth = OperatorAuth(app)
    app.extensions["stringer_auth"] = auth
    app.config.update(
        PERMANENT_SESSION_LIFETIME=SESSION_LIFETIME,
        SESSION_REFRESH_EACH_REQUEST=False,
    )

    @app.get("/sign-in")
    def sign_in():
        return render_template("sign_in.html")

    @app.get("/auth/login")
    def start_sign_in():
        session_id = session.get("operator_session")
        if session_id and auth.authenticate(session_id):
            return redirect(url_for("jobs.queue"), code=303)
        session.clear()
        try:
            auth.metadata()
            callback = app.config["PUBLIC_ORIGIN"] + url_for("auth_callback")
            response = auth.provider.authorize_redirect(callback, kc_idp_hint="google")
        except PROVIDER_ERRORS:
            app.logger.warning("Could not start Keycloak sign-in.")
            return render_template("sign_in.html", error="Die Anmeldung ist gerade nicht verfügbar."), 503
        session["oidc_started_at"] = now()
        return response

    @app.get("/auth/callback")
    def auth_callback():
        started = session.pop("oidc_started_at", None)
        invalid = "Die Anmeldung ist fehlgeschlagen. Bitte versuche es erneut."
        if started is None:
            return render_template("sign_in.html", error=invalid), 400
        try:
            if now() >= started + LOGIN_TIMEOUT or not request.args.get("code"):
                raise ValueError("Missing or expired authorization response")
            if request.args.get("iss", auth.issuer) != auth.issuer:
                raise ValueError("Unexpected authorization response issuer")
            auth.metadata()
            token = auth.provider.authorize_access_token(
                claims_options={
                    "iss": {"essential": True, "value": auth.issuer},
                    "aud": {"essential": True, "values": [auth.client_id]},
                },
                leeway=30,
                allow_redirects=False,
            )
            claims = token["userinfo"]
            if not token.get("id_token") or not claims.get("sub"):
                raise ValueError("Missing OIDC identity")
            fields = auth.token_fields(token)
        except PROVIDER_ERRORS:
            return render_template("sign_in.html", error=invalid), 400
        finally:
            session.clear()
        if not has_operator_role(claims):
            return render_template("sign_in.html", error="Dieses Konto hat keinen Zugriff auf Stringer."), 403

        session_id = secrets.token_urlsafe(32)
        current_time = now()
        with write() as connection:
            connection.execute("DELETE FROM operator_sessions WHERE expires_at <= ?", (current_time,))
            connection.execute(
                """INSERT INTO operator_sessions (id, subject, refresh_token, refresh_at, expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (session_id, claims["sub"], *fields, current_time + int(SESSION_LIFETIME.total_seconds())),
            )
        session.permanent = True
        session["operator_session"] = session_id
        return redirect(url_for("jobs.queue"), code=303)

    @app.post("/sign-out")
    def sign_out():
        session_id = session.get("operator_session")
        if session_id:
            with write() as connection:
                connection.execute("DELETE FROM operator_sessions WHERE id = ?", (session_id,))
        session.clear()
        return redirect(url_for("sign_in"), code=303)
