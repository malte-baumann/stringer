# Stringer

A phone-friendly web app for receiving badminton rackets, managing the stringing queue, sharing pickup status, and recording string purchases.

## Run locally

Use Python 3.12 or newer and install the system QR library (Debian and Ubuntu: `libqrencode4`; Fedora: `qrencode-libs`).

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export STRINGER_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export STRINGER_SESSION_ENCRYPTION_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
export STRINGER_OIDC_ISSUER=https://auth.example.com/realms/badminton
export STRINGER_OIDC_CLIENT_ID=stringer-local
# Set STRINGER_OIDC_CLIENT_SECRET to the secret for your local Keycloak client.
flask --app stringer run
```

For local sign-in, set up a separate confidential client with the settings below, register `http://localhost:5000/auth/callback` for that client, and give your account its `operator` role. Select **Mit Google anmelden** at `http://localhost:5000`. Set up adult prices under **Preise**, then choose **Schläger annehmen** from the queue. The SQLite database is created in `instance/stringer.sqlite`. The app writes local pickup emails to `instance/mail` as `.eml` files.

## Run for the club

Use a production WSGI server with HTTPS in front of it. Set these environment variables on the server.

| Variable | Value |
| --- | --- |
| `STRINGER_PUBLIC_ORIGIN` | `https://stringer.example.com`. Generates the OIDC callback, QR codes, and links in pickup emails. |
| `STRINGER_SECRET_KEY` | A persistent random secret generated as above. |
| `STRINGER_OIDC_ISSUER` | `https://auth.example.com/realms/badminton` |
| `STRINGER_OIDC_CLIENT_ID` | `stringer` |
| `STRINGER_OIDC_CLIENT_SECRET` | The secret from the Keycloak client’s **Credentials** tab. |
| `STRINGER_SESSION_ENCRYPTION_KEY` | A persistent Fernet key generated as above. A new key requires operators to sign in again when their session next refreshes. |
| `STRINGER_DATABASE` | Path to the SQLite file on a writable persistent volume. |
| `STRINGER_TIMEZONE` | Calendar and display time zone. Defaults to `Europe/Berlin`. |
| `PAYPAL_USERNAME` | Optional PayPal.Me handle for unpaid rackets. Enter the handle on its own, for example `ClubStringer`. |
| `STRINGER_SMTP_HOST` | SMTP server hostname. |
| `STRINGER_SMTP_MODE` | `starttls` by default, or `ssl` for implicit TLS. |
| `STRINGER_SMTP_PORT` | Defaults to `587`. Set the port your SMTP service expects. |
| `STRINGER_SMTP_USER`, `STRINGER_SMTP_PASSWORD` | Credentials for SMTP, when required. |
| `STRINGER_MAIL_FROM` | The sender address authorized by your SMTP service. |

Set `PAYPAL_USERNAME` as a runtime variable in Coolify. Unpaid rackets with a positive charge get a link such as `https://paypal.me/ClubStringer/15.00`. Set EUR as the default currency in PayPal so the amount is requested in euros. Unpaid rackets also show that Wero or cash is an option. [PayPal.Me help](https://www.paypal.com/uk/cshelp/article/what-is-paypalme-help432)

### Keycloak and Coolify

1. In realm `badminton`, confirm that the Google identity provider is enabled with alias `google` and that the browser flow includes the Identity Provider Redirector. If setting up Google, register the redirect URI shown by Keycloak in the Google OAuth client.
2. Create the OpenID Connect client `stringer` with **Client authentication** and **Standard flow** enabled. Use **Client ID and Secret** authentication and set the PKCE method to **S256**. Disable Direct access grants, Implicit flow, and Service accounts roles. Set the only valid redirect URI to `https://stringer.example.com/auth/callback`.
3. Create the `operator` client role. Under **Client scopes → stringer-dedicated → Mappers**, add a **User Client Role** mapper. Set **Client ID** to `stringer`, **Token Claim Name** to `stringer_roles`, **Claim JSON Type** to `String`, and **Multivalued** to on. Enable **Add to ID token** and **Add to userinfo**. If Full Scope Allowed is disabled, explicitly include the `stringer` client’s `operator` in the dedicated scope’s role mappings.
4. Assign the `stringer` client role `operator` directly to the intended Keycloak account linked to Google. Check that the ID token and UserInfo each contain `"stringer_roles": ["operator"]` for that account.
5. Set the OIDC variables and keys in the table as Coolify runtime variables, retain the persistent SQLite volume, and use `/sign-in` as the health check. Remove the old password hash variable. Startup creates the session table automatically. [Keycloak Server Administration Guide](https://www.keycloak.org/docs/latest/server_admin/)

On the phone, sign in with Google, close and reopen the browser, and confirm the queue opens with the existing session. Then sign out and verify the queue asks for sign-in. From a separate browser session, try a Google account without the role and open a public racket status link. The app allows sessions for up to 30 days and renews them with a regular Keycloak refresh token. The Keycloak SSO and client session idle and maximum settings govern how long renewal succeeds.

Keep a backup of the SQLite database and its encryption key. A ready transition queues its email and attempts delivery. If delivery was interrupted before an attempt began, `flask --app stringer deliver-pickup-email` processes the queued messages. After resolving an explicit SMTP rejection, use `flask --app stringer deliver-pickup-email --retry-failed`. The delivery command also marks attempts interrupted for more than five minutes as unconfirmed. Verify the provider did not accept the email before running `flask --app stringer deliver-pickup-email --retry-unconfirmed JOB`. Use the job number in place of `JOB`. The private job page shows the email status.

## Tests

```sh
python -m unittest discover -s tests
npm ci
npx playwright install chromium
npm run test:browser
```

Set `CHROME_EXECUTABLE` to test with a system Chromium instead. The tests use a temporary SQLite database and capture pickup mail locally.
