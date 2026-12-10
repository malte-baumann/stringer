import json
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.fernet import Fernet
from joserfc import jwt
from joserfc.jwk import RSAKey
from requests import Response


ISSUER = "https://keycloak.example/realms/badminton"
AUTH_CONFIG = {
    "OIDC_ISSUER": ISSUER,
    "OIDC_CLIENT_ID": "stringer",
    "OIDC_CLIENT_SECRET": "test-client-secret",
    "SESSION_ENCRYPTION_KEY": Fernet.generate_key(),
}
SIGNING_KEY = RSAKey.generate_key(2048, parameters={"kid": "test-signing-key"})


class TestProvider:
    def __init__(self):
        self.claims = {"stringer_roles": ["operator"]}
        self.userinfo = {"sub": "google-user", "stringer_roles": ["operator"]}
        self.refresh_denied = False
        self.refresh_requests = []
        self.code_requests = []

    def send(self, request, **kwargs):
        if request.url == f"{ISSUER}/.well-known/openid-configuration":
            return self.response({
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/auth",
                "token_endpoint": f"{ISSUER}/token",
                "userinfo_endpoint": f"{ISSUER}/userinfo",
                "jwks_uri": f"{ISSUER}/certs",
                "id_token_signing_alg_values_supported": ["RS256"],
            })
        if request.url == f"{ISSUER}/certs":
            return self.response({"keys": [SIGNING_KEY.as_dict()]})
        if request.url == f"{ISSUER}/userinfo":
            assert request.headers["Authorization"] == "Bearer refreshed-access-token"
            return self.response(self.userinfo)
        if request.url != f"{ISSUER}/token":
            raise AssertionError(f"Unexpected provider request to {request.url}")
        assert request.headers["Authorization"].startswith("Basic ")
        fields = parse_qs(request.body)
        if fields["grant_type"] == ["refresh_token"]:
            self.refresh_requests.append(fields["refresh_token"][0])
            if self.refresh_denied:
                return self.response({"error": "invalid_grant"}, 400)
            return self.response({
                "access_token": "refreshed-access-token", "token_type": "Bearer",
                "refresh_token": "rotated-refresh-token", "expires_in": 20,
            })
        assert fields["grant_type"] == ["authorization_code"]
        self.code_requests.append(fields)
        now = int(time.time())
        claims = {
            "iss": ISSUER, "sub": "google-user", "aud": "stringer", "iat": now,
            "exp": now + 300, "nonce": fields["code"][0], **self.claims,
        }
        return self.response({
            "access_token": "initial-access-token", "token_type": "Bearer",
            "refresh_token": "initial-refresh-token", "expires_in": 300,
            "id_token": jwt.encode({"alg": "RS256", "kid": "test-signing-key"}, claims, SIGNING_KEY),
        })

    @staticmethod
    def response(data, status=200):
        response = Response()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(data).encode()
        return response


def begin_login(browser, **request_options):
    response = browser.get("/auth/login", **request_options)
    assert response.status_code == 302, response.get_data(as_text=True)
    query = parse_qs(urlsplit(response.location).query)
    callback = "/auth/callback?" + urlencode({"state": query["state"][0], "code": query["nonce"][0]})
    return query, callback
