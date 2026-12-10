import base64
import hashlib
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from stringer import create_app
from stringer.db import db
from tests.oidc_provider import AUTH_CONFIG, ISSUER, TestProvider, begin_login


ORIGIN = "https://stringer.example.com"


class OperatorAuthTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.app = create_app({
            **AUTH_CONFIG,
            "TESTING": True,
            "DATABASE": Path(directory) / "stringer.sqlite",
            "SECRET_KEY": "test-key",
            "PUBLIC_ORIGIN": ORIGIN,
        })
        self.browser = self.app.test_client()
        self.provider = TestProvider()
        self.enterContext(patch("requests.sessions.Session.send", side_effect=self.provider.send))
        self.now = int(time.time())
        self.enterContext(patch("stringer.auth.now", side_effect=lambda: self.now))

    def get(self, path, **options):
        return self.browser.get(path, base_url=ORIGIN, **options)

    def begin_login(self):
        return begin_login(self.browser, base_url=ORIGIN)

    def sign_in(self):
        _, callback = self.begin_login()
        return self.get(callback)

    def stored_sessions(self):
        with self.app.app_context():
            return db().execute("SELECT * FROM operator_sessions").fetchall()

    def test_sign_in_health_check_and_private_pages(self):
        with patch("requests.sessions.Session.send", side_effect=AssertionError("Unexpected OIDC request")):
            page = self.get("/sign-in")
        self.assertIn("Mit Google anmelden", page.get_data(as_text=True))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(self.browser.post("/sign-in", base_url=ORIGIN).status_code, 405)
        for path in ("/", "/prices", "/purchases", "/history"):
            self.assertEqual(self.get(path).location, "/sign-in")
        with self.browser.session_transaction(base_url=ORIGIN) as old_session:
            old_session["signed_in"] = True
        self.assertEqual(self.get("/").location, "/sign-in")

    def test_login_uses_pkce_and_keeps_a_persistent_server_side_session(self):
        query, callback = self.begin_login()
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(query["scope"], ["openid"])
        self.assertEqual(query["kc_idp_hint"], ["google"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["redirect_uri"], [f"{ORIGIN}/auth/callback"])

        response = self.get(callback)
        self.assertEqual(response.location, "/")
        code_request, = self.provider.code_requests
        self.assertEqual(code_request["redirect_uri"], query["redirect_uri"])
        verifier = code_request["code_verifier"][0]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(query["code_challenge"], [challenge])
        header = response.headers["Set-Cookie"]
        for attribute in ("Secure", "HttpOnly", "SameSite=Lax", "Expires="):
            self.assertIn(attribute, header)

        row, = self.stored_sessions()
        self.assertEqual(row["subject"], "google-user")
        self.assertEqual(row["expires_at"], self.now + 30 * 24 * 60 * 60)
        auth = self.app.extensions["stringer_auth"]
        self.assertNotIn(b"initial-refresh-token", row["refresh_token"])
        self.assertEqual(auth.cipher.decrypt(row["refresh_token"]), b"initial-refresh-token")

        cookie = self.browser.get_cookie(self.app.config["SESSION_COOKIE_NAME"], domain="stringer.example.com")
        contents = self.app.session_interface.get_signing_serializer(self.app).loads(cookie.value)
        self.assertEqual(contents, {"_permanent": True, "operator_session": row["id"]})
        reopened = create_app(dict(self.app.config)).test_client()
        reopened.set_cookie(cookie.key, cookie.value, domain="stringer.example.com")
        self.assertEqual(reopened.get("/", base_url=ORIGIN).status_code, 200)
        self.assertEqual(self.get(callback).status_code, 400)

    def test_google_user_without_client_role_is_rejected(self):
        self.provider.claims = {"realm_access": {"roles": ["operator"]}}
        self.assertEqual(self.sign_in().status_code, 403)
        self.assertEqual(self.get("/prices").location, "/sign-in")
        self.assertEqual(self.stored_sessions(), [])

    def test_invalid_authorization_responses_are_rejected(self):
        self.assertEqual(self.get("/auth/callback?state=unknown&code=unsolicited").status_code, 400)
        for changes in ({"state": "wrong"}, {"iss": "https://wrong.example"}, {"code": ""}):
            with self.subTest(changes=changes):
                _, callback = self.begin_login()
                query = {key: values[0] for key, values in parse_qs(urlsplit(callback).query).items()}
                self.assertEqual(self.get("/auth/callback?" + urlencode(query | changes)).status_code, 400)
        self.assertEqual(self.provider.code_requests, [])
        _, callback = self.begin_login()
        self.now += 600
        self.assertEqual(self.get(callback).status_code, 400)
        self.assertEqual(self.stored_sessions(), [])

    def test_invalid_id_token_claims_are_rejected(self):
        for invalid in (
            {"iss": ISSUER + "/wrong"},
            {"aud": "other-client", "azp": "stringer"},
            {"nonce": "wrong"},
            {"exp": self.now - 3600},
        ):
            with self.subTest(invalid=invalid):
                self.provider.claims = {"stringer_roles": ["operator"], **invalid}
                self.assertEqual(self.sign_in().status_code, 400)
        self.assertEqual(self.stored_sessions(), [])

    def test_renewal_rotates_token_without_extending_session(self):
        self.assertEqual(self.sign_in().status_code, 303)
        initial, = self.stored_sessions()
        self.now = initial["refresh_at"]
        self.assertEqual(self.get("/").status_code, 200)
        renewed, = self.stored_sessions()
        self.assertEqual(renewed["expires_at"], initial["expires_at"])
        self.assertGreater(renewed["refresh_at"], initial["refresh_at"])
        self.assertEqual(self.get("/prices").status_code, 200)
        self.assertEqual(self.provider.refresh_requests, ["initial-refresh-token"])
        self.now = renewed["refresh_at"]
        self.assertEqual(self.get("/").status_code, 200)
        self.assertEqual(self.provider.refresh_requests[-1], "rotated-refresh-token")

    def test_expired_session_requires_sign_in_without_refresh(self):
        self.sign_in()
        row, = self.stored_sessions()
        self.now = row["expires_at"]
        self.assertEqual(self.get("/purchases").location, "/auth/login")
        self.assertEqual(self.provider.refresh_requests, [])
        self.assertEqual(self.stored_sessions(), [])

    def test_revocation_and_role_or_subject_changes_require_sign_in(self):
        for revoked, userinfo in (
            (True, {"sub": "google-user", "stringer_roles": ["operator"]}),
            (False, {"sub": "google-user", "stringer_roles": []}),
            (False, {"sub": "different-user", "stringer_roles": ["operator"]}),
        ):
            with self.subTest(revoked=revoked, userinfo=userinfo):
                self.provider.refresh_denied = revoked
                self.provider.userinfo = userinfo
                self.sign_in()
                row, = self.stored_sessions()
                self.now = row["refresh_at"]
                self.assertEqual(self.get("/").location, "/auth/login")
                self.assertEqual(self.stored_sessions(), [])

    def test_sign_out_deletes_session_even_when_refresh_is_due(self):
        self.sign_in()
        page = self.get("/")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))[1]
        row, = self.stored_sessions()
        self.now = row["refresh_at"]
        response = self.browser.post("/sign-out", base_url=ORIGIN, data={"csrf_token": csrf})
        self.assertEqual(response.location, "/sign-in")
        self.assertEqual(self.provider.refresh_requests, [])
        self.assertEqual(self.stored_sessions(), [])
        self.assertEqual(self.get("/").location, "/sign-in")
