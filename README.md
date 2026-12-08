# Stringer

A phone-friendly web app for receiving badminton rackets, managing the stringing queue, sharing pickup status, and recording string purchases.

## Run locally

Use Python 3.12 or newer and install the system QR library (Debian and Ubuntu: `libqrencode4`; Fedora: `qrencode-libs`).

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export STRINGER_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export STRINGER_PASSWORD_HASH="$(python -c 'from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass("Stringer password: ")))')"
flask --app stringer run
```

Open `http://localhost:5000` and sign in with the password you entered. Set up the adult prices in **Prices**, then choose **Receive racket** from the queue. The SQLite database is created in `instance/stringer.sqlite`. In local preview, pickup emails are written to `instance/mail` as `.eml` files.

## Run for the club

Use a production WSGI server with HTTPS in front of it. Set these environment variables on the server.

| Variable | Value |
| --- | --- |
| `STRINGER_PUBLIC_ORIGIN` | The HTTPS origin reachable from the stringer’s phone and owners’ phones. The QR codes and pickup emails use this address. |
| `STRINGER_SECRET_KEY` | A persistent random secret generated as above. |
| `STRINGER_PASSWORD_HASH` | The generated hash of the stringer’s password. |
| `STRINGER_DATABASE` | Path to the SQLite file on a writable persistent volume. |
| `STRINGER_TIMEZONE` | Calendar and display time zone. Defaults to `Europe/Berlin`. |
| `PAYPAL_USERNAME` | Optional PayPal.Me handle for unpaid rackets. Enter the handle on its own, for example `ClubStringer`. |
| `STRINGER_SMTP_HOST` | SMTP server hostname. |
| `STRINGER_SMTP_MODE` | `starttls` by default, or `ssl` for implicit TLS. |
| `STRINGER_SMTP_PORT` | Defaults to `587`. Set the port your SMTP service expects. |
| `STRINGER_SMTP_USER`, `STRINGER_SMTP_PASSWORD` | Credentials for SMTP, when required. |
| `STRINGER_MAIL_FROM` | The sender address authorized by your SMTP service. |

Set `PAYPAL_USERNAME` as a runtime variable in Coolify. Unpaid rackets with a positive charge get a link such as `https://paypal.me/ClubStringer/15.00`. Set EUR as the default currency in PayPal so the amount is requested in euros. Unpaid rackets also show that Wero or cash is an option. [PayPal.Me help](https://www.paypal.com/uk/cshelp/article/what-is-paypalme-help432)

Keep a backup of the SQLite database and rate-limit sign-in attempts at the HTTPS proxy. A ready transition queues its email and attempts delivery. If delivery was interrupted before an attempt began, `flask --app stringer deliver-pickup-email` processes the queued messages. After resolving an explicit SMTP rejection, use `flask --app stringer deliver-pickup-email --retry-failed`. The delivery command also marks attempts interrupted for more than five minutes as unconfirmed. Verify the provider did not accept the email before running `flask --app stringer deliver-pickup-email --retry-unconfirmed JOB`. Use the job number in place of `JOB`. The private job page shows the email status.

## Tests

```sh
python -m unittest discover -s tests
npm ci
npx playwright install chromium
npm run test:browser
```

Set `CHROME_EXECUTABLE` to test with a system Chromium instead. The tests use a temporary SQLite database and capture pickup mail locally.
